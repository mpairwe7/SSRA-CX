"""What an operator stops, every service refuses, without a restart (ADR-055)."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from ssra_core import AuthLevel, ChannelName, SSRAError
from ssra_llm import build_grounded_chat_request
from ssra_runtime import SSRAConversationRuntime, create_runtime_app
from ssra_runtime.gateway_server import create_agentgateway_app
from ssra_runtime.schemas import RuntimeTurnResponse
from ssra_runtime.tools import GovernedMcpGatewayClient
from ssra_security import InMemorySecurityReplayStore, StopKind, StopSwitches
from ssra_testing import AsgiTestClient, make_conversation_event

TAXPAYER = "sub_taxpayer_amina_01"
REASON, OFFICER = "drill", "officer 7"


@pytest.fixture
def store() -> InMemorySecurityReplayStore:
    """The store that the services and the operator share."""
    return InMemorySecurityReplayStore()


@pytest.fixture
def operator(store: InMemorySecurityReplayStore) -> StopSwitches:
    return StopSwitches(store)


@pytest.fixture
def runtime(store: InMemorySecurityReplayStore) -> SSRAConversationRuntime:
    return SSRAConversationRuntime(
        gateway=GovernedMcpGatewayClient(stop_switches=StopSwitches(store))
    )


def _ask(
    runtime: SSRAConversationRuntime, message: str, *, channel: ChannelName = ChannelName.WEB
) -> RuntimeTurnResponse:
    return runtime.run_turn(
        make_conversation_event(message, thread_id="thr_stop", channel=channel),
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref=TAXPAYER,
    )


def test_a_stopped_tool_is_refused_and_the_others_go_on(
    runtime: SSRAConversationRuntime, operator: StopSwitches
) -> None:
    operator.stop(StopKind.TOOL, "ledger.*", reason=REASON, by=OFFICER)
    with pytest.raises(SSRAError, match=r"ledger\.get_balance' is stopped") as refused:
        _ask(runtime, "What is my balance?")
    assert refused.value.status_code == 503
    assert _ask(runtime, "What is my TCC status?").artifacts


def test_a_stopped_channel_gets_a_fixed_text_and_the_others_go_on(
    runtime: SSRAConversationRuntime, operator: StopSwitches
) -> None:
    operator.stop(StopKind.CHANNEL, "sms", reason=REASON, by=OFFICER)
    stopped = _ask(runtime, "What is my balance?", channel=ChannelName.SMS)
    assert stopped.safety_flags == ["CHANNEL_PAUSED_KILL_SWITCH"]
    assert stopped.artifacts == []
    assert _ask(runtime, "What is my balance?").artifacts


def test_the_lowest_level_answers_everything_with_a_fixed_text(
    runtime: SSRAConversationRuntime, operator: StopSwitches
) -> None:
    operator.set_service_level(5, reason=REASON, by=OFFICER)
    assert _ask(runtime, "What is my balance?").safety_flags == ["DEGRADATION_L5_STATIC_FAQ"]


def test_a_stop_is_in_the_audit_log_with_its_reason(
    runtime: SSRAConversationRuntime, operator: StopSwitches
) -> None:
    operator.stop(StopKind.TOOL, "writes", reason=REASON, by=OFFICER)
    _ask(runtime, "What is my balance?")
    (event,) = [e for e in runtime.audit_ledger.events if e.action == "service.stops.changed"]
    assert event.payload is not None
    assert event.payload["is_known"] is True
    stopped = event.payload["stopped"]["tool:writes"]
    assert (stopped["reason"], stopped["by"]) == (REASON, OFFICER)


@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("/v1/voice/tts", {"text": "Hello", "locale": "en"}),
        ("/v1/voice/asr", {"audio_base64": "AAAA", "locale": "en"}),
        ("/v1/voice/receptionist/turn", {"session_id": "s1", "transcript": "Hello"}),
    ],
)
def test_the_speech_routes_stop_with_the_voice_channel(
    path: str, body: dict[str, Any], runtime: SSRAConversationRuntime, operator: StopSwitches
) -> None:
    operator.stop(StopKind.CHANNEL, "voice", reason=REASON, by=OFFICER)
    response = AsgiTestClient(create_runtime_app(runtime)).post(path, json=body)
    assert response.status_code == 503
    assert "The voice channel is stopped" in response.text


def test_the_gateway_calls_no_stopped_tool(
    store: InMemorySecurityReplayStore, operator: StopSwitches
) -> None:
    gateway = AsgiTestClient(create_agentgateway_app(stop_switches=StopSwitches(store)))

    def call() -> int:
        return gateway.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "search_knowledge", "arguments": {"query": "PAYE"}},
            },
            headers={"Mcp-Method": "tools/call", "Mcp-Name": "knowledge"},
        ).status_code

    operator.stop(StopKind.TOOL, "knowledge.search_knowledge", reason=REASON, by=OFFICER)
    assert call() == 503
    operator.resume(StopKind.TOOL, "knowledge.search_knowledge")


@pytest.mark.parametrize("stop", ["model", "level"])
def test_the_gateway_sends_nothing_to_a_stopped_model(
    stop: str,
    store: InMemorySecurityReplayStore,
    operator: StopSwitches,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sent: list[httpx.Request] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    monkeypatch.setenv("SSRA_LLM_UPSTREAM_URL", "http://127.0.0.1:8002/v1")
    monkeypatch.setenv("SSRA_LLM_MODEL", "model-a")
    gateway = AsgiTestClient(
        create_agentgateway_app(
            llm_transport=httpx.MockTransport(upstream), stop_switches=StopSwitches(store)
        )
    )
    if stop == "model":
        operator.stop(StopKind.MODEL, "model-a", reason=REASON, by=OFFICER)
    else:
        operator.set_service_level(4, reason=REASON, by=OFFICER)
    response = gateway.post(
        "/v1/chat/completions",
        json=build_grounded_chat_request(system_prompt="s", user_prompt="q", max_tokens=5),
        headers={"X-SSRA-Risk-Tier": "T0"},
    )
    assert response.status_code == 503
    assert sent == []
