"""Is a request for a person understood, and is every request of one message found?

A request that nobody made is worse than one that is missed, so the gates on the development split
allow none. The gates on the test split sit just under what was measured on it. The
same author wrote both splits, and neither comes from real taxpayers.
"""

from __future__ import annotations

import json
from collections import Counter
from functools import cache
from pathlib import Path
from typing import Any

import pytest
from ssra_core import IntentName, LocaleCode
from ssra_runtime.nodes.goals import find_goals
from ssra_runtime.nodes.understand import understand_node

_DATASETS = Path(__file__).resolve().parents[1] / "datasets"
_PERSON = IntentName.HUMAN_HANDOFF.value


def _load(name: str, key: str) -> list[dict[str, Any]]:
    return json.loads((_DATASETS / f"{name}.json").read_text(encoding="utf-8"))[key]


def _found(text: str, locale: str) -> list[str]:
    spoken = LocaleCode(locale)
    primary = understand_node({"raw_user_text": text, "locale": spoken})["intent"]
    return [goal.intent.intent.value for goal in find_goals(text, primary, locale=spoken).goals]


@cache
def _results(split: str) -> list[tuple[list[str], list[str]]]:
    """Return the expected and the found intents of each message."""
    return [
        (case["intents"], _found(case["text"], case["locale"]))
        for case in _load("orchestration-jan2027", "cases")
        if case["split"] == split
    ]


@pytest.mark.parametrize(
    ("split", "at_least", "false_requests_at_most"), [("dev", 1.0, 0), ("test", 0.95, 0)]
)
def test_a_request_for_a_person_is_recognised(
    split: str, at_least: float, false_requests_at_most: int
) -> None:
    asked = [found for expected, found in _results(split) if _PERSON in expected]
    others = [found for expected, found in _results(split) if _PERSON not in expected]
    recognised = sum(_PERSON in found for found in asked)
    false_requests = sum(_PERSON in found for found in others)
    print(
        f"person/{split}: recognised {recognised}/{len(asked)}, false {false_requests}/{len(others)}"
    )
    assert recognised / len(asked) >= at_least
    assert false_requests <= false_requests_at_most


@pytest.mark.parametrize(
    ("split", "at_least", "false_goals_at_most"), [("dev", 1.0, 0), ("test", 0.95, 1)]
)
def test_every_request_of_a_message_is_found(
    split: str, at_least: float, false_goals_at_most: int
) -> None:
    several = [(Counter(e), Counter(f)) for e, f in _results(split) if len(e) > 1]
    goals = sum(expected.total() for expected, _ in several)
    found_goals = sum((expected & found).total() for expected, found in several)
    # Also a false first goal counts, because the other goals then stand beside it.
    false_goals = sum(
        (Counter(found) - Counter(expected)).total()
        for expected, found in _results(split)
        if len(found) > 1
    )
    print(f"goals/{split}: found {found_goals}/{goals}, false goals beside others {false_goals}")
    assert found_goals / goals >= at_least
    assert false_goals <= false_goals_at_most


@pytest.mark.parametrize(
    "dataset", ["golden-qa-phase1", "golden-qa-diverse-dec2026", "golden-qa-seed"]
)
def test_a_golden_question_has_no_second_goal(dataset: str) -> None:
    several = [
        item["query"]
        for item in _load(dataset, "items")
        if len(_found(item["query"], item["locale"])) > 1
    ]
    assert several == []
