"""Drafts for the knowledge base keep the way back to the page."""

from __future__ import annotations

from typing import Any

import pytest
from ssra_documents import Doubt, draft_as_markdown, make_draft
from test_fields import reading

GRID = {
    "box": {"x1": 0, "y1": 0, "x2": 500, "y2": 100},
    "rows": 2,
    "columns": 2,
    "is_regular": True,
    "cells": [{"row": r, "column": c} for r in range(2) for c in range(2)],
}


def cell(text: str, number: int, **more: Any) -> dict[str, Any]:
    return {"text": text, "table": 0, "cell": number, "row": number, **more}


def test_table_rows_keep_their_columns_when_a_cell_is_empty() -> None:
    read = reading(cell("Item", 0), cell("Rate", 1), cell("18%", 3), tables=[GRID])
    draft = make_draft([read], title="Act")
    assert [(p.table_row, p.text) for p in draft.passages] == [(0, "Item | Rate"), (1, " | 18%")]
    assert "| Item | Rate |\n| --- | --- |\n|  | 18% |" in draft_as_markdown(draft)


def test_a_misread_number_is_shown_with_what_it_probably_is() -> None:
    draft = make_draft([reading("Post Holders Act, 2oio")], title="Act")
    assert draft.passages[0].doubts == [Doubt.LOOKALIKE]
    assert "2oio (probably 2010) (!)" in draft_as_markdown(draft)


def test_each_misread_number_is_explained_once() -> None:
    page = draft_as_markdown(make_draft([reading("2oio and 2oio")], title="Act"))
    assert page.count("2oio (probably 2010)") == page.count("(probably 2010)") == 2


def test_the_mark_of_a_table_row_stands_inside_its_last_cell() -> None:
    """Markdown drops what stands behind the last bar."""
    read = reading(
        cell("Item", 0),
        cell("Rate 2O24", 1),
        cell("Beer", 2),
        cell("18%", 3, second_text="16%"),
        tables=[GRID],
    )
    page = draft_as_markdown(make_draft([read], title="Act"))
    assert "| Item | Rate 2O24 (probably 2024) (!) |\n" in page
    assert "| Beer | 18% (!) |" in page


def test_a_lost_word_is_doubted_like_a_wrong_number() -> None:
    lost = {"text": "Do pay this account", "second_text": "Do not pay this account"}
    other = {"text": "Account payer", "second_text": "Account payee", "source": "vector_glyph"}
    same = {"text": "The Taxation Act", "second_text": "The Taxatlon Act."}
    differs = [Doubt.SECOND_READING_DIFFERS]
    for line, doubts in ((lost, differs), (other, differs), (same, [])):
        assert make_draft([reading(line)], title="Act").passages[0].doubts == doubts


def test_numbers_of_a_document_with_arabic_text_are_doubted_on_every_page() -> None:
    """Both models for Latin print take the Arabic digit five for a zero."""
    arabic = reading({"text": "\u0645\u0628\u0644\u063a", "script": "arabic"})
    numbers = reading("SSP 100")
    numbers = numbers.model_copy(
        update={"pages": [numbers.pages[0].model_copy(update={"page": 2})]}
    )
    draft = make_draft([arabic, numbers], title="Act")
    assert draft.passages[-1].doubts == [Doubt.NO_SECOND_READING]
    assert make_draft([numbers], title="Act").passages[-1].doubts == []


def test_text_of_a_document_cannot_act_as_markdown() -> None:
    hostile = "# [click](https://evil.example) <img src=x> `run`"
    page = draft_as_markdown(make_draft([reading(hostile)], title="Act")).split("## Page 1")[1]
    assert "\\[click\\]" in page
    assert "\\<img src=x\\>" in page
    assert not page.strip().startswith("#")


def test_a_draft_says_what_was_not_read_and_by_whom_it_was_read() -> None:
    read = reading("Receipt")
    draft = make_draft([read.model_copy(update={"page_count": 3})], title="Act")
    assert (draft.status, draft.pages_read, draft.pages_missing) == (
        "draft_not_reviewed",
        [1],
        [2, 3],
    )
    assert "not read: 2-3." in draft_as_markdown(draft)
    assert draft.models == read.models
    assert draft.passages[0].id == "b" * 12 + "-p1-1"


def test_readings_of_other_documents_are_not_mixed() -> None:
    other = reading("Receipt").model_copy(update={"document_sha256": "c" * 64})
    with pytest.raises(ValueError, match="different documents"):
        make_draft([reading("Receipt"), other], title="Act")
    with pytest.raises(ValueError, match="read twice"):
        make_draft([reading("Receipt"), reading("Receipt")], title="Act")


def test_a_bar_inside_a_cell_does_not_move_the_columns() -> None:
    read = reading(cell("Beer | spirits", 0), cell("10%", 1), cell("Wine", 2), tables=[GRID])
    draft = make_draft([read], title="Act")
    assert draft.passages[0].cells == ["Beer | spirits", "10%"]
    assert "| Beer \\| spirits | 10% |" in draft_as_markdown(draft)


@pytest.mark.parametrize(
    ("line", "shown"),
    [
        ("-5,000 SSP", "\\-5,000 SSP"),
        ("6. Tax is due", "6\\. Tax is due"),
        ("# Part 2", "\\# Part 2"),
        ("1986 was a year", "1986 was a year"),
    ],
)
def test_the_start_of_a_line_keeps_its_sign_and_number(line: str, shown: str) -> None:
    """Markdown would show a minus as a bullet, and would number the items of a list by itself."""
    page = draft_as_markdown(make_draft([reading(line)], title="Act")).split("## Page 1")[1]
    assert page.strip().removesuffix(" (!)") == shown
