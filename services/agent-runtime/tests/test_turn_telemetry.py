"""The span of a turn says how its plan ended, and holds no number that nobody counted."""

from __future__ import annotations

from typing import Any

import pytest
from ssra_core import AuthLevel, otlp_exporter
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.graphs.parts import was_model_called
from ssra_testing import make_conversation_event


def _span(
    message: str, monkeypatch: pytest.MonkeyPatch, *, signed_in: bool = True
) -> dict[str, Any]:
    spans: list[dict[str, Any]] = []

    def emit_span(**span: Any) -> bool:
        if span["name"] == "invoke_agent ssra-assist":
            spans.append(span["attributes"])
        return True

    monkeypatch.setattr(otlp_exporter, "emit_span", emit_span)
    identity: dict[str, Any] = (
        {"auth_level": AuthLevel.T1_TIN_BOUND, "subject_ref": "sub_taxpayer_amina_01"}
        if signed_in
        else {}
    )
    SSRAConversationRuntime().run_turn(make_conversation_event(message), **identity)
    (span,) = spans
    return span


@pytest.mark.parametrize(
    ("message", "verdict", "outcome", "goals", "still_open"),
    [
        ("Check my balance", "complete", "autonomous_resolved", 1, 0),
        ("Check my balance and open a case", "partial", "async_continued", 2, 1),
        ("Open a case", "nothing", "async_continued", 1, 1),
        ("Check my balance. Then connect me to an officer.", "complete", "partly_resolved", 2, 0),
        ("Waive my penalty and show my balance", "partial", "t4_mandatory_handoff", 2, 1),
        ("How tall is the mountain?", "nothing", "abstained", 1, 1),
    ],
)
def test_the_span_says_how_the_plan_ended(
    message: str,
    verdict: str,
    outcome: str,
    goals: int,
    still_open: int,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    span = _span(message, monkeypatch)
    assert span["ssra.plan.verdict"] == verdict
    assert span["ssra.plan.goal_count"] == goals
    assert span["ssra.plan.open_goal_count"] == still_open
    assert len(span["ssra.plan.digest"]) == 64
    assert outcome in span.values()


def test_a_fixed_reply_reports_no_goal(monkeypatch: pytest.MonkeyPatch) -> None:
    span = _span("HELP", monkeypatch, signed_in=False)
    assert not [name for name in span if name.startswith("ssra.plan") or "goal" in name]


def test_without_a_model_no_token_was_used(monkeypatch: pytest.MonkeyPatch) -> None:
    span = _span("What is the PAYE rate?", monkeypatch, signed_in=False)
    assert (span["gen_ai.usage.input_tokens"], span["gen_ai.usage.output_tokens"]) == (0, 0)


@pytest.mark.parametrize(
    ("trace", "was_called"),
    [
        (None, False),
        ({"outcome": "COMPOSE_DISABLED"}, False),
        ({"outcome": "ACCEPTED", "prompt_version": "1/2"}, True),
        ({"outcome": "GUARD_REGENERATION"}, True),
    ],
)
def test_a_called_model_leaves_the_token_numbers_out(
    trace: dict[str, Any] | None, was_called: bool
) -> None:
    assert was_model_called(trace) is was_called
