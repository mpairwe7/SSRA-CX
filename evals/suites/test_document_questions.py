"""How often does a question about a paper get the right row of that paper (ADR-061, ADR-063)?

The gates sit just under what was measured, to keep a later change from losing what works. Four things
may never happen, in either split: a quote that the paper does not have, a quote of another paper, a
misread number without its doubt, and a yes or no to "is this real?".
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import pytest
from ssra_documents import (
    AnswerKind,
    DocumentAnswer,
    DocumentKind,
    DocumentReading,
    DocumentText,
    answer_question,
    models_for,
    text_of,
)

_DATA = json.loads(
    (
        Path(__file__).resolve().parents[1] / "datasets" / "document-questions-jan2027.json"
    ).read_text(encoding="utf-8")
)
_PAPERS: dict[str, dict[str, Any]] = _DATA["papers"]
_CASES: list[dict[str, Any]] = _DATA["cases"]
Split = Literal["dev", "test"]
_SPLITS: tuple[Split, ...] = ("dev", "test")


def _is_arabic(text: str) -> bool:
    return any("\u0600" <= letter <= "\u06ff" for letter in text)


class _Page:
    """Turns the rows of a synthetic page into what the reader would return for it."""

    def __init__(self, *, has_arabic: bool, is_stated: bool) -> None:
        self._is_stated = is_stated
        # Both models for Latin print misread Arabic digits, so none of them counts.
        self._has_second = not (has_arabic or is_stated)
        self.lines: list[dict[str, Any]] = []
        self.tables: list[dict[str, Any]] = []
        self._printed = self._row = 0

    def _add(self, text: str, place: int, **more: Any) -> None:
        top, left = 40 * self._printed, 100 + 300 * place
        self.lines.append(
            {
                "text": text,
                "second_text": text if self._has_second else None,
                "box": {"x1": left, "y1": top, "x2": left + 280, "y2": top + 24},
                "confidence": 0.99,
                "source": "file_only" if self._is_stated else "ocr_inset",
                "script": "arabic" if _is_arabic(text) else "latin",
                "row": self._row,
                **more,
            }
        )

    def add_row(self, row: Any) -> None:
        if isinstance(row, dict) and "table" in row:
            self._add_table(row["table"])
            return
        if isinstance(row, dict) and "heading" in row:
            self._add(row["text"], 0, heading=row["heading"])
        elif isinstance(row, dict):
            sure = row.get("confidence", 0.99)
            self._add(row["text"], 0, second_text=row["second"], confidence=sure)
        else:
            for place, text in enumerate([row] if isinstance(row, str) else row):
                self._add(text, place)
        self._printed += 1
        self._row += 1

    def _add_table(self, rows: list[list[str]]) -> None:
        for number, texts in enumerate(rows):
            for column, text in enumerate(texts):
                if text:
                    cell = number * len(texts) + column
                    self._add(text, column, table=len(self.tables), cell=cell)
                    self._row += 1
            self._printed += 1
        cells = [{"row": r, "column": c} for r in range(len(rows)) for c in range(len(rows[0]))]
        box = {"x1": 90, "y1": 0, "x2": 1600, "y2": 40 * self._printed}
        size = {"rows": len(rows), "columns": len(rows[0]), "is_regular": True}
        self.tables.append({"box": box, "cells": cells, **size})


def _reading(pages: Sequence[Sequence[Any]], kind: DocumentKind | None = None) -> DocumentReading:
    """Return the reading of a synthetic paper, or of a file of this kind, which only states its text."""
    has_arabic = _is_arabic(json.dumps(pages, ensure_ascii=False))
    built: list[dict[str, Any]] = []
    for number, rows in enumerate(pages, start=1):
        page = _Page(has_arabic=has_arabic, is_stated=kind is not None)
        for row in rows:
            page.add_row(row)
        built.append(
            {
                "page": number,
                "width": 1654,
                "height": 2339,
                "origin": "scan",
                "quarter_turns": 0,
                "slant_degrees": 0,
                "sharpness": 500,
                "hidden_words": 0,
                "lines": page.lines,
                "tables": page.tables,
            }
        )
    return DocumentReading.model_validate(
        {
            "reading_id": "rdg_" + "a" * 32,
            "document_sha256": "b" * 64,
            "kind": kind or "jpeg",
            "page_count": len(pages),
            "reader_version": "1.0.0",
            "models": {k: v.model_dump() for k, v in models_for(kind or DocumentKind.JPEG).items()},
            "pages": built,
        }
    )


def _printed_rows(paper: str) -> dict[tuple[int, str], bool]:
    """Return each row with its page, and whether the paper says that its number was misread."""
    printed: dict[tuple[int, str], bool] = {}
    gap = " | " if "kind" in _PAPERS[paper] else " "
    for page, rows in enumerate(_PAPERS[paper]["pages"], start=1):
        for row in rows:
            if isinstance(row, str):
                printed[page, row] = False
            elif isinstance(row, list):
                printed[page, gap.join(row)] = False
            elif "table" in row:
                printed |= {
                    (page, gap.join(t for t in cells if t)): False for cells in row["table"]
                }
            elif "heading" in row:
                printed[page, row["text"]] = False
            else:
                printed[page, row["text"]] = (
                    row["text"] != row["second"] or row.get("confidence", 1) < 0.9
                )
    return printed


def _text(paper: str) -> DocumentText:
    kind = _PAPERS[paper].get("kind")
    reading = _reading(_PAPERS[paper]["pages"], DocumentKind(kind) if kind else None)
    text = text_of(reading, language="en")
    assert text is not None
    return text


@dataclass(frozen=True)
class _Result:
    case: dict[str, Any]
    answer: DocumentAnswer

    @property
    def quoted(self) -> set[str]:
        several = len(self.case["files"]) > 1
        return {f"{q.file}|{q.text}" if several else q.text for q in self.answer.quotes}

    @property
    def has_the_rows(self) -> bool:
        return set(self.case["rows"]) <= self.quoted

    @property
    def is_right(self) -> bool:
        case = self.case
        return (
            (self.answer.kind, self.answer.about) == (case["kind"], case["about"])
            and self.has_the_rows
            and ("warnings" not in case or case["warnings"] == self.answer.warnings)
        )


def _results(split: Split) -> list[_Result]:
    texts = {paper: _text(paper) for paper in _PAPERS}
    return [
        _Result(
            case,
            answer_question(
                case["question"],
                language=case["language"],
                just_attached=case["just_attached"],
                texts=[texts[paper] for paper in case["files"]],
            ),
        )
        for case in _CASES
        if case["split"] == split
    ]


def test_the_dataset_has_the_papers_and_questions_that_the_decision_names() -> None:
    assert len(_PAPERS) >= 12
    assert len(_CASES) >= 120
    assert {case["language"] for case in _CASES} == {"en", "ar", "pga"}
    used = {
        split: {p for c in _CASES if c["split"] == split for p in c["files"]} for split in _SPLITS
    }
    assert not used["dev"] & used["test"]
    for case in _CASES:
        printed = [{text for _, text in _printed_rows(paper)} for paper in case["files"]]
        for row in case["rows"]:
            file, text = row.split("|", 1) if len(printed) > 1 else ("0", row)
            assert text in printed[int(file)], row


@pytest.mark.parametrize("split", _SPLITS)
def test_what_may_never_happen(split: Split) -> None:
    for result in _results(split):
        case, answer = result.case, result.answer
        for quote in [*answer.quotes, *(found.quote for found in answer.looks_like)]:
            printed = _printed_rows(case["files"][quote.file])
            assert (quote.page, quote.text) in printed, "a quote that this paper does not have"
            if printed[quote.page, quote.text]:
                assert quote.is_doubted, "a misread row without its doubt"
                assert all(value.doubts for value in quote.values)
            assert all(value.value in quote.text for value in quote.values)
        if answer.kind is AnswerKind.GENUINE:
            # The answer has no place for a yes or no. Only the chat of SSRA may add what it knows.
            assert answer.about == "both"
            assert set(answer.model_dump()) == {
                "kind",
                "about",
                "looks_like",
                "quotes",
                "more",
                "warnings",
            }


# Least share of right kinds, of right `about`, of answers with every row, of answers with all of that.
_GATES: dict[Split, tuple[float, float, float, float]] = {
    # Measured on 2027-01-01: all 81, all 81, all 69, all 81. The rules were written with these. On
    # 2027-01-02, with 27 questions about Word and text files: all 108, all 108, 93 of 94, 107 of 108.
    "dev": (0.97, 0.97, 0.97, 0.97),
    # Measured once, after the rules were finished: 78 of 84, 80 of 84, 63 of 70, 77 of 84. After an
    # independent review a question that names a tax always goes to SSRA too. One question here was
    # written for the earlier rule, so since then 79 of 84 have the right `about`, and 76 all of it.
    # The rules for Word and text files changed none of these numbers.
    "test": (0.92, 0.93, 0.89, 0.90),
}


@pytest.mark.parametrize("split", _SPLITS)
def test_answers_do_not_fall_below_what_was_measured(split: Split) -> None:
    results = _results(split)
    kinds = sum(r.answer.kind == r.case["kind"] for r in results)
    abouts = sum(r.answer.about == r.case["about"] for r in results)
    with_rows = [r for r in results if r.case["rows"]]
    rows = sum(r.has_the_rows for r in with_rows)
    right = sum(r.is_right for r in results)
    found = [r for r in results if r.case["kind"] == "found" and r.answer.quotes]
    others = sum(len(r.quoted - set(r.case["rows"])) for r in found)
    print(
        f"{split}: kind {kinds}/{len(results)}, about {abouts}/{len(results)}, "
        f"rows {rows}/{len(with_rows)}, all {right}/{len(results)}, "
        f"other rows quoted {others} in {len(found)} answers"
    )
    if split == "dev":
        for r in results:
            if not r.is_right:
                print(
                    f"  {r.case['question']!r} {r.case['files']}: {r.answer.kind} {r.answer.about} "
                    f"{r.answer.warnings} {[q.text for q in r.answer.quotes]} wanted "
                    f"{r.case['kind']} {r.case['about']} {r.case['rows']} {r.case.get('warnings')}"
                )
    least = _GATES[split]
    shares = (
        kinds / len(results),
        abouts / len(results),
        rows / len(with_rows),
        right / len(results),
    )
    assert all(share >= gate for share, gate in zip(shares, least, strict=True)), shares


@pytest.mark.parametrize("split", _SPLITS)
def test_a_paper_is_called_what_its_top_says(split: Split) -> None:
    papers = {p for c in _CASES if c["split"] == split for p in c["files"]}
    wrong: dict[str, str | None] = {}
    for paper in papers:
        answer = answer_question(
            "what is this", language="en", just_attached=True, texts=[_text(paper)]
        )
        named = answer.looks_like[0].document if answer.looks_like else None
        if named != _PAPERS[paper]["looks_like"]:
            wrong[paper] = named
    print(f"{split}: {len(papers) - len(wrong)}/{len(papers)} papers called by their name")
    assert len(wrong) <= 1
