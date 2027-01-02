"""What is kept of a reading for questions: every printed row, with the doubts of its numbers."""

from __future__ import annotations

from typing import Any

import pytest
from ssra_documents import DocumentText, Doubt, FieldName, extract_fields, text_of
from ssra_documents.text import MAX_LETTERS, MAX_ROWS, MAX_VALUES, PrintedRow
from test_fields import reading, word_reading


def rows_of(*lines: str | dict[str, Any], language: str = "en", **page: Any) -> list[PrintedRow]:
    text = text_of(reading(*lines, **page), language=language)
    assert text is not None
    return text.rows


def texts(rows: list[PrintedRow]) -> list[str]:
    return [row.text for row in rows]


def at(text: str, x1: float, y1: float, *, row: int, **more: Any) -> dict[str, Any]:
    box = {"x1": x1, "y1": y1, "x2": x1 + 8 * len(text), "y2": y1 + 20}
    return {"text": text, "box": box, "row": row, **more}


def table(*rows: list[str], is_regular: bool = True) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return the lines of a table as the reader gives them, cell by cell, and the table."""
    cells = [{"row": r, "column": c} for r, row in enumerate(rows) for c in range(len(row))]
    lines = [
        at(text, 200 * c, 30 * r, row=r * len(rows[0]) + c, table=0, cell=r * len(rows[0]) + c)
        for r, row in enumerate(rows)
        for c, text in enumerate(row)
        if text
    ]
    box = {"x1": 0, "y1": 0, "x2": 900, "y2": 900}
    size = {"rows": len(rows), "columns": len(rows[0]), "is_regular": is_regular}
    return lines, {"box": box, "cells": cells, **size}


def test_pieces_of_one_printed_line_are_one_row_with_all_its_values() -> None:
    rows = rows_of(
        {"text": "Receipt No: RSS/2026-1", "row": 0}, {"text": "Date: 12/03/2026", "row": 0}
    )
    assert texts(rows) == ["Receipt No: RSS/2026-1 Date: 12/03/2026"]
    assert [(v.name, v.value) for v in rows[0].values] == [
        (FieldName.DOCUMENT_REFERENCE, "RSS/2026-1"),
        (FieldName.DATE, "12/03/2026"),
    ]


def test_a_row_of_a_table_knows_the_row_with_the_names_of_the_columns() -> None:
    lines, grid = table(
        ["Item", "Quantity", "Amount"], ["Rent", "1", "5,000"], ["Total", "", "5,000"]
    )
    rows = rows_of(*lines, tables=[grid])
    assert texts(rows) == ["Item Quantity Amount", "Rent 1 5,000", "Total 5,000"]
    assert [row.header for row in rows] == [None, 0, None]


def test_the_cells_of_a_file_without_a_picture_stay_apart() -> None:
    """Nobody sees the lines of its table, and 100 200 300 would look like one number."""
    lines, grid = table(["100", "200", "300"], ["4", "5", "6"])
    text = text_of(word_reading(*lines, tables=[grid]), language="en")
    assert text is not None
    assert texts(text.rows) == ["100 | 200 | 300", "4 | 5 | 6"]
    beside = text_of(
        word_reading({"text": "Tax 100", "row": 0}, {"text": "200", "row": 0}), language="en"
    )
    assert beside is not None
    assert texts(beside.rows) == ["Tax 100 | 200"]


@pytest.mark.parametrize(
    ("pieces", "row"),
    [
        (("100", "200"), "Rent | 100 | 200"),
        (("SSP 1", "250 000"), "Rent | SSP 1 | 250 000"),
        (("until 2026.", "5 days"), "Rent | until 2026. | 5 days"),
        (("SSP 100", "a month"), "Rent | SSP 100 a month"),
        (("for", "12 months"), "Rent | for 12 months"),
    ],
)
def test_two_numbers_in_one_cell_stay_two_numbers(pieces: tuple[str, ...], row: str) -> None:
    [first, *_], grid = table(["Rent", "x"])
    cell = {"row": 0, "table": 0, "cell": 1}
    lines = [first, *({"text": piece, **cell} for piece in pieces)]
    made = text_of(word_reading(*lines, tables=[grid]), language="en")
    assert made is not None
    assert texts(made.rows) == [row]


def test_a_row_knows_whether_it_is_a_heading() -> None:
    text = text_of(word_reading("Note", {"text": "Fees", "heading": 2}, "Rent"), language="en")
    assert text is not None
    assert [row.heading for row in text.rows] == [None, 2, None]
    large = {"text": "Fees", "box": {"x1": 0, "y1": 0, "x2": 90, "y2": 40}}
    assert [row.heading for row in rows_of(large, "Rent", "Water", "Light")] == [
        1,
        None,
        None,
        None,
    ]


def test_a_label_is_joined_with_the_value_that_is_printed_beside_it() -> None:
    """The reader takes labels and values that stand far apart for two columns."""
    rows = rows_of(
        at("Payment details", 10, 0, row=0),
        at("Received from:", 10, 40, row=1),
        at("Rent", 10, 80, row=2),
        at("Total paid", 10, 120, row=3),
        at("Nile Stationery", 900, 42, row=4),
        at("SSP 45,000", 900, 81, row=5),
        at("SSP 45,500", 900, 119, row=6),
    )
    assert texts(rows) == [
        "Payment details",
        "Received from: Nile Stationery",
        "Rent SSP 45,000",
        "Total paid SSP 45,500",
    ]
    assert rows[3].values[0].value == "SSP 45,500"


def test_two_columns_of_sentences_stay_apart() -> None:
    lines = [
        at("the tax is paid by the owner", 10, 0, row=0),
        at("of the shop every month", 10, 40, row=1),
        at("the officer visits the market", 900, 0, row=2),
        at("2 times and writes a report", 900, 40, row=3),
    ]
    assert texts(rows_of(*lines)) == [line["text"] for line in lines]


def test_a_long_row_is_cut_between_words_and_never_inside_a_value() -> None:
    line = "word " * 77 + "SSP 1,250,000 is the fee " + "more " * 60
    rows = rows_of(line)
    assert all(len(row.text) <= 400 for row in rows)
    assert " ".join(texts(rows)) == line.strip()
    [with_value] = [row for row in rows if row.values]
    assert "SSP 1,250,000" in with_value.text
    assert not any(row.is_doubted for row in rows)


def test_a_word_without_an_end_is_cut_and_doubted() -> None:
    rows = rows_of("7" * 2_000)
    assert "".join(texts(rows)) == "7" * 2_000
    assert all(len(row.text) <= 400 and row.is_doubted for row in rows)


def test_marks_that_nobody_sees_are_left_out() -> None:
    """A mark that turns the direction of writing could show 000,1 for 1,000."""
    rows = rows_of("Total \u202eSSP 1,000\u202c", "\u200b\u2066\u2069", "a\x00b\u2028c")
    assert texts(rows) == ["Total SSP 1,000", "a b c"]
    # Here such a mark cuts a number in two, and the quote shows it as one.
    [row] = rows_of("Total SSP 1\u200b000")
    assert (row.text, row.values[0].value) == ("Total SSP 1000", "SSP 1")
    assert Doubt.PART_OF_NUMBER in row.values[0].doubts


def test_every_value_has_its_doubts_also_beyond_those_that_the_check_shows() -> None:
    lines = [{"text": f"SSP {n},000", "second_text": f"SSP {n},000"} for n in range(1, 90)]
    lines.append({"text": "SSP 7,000", "second_text": "SSP 1,000"})
    read = reading(*lines)
    assert len(extract_fields(read, language="en")[0]) == 60
    rows = rows_of(*lines)
    assert len(rows) == 90
    assert not any(row.is_doubted for row in rows[:-1])
    assert rows[-1].is_doubted
    assert rows[-1].values[0].doubts == [Doubt.SECOND_READING_DIFFERS]


@pytest.mark.parametrize(
    ("changed", "is_doubted"),
    [
        ({}, False),
        ({"second_text": "Signed: Peter Lado"}, True),
        ({"second_text": "signed  Peter Ladu."}, False),
        ({"confidence": 0.5}, True),
        ({"text": "Room 4", "second_text": "Room 9"}, True),
        ({"text": "Room 4", "second_text": None}, True),
        ({"text": "Room", "second_text": "Room 4"}, True),
    ],
)
def test_a_row_is_doubted_when_it_may_be_misread(changed: dict[str, Any], is_doubted: bool) -> None:
    text = "Signed: Peter Ladu"
    [row] = rows_of({"text": text, "second_text": text, **changed})
    assert row.is_doubted is is_doubted


def test_doubts_about_a_page_or_a_language_reach_each_row_with_a_number() -> None:
    assert [r.is_doubted for r in rows_of("Room 4", "Room", hidden_words=2)] == [True, False]
    assert [r.is_doubted for r in rows_of("Room 4", "Room", language="din")] == [True, True]
    arabic = {"text": "الغرفة", "script": "arabic", "second_text": None}
    assert [r.is_doubted for r in rows_of("Room 4", arabic)] == [True, False]
    lines, grid = table(["Item", "Amount"], ["Rent", "5,000"], is_regular=False)
    assert [r.is_doubted for r in rows_of(*lines, tables=[grid])] == [False, True]


def test_an_empty_or_an_endless_paper_has_no_text() -> None:
    assert text_of(reading(), language="en") is None
    assert text_of(reading("\u200b"), language="en") is None
    long = ["x" * 2_000] * (MAX_LETTERS // 2_000)
    assert text_of(reading(*long), language="en") is not None
    assert text_of(reading(*long, "x"), language="en") is None
    many = ["1% " * 500] * (MAX_VALUES // 500)
    assert text_of(reading(*many), language="en") is not None
    assert text_of(reading(*many, "1%"), language="en") is None
    full = reading(*["x"] * 1_000).pages[0]
    pages = [full.model_copy(update={"page": n}) for n in range(1, MAX_ROWS // 1_000 + 1)]
    dense = reading("x").model_copy(update={"pages": pages})
    assert text_of(dense, language="en") is not None
    last = reading("x").pages[0].model_copy(update={"page": len(pages) + 1})
    assert text_of(dense.model_copy(update={"pages": [*pages, last]}), language="en") is None


def test_the_text_survives_the_way_to_the_page_and_back() -> None:
    text = text_of(reading("OFFICIAL RECEIPT", "Total SSP 1,2O0"), language="en")
    assert text is not None
    assert DocumentText.model_validate_json(text.model_dump_json()) == text
    assert text.reader_version == "1"
    assert text.rows[1].values[0].suggestion == "SSP 1,200"
