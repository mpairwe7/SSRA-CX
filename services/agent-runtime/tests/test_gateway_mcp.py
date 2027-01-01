"""HTTP-level tests of the agentgateway start-up gate and its `/mcp` route."""

from __future__ import annotations

import json
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from ssra_core import AuthLevel, SSRAError, utc_now
from ssra_mcp import JSON_SCHEMA_2020_12
from ssra_runtime.gateway_server import create_agentgateway_app
from ssra_security import ConfirmationTokenManager, TokenExchangeService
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
    monkeypatch.setenv("SSRA_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    with pytest.raises(SSRAError, match="SSRA_VALKEY_URL"):
        create_agentgateway_app()
    monkeypatch.setenv("SSRA_VALKEY_URL", "rediss://valkey:6379")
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


_FORM: dict[str, Any] = {
    "$schema": JSON_SCHEMA_2020_12,
    "type": "object",
    "additionalProperties": False,
    "properties": {"x": {"type": "string"}},
}


def _send(
    client: AsgiTestClient,
    method: str,
    params: dict[str, Any],
    *,
    authorization: str | None = None,
) -> Any:
    headers = {"Mcp-Method": method, "Mcp-Name": "tcc"}
    if authorization is not None:
        headers["Authorization"] = authorization
    return client.post(
        "/mcp",
        headers=headers,
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params},
    )


def _bearer(subject_ref: str, audience: str = "mcp-tcc") -> str:
    token = TokenExchangeService().mint_exchanged_token(
        audience=audience,
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref=subject_ref,
        conversation_id="thr_test",
    )
    return f"Bearer {token}"


@pytest.mark.parametrize("authorization", [None, "", "Bearer ", "Bearer {}.forged"])
@pytest.mark.parametrize(
    "method",
    ["elicitation/create", "tasks/create", "tasks/get", "tasks/update", "tasks/cancel"],
)
def test_gateway_elicitation_and_tasks_need_a_verified_token(
    method: str, authorization: str | None
) -> None:
    res = _send(
        AsgiTestClient(create_agentgateway_app()),
        method,
        {"requestedSchema": _FORM, "taskId": "task_unknown"},
        authorization=authorization,
    )
    assert res.status_code == 401
    assert res.json()["error"]["code"] == "NOT_AUTHORIZED"
    assert (
        "/.well-known/oauth-protected-resource/servers/mcp-tcc" in res.headers["WWW-Authenticate"]
    )


def test_gateway_elicitation_and_tasks_serve_the_subject_of_a_verified_token() -> None:
    client = AsgiTestClient(create_agentgateway_app())
    owner = _bearer("sub_owner")
    elicited = _send(client, "elicitation/create", {"requestedSchema": _FORM}, authorization=owner)
    assert elicited.status_code == 200

    created = _send(client, "tasks/create", {"operation": "audit_export"}, authorization=owner)
    assert created.status_code == 200
    task = {"taskId": created.json()["task"]["taskId"]}
    for method in ("tasks/get", "tasks/update", "tasks/cancel"):
        stranger = _send(client, method, task, authorization=_bearer("sub_stranger"))
        assert stranger.status_code == 403, method
        assert _send(client, method, task, authorization=owner).status_code == 200, method

    other_audience = _bearer("sub_owner", audience="mcp-ledger")
    assert _send(client, "tasks/get", task, authorization=other_audience).status_code == 403


@pytest.mark.parametrize(
    ("age_seconds", "answer"), ((200, "UPSTREAM_UNAVAILABLE"), (None, "STEP_UP_REQUIRED"))
)
def test_gateway_passes_the_time_of_the_step_up_to_the_tool(
    age_seconds: int | None, answer: str
) -> None:
    """The tool itself stays closed until SSRA confirms the payment system."""
    at = None if age_seconds is None else utc_now() - timedelta(seconds=age_seconds)
    token = TokenExchangeService().mint_exchanged_token(
        audience="mcp-payments-info",
        auth_level=AuthLevel.T3_STEP_UP,
        subject_ref="sub_taxpayer_amina_01",
        step_up_verified_at=at,
        conversation_id="thr_test",
    )
    arguments = {"tax_type": "PAYE", "amount_ssp": "5000.00"}
    confirmation = ConfirmationTokenManager().issue_token(
        conversation_id="thr_test",
        tool_name="generate_payment_reference",
        arguments=arguments,
        subject_ref="sub_taxpayer_amina_01",
    )
    refused = _call(
        AsgiTestClient(create_agentgateway_app()),
        {
            "name": "generate_payment_reference",
            "arguments": {
                **arguments,
                "confirmation_token": confirmation.token,
                "idempotency_key": confirmation.idempotency_key,
            },
        },
        {"Mcp-Name": "payments-info", "Authorization": f"Bearer {token}"},
    )
    assert refused.json()["error"]["code"] == answer


def test_gateway_elicitation_takes_no_regular_expression() -> None:
    client = AsgiTestClient(create_agentgateway_app())
    started = time.perf_counter()
    res = _send(
        client,
        "elicitation/create",
        {
            "requestedSchema": {
                **_FORM,
                "properties": {"x": {"type": "string", "pattern": "^(a+)+$"}},
            },
            "response": {"action": "accept", "content": {"x": "a" * 27 + "!"}},
        },
        authorization=_bearer("sub_owner"),
    )
    assert time.perf_counter() - started < 1.0
    assert res.status_code == 400
    assert "unsupported keyword(s): ['pattern']" in res.json()["error"]["message"]


@pytest.mark.parametrize(
    "change",
    [
        {"jsonrpc": "1.0"},
        {"jsonrpc": 2.0},
        {"jsonrpc": None},
        {"method": None},
        {"method": 7},
        {"CALLER_KEY": 1},
        {"_meta": None},
        {"_meta": ["CALLER_KEY"]},
        {"params": {"_meta": "CALLER_KEY"}},
    ],
)
@pytest.mark.parametrize("method", ["tools/list", "server/discover", "tools/call"])
def test_gateway_refuses_a_malformed_json_rpc_envelope(method: str, change: dict[str, Any]) -> None:
    res = AsgiTestClient(create_agentgateway_app()).post(
        "/mcp",
        headers={"Mcp-Method": method, "Mcp-Name": "tax-facts"},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": method,
            "params": {"name": "list_tax_facts", "arguments": {}},
            **change,
        },
    )
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "VALIDATION_FAILED"
    assert "-32600" in res.json()["error"]["message"]
    assert "CALLER_KEY" not in res.text


@pytest.mark.parametrize("raw", [b"", b"{}", b"[]", b'"x"', b"null", b'{"method":"tools/list"}'])
def test_gateway_refuses_a_body_that_is_not_a_json_rpc_request(raw: bytes) -> None:
    res = AsgiTestClient(create_agentgateway_app()).post(
        "/mcp", headers={"Mcp-Method": "tools/list", "Mcp-Name": "tax-facts"}, content=raw
    )
    assert res.status_code == 400
    assert res.json()["error"]["code"] == "VALIDATION_FAILED"


@pytest.mark.parametrize("method", ["tools/list", "server/discover"])
def test_gateway_catalogue_reads_need_no_token(method: str) -> None:
    res = _send(AsgiTestClient(create_agentgateway_app()), method, {})
    assert res.status_code == 200
