"""A calculator may only use an amount the person stated, so the parser never guesses one."""

from __future__ import annotations

import pytest
from ssra_runtime.nodes.amounts import read_amounts

UNREADABLE = "unreadable"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # (value, currency, period) of the one amount, () for none, or UNREADABLE.
        ("PAYE on 250000", ("250000", None, None)),
        ("PAYE on 5 million SSP", ("5000000", "SSP", None)),
        ("PAYE on 250k SSP", ("250000", "SSP", None)),
        ("PAYE on 1.5m SSP", ("1500000", "SSP", None)),
        ("PAYE on SSP 2 billion", ("2000000000", "SSP", None)),
        ("PAYE on 250 thousand pounds", ("250000", "SSP", None)),
        ("PAYE on 250 000 SSP", ("250000", "SSP", None)),
        ("PAYE on 1 250 000 SSP", ("1250000", "SSP", None)),
        ("PAYE on 250,000.50 SSP", ("250000.5", "SSP", None)),
        ("٢٥٠ ألف جنيه", ("250000", "SSP", None)),
        ("٥ مليون جنيه", ("5000000", "SSP", None)),
        ("٢ مليار جنيه", ("2000000000", "SSP", None)),
        ("٢٥٠٠٠٠٫٥٠", ("250000.5", None, None)),
        ("٢٥٠٬٠٠٠ جنيه", ("250000", "SSP", None)),
        ("3000 USD", ("3000", "USD", None)),
        ("$3,000", ("3000", "USD", None)),
        ("2,000 euros", ("2000", "OTHER", None)),
        ("5,000 Egyptian pounds", ("5000", "OTHER", None)),
        ("salary of 300,000 SSP per month", ("300000", "SSP", "MONTH")),
        ("yearly salary of 1,200,000 SSP", ("1200000", "SSP", "OTHER")),
        ("1,200,000 SSP for 6 months", ("1200000", "SSP", "OTHER")),
        ("راتب سنوي ١٢٠٠٠٠٠ جنيه", ("1200000", "SSP", "OTHER")),
        ("My TIN is •••••0300. Salary 300,000", ("300000", None, None)),
        ("300,000 SSP, I repeat 300000", ("300000", "SSP", None)),
        ("SSP 45", ("45", "SSP", None)),
        # Not amounts: masked digits, dates, references, percentages and small counts.
        ("My TIN is •••••0300", ()),
        ("Circular 12 of 2026-03-01", ()),
        ("returns due by day 15 in 2026", ()),
        ("the 15% rate", ()),
        ("HS 8703.23", ()),
        # Amounts that cannot be read exactly.
        ("PAYE on -50000", UNREADABLE),
        ("PAYE on minus 50000 SSP", UNREADABLE),
        ("PAYE on five million pounds", UNREADABLE),
        ("خمسة ملايين جنيه", UNREADABLE),
        ("khamsa milyon", UNREADABLE),
        ("PAYE on 25,00 SSP", UNREADABLE),
        ("PAYE on 1,2345 SSP", UNREADABLE),
        ("PAYE on 250.000 SSP", UNREADABLE),
        ("PAYE on 2 x 150000", UNREADABLE),
        ("PAYE on 1e6 SSP", UNREADABLE),
        ("PAYE on 200000-300000 SSP", UNREADABLE),
        ("PAYE on USD 3000 SSP", UNREADABLE),
        ("PAYE on 5 million and a half SSP", UNREADABLE),
    ],
)
def test_reads_only_the_amount_that_was_stated(text: str, expected: tuple[str, ...] | str) -> None:
    reading = read_amounts(text)
    if expected == UNREADABLE:
        assert reading.unreadable
        return
    assert not reading.unreadable
    assert [(a.value, a.currency, a.period) for a in reading.amounts] == (
        [expected] if expected else []
    )


def test_keeps_two_different_amounts_apart() -> None:
    reading = read_amounts("salary 300,000 SSP, or is it 400,000 SSP?")
    assert [a.value for a in reading.amounts] == ["300000", "400000"]


def test_a_currency_between_two_numbers_belongs_to_the_second() -> None:
    reading = read_amounts("salary SSP 300,000 USD 10,000 goods")
    assert [(a.value, a.currency) for a in reading.amounts] == [("300000", "SSP"), ("10000", "USD")]


def test_a_text_full_of_numbers_is_not_read_as_an_amount() -> None:
    reading = read_amounts("PAYE on 300000 SSP " + "7 " * 300)
    assert reading.unreadable
    assert reading.amounts == ()


def test_marks_the_amount_labelled_cif() -> None:
    reading = read_amounts("salary 300,000 SSP and CIF value 10,000 USD")
    assert [(a.value, a.currency, a.is_cif) for a in reading.amounts] == [
        ("300000", "SSP", False),
        ("10000", "USD", True),
    ]
