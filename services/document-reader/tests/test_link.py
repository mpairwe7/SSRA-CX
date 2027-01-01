"""The encrypted link: only a service with a certificate of our own authority gets an answer."""

from __future__ import annotations

import http.client
import logging
import shutil
import socket
import ssl
import subprocess
import threading
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
import server
from link import Server, tls

MakePki = Callable[..., Path]


def _openssl(*arguments: str) -> None:
    subprocess.run(["openssl", *arguments], check=True, capture_output=True, timeout=30)  # noqa: S603, S607


@pytest.fixture(scope="module")
def make_pki(tmp_path_factory: pytest.TempPathFactory) -> MakePki:
    """Return a function that writes the three files of a service, signed by a named authority."""
    authorities = tmp_path_factory.mktemp("authorities")

    def make(service: str, *, authority: str = "ours") -> Path:
        key, certificate = authorities / f"{authority}.key", authorities / f"{authority}.crt"
        curve = ("-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-noenc")
        if not certificate.exists():
            _openssl("req", "-x509", *curve, "-keyout", str(key), "-out", str(certificate),
                     "-days", "1", "-subj", f"/CN={authority}",
                     "-addext", "keyUsage=critical,keyCertSign,cRLSign")  # fmt: skip
        folder = tmp_path_factory.mktemp(service)
        shutil.copy(certificate, folder / "ca.crt")
        _openssl("req", "-x509", *curve, "-CA", str(certificate), "-CAkey", str(key),
                 "-keyout", str(folder / "client.key"), "-out", str(folder / "client.crt"),
                 "-days", "1", "-subj", f"/CN={service}",
                 "-addext", f"subjectAltName=DNS:{service}",
                 "-addext", "basicConstraints=critical,CA:FALSE",
                 "-addext", "authorityKeyIdentifier=keyid")  # fmt: skip
        return folder

    return make


@pytest.fixture
def reader_pki(make_pki: MakePki) -> Path:
    return make_pki("document-reader")


@pytest.fixture
def port(reader_pki: Path) -> Iterator[int]:
    running = Server(("127.0.0.1", 0), server.Handler, reader_pki)
    threading.Thread(target=running.serve_forever, daemon=True).start()
    yield running.server_address[1]
    running.shutdown()
    running.server_close()


def ask(port: int, context: ssl.SSLContext) -> tuple[int, str | None, bytes | None]:
    """Return the status, the version of TLS and the certificate that the reader showed."""
    with (
        socket.create_connection(("127.0.0.1", port), timeout=10) as plain,
        context.wrap_socket(plain, server_hostname="document-reader") as secured,
    ):
        secured.sendall(b"GET /healthz HTTP/1.1\r\nHost: document-reader\r\n\r\n")
        answer = http.client.HTTPResponse(secured)
        answer.begin()
        return answer.status, secured.version(), secured.getpeercert(binary_form=True)


def test_the_gateway_is_answered_over_tls_with_its_certificate(
    port: int, make_pki: MakePki
) -> None:
    status, version, _ = ask(port, tls(make_pki("agentgateway"), ssl.Purpose.SERVER_AUTH))
    assert (status, version) == (200, "TLSv1.3")


def test_nobody_else_is_answered(
    port: int, make_pki: MakePki, reader_pki: Path, caplog: pytest.LogCaptureFixture
) -> None:
    without = ssl.create_default_context(cafile=str(reader_pki / "ca.crt"))
    stranger = tls(make_pki("agentgateway", authority="other"), ssl.Purpose.SERVER_AUTH)
    stranger.load_verify_locations(reader_pki / "ca.crt")
    with caplog.at_level(logging.WARNING):
        for context in (without, stranger):
            with pytest.raises((OSError, http.client.HTTPException)):
                ask(port, context)
        plain = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        plain.request("GET", "/healthz")
        with pytest.raises((OSError, http.client.HTTPException)):
            plain.getresponse()
    assert ask(port, tls(make_pki("agentgateway"), ssl.Purpose.SERVER_AUTH))[0] == 200
    assert "connection_failed error=SSL" in caplog.text
    assert "Traceback" not in caplog.text


def test_a_caller_that_says_nothing_does_not_keep_others_waiting(
    port: int, make_pki: MakePki
) -> None:
    with socket.create_connection(("127.0.0.1", port), timeout=10):
        assert ask(port, tls(make_pki("agentgateway"), ssl.Purpose.SERVER_AUTH))[0] == 200


def test_a_replaced_certificate_is_shown_without_a_restart(
    port: int, make_pki: MakePki, reader_pki: Path
) -> None:
    gateway = tls(make_pki("agentgateway"), ssl.Purpose.SERVER_AUTH)
    first = ask(port, gateway)[2]
    fresh = make_pki("document-reader")
    shutil.copy(fresh / "client.key", reader_pki / "client.key")
    with pytest.raises(OSError, match=""):  # The new key does not fit the old certificate.
        ask(port, gateway)
    shutil.copy(fresh / "client.crt", reader_pki / "client.crt")
    status, _, second = ask(port, gateway)
    assert status == 200
    assert second != first


@pytest.mark.parametrize("folder", ["", "/nowhere"])
def test_outside_reference_mode_it_does_not_start_without_certificates(
    folder: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SSRA_RUNTIME_MODE", raising=False)
    monkeypatch.setenv("SSRA_DOCUMENT_READER_TOKEN", "t" * 32)
    monkeypatch.setenv("SSRA_DOCUMENT_READER_PKI_DIR", folder)
    with pytest.raises(SystemExit, match=r"PKI_DIR is needed|certificates"):
        server.main()
