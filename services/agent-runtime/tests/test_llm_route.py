"""Governed Sunflower LLM route: gateway policy, runtime client, and grounded compose (ADR-0032)."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from ssra_core import ChannelCapabilities, LocaleCode, McpErrorCode, RiskTier, SSRAError
from ssra_llm import (
    build_grounded_chat_request,
    extract_completion_text,
    parse_risk_tier,
    sanitize_chat_egress_request,
)
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.gateway_server import create_agentgateway_app
from ssra_runtime.nodes import llm_compose
from ssra_runtime.nodes.llm_compose import check_model_reply, compose_with_llm
from ssra_runtime.tools.llm_client import GovernedLlmClient
from ssra_testing import AsgiTestClient, make_conversation_event

_CHUNK: dict[str, Any] = {
    "id": "chk_test_01",
    "doc_title": "Taxation Act 2009",
    "section_anchor": "Part-IV-Sec-18-PAYE",
    "effective_from": "2024-07-01",
    "content": "PAYE returns are filed monthly on https://etax.nra.gov.ss/ by day 15 of the following month.",
}


def _completion(text: str) -> dict[str, Any]:
    return {"choices": [{"index": 0, "message": {"role": "assistant", "content": text}}]}


def _client_returning(text: str, seen: list[httpx.Request] | None = None) -> GovernedLlmClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        return httpx.Response(200, json=_completion(text))

    return GovernedLlmClient(
        gateway_base_url="http://127.0.0.1:8090/v1",
        transport=httpx.MockTransport(handler),
    )


# --- shared egress policy -------------------------------------------------------------------


def test_egress_policy_rejects_t4_tools_streaming_and_caps_tokens() -> None:
    with pytest.raises(SSRAError) as t4:
        parse_risk_tier("T4")
    assert t4.value.code == McpErrorCode.NOT_AUTHORIZED
    with pytest.raises(SSRAError):
        parse_risk_tier(None)

    body = build_grounded_chat_request(system_prompt="sys", user_prompt="q", max_tokens=5000)
    out = sanitize_chat_egress_request(body, forced_model="repo@rev", max_tokens_cap=512)
    assert out["max_tokens"] == 512
    assert out["model"] == "repo@rev"
    assert out["stream"] is False
    assert out["chat_template_kwargs"] == {"enable_thinking": False}

    for bad in (
        {**body, "tools": [{"type": "function"}]},
        {**body, "stream": True},
        {**body, "messages": [{"role": "assistant", "content": "x"}]},
        {**body, "messages": [{"role": "user", "content": "x", "name": "y"}]},
    ):
        with pytest.raises(SSRAError):
            sanitize_chat_egress_request(bad, forced_model=None)


def test_egress_policy_strips_special_tokens() -> None:
    body = {"messages": [{"role": "user", "content": "hi <|image_pad|> there"}]}
    out = sanitize_chat_egress_request(body, forced_model=None)
    assert "<|image_pad|>" not in out["messages"][0]["content"]
    assert "model" not in out


# --- agentgateway LLM route -----------------------------------------------------------------


def test_gateway_llm_route_forwards_sanitized_body(monkeypatch: pytest.MonkeyPatch) -> None:
    forwarded: list[dict[str, Any]] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://127.0.0.1:8002/v1/chat/completions"
        forwarded.append(json.loads(request.content))
        return httpx.Response(200, json=_completion("ok"))

    monkeypatch.setenv("SSRA_LLM_UPSTREAM_URL", "http://127.0.0.1:8002/v1")
    monkeypatch.setenv("SSRA_LLM_MODEL", "Sunbird/Sunflower-Qwen3.5-9B-bnb-4bit@rev")
    monkeypatch.setenv("SSRA_LLM_MAX_TOKENS_CAP", "64")
    gw = AsgiTestClient(create_agentgateway_app(llm_transport=httpx.MockTransport(upstream)))
    body = build_grounded_chat_request(system_prompt="sys", user_prompt="q", max_tokens=256)

    ok = gw.post("/v1/chat/completions", json=body, headers={"X-SSRA-Risk-Tier": "T0"})
    assert ok.status_code == 200
    assert ok.json()["choices"][0]["message"]["content"] == "ok"
    assert forwarded[0]["max_tokens"] == 64
    assert forwarded[0]["model"] == "Sunbird/Sunflower-Qwen3.5-9B-bnb-4bit@rev"

    assert gw.post("/v1/chat/completions", json=body).status_code == 400
    t4 = gw.post("/v1/chat/completions", json=body, headers={"X-SSRA-Risk-Tier": "T4"})
    assert t4.status_code == 403
    tools = gw.post(
        "/v1/chat/completions",
        json={**body, "tools": []},
        headers={"X-SSRA-Risk-Tier": "T0"},
    )
    assert tools.status_code == 400
    assert len(forwarded) == 1


def test_gateway_llm_route_refuses_public_upstream_and_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = build_grounded_chat_request(system_prompt="s", user_prompt="q", max_tokens=8)
    monkeypatch.delenv("SSRA_LLM_UPSTREAM_URL", raising=False)
    gw = AsgiTestClient(create_agentgateway_app())
    assert (
        gw.post("/v1/chat/completions", json=body, headers={"X-SSRA-Risk-Tier": "T0"}).status_code
        == 503
    )
    monkeypatch.setenv("SSRA_LLM_UPSTREAM_URL", "https://api.example.com/v1")
    assert (
        gw.post("/v1/chat/completions", json=body, headers={"X-SSRA-Risk-Tier": "T0"}).status_code
        == 403
    )


def test_gateway_llm_route_hides_upstream_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def upstream(_: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom at 0x7fdeadbeef00")

    monkeypatch.setenv("SSRA_LLM_UPSTREAM_URL", "http://127.0.0.1:8002/v1")
    gw = AsgiTestClient(create_agentgateway_app(llm_transport=httpx.MockTransport(upstream)))
    body = build_grounded_chat_request(system_prompt="s", user_prompt="q", max_tokens=8)
    resp = gw.post("/v1/chat/completions", json=body, headers={"X-SSRA-Risk-Tier": "T0"})
    assert resp.status_code == 502
    assert "0x7f" not in resp.text


# --- runtime client ---------------------------------------------------------------------------


def test_client_from_env_and_sovereign_host_check() -> None:
    assert GovernedLlmClient.from_env({}) is None
    client = GovernedLlmClient.from_env(
        {"SSRA_LLM_GATEWAY_URL": "http://agentgateway:8088/v1", "SSRA_LLM_MAX_TOKENS": "99"}
    )
    assert client is not None
    assert client.endpoint == "http://agentgateway:8088/v1/chat/completions"
    assert client.max_tokens == 99
    with pytest.raises(SSRAError):
        GovernedLlmClient(gateway_base_url="https://api.openai.com/v1")


def test_client_sends_tier_header_and_opens_breaker() -> None:
    seen: list[httpx.Request] = []
    client = _client_returning("hello", seen)
    out = client.complete(system_prompt="s", user_prompt="u", tier=RiskTier.T1)
    assert out.text == "hello"
    assert seen[0].headers["X-SSRA-Risk-Tier"] == "T1"
    assert "traceparent" in seen[0].headers
    with pytest.raises(SSRAError):
        client.complete(system_prompt="s", user_prompt="u", tier=RiskTier.T4)

    def down(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    failing = GovernedLlmClient(
        gateway_base_url="http://127.0.0.1:8090/v1", transport=httpx.MockTransport(down)
    )
    for _ in range(2):
        with pytest.raises(SSRAError):
            failing.complete(system_prompt="s", user_prompt="u", tier=RiskTier.T0)
    with pytest.raises(SSRAError) as opened:
        failing.complete(system_prompt="s", user_prompt="u", tier=RiskTier.T0)
    assert "Circuit breaker OPEN" in opened.value.message


# --- reply checks & compose ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        ("File PAYE monthly by day 15 on https://etax.nra.gov.ss/.", None),
        ("File PAYE by day 20.", "UNTRACED_NUMBER"),
        ("Pay at https://pay-ssra.example.com now.", "UNTRACED_URL"),
        ("<b>File</b> monthly.", "MARKUP"),
        ("ABSTAIN", "MODEL_ABSTAINED"),
        ("   ", "EMPTY"),
    ],
)
def test_check_model_reply(reply: str, reason: str | None) -> None:
    assert check_model_reply(reply, evidence=str(_CHUNK["content"])) == reason


def _compose(client: GovernedLlmClient | None, **overrides: Any) -> llm_compose.LlmComposeOutcome:
    kwargs: dict[str, Any] = {
        "question": "When is PAYE due?",
        "chunk": _CHUNK,
        "locale": LocaleCode.EN,
        "capabilities": ChannelCapabilities(),
        "tier": RiskTier.T0,
        "llm_enabled_by_ladder": True,
        "is_regeneration": False,
        "client": client,
    }
    kwargs.update(overrides)
    return compose_with_llm(**kwargs)


def test_compose_with_llm_accepts_grounded_reply_and_skips_when_unsafe() -> None:
    good = _compose(_client_returning("PAYE returns are due by day 15 of the following month."))
    assert good.text == "PAYE returns are due by day 15 of the following month."
    assert good.trace["outcome"] == "ACCEPTED"
    assert good.trace["model_route"] == llm_compose.MODEL_ROUTE_LLM

    invented = _compose(_client_returning("PAYE is due by day 30."))
    assert invented.text is None
    assert invented.trace["outcome"] == "REJECTED:UNTRACED_NUMBER"

    assert _compose(_client_returning("x"), locale=LocaleCode.NUS).trace["outcome"] == (
        "LOCALE_NOT_DECLARED_FOR_MODEL"
    )
    assert _compose(_client_returning("x"), is_regeneration=True).text is None
    assert _compose(_client_returning("x"), llm_enabled_by_ladder=False).text is None
    assert _compose(_client_returning("x"), tier=RiskTier.T4).text is None
    din = _compose(_client_returning("PAYE ka thiec aköl 15."), locale=LocaleCode.DIN)
    assert din.trace["outcome"] == "ACCEPTED"


def test_runtime_knowledge_turn_uses_model_text_with_original_citation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        llm_compose,
        "get_default_llm_client",
        lambda: _client_returning("Late filing attracts a penalty; see the cited guidance."),
    )
    runtime = SSRAConversationRuntime()
    turn = runtime.run_turn(
        make_conversation_event("What is the deadline for filing PAYE returns?")
    )
    assert turn.answer is not None
    assert not turn.answer.abstained
    assert turn.answer.segments[0].text.endswith(
        "Late filing attracts a penalty; see the cited guidance."
    )
    assert turn.answer.citations
    assert turn.answer.segments[0].citation_ids == [turn.answer.citations[0].id]


def test_runtime_knowledge_turn_falls_back_when_model_invents_numbers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        llm_compose,
        "get_default_llm_client",
        lambda: _client_returning("The penalty is 99.5% per day."),
    )
    runtime = SSRAConversationRuntime()
    turn = runtime.run_turn(
        make_conversation_event("What is the deadline for filing PAYE returns?")
    )
    assert turn.answer is not None
    assert "99.5" not in turn.answer.segments[0].text


# --- edge cases (validation, malformed upstream payloads, config parsing) -----------------------


@pytest.mark.parametrize(
    "body",
    [
        {"messages": []},
        {"messages": "hi"},
        {"messages": [{"role": "user", "content": "x" * 32_001}]},
        {"messages": [{"role": "user", "content": "q"}], "max_tokens": 0},
        {"messages": [{"role": "user", "content": "q"}], "max_tokens": True},
        {"messages": [{"role": "user", "content": "q"}], "temperature": "hot"},
    ],
)
def test_egress_policy_rejects_malformed_bodies(body: dict[str, Any]) -> None:
    with pytest.raises(SSRAError):
        sanitize_chat_egress_request(body, forced_model=None)


@pytest.mark.parametrize(
    "payload",
    [{}, {"choices": []}, {"choices": ["x"]}, {"choices": [{"message": "x"}]}],
)
def test_extract_completion_text_rejects_malformed_payloads(payload: dict[str, Any]) -> None:
    with pytest.raises(SSRAError):
        extract_completion_text(payload)


def test_client_env_parsing_defaults_and_upstream_status() -> None:
    client = GovernedLlmClient.from_env(
        {
            "SSRA_LLM_GATEWAY_URL": "http://127.0.0.1:8090/v1",
            "SSRA_LLM_TIMEOUT_SECONDS": "soon",
            "SSRA_LLM_MAX_TOKENS": "many",
        }
    )
    assert client is not None
    assert client.max_tokens == 256
    assert client.timeout_seconds == 120.0

    bad_status = GovernedLlmClient(
        gateway_base_url="http://127.0.0.1:8090/v1",
        transport=httpx.MockTransport(lambda _: httpx.Response(429, json={"error": {}})),
    )
    with pytest.raises(SSRAError):
        bad_status.complete(system_prompt="s", user_prompt="u", tier=RiskTier.T0)
    malformed = GovernedLlmClient(
        gateway_base_url="http://127.0.0.1:8090/v1",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"choices": []})),
    )
    with pytest.raises(SSRAError):
        malformed.complete(system_prompt="s", user_prompt="u", tier=RiskTier.T0)


def test_gateway_llm_route_json_error_status_and_bad_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSRA_LLM_UPSTREAM_URL", "http://127.0.0.1:8002/v1")
    monkeypatch.setenv("SSRA_LLM_MAX_TOKENS_CAP", "lots")
    monkeypatch.setenv("SSRA_LLM_UPSTREAM_TIMEOUT_SECONDS", "never")
    gw = AsgiTestClient(
        create_agentgateway_app(
            llm_transport=httpx.MockTransport(
                lambda _: httpx.Response(503, json={"error": {"message": "loading"}})
            )
        )
    )
    body = build_grounded_chat_request(system_prompt="s", user_prompt="q", max_tokens=8)
    resp = gw.post("/v1/chat/completions", json=body, headers={"X-SSRA-Risk-Tier": "T0"})
    assert resp.status_code == 502
    assert "loading" not in resp.text


def test_reply_checks_neutrality_pii_and_unavailable_upstream() -> None:
    evidence = str(_CHUNK["content"])
    assert check_model_reply("Your penalty will be waived.", evidence=evidence) == "NEUTRALITY"
    phone_text = "Call +211912345678 for help."
    assert check_model_reply(phone_text, evidence=phone_text) == "PII"
    assert _compose(_client_returning("x"), question="  ").trace["outcome"] == "EMPTY_QUESTION"

    down = GovernedLlmClient(
        gateway_base_url="http://127.0.0.1:8090/v1",
        transport=httpx.MockTransport(lambda _: httpx.Response(500, json={})),
    )
    assert _compose(down).trace["outcome"] == "UPSTREAM_UNAVAILABLE"
