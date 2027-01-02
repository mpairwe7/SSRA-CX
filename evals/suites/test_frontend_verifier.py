"""The check of the web page finds the recogniser of the browser under each of its names (ADR-0068)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from verify_frontend_budgets_and_a11y import (  # pyright: ignore[reportMissingImports]
    names_browser_recogniser,
)


@pytest.mark.parametrize(
    "code",
    [
        "new SpeechRecognition()",
        "window.SpeechRecognition",
        'window["SpeechRecognition"]',
        "const { SpeechRecognition: Recogniser } = window;",
        "new webkitSpeechRecognition()",
        "window.webkitSpeechRecognition",
    ],
)
def test_the_recogniser_of_the_browser_is_found(code: str) -> None:
    assert names_browser_recogniser(f"const rec = 1;\n{code}\n")


@pytest.mark.parametrize("code", ["stopActiveSpeechRecognition();", "Speech recognition is busy."])
def test_names_of_the_page_itself_are_allowed(code: str) -> None:
    assert not names_browser_recogniser(code)
