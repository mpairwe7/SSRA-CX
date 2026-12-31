"""The gateway in production talks only to clients with a certificate. Real sockets on loopback."""

from __future__ import annotations

import contextlib
import os
import socket
import ssl
import threading
import time
from collections.abc import Generator
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

import httpx
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from cryptography.x509.oid import NameOID
from ssra_core import RiskTier, SSRAError, utc_now
from ssra_runtime.gateway_server import create_agentgateway_app
from ssra_runtime.gateway_tls import server_config, server_context
from ssra_runtime.tools import GovernedMcpGatewayClient
from ssra_runtime.tools.llm_client import GovernedLlmClient

# Python 3.13 and later refuse a certificate that does not say what its key is for.
_KEY_USAGES = (
    "digital_signature",
    "content_commitment",
    "key_encipherment",
    "data_encipherment",
    "key_agreement",
    "key_cert_sign",
    "crl_sign",
    "encipher_only",
    "decipher_only",
)


class Authority:
    """A certificate authority that exists only in this test."""

    def __init__(self, name: str) -> None:
        self._key = ec.generate_private_key(ec.SECP256R1())
        self._name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        self.certificate = self._sign(self._name, self._key, is_ca=True)

    def _sign(
        self, subject: x509.Name, key: ec.EllipticCurvePrivateKey, *, is_ca: bool
    ) -> x509.Certificate:
        now = utc_now()
        usage = dict.fromkeys(_KEY_USAGES, False) | (
            {"key_cert_sign": True, "crl_sign": True} if is_ca else {"digital_signature": True}
        )
        issuer = x509.AuthorityKeyIdentifier.from_issuer_public_key(self._key.public_key())
        return (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(self._name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
            .add_extension(x509.BasicConstraints(ca=is_ca, path_length=None), critical=True)
            .add_extension(x509.KeyUsage(**usage), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), False)
            .add_extension(issuer, critical=False)
            .sign(self._key, hashes.SHA256())
        )

    def issue(self, folder: Path, *, trusts: Authority | None = None) -> int:
        """Write a certificate with its key, and return its serial number."""
        folder.mkdir(exist_ok=True)
        key = ec.generate_private_key(ec.SECP256R1())
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, folder.name)])
        certificate = self._sign(name, key, is_ca=False)
        (folder / "client.crt").write_bytes(certificate.public_bytes(Encoding.PEM))
        (folder / "client.key").write_bytes(
            key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
        )
        ca = (trusts or self).certificate
        (folder / "ca.crt").write_bytes(ca.public_bytes(Encoding.PEM))
        return certificate.serial_number


@dataclass(frozen=True)
class Gateway:
    port: int
    authority: Authority
    folder: Path

    @property
    def url(self) -> str:
        return f"https://localhost:{self.port}"

    def serial(self, client: Path) -> int:
        """Connect with the certificate of this client, and return the serial number of the server's."""
        context = ssl.create_default_context(cafile=str(client / "ca.crt"))
        context.load_cert_chain(client / "client.crt", client / "client.key")
        with (
            socket.create_connection(("localhost", self.port), timeout=5) as raw,
            context.wrap_socket(raw, server_hostname="localhost") as connection,
        ):
            assert connection.version() == "TLSv1.3"
            shown = connection.getpeercert(binary_form=True)
        assert shown is not None
        return x509.load_der_x509_certificate(shown).serial_number


@pytest.fixture
def gateway(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Generator[Gateway]:
    authority = Authority("internal")
    folder = tmp_path / "agentgateway"
    authority.issue(folder)
    monkeypatch.setenv("SSRA_GATEWAY_PKI_DIR", str(folder))
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]
    server = uvicorn.Server(server_config(create_agentgateway_app(), host="127.0.0.1", port=port))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started
    yield Gateway(port, authority, folder)
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def runtime_folder(gateway: Gateway, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    folder = tmp_path / "agent-runtime"
    gateway.authority.issue(folder)
    monkeypatch.setenv("SSRA_GATEWAY_PKI_DIR", str(folder))
    return folder


def _paye(gateway: Gateway) -> str:
    tools = GovernedMcpGatewayClient(gateway_base_url=gateway.url, allow_env_http_transport=False)
    try:
        answer = tools.invoke_tool(
            server_name="tax-facts",
            tool_name="calculate_paye_estimate",
            arguments={"gross_monthly_ssp": "250000"},
        )
    finally:
        tools.close()
    return answer.structured_content["estimated_tax_ssp"]


def test_the_runtime_calls_a_tool_with_its_certificate(
    gateway: Gateway, runtime_folder: Path
) -> None:
    assert _paye(gateway) == "25000"


def test_the_text_model_is_reached_over_the_same_connection(
    gateway: Gateway, runtime_folder: Path
) -> None:
    """No model is configured, so the gateway refuses the request. It has to arrive for that."""
    client = GovernedLlmClient(gateway_base_url=f"{gateway.url}/v1")
    with pytest.raises(SSRAError, match="returned HTTP"):
        client.complete(system_prompt="s", user_prompt="u", tier=RiskTier.T0)


def test_a_client_without_a_certificate_gets_no_answer(
    gateway: Gateway, runtime_folder: Path
) -> None:
    context = ssl.create_default_context(cafile=str(runtime_folder / "ca.crt"))
    with pytest.raises(httpx.TransportError):
        httpx.get(f"{gateway.url}/healthz", verify=context, trust_env=False, timeout=5)


def test_a_certificate_of_another_authority_gets_no_answer(
    gateway: Gateway, runtime_folder: Path
) -> None:
    Authority("other").issue(runtime_folder, trusts=gateway.authority)
    with pytest.raises(SSRAError) as refused:
        _paye(gateway)
    assert refused.value.status_code == 503


def test_the_runtime_refuses_a_gateway_of_another_authority(
    gateway: Gateway, runtime_folder: Path
) -> None:
    gateway.authority.issue(runtime_folder, trusts=Authority("other"))
    with pytest.raises(SSRAError) as refused:
        _paye(gateway)
    assert refused.value.status_code == 503


def test_an_older_tls_version_is_refused(gateway: Gateway, runtime_folder: Path) -> None:
    context = ssl.create_default_context(cafile=str(runtime_folder / "ca.crt"))
    context.load_cert_chain(runtime_folder / "client.crt", runtime_folder / "client.key")
    context.maximum_version = ssl.TLSVersion.TLSv1_2
    with pytest.raises(httpx.ConnectError):
        httpx.get(f"{gateway.url}/healthz", verify=context, trust_env=False, timeout=5)


def _touch_later(folder: Path) -> None:
    """Two writes in one test can fall into one tick of the file clock."""
    later = time.time() + 5
    for name in ("ca.crt", "client.crt", "client.key"):
        os.utime(folder / name, (later, later))


def test_a_replaced_certificate_is_used_without_a_restart(
    gateway: Gateway, runtime_folder: Path
) -> None:
    before = gateway.serial(runtime_folder)
    renewed = gateway.authority.issue(gateway.folder)
    _touch_later(gateway.folder)
    gateway.serial(runtime_folder)  # This connection notices the new files, the next one uses them
    assert gateway.serial(runtime_folder) == renewed != before


def test_the_old_certificate_stays_while_the_new_files_do_not_fit(
    gateway: Gateway, runtime_folder: Path
) -> None:
    before = gateway.serial(runtime_folder)
    key = (gateway.folder / "client.key").read_bytes()
    gateway.authority.issue(gateway.folder)
    (gateway.folder / "client.key").write_bytes(key)
    _touch_later(gateway.folder)
    assert [gateway.serial(runtime_folder) for _ in range(3)] == [before] * 3


def test_a_replaced_authority_is_used_without_a_restart(
    gateway: Gateway, runtime_folder: Path
) -> None:
    tools = GovernedMcpGatewayClient(gateway_base_url=gateway.url, allow_env_http_transport=False)
    successor = Authority("successor")
    for folder in (gateway.folder, runtime_folder):
        successor.issue(folder)
        _touch_later(folder)
    with contextlib.suppress(ssl.SSLError):
        gateway.serial(runtime_folder)  # This connection notices the new files
    answer = tools.invoke_tool(
        server_name="tax-facts",
        tool_name="calculate_paye_estimate",
        arguments={"gross_monthly_ssp": "250000"},
    )
    assert answer.structured_content["estimated_tax_ssp"] == "25000"
    tools.close()


def test_the_text_model_fails_softly_while_the_new_files_do_not_fit(
    gateway: Gateway, runtime_folder: Path
) -> None:
    key = (runtime_folder / "client.key").read_bytes()
    gateway.authority.issue(runtime_folder)
    (runtime_folder / "client.key").write_bytes(key)
    client = GovernedLlmClient(gateway_base_url=f"{gateway.url}/v1")
    with pytest.raises(SSRAError) as refused:
        client.complete(system_prompt="s", user_prompt="u", tier=RiskTier.T0)
    assert refused.value.status_code == 503


def test_the_runtime_renews_its_certificate_between_calls(
    gateway: Gateway, runtime_folder: Path
) -> None:
    tools = GovernedMcpGatewayClient(gateway_base_url=gateway.url, allow_env_http_transport=False)
    Authority("other").issue(runtime_folder, trusts=gateway.authority)
    _touch_later(runtime_folder)
    with pytest.raises(SSRAError) as refused:
        tools.invoke_tool(
            server_name="tax-facts",
            tool_name="calculate_paye_estimate",
            arguments={"gross_monthly_ssp": "250000"},
        )
    assert refused.value.status_code == 503, "the first connection must use the new files"
    tools.close()


def test_the_gateway_does_not_start_without_its_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SSRA_GATEWAY_PKI_DIR", raising=False)
    with pytest.raises(RuntimeError, match="SSRA_GATEWAY_PKI_DIR"):
        server_context()
    monkeypatch.setenv("SSRA_GATEWAY_PKI_DIR", str(tmp_path))
    with pytest.raises(OSError, match="No such file"):
        server_context()
