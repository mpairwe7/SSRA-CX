"""The trace of a plan says what was asked, what ran and what stayed open, and quotes nobody (ADR-060)."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from ssra_core import AuthLevel, ChannelName, IntentName, LocaleCode, RiskTier, new_id
from ssra_runtime.nodes.egress import egress_node
from ssra_runtime.plan import (
    MAX_GOALS,
    Goal,
    HandoffStep,
    Plan,
    PlanRun,
    Refusal,
    Step,
    StepOutcome,
    ToolStep,
)
from ssra_runtime.plan_trace import plan_trace, rebuild_plan
from ssra_runtime.replay import ConversationReplayStore, ReconstructedTurnRecord
from ssra_runtime.schemas import ToolArtifact, TurnBudget
from ssra_security import HashChainedAuditLedger

PLAN = Plan(
    plan_id="pln_1",
    policy_version="p1",
    goals=(
        Goal(goal_id="g1", intent=IntentName.GET_BALANCE, tier=RiskTier.T1),
        Goal(goal_id="g2", intent=IntentName.HUMAN_HANDOFF, tier=RiskTier.T0),
        Goal(goal_id="g3", intent=IntentName.BOOK_APPOINTMENT, tier=RiskTier.T2),
    ),
    steps=(
        ToolStep(step_id="s1", goal_id="g1", tool="ledger.get_balance", tier=RiskTier.T1),
        HandoffStep(step_id="s2", goal_id="g2", reason="USER_REQUEST"),
    ),
    refused={"g3": Refusal.ONE_WRITE_ONLY},
)


def run_with_the_balance_read() -> PlanRun:
    run = PlanRun(PLAN)
    run.finish(run.claim_call({"g1"}, "ledger.get_balance"), StepOutcome.DONE, "art_1")
    return run


def egress(**state: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return what the node gives to the turn, and the payload as the audit log holds it."""
    ledger = HashChainedAuditLedger()
    graph_state: Any = {"thread_id": "thr_1", **state}
    update = egress_node(graph_state, ledger)
    return update, json.loads(ledger.events[-1].model_dump_json())["payload"]


def record_turn(**changes: Any) -> ReconstructedTurnRecord:
    return ConversationReplayStore().record_turn(
        thread_id="thr_1",
        channel=ChannelName.WEB,
        locale=LocaleCode.EN,
        auth_level=AuthLevel.ANONYMOUS,
        subject_ref=None,
        redacted_input="",
        intent_name="get_balance",
        risk_tier=RiskTier.T1,
        policy_decision="ALLOW",
        prompt_version="1",
        model_route="none",
        knowledge_snapshot_version="1",
        tool_calls=[],
        citations=[],
        numbers=[],
        output_text="",
        abstained=False,
        safety_flags=[],
        audit_event_hash="0",
        **changes,
    )


@st.composite
def plans(draw: st.DrawFn) -> Plan:
    goals: list[Goal] = []
    steps: list[Step] = []
    refused: dict[str, Refusal] = {}
    for number in range(1, draw(st.integers(1, MAX_GOALS)) + 1):
        goal_id, step_id = f"g{number}", f"s{number}"
        tier = draw(st.sampled_from(RiskTier))
        goals.append(Goal(goal_id=goal_id, intent=draw(st.sampled_from(IntentName)), tier=tier))
        match draw(st.sampled_from(["tool", "handoff", "refused"])):
            case "tool":
                steps.append(
                    ToolStep(
                        step_id=step_id,
                        goal_id=goal_id,
                        tool="tax-facts.list_tax_facts",
                        tier=tier,
                        max_calls=draw(st.integers(1, 6)),
                        is_optional=draw(st.booleans()),
                    )
                )
            case "handoff":
                steps.append(HandoffStep(step_id=step_id, goal_id=goal_id, reason="T4_POLICY"))
            case _:
                refused[goal_id] = draw(st.sampled_from(Refusal))
    return Plan(
        plan_id=new_id("pln"),
        policy_version=draw(st.binary(min_size=32, max_size=32)).hex(),
        goals=tuple(goals),
        steps=tuple(steps),
        refused=refused,
    )


def test_the_trace_says_what_ran_and_what_was_not_reached() -> None:
    budget = TurnBudget(tool_calls_used=1, deadline_monotonic=time.monotonic() + 5)
    trace = plan_trace(run_with_the_balance_read(), budget)
    assert trace["digest"] == PLAN.digest
    assert trace["steps"] == [
        {"step_id": "s1", "outcome": "done", "calls": 1, "artifact_ids": ["art_1"]},
        {"step_id": "s2", "outcome": "not_run", "calls": 0, "artifact_ids": []},
    ]
    assert trace["verdict"]["status"] == "partial"
    assert [(goal["goal_id"], goal["open_because"]) for goal in trace["verdict"]["open_goals"]] == [
        ("g2", "not_run"),
        ("g3", "one_write_only"),
    ]
    assert trace["limits"]["tool_calls_used"] == 1
    assert trace["limits"]["max_tool_calls"] == budget.max_tool_calls
    assert 4000 < trace["limits"]["time_left_ms"] <= 5000


@pytest.mark.parametrize(
    ("deadline", "time_left_ms"), [(None, None), (float("inf"), None), (0.0, 0)]
)
def test_the_time_left_is_a_number_that_json_can_hold(
    deadline: float | None, time_left_ms: int | None
) -> None:
    trace = plan_trace(run_with_the_balance_read(), TurnBudget(deadline_monotonic=deadline))
    assert trace["limits"]["time_left_ms"] == time_left_ms


def test_a_run_without_a_budget_has_no_limits() -> None:
    assert plan_trace(run_with_the_balance_read(), None)["limits"] is None


@given(plans())
def test_the_plan_can_be_rebuilt_from_the_audit_log(plan: Plan) -> None:
    _, payload = egress(plan_run=PlanRun(plan))
    rebuilt = rebuild_plan(payload["plan_trace"])
    assert rebuilt == plan
    assert rebuilt.digest == plan.digest


CHANGES: dict[str, Callable[[dict[str, Any]], object]] = {
    "tool": lambda trace: trace["plan"]["steps"][0].update(tool="tcc.get_tcc_status"),
    "tier": lambda trace: trace["plan"]["goals"][0].update(tier="T0"),
    "refusal": lambda trace: trace["plan"]["refused"].update(g3="officer_first"),
    "lost step": lambda trace: trace["plan"]["steps"].pop(),
    "digest": lambda trace: trace.update(digest="0" * 64),
    "no digest": lambda trace: trace.pop("digest"),
    "no plan": lambda trace: trace.pop("plan"),
}


@pytest.mark.parametrize("change", CHANGES.values(), ids=CHANGES.keys())
def test_a_changed_trace_is_refused(change: Callable[[dict[str, Any]], object]) -> None:
    trace = plan_trace(run_with_the_balance_read(), None)
    change(trace)
    with pytest.raises(ValueError):
        rebuild_plan(trace)


@given(
    word=st.text("qxzj", min_size=6) | st.text("ضظغ", min_size=4),
    subject_ref=st.from_regex(r"sub_[a-z]{4}_[0-9]{10}", fullmatch=True),
    amount=st.integers(10**11, 10**12),
)
def test_the_trace_quotes_nobody(word: str, subject_ref: str, amount: int) -> None:
    run = run_with_the_balance_read()
    artifact = ToolArtifact(
        id="art_1",
        server="ledger",
        tool="get_balance",
        tier=RiskTier.T1,
        structured_content={"total_outstanding_ssp": str(amount), "note": word},
        provenance={"source_id": word},
        data_classification="CONFIDENTIAL",
    )
    update, payload = egress(
        subject_ref=subject_ref,
        raw_user_text=word,
        redacted_user_text=word,
        slots={"gross": amount, "note": word},
        artifacts=[artifact],
        budget=TurnBudget(
            tool_call_counts={f"{word}{subject_ref}": 1},
            memoized_read_artifacts={word: artifact.model_dump(mode="json")},
        ),
        plan_run=run,
        verdict=run.verdict([f"GROUNDING_FAILED:{word}", word, "MISSING_PROVENANCE:a.b"]),
    )
    trace = update["plan_trace"]
    assert payload["plan_trace"] == trace
    assert trace["verdict"]["status"] == "partial"
    assert trace["verdict"]["faults"] == [
        "GROUNDING_FAILED",
        "MISSING_PROVENANCE",
        "UNRECOGNISED_FLAG",
    ]
    written = json.dumps(trace, ensure_ascii=False)
    assert word not in written
    assert subject_ref not in written
    assert str(amount) not in written


def test_a_fixed_reply_has_no_plan_to_record() -> None:
    update, payload = egress()
    assert update["plan_trace"] is None
    assert payload["plan_trace"] is None
    assert record_turn().plan_trace is None


def test_the_replay_keeps_the_trace_of_the_audit_event() -> None:
    update, payload = egress(plan_run=run_with_the_balance_read(), budget=TurnBudget())
    assert record_turn(plan_trace=update["plan_trace"]).plan_trace == payload["plan_trace"]
