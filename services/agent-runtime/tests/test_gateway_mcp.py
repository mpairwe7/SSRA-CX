"""HTTP-level tests of the agentgateway start-up gate and its `/mcp` route."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from ssra_core import SSRAError
from ssra_runtime.gateway_server import create_agentgateway_app
from ssra_testing import AsgiTestClient

_SECRET_VARS = (
    "SSRA_CONFIRM_HMAC_SECRET",
    "SSRA_FLAG_HMAC_SECRET",
    "SSRA_TOKEN_EXCHANGE_SECRET",
    "SSRA_CHANNEL_WEBHOOK_SECRET",
    "SSRA_METRICS_TOKEN",
    "SSRA_GATEWAY_INTERNAL_TOKEN",
    "SSRA_OPENBAO_TRANSIT_KEY",
    "SSRA_OIDC_SIGNING_PRIVATE_KEY_PEM",
)


_PRIVATE_KEY_PEM = (
    Ed25519PrivateKey.generate()
    .private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    .decode()
)


def _call(client: AsgiTestClient, params: Any, headers: dict[Any, Any] | None = None) -> Any:
    return client.post(
        "/mcp",
        headers={"Mcp-Method": "tools/call", "Mcp-Name": "tax-facts", **(headers or {})},
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params},
    )


def test_gateway_outside_reference_mode_needs_secrets_and_serves_no_fixtures(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "production")
    for name in _SECRET_VARS:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(f"{name}_FILE", raising=False)
    monkeypatch.delenv("OPENBAO_ADDR", raising=False)
    with pytest.raises(SSRAError, match="SSRA_TOKEN_EXCHANGE_SECRET") as refused:
        create_agentgateway_app()
    assert refused.value.status_code == 503

    for name in _SECRET_VARS:
        secret_file = tmp_path / name.lower()
        secret_file.write_text(
            _PRIVATE_KEY_PEM if name.endswith("_PEM") else f"{name.lower()}-{'s' * 32}\n",
            encoding="utf-8",
        )
        monkeypatch.setenv(f"{name}_FILE", str(secret_file))
    client = AsgiTestClient(create_agentgateway_app())
    res = _call(client, {"name": "get_tax_fact", "arguments": {"fact_key": "paye"}})
    assert res.status_code == 503
    assert res.headers["content-type"].startswith("application/problem+json")
    assert res.json()["code"] == "UPSTREAM_UNAVAILABLE"
    listing = client.post(
        "/mcp", headers={"Mcp-Method": "tools/list", "Mcp-Name": "ledger"}, json={}
    )
    assert listing.status_code == 503
    assert client.get("/healthz").status_code == 200

    scrape = client.get(
        "/metrics", headers={"Authorization": f"Bearer ssra_metrics_token-{'s' * 32}"}
    )
    assert scrape.status_code == 200


@pytest.mark.parametrize(
    "params",
    [
        None,
        [],
        ["x"],
        "x",
        7,
        {"name": "get_tax_fact", "arguments": None},
        {"name": "get_tax_fact", "arguments": ["x"]},
        {"name": "get_tax_fact", "arguments": "x"},
    ],
)
def test_mcp_params_of_the_wrong_type_are_a_client_error(params: Any) -> None:
    res = _call(AsgiTestClient(create_agentgateway_app()), params)
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "VALIDATION_FAILED"


def test_mcp_bearer_signature_with_non_ascii_bytes_is_unauthorized() -> None:
    res = _call(
        AsgiTestClient(create_agentgateway_app()),
        {"name": "get_tax_fact", "arguments": {}},
        headers={b"Authorization": "Bearer {}.\u00e9".encode("latin-1")},
    )
    assert res.status_code == 401


def test_half_a_surrogate_pair_in_mcp_arguments_is_a_client_error() -> None:
    params = {"name": "get_section", "arguments": {"section_anchor": "\ud83d"}}
    res = AsgiTestClient(create_agentgateway_app()).post(
        "/mcp",
        headers={
            "Mcp-Method": "tools/call",
            "Mcp-Name": "knowledge",
            "Content-Type": "application/json",
        },
        content=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}),
    )
    assert res.status_code == 400
