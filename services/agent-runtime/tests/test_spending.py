"""Limits for the cost of model calls, for all processes together (ADR-055)."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import ssra_runtime.spending as spending_module
import ssra_runtime.tools.mcp_client as mcp_client_module
import yaml
from hypothesis import given
from hypothesis import strategies as st
from ssra_core import McpErrorCode, RiskTier, SSRAError
from ssra_llm import (
    CONVERSATION_HEADER,
    RISK_TIER_HEADER,
    build_grounded_chat_request,
    conversation_ref,
)
from ssra_runtime.gateway_server import create_agentgateway_app
from ssra_runtime.personal_totals import DEFAULT_READS, DEFAULT_WRITES
from ssra_runtime.schemas import TurnBudget
from ssra_runtime.spending import DailySpending, Reservation, TokenPrices
from ssra_runtime.tools import GovernedMcpGatewayClient
from ssra_runtime.tools.llm_client import GovernedLlmClient
from ssra_security import InMemorySecurityReplayStore
from ssra_testing import AsgiTestClient

ROOT = Path(__file__).resolve().parents[3]


@pytest.fixture
def store() -> InMemorySecurityReplayStore:
    return InMemorySecurityReplayStore()


class _Silent(InMemorySecurityReplayStore):
    is_silent = False

    def add_until_quiet(self, namespace: str, key: str, amount: int, quiet_seconds: int) -> int:
        if self.is_silent:
            raise SSRAError(McpErrorCode.UPSTREAM_UNAVAILABLE, "silent", status_code=503)
        return super().add_until_quiet(namespace, key, amount, quiet_seconds)


def _refusal(spending: DailySpending, usd: float, **more: Any) -> int:
    with pytest.raises(SSRAError) as refused:
        spending.reserve(usd, **more)
    return refused.value.status_code


def test_two_processes_share_one_limit(store: InMemorySecurityReplayStore) -> None:
    one, two = (DailySpending(store, daily_usd_cap=1.0) for _ in range(2))
    one.reserve(0.7)
    assert _refusal(two, 0.4) == 429
    two.reserve(0.3)
    assert _refusal(one, 0.0) == 429


def test_calls_at_the_same_time_cannot_pass_the_limit(store: InMemorySecurityReplayStore) -> None:
    spending = DailySpending(store, daily_usd_cap=1.0)

    def call(_: int) -> bool:
        try:
            spending.reserve(0.1)
        except SSRAError:
            return False
        return True

    with ThreadPoolExecutor(16) as pool:
        granted = sum(pool.map(call, range(64)))
    assert 1 <= granted <= 10
    assert DailySpending(store, daily_usd_cap=1.0).spent_usd() == pytest.approx(granted * 0.1)


def test_the_real_cost_replaces_the_highest_possible_one(
    store: InMemorySecurityReplayStore,
) -> None:
    spending = DailySpending(store, daily_usd_cap=1.0)
    spending.settle(spending.reserve(0.9), usd=0.2)
    assert spending.spent_usd() == pytest.approx(0.2)
    spending.reserve(0.8)


def test_one_conversation_cannot_use_the_tokens_of_others(
    store: InMemorySecurityReplayStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SSRA_LLM_DAILY_TOKENS_PER_CONVERSATION", "1000")
    spending = DailySpending(store, daily_usd_cap=1.0)
    spending.settle(spending.reserve(0.1, conversation="a", tokens=900), usd=0.1, tokens=500)
    spending.reserve(0.1, conversation="a", tokens=500)
    assert _refusal(spending, 0.1, conversation="a", tokens=1) == 429
    assert spending.spent_usd() == pytest.approx(0.2)
    spending.reserve(0.1, conversation="b", tokens=900)


def test_a_silent_store_refuses_calls_and_keeps_what_was_counted() -> None:
    store = _Silent()
    spending = DailySpending(store, daily_usd_cap=1.0)
    reserved = spending.reserve(0.5)
    store.is_silent = True
    spending.settle(reserved, usd=0.0)
    assert _refusal(spending, 0.1) == 503
    assert spending.spent_usd() == pytest.approx(0.5)
    assert not spending.is_cap_reached()


def test_the_count_starts_again_on_the_next_day(
    store: InMemorySecurityReplayStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    today = "2026-12-31"
    monkeypatch.setattr(spending_module, "juba_date", lambda: today)
    spending = DailySpending(store, daily_usd_cap=1.0)
    late = spending.reserve(1.0)
    today = "2027-01-01"
    assert spending.spent_usd() == 0.0
    spending.reserve(0.4)
    spending.settle(late, usd=0.1)
    assert DailySpending(store, daily_usd_cap=1.0).spent_usd() == pytest.approx(0.4)


def test_a_silent_store_does_not_carry_the_sum_into_the_next_day(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    today = "2026-12-31"
    monkeypatch.setattr(spending_module, "juba_date", lambda: today)
    store = _Silent()
    spending = DailySpending(store, daily_usd_cap=1.0)
    spending.reserve(1.0)
    store.is_silent = True
    today = "2027-01-01"
    assert spending.spent_usd() == 0.0
    assert _refusal(spending, 0.1) == 503, "without the store there is still no call"


def test_a_call_that_is_not_counted_for_its_conversation_costs_nothing() -> None:
    class CannotCountTokens(InMemorySecurityReplayStore):
        def add_until_quiet(self, namespace: str, key: str, amount: int, quiet_seconds: int) -> int:
            if key.startswith("tokens:"):
                raise SSRAError(McpErrorCode.UPSTREAM_UNAVAILABLE, "silent", status_code=503)
            return super().add_until_quiet(namespace, key, amount, quiet_seconds)

    store = CannotCountTokens()
    spending = DailySpending(store, daily_usd_cap=1.0)
    for _ in range(3):
        assert _refusal(spending, 0.5, conversation="c", tokens=1) == 503
    assert DailySpending(store).spent_usd() == 0.0


_COST = st.integers(min_value=0, max_value=600)


@given(st.lists(st.tuples(_COST, _COST, st.booleans(), st.booleans()), max_size=25))
def test_no_day_passes_its_limit_and_each_ends_with_the_real_cost_of_its_calls(
    calls: list[tuple[int, int, bool, bool]],
) -> None:
    """A call is its highest cost, its real cost, whether it ends at once, and whether the day does.

    The costs are in thousandths of a dollar, and the limit of a day is one dollar.
    """
    counted: Counter[str] = Counter()
    running: list[tuple[Reservation, int, int]] = []
    store = InMemorySecurityReplayStore()
    spending = DailySpending(store, daily_usd_cap=1.0)
    today = date(2026, 12, 20)

    def end(reserved: Reservation, most: int, real: int) -> None:
        spending.settle(reserved, usd=real / 1000)
        counted[reserved.day] += real - most

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(spending_module, "juba_date", lambda: today.isoformat())
        for most, share, ends_at_once, is_last_of_day in calls:
            before = counted[today.isoformat()]
            try:
                reserved = spending.reserve(most / 1000)
            except SSRAError:
                assert before + most > 1000 or before == 1000
            else:
                counted[reserved.day] += most
                assert counted[reserved.day] <= 1000
                running.append((reserved, most, min(share, most)))
                if ends_at_once:
                    end(*running.pop())
            if is_last_of_day:
                today += timedelta(days=1)
        for call in running:
            end(*call)
        for day, thousandths in counted.items():
            today = date.fromisoformat(day)
            spent = DailySpending(store).spent_usd()
            assert spent == pytest.approx(thousandths / 1000, abs=1e-9)


@pytest.mark.parametrize("value", ["nan", "inf", "-1", "a lot"])
def test_a_price_that_is_no_number_is_an_error(value: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSRA_LLM_INPUT_COST_PER_1K_USD", value)
    with pytest.raises(SSRAError, match="must be a number from 0 up"):
        TokenPrices.from_env()


def test_only_reference_mode_takes_a_missing_price_for_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("SSRA_LLM_INPUT_COST_PER_1K_USD", "SSRA_LLM_OUTPUT_COST_PER_1K_USD"):
        monkeypatch.delenv(name, raising=False)
    assert TokenPrices.from_env() == TokenPrices(0.0, 0.0)
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "production")
    with pytest.raises(SSRAError, match="SSRA_LLM_INPUT_COST_PER_1K_USD is not set"):
        TokenPrices.from_env()
    monkeypatch.setenv("SSRA_LLM_INPUT_COST_PER_1K_USD", "0")
    monkeypatch.setenv("SSRA_LLM_OUTPUT_COST_PER_1K_USD", "0.5")
    assert TokenPrices.from_env().cost(1000, 2000) == pytest.approx(1.0)


def _ask(gateway: AsgiTestClient, thread: str = "thr_1") -> int:
    return gateway.post(
        "/v1/chat/completions",
        json=build_grounded_chat_request(system_prompt="s", user_prompt="q" * 98, max_tokens=100),
        headers={RISK_TIER_HEADER: "T0", CONVERSATION_HEADER: conversation_ref(thread)},
    ).status_code


@pytest.mark.parametrize(
    ("reply", "spent"),
    [
        ({"usage": {"prompt_tokens": 30, "completion_tokens": 20}}, 0.05),
        # 99 bytes of text, 99 bytes of marks around it and 100 tokens to write
        ({}, 0.298),
        ({"usage": {"prompt_tokens": "30", "completion_tokens": 20}}, 0.298),
        ({"usage": {"prompt_tokens": 10**30, "completion_tokens": 20}}, 0.298),
        ({"usage": {"prompt_tokens": True, "completion_tokens": 20}}, 0.298),
    ],
)
def test_the_gateway_counts_what_the_reply_states_or_else_the_most(
    reply: dict[str, Any],
    spent: float,
    store: InMemorySecurityReplayStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SSRA_LLM_UPSTREAM_URL", "http://127.0.0.1:8002/v1")
    monkeypatch.setenv("SSRA_LLM_MODEL", "model-a")
    monkeypatch.setenv("SSRA_LLM_INPUT_COST_PER_1K_USD", "1")
    monkeypatch.setenv("SSRA_LLM_OUTPUT_COST_PER_1K_USD", "1")
    monkeypatch.setenv("SSRA_LLM_DAILY_TOKENS_PER_CONVERSATION", "400")
    gateway = AsgiTestClient(
        create_agentgateway_app(
            llm_transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply)),
            replay_store=store,
        )
    )
    assert _ask(gateway) == 200
    assert DailySpending(store).spent_usd() == pytest.approx(spent)
    assert _ask(gateway) == (200 if spent == 0.05 else 429)
    assert _ask(gateway, "thr_2") == 200


def test_a_model_that_cannot_be_reached_costs_nothing(
    store: InMemorySecurityReplayStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    monkeypatch.setenv("SSRA_LLM_UPSTREAM_URL", "http://127.0.0.1:8002/v1")
    monkeypatch.setenv("SSRA_LLM_MODEL", "model-a")
    monkeypatch.setenv("SSRA_LLM_INPUT_COST_PER_1K_USD", "1")
    gateway = AsgiTestClient(
        create_agentgateway_app(llm_transport=httpx.MockTransport(refuse), replay_store=store)
    )
    assert _ask(gateway) == 502
    assert DailySpending(store).spent_usd() == 0.0


def test_the_runtime_names_the_conversation_by_a_hash() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]})

    GovernedLlmClient(
        gateway_base_url="http://127.0.0.1:8090/v1", transport=httpx.MockTransport(answer)
    ).complete(system_prompt="s", user_prompt="q", tier=RiskTier.T0, thread_id="thr_1")
    assert seen[0].headers[CONVERSATION_HEADER] == conversation_ref("thr_1")
    assert "thr_1" not in str(seen[0].headers)


def test_no_tool_call_begins_after_the_time_of_the_turn() -> None:
    gateway = GovernedMcpGatewayClient()
    call: dict[str, Any] = {
        "server_name": "knowledge",
        "tool_name": "search_knowledge",
        "arguments": {"query": "PAYE"},
    }
    assert gateway.invoke_tool(**call, budget=TurnBudget(deadline_monotonic=float("inf")))
    with pytest.raises(SSRAError, match="The time of this turn is over"):
        gateway.invoke_tool(**call, budget=TurnBudget(deadline_monotonic=0.0))


@pytest.mark.parametrize(("seconds", "calls"), [(0.5, 2), (2.0, 1)])
def test_a_second_attempt_does_not_begin_after_the_time_of_the_turn(
    seconds: float, calls: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = 0.0
    seen: list[dict[str, Any]] = []

    def fail(arguments: dict[str, Any], _context: object) -> dict[str, Any]:
        nonlocal now
        now += seconds
        seen.append(arguments)
        raise SSRAError(McpErrorCode.UPSTREAM_UNAVAILABLE, "no answer", status_code=503)

    gateway = GovernedMcpGatewayClient()
    tools = gateway.servers["knowledge"]._tools  # pyright: ignore[reportPrivateUsage]
    tools["search_knowledge"] = replace(tools["search_knowledge"], handler=fail)
    monkeypatch.setattr(mcp_client_module.time, "monotonic", lambda: now)
    with pytest.raises(SSRAError):
        gateway.invoke_tool(
            server_name="knowledge",
            tool_name="search_knowledge",
            arguments={"query": "PAYE"},
            budget=TurnBudget(deadline_monotonic=1.0),
        )
    assert len(seen) == calls


@pytest.mark.parametrize("name", ["routes.yaml", "routes.vllm-fp8.yaml"])
def test_the_routes_state_the_limits_of_the_code(name: str) -> None:
    limits = yaml.safe_load((ROOT / "infra/gateway" / name).read_text())["spec"]["spendLimits"]
    assert limits == {
        "dailyUsdCap": spending_module.DEFAULT_DAILY_USD_CAP,
        "perConversationDailyTokens": spending_module.DEFAULT_DAILY_TOKENS_PER_CONVERSATION,
        "perTurnMaxToolCalls": TurnBudget().max_tool_calls,
        "personalReadsInTenMinutes": DEFAULT_READS,
        "writesInTenMinutes": DEFAULT_WRITES,
    }
