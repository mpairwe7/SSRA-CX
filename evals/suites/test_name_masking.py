"""How many personal names are masked before a message is logged or leaves the runtime?

Masking works on words that introduce a name, so many names stay readable (ADR-043). The gates sit
just under what was measured, to keep a later change from losing what is caught.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from ssra_security import redact_for_logs_and_models

_CASES = json.loads(
    (Path(__file__).resolve().parents[1] / "datasets" / "introduced-names-dec2026.json").read_text(
        encoding="utf-8"
    )
)["cases"]


def _is_name_gone(name: str, masked: str) -> bool:
    # Arabic joins "and", "for" and "with" to the name.
    return not any(
        re.search(rf"(?<!\w)[وفلبك]?{re.escape(word)}(?!\w)", masked) for word in name.split()
    )


def test_a_name_that_follows_a_joined_and_is_not_gone() -> None:
    assert not _is_name_gone("عائشة", "نحن شركاء، [REDACTED_NAME] وعائشة")
    assert _is_name_gone("عائشة", "نحن شركاء، [REDACTED_NAME]")


@pytest.mark.parametrize(
    ("split", "masked_at_least", "wrongly_masked_at_most"),
    [("dev", 0.90, 0.03), ("test", 0.45, 0.10)],
)
def test_masking_does_not_fall_below_what_was_measured(
    split: str, masked_at_least: float, wrongly_masked_at_most: float
) -> None:
    named = [case for case in _CASES if case["split"] == split and case["names"]]
    others = [case for case in _CASES if case["split"] == split and not case["names"]]
    masked = sum(
        all(_is_name_gone(name, redact_for_logs_and_models(case["text"])) for name in case["names"])
        for case in named
    )
    wrongly_masked = sum(
        "[REDACTED_NAME]" in redact_for_logs_and_models(case["text"]) for case in others
    )
    print(f"{split}: masked {masked}/{len(named)}, wrongly {wrongly_masked}/{len(others)}")
    assert masked / len(named) >= masked_at_least
    assert wrongly_masked / len(others) <= wrongly_masked_at_most
