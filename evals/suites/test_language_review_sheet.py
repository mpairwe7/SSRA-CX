"""The sheet for native speakers (OQ-008) holds the texts that people read, sorted by language."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))

from build_language_review_sheet import (  # pyright: ignore[reportMissingImports]
    LANGUAGES,
    review_rows,
)
from ssra_core import LocaleCode
from ssra_runtime import safety_replies
from ssra_runtime.safety_replies import SafetyReply, safety_reply

TOOL = Path(__file__).resolve().parents[2] / "tools" / "build_language_review_sheet.py"


def test_every_safety_reply_is_listed_with_its_english_in_both_languages() -> None:
    rows = [row for row in review_rows() if row.kind == "safety reply"]
    assert len(rows) == 2 * len(SafetyReply)
    assert all(row.english for row in rows)
    arabic = {row.text for row in rows if row.language == "Arabic"}
    assert arabic == {safety_reply(reply, LocaleCode.AR) for reply in SafetyReply}


def test_every_translated_safety_reply_is_in_the_sheet() -> None:
    written = {
        (language, text)
        for texts in safety_replies._REPLIES.values()  # pyright: ignore[reportPrivateUsage]
        for locale, language in LANGUAGES.items()
        if (text := texts.get(locale))
    }
    assert {language for language, _ in written} == {"Arabic", "Juba Arabic"}
    assert written <= {(row.language, row.text) for row in review_rows()}


def test_sentences_written_in_code_are_listed_under_their_language() -> None:
    rows = [row for row in review_rows() if row.kind == "answer text"]
    juba = " ".join(row.text for row in rows if row.language == "Juba Arabic")
    arabic = " ".join(row.text for row in rows if row.language == "Arabic")
    assert "Salam, ana muwazaf min SSRA" in juba
    assert "Anina fahim mawdu taki" in juba
    assert "Anina fahim mawdu taki" not in arabic
    assert "before income" not in arabic  # a word list of the message reader


def test_the_web_page_and_the_tax_terms_are_listed() -> None:
    kinds = {(row.language, row.kind) for row in review_rows() if row.text and row.english}
    for language in ("Arabic", "Juba Arabic"):
        assert {(language, "web page"), (language, "tax term")} <= kinds


def test_the_sheet_does_not_depend_on_the_language_of_the_computer(tmp_path: Path) -> None:
    sheet = tmp_path / "sheet.csv"
    subprocess.run(  # noqa: S603
        [sys.executable, str(TOOL), str(sheet)],
        env={**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"},
        check=True,
    )
    assert "Anina fahim mawdu taki" in sheet.read_text(encoding="utf-8")
