"""The plan loses no goal, and its verdict says "complete" only when every goal was reached (ADR-060)."""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError
from ssra_core import IntentName, McpErrorCode, RiskTier, SSRAError
from ssra_runtime.plan import (
    Goal,
    HandoffStep,
    Plan,
    PlanRun,
    Refusal,
    Step,
    StepOutcome,
    ToolStep,
    UnplannedCallError,
    outcome_of,
)

BALANCE = Goal(goal_id="g1", intent=IntentName.GET_BALANCE, tier=RiskTier.T1)
PERSON = Goal(goal_id="g2", intent=IntentName.HUMAN_HANDOFF, tier=RiskTier.T0)
READ = ToolStep(step_id="s1", goal_id="g1", tool="ledger.get_balance", tier=RiskTier.T1)
TO_OFFICER = HandoffStep(step_id="s2", goal_id="g2", reason="USER_REQUEST")


def make_plan(
    goals: tuple[Goal, ...] = (BALANCE, PERSON),
    steps: tuple[Step, ...] = (READ, TO_OFFICER),
    **changes: Any,
) -> Plan:
    return Plan(plan_id="pln_1", policy_version="p1", goals=goals, steps=steps, **changes)


def write(step_id: str, goal_id: str) -> ToolStep:
    return ToolStep(
        step_id=step_id,
        goal_id=goal_id,
        tool="cases.create_case",
        tier=RiskTier.T2,
        effect="write",
    )


@pytest.mark.parametrize(
    "broken",
    [
        {"steps": (READ,)},
        {"steps": (READ, TO_OFFICER), "goals": (BALANCE,)},
        {"steps": (READ, TO_OFFICER), "refused": {"g2": Refusal.ONE_ANSWER_ONLY}},
        {"steps": (READ, TO_OFFICER), "refused": {"g5": Refusal.ONE_ANSWER_ONLY}},
        {"steps": (READ, TO_OFFICER.model_copy(update={"step_id": "s1"}))},
        {"steps": (write("s1", "g1"), write("s2", "g2"))},
        {"goals": (), "steps": ()},
    ],
    ids=[
        "lost goal",
        "unknown goal",
        "refused and planned",
        "unknown refusal",
        "same id",
        "two writes",
        "no goal",
    ],
)
def test_a_plan_that_loses_a_request_cannot_be_built(broken: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        make_plan(**broken)


def test_nothing_recorded_is_nothing_reached() -> None:
    verdict = PlanRun(make_plan()).verdict()
    assert verdict.status == "nothing"
    assert {goal.open_because for goal in verdict.goals} == {StepOutcome.NOT_RUN}


def test_complete_needs_every_goal() -> None:
    run = PlanRun(make_plan())
    run.finish(READ, StepOutcome.DONE, "art_1")
    assert run.verdict().status == "partial"
    assert [goal.intent for goal in run.verdict().open_goals] == [IntentName.HUMAN_HANDOFF]
    run.finish(TO_OFFICER, StepOutcome.HANDED_OVER)
    assert run.verdict().status == "complete"
    assert run.verdict(faults=["QUIET_FAULT"]).status == "partial"


def test_a_fault_opens_its_own_goal_and_no_other() -> None:
    run = PlanRun(make_plan())
    run.finish(READ, StepOutcome.DONE, "art_1")
    run.finish(TO_OFFICER, StepOutcome.HANDED_OVER)
    run.found_a_fault("g1")
    verdict = run.verdict(faults=["QUIET_FAULT"])
    assert [(goal.goal_id, goal.open_because) for goal in verdict.open_goals] == [
        ("g1", StepOutcome.FAILED)
    ]
    assert verdict.status == "partial"


def test_a_message_that_asked_for_more_than_its_goals_is_not_complete() -> None:
    run = PlanRun(make_plan(is_cut=True))
    run.finish(READ, StepOutcome.DONE, "art_1")
    run.finish(TO_OFFICER, StepOutcome.HANDED_OVER)
    assert run.verdict().open_goals == ()
    assert run.verdict().status == "partial"


def test_done_without_a_result_is_a_failure() -> None:
    run = PlanRun(make_plan())
    run.finish(READ, StepOutcome.DONE)
    assert run.verdict().goals[0].open_because is StepOutcome.FAILED


def test_a_later_success_does_not_hide_a_failed_call() -> None:
    run = PlanRun(make_plan())
    run.finish(READ, StepOutcome.DONE, "art_1")
    run.finish(READ, StepOutcome.OVER_BUDGET)
    run.finish(READ, StepOutcome.DONE, "art_2")
    assert run.verdict().goals[0].open_because is StepOutcome.OVER_BUDGET
    assert run.artifact_ids("s1") == ("art_1", "art_2")


def test_an_answer_without_evidence_leaves_its_goal_open() -> None:
    run = PlanRun(make_plan(goals=(BALANCE,), steps=(READ,)))
    run.finish(READ, StepOutcome.DONE, "art_1")
    run.found_no_evidence("g1")
    assert run.verdict().status == "nothing"


def test_an_optional_step_may_stay_out_but_not_fail() -> None:
    facts = READ.model_copy(
        update={"step_id": "s2", "tool": "tax-facts.list_tax_facts", "is_optional": True}
    )
    run = PlanRun(make_plan(goals=(BALANCE,), steps=(READ, facts)))
    run.finish(READ, StepOutcome.DONE, "art_1")
    assert run.verdict().status == "complete"
    run.finish(facts, StepOutcome.FAILED)
    assert run.verdict().status == "nothing"


def test_a_call_outside_the_plan_is_refused() -> None:
    run = PlanRun(make_plan())
    assert run.claim_call({"g1"}, "ledger.get_balance") == READ
    with pytest.raises(UnplannedCallError):
        run.claim_call({"g1"}, "ledger.get_balance")
    with pytest.raises(UnplannedCallError):
        run.claim_call({"g1"}, "tcc.get_tcc_status")
    with pytest.raises(UnplannedCallError):
        run.claim_call({"g2"}, "ledger.get_balance")


def test_the_digest_does_not_depend_on_the_order_of_keys() -> None:
    goals = (BALANCE, PERSON, PERSON.model_copy(update={"goal_id": "g3"}))
    refused = {"g2": Refusal.ONE_ANSWER_ONLY, "g3": Refusal.OUT_OF_SCOPE}
    plans = [
        make_plan(goals=goals, steps=(READ,), refused=dict(order))
        for order in (refused.items(), reversed(refused.items()))
    ]
    assert plans[0].digest == plans[1].digest


def test_the_digest_names_this_plan_only() -> None:
    assert make_plan().digest == make_plan().digest
    assert make_plan().digest != make_plan().model_copy(update={"plan_id": "pln_2"}).digest


@pytest.mark.parametrize(
    ("code", "outcome"),
    [
        (McpErrorCode.RATE_LIMITED, StepOutcome.OVER_BUDGET),
        (McpErrorCode.NOT_AUTHORIZED, StepOutcome.NOT_ALLOWED),
        (McpErrorCode.STEP_UP_REQUIRED, StepOutcome.NOT_ALLOWED),
        (McpErrorCode.NOT_FOUND, StepOutcome.NO_EVIDENCE),
        (McpErrorCode.UPSTREAM_UNAVAILABLE, StepOutcome.FAILED),
    ],
)
def test_an_error_of_a_tool_is_an_outcome(code: McpErrorCode, outcome: StepOutcome) -> None:
    assert outcome_of(SSRAError(code, "x")) is outcome


@given(st.lists(st.sampled_from(StepOutcome), min_size=2, max_size=2))
def test_only_reached_goals_make_a_turn_complete(ends: list[StepOutcome]) -> None:
    run = PlanRun(make_plan())
    for step, end in zip((READ, TO_OFFICER), ends, strict=True):
        run.finish(step, end, "art_1" if end is StepOutcome.DONE else None)
    is_reached = [end in {StepOutcome.DONE, StepOutcome.HANDED_OVER} for end in ends]
    expected = "complete" if all(is_reached) else "partial" if any(is_reached) else "nothing"
    assert run.verdict().status == expected
