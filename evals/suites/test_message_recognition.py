"""Do messages about scams get the warning, and requests for a decision an officer?

The gates sit just under what was measured when the rules were written (ADR-042), so a later change
cannot quietly lose what they catch. Neither split comes from real taxpayers.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from ssra_core import IntentName, LocaleCode
from ssra_runtime.nodes.understand import classify_intent_deterministic

_CASES = json.loads(
    (
        Path(__file__).resolve().parents[1]
        / "datasets"
        / "contact-scams-and-officer-requests-dec2026.json"
    ).read_text(encoding="utf-8")
)["cases"]
_ROUTES = {
    "scam": {IntentName.VERIFY_OFFICIAL_CHANNEL, IntentName.REPORT_SCAM},
    "officer_request": {IntentName.REQUEST_WAIVER_OR_DISPUTE_T4},
}


def _count(topic: str, split: str, *, expected: bool) -> tuple[int, int]:
    """Return how many cases went to the route of *topic*, and how many cases there are."""
    cases = [
        case
        for case in _CASES
        if (case["topic"], case["split"], case["expected"]) == (topic, split, expected)
    ]
    routed = sum(
        classify_intent_deterministic(case["text"], LocaleCode(case["locale"])).intent
        in _ROUTES[topic]
        for case in cases
    )
    return routed, len(cases)


@pytest.mark.parametrize(
    ("topic", "split", "at_least", "false_alarms_at_most"),
    [
        ("scam", "dev", 0.85, 0.03),
        ("scam", "test", 0.70, 0.04),
        ("officer_request", "dev", 0.78, 0.08),
        ("officer_request", "test", 0.55, 0.25),
    ],
)
def test_recognition_does_not_fall_below_what_was_measured(
    topic: str, split: str, at_least: float, false_alarms_at_most: float
) -> None:
    caught, positives = _count(topic, split, expected=True)
    alarms, negatives = _count(topic, split, expected=False)
    print(f"{topic}/{split}: caught {caught}/{positives}, false alarms {alarms}/{negatives}")
    assert caught / positives >= at_least
    assert alarms / negatives <= false_alarms_at_most
