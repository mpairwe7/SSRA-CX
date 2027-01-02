"""What a visitor gets of a text file: its rows as typed, and a table where there is one (ADR-063)."""

from __future__ import annotations

import re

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


@pytest.mark.parametrize("separator", [";", "\t", "|"])
def test_the_numbers_of_three_columns_never_become_one(separator: str) -> None:
    page = text_page(
        separator.join(("100", "200", "300")).encode()
        + b"\n"
        + b"4,5,6".replace(b",", separator.encode())
    )
    assert [line["text"] for line in page["lines"]] == ["100", "200", "300", "4", "5", "6"]
    assert [row.text for row in text_in(page, "text").rows] == ["100 | 200 | 300", "4 | 5 | 6"]


def test_a_table_knows_the_names_of_its_columns() -> None:
    page = text_page(b'Item,Count,"Amount, SSP"\nRent,1,"1,250,000"\n\nWater,2,50\n')
    text = text_in(page, "text")
    assert [(row.text, row.header) for row in text.rows] == [
        ("Item | Count | Amount, SSP", None),
        ("Rent | 1 | 1,250,000", 0),
        ("Water | 2 | 50", 0),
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


@pytest.mark.parametrize(
    "text",
    [
        "Total due: SSP 45,000\nPenalty: SSP 5,000",
        "Income 1,250,000\nTax 1,125,000.50",
        # Two numbers or one in each row: nobody can tell, so they stay as they were typed.
        "1,200\n2,300",
        "Total: SSP 45,50\nPenalty: SSP 5,25",
        "We met on Monday, in Juba\nAll agreed, and left",
        '"Rent", paid\n"Water", open',
        '"a"b",5,000\n"c"d",6,000',
        # No cell has the amount 000.
        "Fees,charges\nRent 45,000\nWater 5,000",
        "Item, Amount\nRent, 45,250",
    ],
)
def test_the_comma_of_a_number_or_a_sentence_parts_no_cells(text: str) -> None:
    assert rows(text) == text.split("\n")


@pytest.mark.parametrize(
    ("text", "found"),
    [
        ('Item,Amount\nTraining,"1,250,000"', ["Item | Amount", "Training | 1,250,000"]),
        (
            'Item,Amount\nTraining,"1,250 ""net"", or"',
            ["Item | Amount", 'Training | 1,250 "net", or'],
        ),
        ("Training,1250000\nRent,95000", ["Training | 1250000", "Rent | 95000"]),
        ("a,100\nb,200", ["a | 100", "b | 200"]),
        ('"5","200"\n"6","300"', ["5 | 200", "6 | 300"]),
        ("Item,Count,Price\nChairs,4,90", ["Item | Count | Price", "Chairs | 4 | 90"]),
        ("Name,Paid,Open\nDeng,SSP 500,250", ["Name | Paid | Open", "Deng | SSP 500 | 250"]),
        ("Date,Amount\n2026-05-05,500", ["Date | Amount", "2026-05-05 | 500"]),
    ],
)
def test_a_comma_between_two_cells_still_parts_them(text: str, found: list[str]) -> None:
    assert rows(text) == found


@pytest.mark.parametrize(
    "text",
    [
        "Tea,2,250\nSugar,3,400",
        "Item,2025,2026\nRent,700,800",
        "My costs\nTea,2,250\nSalt,3,400\nBread,4,500\nIn all SSP 45,000",
        "Total,45,000\nPenalty,5,000",
    ],
)
def test_a_number_that_may_be_two_cells_is_doubted(text: str) -> None:
    found = text_in(text_page(text.encode()), "text").rows
    assert [row.text for row in found] == text.split("\n")
    doubted = [row.text for row in found if row.is_doubted]
    assert doubted == [line for line in text.split("\n") if re.search(r",\d+,\d", line)]


@pytest.mark.parametrize(
    "text", ["Total due: SSP 45,000\nPenalty: SSP 5,000", "Paid 1,250,000, and no more"]
)
def test_an_amount_with_its_commas_has_no_doubt(text: str) -> None:
    assert not any(row.is_doubted for row in text_in(text_page(text.encode()), "text").rows)


@pytest.mark.parametrize("text", ["Paid \u202e1,000   2,000", "Paid;\u202e1,000;2,000\na;b;c"])
def test_a_mark_that_turns_letters_round_holds_in_the_next_columns_too(text: str) -> None:
    [first, *_] = text_in(text_page(text.encode()), "text").rows
    assert first.text in {"Paid 1,000 | 2,000", "Paid | 1,000 | 2,000"}
    lines = text_page(text.encode())["lines"][:3]
    assert [line["text"][0] for line in lines if "000" in line["text"]][-1] == "\u202e"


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
        ("a," * 101 + "a\n") * 2,
        ("a," * 9 + "a\n") * 1_001,
    ],
    ids=["rows", "letters", "no-place-to-cut", "columns", "cells"],
)
def test_a_text_beyond_the_limits_is_refused_and_never_cut(text: str) -> None:
    with pytest.raises(DocumentRefusedError, match="too_large_to_open"):
        text_page(text.encode())


def test_a_text_without_words_has_no_rows() -> None:
    assert reading_of(text_page(b" \n\t\n"), "text").pages[0].lines == []
