"""The envelope tells an officer what was asked and how far it got, without the taxpayer's reference."""

from __future__ import annotations

from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from ssra_core import AuthLevel, HandoffEnvelope, IntentName, RiskTier
from ssra_runtime.graphs.handoff import complete_envelope, execute_handoff_subgraph
from ssra_runtime.plan import Goal, HandoffStep, Plan, PlanRun, Refusal, StepOutcome, ToolStep
from ssra_runtime.schemas import ToolArtifact

READ = ToolStep(step_id="s1", goal_id="g1", tool="ledger.get_balance", tier=RiskTier.T1)
TO_OFFICER = HandoffStep(step_id="s2", goal_id="g2", reason="USER_REQUEST")
PLAN = Plan(
    plan_id="pln_1",
    policy_version="p1",
    goals=(
        Goal(goal_id="g1", intent=IntentName.GET_BALANCE, tier=RiskTier.T1),
        Goal(goal_id="g2", intent=IntentName.HUMAN_HANDOFF, tier=RiskTier.T0),
        Goal(goal_id="g3", intent=IntentName.BOOK_APPOINTMENT, tier=RiskTier.T2),
    ),
    steps=(READ, TO_OFFICER),
    refused={"g3": Refusal.ONE_WRITE_ONLY},
)


def balance(**content: Any) -> ToolArtifact:
    return ToolArtifact(
        id="art_1",
        server="ledger",
        tool="get_balance",
        tier=RiskTier.T1,
        structured_content=content,
        provenance={},
        data_classification="CONFIDENTIAL",
    )


def hand_over(**changes: Any) -> HandoffEnvelope:
    state: Any = {
        "thread_id": "thr_1",
        "policy_decision": "HANDOFF",
        "auth_level": AuthLevel.T1_TIN_BOUND,
        "subject_ref": "sub_taxpayer_amina_01",
        **changes,
    }
    return execute_handoff_subgraph(state)["handoff_envelope"]


def states(envelope: HandoffEnvelope) -> list[tuple[str, str, str, str | None]]:
    return [(g.goal_id, g.intent.value, g.state, g.reason) for g in envelope.goals]


@pytest.mark.parametrize(
    ("subject_ref", "masked"),
    [("sub_taxpayer_amina_01", "••••"), ("sub_1002001234", "••••1234"), (None, None)],
)
def test_the_reference_is_masked(subject_ref: str | None, masked: str | None) -> None:
    assert hand_over(subject_ref=subject_ref).subject_ref_masked == masked


def test_a_handoff_without_a_plan_names_no_goal() -> None:
    envelope = hand_over(artifacts=[balance()])
    assert envelope.envelope_version == "3.0"
    assert envelope.plan_digest is None
    assert envelope.goals == []
    assert envelope.evidence_ids == ["art_1"]
    assert envelope.limits_reached is False


def test_a_faulty_result_is_not_called_reached() -> None:
    run = PlanRun(PLAN)
    run.finish(READ, StepOutcome.DONE, "art_1")
    run.found_a_fault("g1")
    envelope = complete_envelope(
        hand_over(plan_run=run), run, [balance()], run.verdict(["QUIET_FAULT_DETECTED:x"])
    )
    assert states(envelope)[0] == ("g1", "get_balance", "open", "failed")


def test_the_completed_envelope_says_what_the_other_parts_did() -> None:
    run = PlanRun(PLAN)
    early = hand_over(plan_run=run)
    assert early.plan_digest == PLAN.digest
    assert states(early) == [
        ("g1", "get_balance", "open", "not_run"),
        ("g2", "human_handoff", "open", "not_run"),
        ("g3", "book_appointment", "open", "one_write_only"),
    ]

    run.finish(TO_OFFICER, StepOutcome.HANDED_OVER)
    run.finish(READ, StepOutcome.DONE, "art_1")
    complete = complete_envelope(early, run, [balance()])
    assert states(complete) == [
        ("g1", "get_balance", "reached", None),
        ("g2", "human_handoff", "reached", None),
        ("g3", "book_appointment", "open", "one_write_only"),
    ]
    assert complete.evidence_ids == ["art_1"]
    assert complete.verified_tool_artifacts == [
        {"id": "art_1", "server": "ledger", "tool": "get_balance"}
    ]
    assert complete.limits_reached is False
    assert complete.ticket == early.ticket


def test_an_officer_sees_that_a_limit_ended_the_turn() -> None:
    run = PlanRun(PLAN)
    run.finish(READ, StepOutcome.OVER_BUDGET)
    envelope = complete_envelope(hand_over(), run, [])
    assert envelope.limits_reached is True
    assert states(envelope)[0] == ("g1", "get_balance", "open", "over_budget")


@given(
    word=st.text("qxzj", min_size=6) | st.text("ضظغ", min_size=4),
    subject_ref=st.from_regex(r"sub_[a-z]{4}_[0-9]{10}", fullmatch=True),
    amount=st.integers(10**11, 10**12),
)
def test_the_envelope_quotes_nobody(word: str, subject_ref: str, amount: int) -> None:
    run = PlanRun(PLAN)
    run.finish(READ, StepOutcome.DONE, "art_1")
    envelope = hand_over(
        subject_ref=subject_ref,
        raw_user_text=word,
        redacted_user_text=word,
        slots={"gross": amount, "note": word},
        artifacts=[balance(total_outstanding_ssp=str(amount), note=word)],
        plan_run=run,
    )
    written = envelope.model_dump_json()
    assert HandoffEnvelope.model_validate_json(written) == envelope
    assert word not in written
    assert subject_ref not in written
    assert str(amount) not in written
