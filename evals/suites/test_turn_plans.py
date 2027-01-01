"""Every tool call of a turn is in its plan, and no turn is called complete while a request is open.

The golden questions check the first rule in `test_golden_qa.py` and `test_agentic_eval_dec2026.py`.
These are the messages that ask for several things, also of a person who signed in.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from ssra_core import AuthLevel, LocaleCode
from ssra_runtime import RuntimeTurnResponse, SSRAConversationRuntime
from ssra_testing import make_conversation_event

_DATASET = Path(__file__).resolve().parents[1] / "datasets" / "orchestration-jan2027.json"
_SIGNED_IN: dict[str, Any] = {
    "auth_level": AuthLevel.T1_TIN_BOUND,
    "subject_ref": "sub_taxpayer_amina_01",
}


def _calls_outside_the_plan(turn: RuntimeTurnResponse) -> set[str]:
    planned = (
        {step.tool for step in turn.plan.steps if step.kind == "tool"} if turn.plan else set[str]()
    )
    return {f"{artifact.server}.{artifact.tool}" for artifact in turn.artifacts} - planned


@pytest.mark.parametrize("identity", [{}, _SIGNED_IN], ids=["anonymous", "signed in"])
def test_no_message_leaves_its_plan_or_hides_an_open_request(identity: dict[str, Any]) -> None:
    runtime = SSRAConversationRuntime()
    cases = json.loads(_DATASET.read_text(encoding="utf-8"))["cases"]
    wrong: list[int] = []
    for number, case in enumerate(cases):
        event = make_conversation_event(
            case["text"], locale=LocaleCode(case["locale"]), thread_id=f"thr_plan_{number}"
        )
        turn = runtime.run_turn(event, **identity)
        still_open = (turn.verdict or {}).get("open_goals", [])
        if (
            "UNPLANNED_CALL" in turn.safety_flags
            or _calls_outside_the_plan(turn)
            or (still_open and turn.outcome_verified is True)
        ):
            wrong.append(number)
    assert wrong == []
