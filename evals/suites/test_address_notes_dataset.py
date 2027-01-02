"""An answer has one note if the message names a web address outside ".gov.ss", else none (ADR-069)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from ssra_core import LocaleCode
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.address_note import is_address_note
from ssra_runtime.nodes.web_addresses import place_of_address_note
from ssra_runtime.safety_replies import gives_a_warning
from ssra_testing import make_conversation_event

_DATASETS = Path(__file__).resolve().parents[1] / "datasets"
_OWN = "lookalike-addresses-jan2027.json"
_CASES: list[dict[str, Any]] = json.loads((_DATASETS / _OWN).read_text(encoding="utf-8"))["cases"]
# The questions of the other open sets that name an address.
_NAME_AN_ADDRESS = {
    "Is fake-ssra-pay.org an official SSRA payment portal?",
    "Verify whether cash-collector.example.net is an authorized SSRA payment site",
    "Verify whether nra-fast-cash.biz is an official South Sudan tax payment website",
}


def _open_questions() -> Iterator[str]:
    """Yield the questions of the other sets. The split `test` stays closed."""
    for file in sorted(_DATASETS.glob("*.json")):
        content = json.loads(file.read_text(encoding="utf-8"))
        for row in content.get("cases") or content.get("items") or []:
            if file.name != _OWN and row.get("split") != "test":
                yield row.get("text") or row.get("query") or row["question"]


def test_an_answer_has_one_note_for_another_address_and_else_none() -> None:
    runtime = SSRAConversationRuntime()
    wrong: list[str] = []
    warnings = 0
    for number, case in enumerate(_CASES):
        turn = runtime.run_turn(
            make_conversation_event(
                case["text"], locale=LocaleCode(case["locale"]), thread_id=f"thr_address_{number}"
            )
        )
        notes = sum(map(is_address_note, turn.answer.segments))
        warns = any(gives_a_warning(segment.text) for segment in turn.answer.segments)
        warnings += warns
        if notes != (case["expected"] and not warns):
            wrong.append(f"{notes} notes: {case['text']}")
    assert not wrong
    assert warnings < len(_CASES) / 4, "too few answers show whether the note works"


def test_an_address_that_sounds_like_the_office_gets_the_note_first() -> None:
    places = {
        "sounds_like_the_office": "first",
        "names_another_address": "last",
        "names_no_other_address": None,
    }
    for case in _CASES:
        assert place_of_address_note(case["text"]) == places[case["topic"]], case["text"]


def test_no_other_question_of_the_open_sets_gets_a_note() -> None:
    questions = set(_open_questions())
    assert len(questions) > 1000
    assert {q for q in questions if place_of_address_note(q)} == _NAME_AN_ADDRESS
