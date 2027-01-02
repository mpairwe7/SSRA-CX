"""What a visitor gets of a text file: its rows as typed, and a table where there is one (ADR-063)."""

from __future__ import annotations

import pytest
from reader.pages import DocumentRefusedError
from reader.plain import letters_in, text_page
from ssra_documents import DocumentKind, sniff_kind
from test_word import reading_of, text_in


def rows(data: str | bytes) -> list[str]:
    page = text_page(data if isinstance(data, bytes) else data.encode())
    return [row.text for row in text_in(page, "text").rows]


def test_rows_come_as_they_were_typed() -> None:
    assert rows("Dear Sir,\r\n\r\nFee: SSP 5,000\rشكرا\n<b>bold</b>") == [
        "Dear Sir,",
        "Fee: SSP 5,000",
        "شكرا",
        "<b>bold</b>",
    ]


@pytest.mark.parametrize(
    "data",
    [
        "Fee نقدا".encode(),
        "Fee نقدا".encode("utf-8-sig"),
        "Fee نقدا".encode("utf-16"),
        b"\xfe\xff" + "Fee نقدا".encode("utf-16-be"),
    ],
)
def test_the_encodings_of_common_programs_are_read(data: bytes) -> None:
    assert rows(data) == ["Fee نقدا"]


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\xef\xbb\xbf",
        b"a\x00b",
        b"a\x1bb",
        b"a\x7fb",
        "a\x85b".encode(),
        b"caf\xe9",
        "text".encode("utf-16-le"),
        b"\xff\xfea",
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1",
        "text".encode("utf-32"),
    ],
)
def test_what_is_no_text_is_refused_here_and_at_the_door(data: bytes) -> None:
    with pytest.raises(DocumentRefusedError, match="unreadable_document"):
        text_page(data)
    assert letters_in(data) is None
    assert sniff_kind(data) is None


@pytest.mark.parametrize("separator", [",", ";", "\t", "|"])
def test_the_numbers_of_three_columns_never_become_one(separator: str) -> None:
    page = text_page(
        separator.join(("100", "200", "300")).encode()
        + b"\n"
        + b"4,5,6".replace(b",", separator.encode())
    )
    assert [line["text"] for line in page["lines"]] == ["100", "200", "300", "4", "5", "6"]
    assert [row.text for row in text_in(page, "text").rows] == ["100 | 200 | 300", "4 | 5 | 6"]


def test_a_table_knows_the_names_of_its_columns() -> None:
    page = text_page(b'Item,Count,"Amount, SSP"\nRent,1,"1,250,000"\n\nWater,2,500\n')
    text = text_in(page, "text")
    assert [(row.text, row.header) for row in text.rows] == [
        ("Item | Count | Amount, SSP", None),
        ("Rent | 1 | 1,250,000", 0),
        ("Water | 2 | 500", 0),
    ]
    assert not any(row.is_doubted for row in text.rows)


def test_a_comma_can_be_the_point_of_a_number() -> None:
    assert rows("Item;Price\nTea;1,50\nSugar;12,75") == [
        "Item | Price",
        "Tea | 1,50",
        "Sugar | 12,75",
    ]
    # Here the comma would give two cells in each row as well.
    assert rows("Tea;1,50\nSugar;12,75") == ["Tea | 1,50", "Sugar | 12,75"]


def test_rows_with_different_numbers_of_cells_are_no_table() -> None:
    assert rows("Payroll\nAchol,100,200\nDeng,300") == ["Payroll", "Achol,100,200", "Deng,300"]
    assert rows("a,b") == ["a,b"]


def test_markup_and_programs_are_shown_and_never_followed() -> None:
    for text in (
        '<?xml version="1.0"?><!DOCTYPE d [<!ENTITY a "b">]><d>&a;</d>',
        "<html><script>alert(1)</script></html>",
        "{\\rtf1 hello}",
        "#!/bin/sh",
        "=cmd|' /C calc'!A0",
    ):
        assert sniff_kind(text.encode()) is DocumentKind.TEXT
        assert rows(text) == [text]


@pytest.mark.parametrize(
    "text",
    [
        "x\n" * 3_001,
        "word " * 40_001,
        "7" * 2_001,
        ("1," * 101 + "1\n") * 2,
        ("1," * 9 + "1\n") * 1_001,
    ],
    ids=["rows", "letters", "no-place-to-cut", "columns", "cells"],
)
def test_a_text_beyond_the_limits_is_refused_and_never_cut(text: str) -> None:
    with pytest.raises(DocumentRefusedError, match="too_large_to_open"):
        text_page(text.encode())


def test_a_text_without_words_has_no_rows() -> None:
    assert reading_of(text_page(b" \n\t\n"), "text").pages[0].lines == []
