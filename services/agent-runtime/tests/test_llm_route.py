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
    "section_anchor": "Part-IV-Sec-18-PAYE-Filing",
    "effective_from": "2024-07-01",
    "content": "PAYE returns are filed monthly on https://etax.nra.gov.ss/ by day 15 of the following month.",
}


@pytest.fixture(autouse=True)
def _rephrase_mode(monkeypatch: pytest.MonkeyPatch) -> None:
    """These tests exercise the opt-in phrasing path; production defaults to `off`."""
    monkeypatch.setenv("SSRA_LLM_COMPOSE_MODE", "rephrase")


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
            sanitize_chat_egress_request(bad, forced_model="m")


def test_egress_policy_strips_special_tokens() -> None:
    body = {"messages": [{"role": "user", "content": "hi <|image_pad|> there"}]}
    out = sanitize_chat_egress_request(body, forced_model="m")
    assert "<|image_pad|>" not in out["messages"][0]["content"]
    assert out["model"] == "m"


def test_egress_policy_requires_pinned_model_and_real_text() -> None:
    body = {"messages": [{"role": "user", "content": "q"}], "model": "caller-choice"}
    for pin in (None, ""):
        with pytest.raises(SSRAError) as unpinned:
            sanitize_chat_egress_request(body, forced_model=pin)
        assert unpinned.value.status_code == 503
    token_only = {"messages": [{"role": "user", "content": "<|image_pad|>"}]}
    with pytest.raises(SSRAError) as empty:
        sanitize_chat_egress_request(token_only, forced_model="m")
    assert empty.value.status_code == 400


@pytest.mark.parametrize("temperature", [10**400, float("inf"), float("nan")])
def test_egress_policy_rejects_non_finite_temperature(temperature: float) -> None:
    body = {"messages": [{"role": "user", "content": "q"}], "temperature": temperature}
    with pytest.raises(SSRAError) as exc:
        sanitize_chat_egress_request(body, forced_model="m")
    assert exc.value.status_code == 400
    ok = {"messages": [{"role": "user", "content": "q"}], "temperature": 3}
    assert sanitize_chat_egress_request(ok, forced_model="m")["temperature"] == 1.0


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
    monkeypatch.setenv("SSRA_LLM_MODEL", "repo@rev")
    gw = AsgiTestClient(create_agentgateway_app(llm_transport=httpx.MockTransport(upstream)))
    body = build_grounded_chat_request(system_prompt="s", user_prompt="q", max_tokens=8)
    resp = gw.post("/v1/chat/completions", json=body, headers={"X-SSRA-Risk-Tier": "T0"})
    assert resp.status_code == 502
    assert "0x7f" not in resp.text


def test_gateway_llm_route_forwards_upstream_api_key_without_leaking_gateway_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    seen_auth: list[str | None] = []

    def upstream(request: httpx.Request) -> httpx.Response:
        seen_auth.append(request.headers.get("authorization"))
        return httpx.Response(200, json=_completion("secured"))

    key_file = tmp_path / "sunflower.key"
    key_file.write_text(
        "# comment line\nup_key_from_file_0123456789abcdef\nsecond_key\n", encoding="utf-8"
    )
    monkeypatch.setenv("SSRA_LLM_UPSTREAM_URL", "http://127.0.0.1:8002/v1")
    monkeypatch.setenv("SSRA_LLM_MODEL", "repo@rev")
    monkeypatch.setenv("SSRA_GATEWAY_INTERNAL_TOKEN", "gw_internal_secret_0123456789abcdef")
    monkeypatch.delenv("SSRA_LLM_UPSTREAM_API_KEY", raising=False)
    monkeypatch.setenv("SSRA_LLM_UPSTREAM_API_KEY_FILE", str(key_file))
    gw = AsgiTestClient(create_agentgateway_app(llm_transport=httpx.MockTransport(upstream)))
    body = build_grounded_chat_request(system_prompt="s", user_prompt="q", max_tokens=8)

    resp = gw.post(
        "/v1/chat/completions",
        json=body,
        headers={
            "X-SSRA-Risk-Tier": "T0",
            "Authorization": "Bearer gw_internal_secret_0123456789abcdef",
        },
    )
    assert resp.status_code == 200
    assert seen_auth == ["Bearer up_key_from_file_0123456789abcdef"]

    monkeypatch.setenv("SSRA_LLM_UPSTREAM_API_KEY_FILE", str(tmp_path / "missing.key"))
    missing_resp = gw.post(
        "/v1/chat/completions",
        json=body,
        headers={
            "X-SSRA-Risk-Tier": "T0",
            "Authorization": "Bearer gw_internal_secret_0123456789abcdef",
        },
    )
    assert missing_resp.status_code == 503

    bad_utf8 = tmp_path / "binary.key"
    bad_utf8.write_bytes(b"\xff\xfe\xfd")
    monkeypatch.setenv("SSRA_LLM_UPSTREAM_API_KEY_FILE", str(bad_utf8))
    assert (
        gw.post(
            "/v1/chat/completions",
            json=body,
            headers={
                "X-SSRA-Risk-Tier": "T0",
                "Authorization": "Bearer gw_internal_secret_0123456789abcdef",
            },
        ).status_code
        == 503
    )

    monkeypatch.setenv("SSRA_GATEWAY_INTERNAL_TOKEN", "#hash_prefixed_internal_secret_012345")
    monkeypatch.setenv("SSRA_LLM_UPSTREAM_API_KEY", "up_key_from_env_0123456789abcdef")
    resp2 = gw.post(
        "/v1/chat/completions",
        json=body,
        headers={
            "X-SSRA-Risk-Tier": "T0",
            "Authorization": "Bearer #hash_prefixed_internal_secret_012345",
        },
    )
    assert resp2.status_code == 200
    assert seen_auth[-1] == "Bearer up_key_from_env_0123456789abcdef"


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
        ("Visit https://etax.nra.gov.s for PAYE.", "UNTRACED_URL"),
        ("File PAYE monthly at https://etax.nra.gov.ss/paye/returns.", None),
        ("PAYE returns are not filed monthly.", "UNSUPPORTED_NEGATION"),
        ("Businesses can obtain registration without validation.", "UNSUPPORTED_NEGATION"),
        (
            "Employers deposit withholding certificates quarterly with commercial banks.",
            "UNSUPPORTED_CLAIM",
        ),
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


def test_non_english_replies_need_operator_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SSRA_LLM_UNVERIFIED_LOCALES", raising=False)
    din = _compose(_client_returning("PAYE ka thiec aköl 15."), locale=LocaleCode.DIN)
    assert din.text is None
    assert din.trace["outcome"] == "REJECTED:CLAIM_SUPPORT_UNVERIFIABLE_LOCALE"
    monkeypatch.setenv("SSRA_LLM_UNVERIFIED_LOCALES", "din, bfa")
    din = _compose(_client_returning("PAYE ka thiec aköl 15."), locale=LocaleCode.DIN)
    assert din.trace["outcome"] == "ACCEPTED"


def test_runtime_knowledge_turn_uses_model_text_with_original_citation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected = (
        "Employers must withhold PAYE and file returns on https://etax.nra.gov.ss/ "
        "by day 15 of the following month."
    )
    monkeypatch.setattr(
        llm_compose,
        "get_default_llm_client",
        lambda: _client_returning(expected),
    )
    runtime = SSRAConversationRuntime()
    turn = runtime.run_turn(
        make_conversation_event("What is the deadline for filing PAYE returns?")
    )
    assert turn.answer is not None
    assert not turn.answer.abstained
    assert turn.answer.segments[0].text.endswith(expected)
    assert turn.answer.citations
    assert turn.answer.citations[0].section_anchor == "Part-IV-Sec-18-PAYE-Filing"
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
        sanitize_chat_egress_request(body, forced_model="m")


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
    assert client.timeout_seconds == 9.0
    slow = GovernedLlmClient.from_env(
        {"SSRA_LLM_GATEWAY_URL": "http://127.0.0.1:8090/v1", "SSRA_LLM_TIMEOUT_SECONDS": "150"}
    )
    assert slow is not None
    assert slow.timeout_seconds == 10.0  # capped below the 15 s web BFF turn deadline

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
    monkeypatch.setenv("SSRA_LLM_MODEL", "repo@rev")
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
    waived = "Your penalty will be waived."
    assert check_model_reply(waived, evidence=waived) == "NEUTRALITY"
    phone_text = "Call +211912345678 for help."
    assert check_model_reply(phone_text, evidence=phone_text) == "PII"
    assert _compose(_client_returning("x"), question="  ").trace["outcome"] == "EMPTY_QUESTION"

    down = GovernedLlmClient(
        gateway_base_url="http://127.0.0.1:8090/v1",
        transport=httpx.MockTransport(lambda _: httpx.Response(500, json={})),
    )
    assert _compose(down).trace["outcome"] == "UPSTREAM_UNAVAILABLE"


def test_compose_checks_eligibility_before_building_the_client(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def misconfigured() -> GovernedLlmClient | None:
        raise SSRAError(McpErrorCode.NOT_AUTHORIZED, "public gateway URL", status_code=503)

    monkeypatch.setattr(llm_compose, "get_default_llm_client", misconfigured)
    assert _compose(None, llm_enabled_by_ladder=False).trace["outcome"] == "DEGRADATION_LADDER"
    outcome = _compose(None)
    assert outcome.text is None
    assert outcome.trace["outcome"] == "LLM_ROUTE_MISCONFIGURED"
    monkeypatch.setattr(llm_compose, "get_default_llm_client", lambda: None)
    assert _compose(None).trace["outcome"] == "LLM_ROUTE_NOT_CONFIGURED"


def test_compose_respects_the_turn_deadline() -> None:
    import time

    seen: list[httpx.Request] = []
    late = _compose(
        _client_returning("PAYE returns are filed monthly.", seen),
        deadline_monotonic=time.monotonic() + 2.5,
    )
    assert late.trace["outcome"] == "TURN_DEADLINE"
    assert not seen
    ok = _compose(
        _client_returning("PAYE returns are filed monthly.", seen),
        deadline_monotonic=time.monotonic() + 6.0,
    )
    assert ok.trace["outcome"] == "ACCEPTED"
    read_timeout = seen[0].extensions["timeout"]["read"]
    assert 0 < read_timeout <= 4.0


def test_gateway_llm_route_refuses_unpinned_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSRA_LLM_UPSTREAM_URL", "http://127.0.0.1:8002/v1")
    monkeypatch.delenv("SSRA_LLM_MODEL", raising=False)
    gw = AsgiTestClient(
        create_agentgateway_app(
            llm_transport=httpx.MockTransport(lambda _: httpx.Response(200, json=_completion("x")))
        )
    )
    body = build_grounded_chat_request(system_prompt="s", user_prompt="q", max_tokens=8)
    resp = gw.post("/v1/chat/completions", json=body, headers={"X-SSRA-Risk-Tier": "T0"})
    assert resp.status_code == 503


def test_fp8_gateway_routes_differ_only_in_llm_upstream_and_model() -> None:
    from pathlib import Path

    import yaml

    root = Path(__file__).resolve().parents[3] / "infra" / "gateway"
    base = yaml.safe_load((root / "routes.yaml").read_text(encoding="utf-8"))
    fp8 = yaml.safe_load((root / "routes.vllm-fp8.yaml").read_text(encoding="utf-8"))
    assert fp8["spec"]["llm"]["upstream"] == "http://vllm-sovereign:8001/v1"
    assert fp8["spec"]["llm"]["forcedModel"] == "ssra-sovereign/sunflower-qwen3.5-9b"
    for doc in (base, fp8):
        doc["spec"]["llm"].pop("upstream")
        doc["spec"]["llm"].pop("forcedModel")
    assert base == fp8


def test_claim_support_and_url_helpers_edge_cases(monkeypatch: pytest.MonkeyPatch) -> None:
    # A reply of short words only is still checked against the evidence.
    issue = llm_compose.claim_support_issue("Pay it now.", evidence="unrelated")
    assert issue == "UNSUPPORTED_CLAIM"
    assert not llm_compose._url_allowed("https://", "no links here")  # pyright: ignore[reportPrivateUsage]

    monkeypatch.setenv("SSRA_LLM_UPSTREAM_URL", "http://127.0.0.1:8002/v1")
    monkeypatch.setenv("SSRA_LLM_MODEL", "repo@rev")
    capped = AsgiTestClient(
        create_agentgateway_app(
            daily_usd_cap=0.0,
            llm_transport=httpx.MockTransport(lambda _: httpx.Response(200, json=_completion("x"))),
        )
    )
    body = build_grounded_chat_request(system_prompt="s", user_prompt="q", max_tokens=8)
    resp = capped.post("/v1/chat/completions", json=body, headers={"X-SSRA-Risk-Tier": "T0"})
    assert resp.status_code == 429


def test_slow_model_hits_the_wall_clock_deadline_and_keeps_the_extractive_answer() -> None:
    import time

    def slow(request: httpx.Request) -> httpx.Response:
        time.sleep(
            3.0
        )  # e.g. a slow connect followed by a slow body: no single httpx timeout fires
        return httpx.Response(200, json=_completion("PAYE returns are filed monthly."))

    client = GovernedLlmClient(
        gateway_base_url="http://127.0.0.1:8090/v1", transport=httpx.MockTransport(slow)
    )
    started = time.monotonic()
    outcome = _compose(client, deadline_monotonic=time.monotonic() + 3.4)
    elapsed = time.monotonic() - started
    assert outcome.text is None
    assert outcome.trace["outcome"] == "UPSTREAM_UNAVAILABLE"
    assert elapsed < 2.2  # stopped at the 1.4 s budget, not after the 3 s response


def test_compose_is_off_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[httpx.Request] = []
    monkeypatch.delenv("SSRA_LLM_COMPOSE_MODE")
    outcome = _compose(_client_returning("PAYE returns are filed monthly.", seen))
    assert outcome.text is None
    assert outcome.trace["outcome"] == "COMPOSE_DISABLED"
    assert not seen


def test_timed_out_request_closes_its_connection_and_frees_the_worker() -> None:
    import threading
    import time

    closed = threading.Event()
    sent: list[int] = []

    class Trickle(httpx.SyncByteStream):
        def __iter__(self):  # pyright: ignore[reportImplicitOverride]
            for _ in range(40):  # 40 x 0.1 s: never a single slow read, never a total timeout
                time.sleep(0.1)
                sent.append(1)
                yield b" "

        def close(self) -> None:  # pyright: ignore[reportImplicitOverride]
            closed.set()

    client = GovernedLlmClient(
        gateway_base_url="http://127.0.0.1:8090/v1",
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=Trickle())),
    )
    with pytest.raises(SSRAError):
        client.complete(system_prompt="s", user_prompt="u", tier=RiskTier.T0, timeout_seconds=0.5)
    assert closed.wait(timeout=1.0)  # the worker closed the stream shortly after the budget
    assert len(sent) < 40


def test_compose_with_llm_cpu_backpressure_cooldown(monkeypatch: pytest.MonkeyPatch) -> None:
    """When CPU LLM misses deadline, adaptive cooldown skips subsequent calls until expiry/reset."""
    from ssra_core import ChannelCapabilities, LocaleCode
    from ssra_runtime.nodes import llm_compose as lc

    lc.reset_llm_cpu_cooldown()
    monkeypatch.setenv("SSRA_LLM_COMPOSE_MODE", "rephrase")
    monkeypatch.setenv("SSRA_LLM_TIMEOUT_COOLDOWN_SECONDS", "30")

    calls = 0

    class FailingClient:
        def complete(self, **_kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            raise SSRAError(McpErrorCode.UPSTREAM_UNAVAILABLE, "cpu timeout", status_code=504)

    monkeypatch.setattr(lc, "get_default_llm_client", lambda: FailingClient())
    chunk = {
        "doc_title": "Taxation Act 2009",
        "section_anchor": "Part-IV-Sec-18-PAYE-Filing",
        "effective_from": "2024-07-01",
        "content": "Monthly PAYE returns are due by day 15 of the following month.",
    }
    caps = ChannelCapabilities(max_len=4000, rich_ui=True)

    out1 = lc.compose_with_llm(
        question="When is PAYE due?",
        chunk=chunk,
        locale=LocaleCode.EN,
        capabilities=caps,
        tier=RiskTier.T0,
        llm_enabled_by_ladder=True,
        is_regeneration=False,
    )
    assert out1.text is None
    assert out1.trace["outcome"] == "UPSTREAM_UNAVAILABLE"
    assert calls == 1

    # Second call during cooldown fast-skips without hitting the overloaded CPU server
    out2 = lc.compose_with_llm(
        question="When is PAYE due?",
        chunk=chunk,
        locale=LocaleCode.EN,
        capabilities=caps,
        tier=RiskTier.T0,
        llm_enabled_by_ladder=True,
        is_regeneration=False,
    )
    assert out2.text is None
    assert out2.trace["outcome"] == "CPU_BACKPRESSURE_COOLDOWN"
    assert calls == 1

    # Invalid cooldown env safely falls back to 0.0 (disabled), and successful call clears cooldown
    lc.reset_llm_cpu_cooldown()
    monkeypatch.setenv("SSRA_LLM_TIMEOUT_COOLDOWN_SECONDS", "not-a-number")
    out_bad = lc.compose_with_llm(
        question="When is PAYE due?",
        chunk=chunk,
        locale=LocaleCode.EN,
        capabilities=caps,
        tier=RiskTier.T0,
        llm_enabled_by_ladder=True,
        is_regeneration=False,
    )
    assert out_bad.trace["outcome"] == "UPSTREAM_UNAVAILABLE"

    monkeypatch.setenv("SSRA_LLM_TIMEOUT_COOLDOWN_SECONDS", "30")

    class OkClient:
        def complete(self, **_kwargs: Any) -> Any:
            from ssra_runtime.tools.llm_client import LlmCompletion

            return LlmCompletion(
                text="Monthly PAYE returns are due by day 15 of the following month.",
                latency_ms=42,
                max_tokens=160,
            )

    monkeypatch.setattr(lc, "get_default_llm_client", lambda: OkClient())
    out3 = lc.compose_with_llm(
        question="When is PAYE due?",
        chunk=chunk,
        locale=LocaleCode.EN,
        capabilities=caps,
        tier=RiskTier.T0,
        llm_enabled_by_ladder=True,
        is_regeneration=False,
    )
    assert out3.text is not None
    assert out3.trace["outcome"] == "ACCEPTED"
    lc.reset_llm_cpu_cooldown()
