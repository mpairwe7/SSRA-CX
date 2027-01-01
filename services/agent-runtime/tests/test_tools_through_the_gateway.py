"""The runtime reaches the tools only through the gateway, which checks who it acts for (ADR-051)."""

from __future__ import annotations

import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from identity_issuer import ISSUER, SyntheticIssuer, write_jwks
from ssra_core import AuthLevel, McpErrorCode, SSRAError
from ssra_mcp.server_base import StatelessMcpServer
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.gateway_server import create_agentgateway_app
from ssra_runtime.main import create_runtime_app
from ssra_runtime.schemas import TurnBudget
from ssra_runtime.tools import GovernedMcpGatewayClient, acting_with
from ssra_runtime.tools.gateway_link import TIME_LEFT_HEADER
from ssra_security import AuditEvent, HashChainedAuditLedger, TokenExchangeService
from ssra_testing import AsgiTestClient

THREAD = "thr_owner_1"
OWNER = "sub_taxpayer_amina_01"  # The mock ledger has records for this one
SERVICE_TOKEN = "s" * 32


class _ToGateway(httpx.BaseTransport):
    """Carries requests to the gateway app, and keeps what was sent."""

    def __init__(self) -> None:
        self.gateway = AsgiTestClient(create_agentgateway_app())
        self.sent: list[httpx.Request] = []

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(request)
        answer = self.gateway.request(
            request.method, request.url.path, headers=dict(request.headers), content=request.content
        )
        return httpx.Response(
            answer.status_code, headers=dict(answer.headers), content=answer.content
        )


@pytest.fixture
def issuer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SyntheticIssuer:
    issuer = SyntheticIssuer()
    monkeypatch.setenv(
        "SSRA_IDENTITY_JWKS_FILE", str(write_jwks(tmp_path / "jwks.json", issuer.jwk()))
    )
    monkeypatch.setenv("SSRA_IDENTITY_ISSUER", ISSUER)
    monkeypatch.setenv("SSRA_GATEWAY_INTERNAL_TOKEN", SERVICE_TOKEN)
    monkeypatch.setenv("SSRA_AUDIT_LOG_PATH", str(tmp_path / "gateway-audit.jsonl"))
    return issuer


@pytest.fixture
def link(issuer: SyntheticIssuer) -> _ToGateway:
    return _ToGateway()


@pytest.fixture
def tools(link: _ToGateway) -> GovernedMcpGatewayClient:
    return GovernedMcpGatewayClient(
        gateway_base_url="http://127.0.0.1:8090",
        http_transport=link,
        allow_env_http_transport=False,
    )


def balance(tools: GovernedMcpGatewayClient, subject_ref: str = OWNER) -> Any:
    return tools.invoke_tool(
        server_name="ledger",
        tool_name="get_balance",
        arguments={},
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref=subject_ref,
    )


def refusals(tmp_path: Path) -> list[AuditEvent]:
    events = HashChainedAuditLedger(tmp_path / "gateway-audit.jsonl").events
    return [event for event in events if event.action == "identity.access.refused"]


def test_a_question_about_the_own_balance_passes_the_gateway(
    issuer: SyntheticIssuer, link: _ToGateway, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The whole way: request, runtime, graph, gateway, tool."""
    runtime = SSRAConversationRuntime(
        gateway=GovernedMcpGatewayClient(
            gateway_base_url="http://127.0.0.1:8090", http_transport=link
        ),
        audit_ledger=HashChainedAuditLedger(),
    )
    token = issuer.token(sub=OWNER)
    answer = AsgiTestClient(create_runtime_app(runtime)).post(
        "/v1/turns",
        json={"message": "What is my balance?", "thread_id": THREAD},
        headers={"Authorization": f"Bearer {token}"},
    )
    assert answer.status_code == 200
    assert [artifact["server"] for artifact in answer.json()["artifacts"]] == ["ledger"]
    [call] = [request for request in link.sent if request.headers["Mcp-Name"] == "ledger"]
    assert call.headers["Authorization"] == f"Bearer {SERVICE_TOKEN}"
    assert call.headers["X-SSRA-Identity-Token"] == token
    assert "X-SSRA-Subject-Ref" not in call.headers
    assert token not in str(runtime.checkpointer.storage), "a stored token could be used again"
    assert refusals(tmp_path) == []


def test_the_runtime_cannot_say_for_whom_it_calls(
    issuer: SyntheticIssuer, tools: GovernedMcpGatewayClient, tmp_path: Path
) -> None:
    """The gateway takes the taxpayer from the token, whatever the runtime wants."""
    with pytest.raises(SSRAError) as anonymous:
        balance(tools)
    assert anonymous.value.status_code == 403
    with acting_with(issuer.token(sub=OWNER)):
        own = balance(tools)
        assert balance(tools, "sub_victim").structured_content == own.structured_content
    with pytest.raises(SSRAError):
        balance(tools)


def _forged(issuer: SyntheticIssuer) -> str:
    return SyntheticIssuer().token(sub=OWNER)


def _expired(issuer: SyntheticIssuer) -> str:
    now = int(time.time())
    return issuer.token(sub=OWNER, iat=now - 400, auth_time=now - 400, exp=now - 100)


def _for_another_service(issuer: SyntheticIssuer) -> str:
    return issuer.token(sub=OWNER, aud="mcp-ledger")


@pytest.mark.parametrize(
    ("make", "code"),
    ((_forged, "SIGNATURE"), (_expired, "EXPIRED"), (_for_another_service, "AUDIENCE")),
)
def test_a_wrong_proof_opens_no_tool_and_is_recorded(
    issuer: SyntheticIssuer,
    tools: GovernedMcpGatewayClient,
    tmp_path: Path,
    make: Callable[[SyntheticIssuer], str],
    code: str,
) -> None:
    with acting_with(make(issuer)), pytest.raises(SSRAError) as refused:
        balance(tools)
    assert (refused.value.code, refused.value.status_code) == (McpErrorCode.NOT_AUTHORIZED, 401)
    assert refused.value.message == "Sign in again to continue."
    [event] = refusals(tmp_path)
    assert (event.payload or {})["reason_code"] == code
    assert event.resource == "mcp://ledger"


def _call(link: _ToGateway, headers: dict[str, str]) -> Any:
    return link.gateway.post(
        "/mcp",
        headers={"Mcp-Method": "tools/call", "Mcp-Name": "ledger", **headers},
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "get_balance", "arguments": {}},
        },
    )


@pytest.mark.parametrize("authorization", ("", "Bearer wrong", f"Basic {SERVICE_TOKEN}"))
def test_a_proof_alone_does_not_open_the_gateway(
    issuer: SyntheticIssuer, link: _ToGateway, tmp_path: Path, authorization: str
) -> None:
    """Somebody who got hold of a taxpayer's token is still not the runtime."""
    headers = {"X-SSRA-Identity-Token": issuer.token(sub=OWNER), "Authorization": authorization}
    assert _call(link, headers).status_code == 401
    assert [(e.payload or {})["reason_code"] for e in refusals(tmp_path)] == ["UNKNOWN_SERVICE"]


def test_the_gateway_takes_no_tool_token_and_no_claim_from_the_runtime(
    issuer: SyntheticIssuer, link: _ToGateway, tmp_path: Path
) -> None:
    own_token = TokenExchangeService().mint_exchanged_token(
        audience="mcp-ledger", auth_level=AuthLevel.T1_TIN_BOUND, subject_ref=OWNER
    )
    assert _call(link, {"Authorization": f"Bearer {own_token}"}).status_code == 401
    service = {"Authorization": f"Bearer {SERVICE_TOKEN}"}
    claim = {"X-SSRA-Auth-Level": "T1_TIN_BOUND", "X-SSRA-Subject-Ref": OWNER}
    assert _call(link, {**service, **claim}).status_code == 401
    proof = {"X-SSRA-Identity-Token": issuer.token(sub=OWNER)}
    assert _call(link, {**service, **claim, **proof}).status_code == 401
    assert _call(link, {**service, **proof}).status_code == 200
    codes = [(event.payload or {})["reason_code"] for event in refusals(tmp_path)]
    assert codes == ["UNKNOWN_SERVICE", "NO_TOKEN", "CLAIM_MISMATCH"]


def test_the_runtime_has_no_key_for_tool_tokens(tools: GovernedMcpGatewayClient) -> None:
    with pytest.raises(SSRAError, match="Only the gateway"):
        _ = tools.token_service


def test_a_tool_token_names_the_service_that_calls(issuer: SyntheticIssuer) -> None:
    service = TokenExchangeService(signing_secret="k" * 32)
    seen: list[Any] = []

    class Spy(TokenExchangeService):
        def verify_exchanged_token(self, token: str, **expected: Any) -> Any:
            seen.append(super().verify_exchanged_token(token, **expected))
            return seen[-1]

    in_gateway = GovernedMcpGatewayClient(
        token_service=Spy(signing_secret="k" * 32), allow_env_http_transport=False
    )
    balance(in_gateway)
    assert seen[-1].act.sub == "ssra-agent-runtime"
    assert seen[-1].scope == "mcp:ledger:read"
    assert '"act":{"sub":"ssra-agent-runtime"}' in service.mint_exchanged_token(
        audience="mcp-ledger", auth_level=AuthLevel.T1_TIN_BOUND, subject_ref=OWNER
    )


@pytest.mark.parametrize(
    "settings",
    (
        {},
        {"SSRA_MCP_TRANSPORT": "http"},
        {"SSRA_MCP_TRANSPORT": "http", "SSRA_AGENTGATEWAY_URL": "http://127.0.0.1:8090"},
        {"SSRA_AGENTGATEWAY_URL": "https://agentgateway:8090"},
    ),
)
def test_outside_reference_mode_the_runtime_runs_no_tool_itself(
    monkeypatch: pytest.MonkeyPatch, settings: dict[str, str]
) -> None:
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "production")
    monkeypatch.setenv("SSRA_CONFIRM_HMAC_SECRET", "c" * 32)
    monkeypatch.delenv("SSRA_MCP_TRANSPORT", raising=False)
    monkeypatch.delenv("SSRA_AGENTGATEWAY_URL", raising=False)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    with pytest.raises(SSRAError) as refused:
        GovernedMcpGatewayClient()
    assert refused.value.status_code == 503


def test_the_gateway_process_does_not_start_the_runtime_app() -> None:
    """The start-up check of the runtime asks for settings that the gateway does not have."""
    code = "import sys, ssra_runtime.gateway_server; print('ssra_runtime.main' in sys.modules)"
    run = subprocess.run(  # noqa: S603
        [sys.executable, "-c", code], capture_output=True, text=True, check=True
    )
    assert run.stdout.strip().splitlines()[-1] == "False"


@pytest.mark.parametrize("is_signed_in", [False, True])
def test_a_gateway_that_knows_no_service_serves_nobody(
    issuer: SyntheticIssuer,
    link: _ToGateway,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    is_signed_in: bool,
) -> None:
    monkeypatch.delenv("SSRA_GATEWAY_INTERNAL_TOKEN")
    proof = {"X-SSRA-Identity-Token": issuer.token(sub=OWNER)} if is_signed_in else {}
    assert _call(link, proof).status_code == 401
    assert [(e.payload or {})["reason_code"] for e in refusals(tmp_path)] == ["UNKNOWN_SERVICE"]


def test_a_confirmation_counts_only_in_the_conversation_of_the_identity_token(
    issuer: SyntheticIssuer, tools: GovernedMcpGatewayClient
) -> None:
    arguments = {"case_type": "INQUIRY", "summary": "Where is my certificate?"}

    def confirm(conversation_id: str) -> Any:
        confirmation = tools.confirmation_manager.issue_token(
            conversation_id=conversation_id,
            tool_name="create_case",
            arguments=arguments,
            subject_ref=OWNER,
        )
        return tools.invoke_tool(
            server_name="cases",
            tool_name="create_case",
            arguments={
                **arguments,
                "confirmation_token": confirmation.token,
                "idempotency_key": confirmation.idempotency_key,
            },
        )

    with acting_with(issuer.token(sub=OWNER, thread_id=THREAD)):
        with pytest.raises(SSRAError) as refused:
            confirm("thr_other")
        assert refused.value.status_code == 403
        assert confirm(THREAD).structured_content["record_id"]


@pytest.mark.parametrize(("seconds", "attempts"), [(0.1, 3), (2.0, 1)])
def test_behind_the_gateway_no_attempt_begins_after_the_time_of_the_turn(
    seconds: float,
    attempts: int,
    tools: GovernedMcpGatewayClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One second is left. The runtime and the gateway both try twice, and after the third failure the
    circuit breaker of the gateway lets nothing through."""
    now = 12.0
    began: list[float] = []

    def fail(*_: object, **__: object) -> dict[str, Any]:
        nonlocal now
        began.append(now)
        now += seconds
        raise SSRAError(McpErrorCode.UPSTREAM_UNAVAILABLE, "no answer", status_code=503)

    monkeypatch.setattr(StatelessMcpServer, "handle_call_tool", fail)
    monkeypatch.setattr(time, "monotonic", lambda: now)
    with pytest.raises(SSRAError):
        tools.invoke_tool(
            server_name="knowledge",
            tool_name="search_knowledge",
            arguments={"query": "PAYE"},
            budget=TurnBudget(deadline_monotonic=13.0),
        )
    assert len(began) == attempts


@pytest.mark.parametrize("left", ["-1", "soon", "9" * 400])
def test_a_time_that_makes_no_sense_is_refused(left: str, link: _ToGateway) -> None:
    answer = link.gateway.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {}},
        headers={"Mcp-Method": "tools/call", "Mcp-Name": "knowledge", TIME_LEFT_HEADER: left},
    )
    assert answer.status_code == 422
