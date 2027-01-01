"""The fixed rules that find misread numbers. The examples come from pages of SSRA's own Acts."""

from __future__ import annotations

import pytest
from ssra_documents import (
    Doubt,
    doubts_about_numbers,
    is_well_grouped,
    lookalike_words,
    numbers_in,
    page_is_unreliable,
)


@pytest.mark.parametrize(
    ("read", "meant"),
    [
        ("2oio", "2010"),
        ("6o", "60"),
        ("1oo", "100"),
        ("14o", "140"),
        ("2O24", "2024"),
        ("l00", "100"),
    ],
)
def test_a_number_with_lookalike_letters_is_found_and_not_corrected(read: str, meant: str) -> None:
    line = f"Post Holders Act, {read}, are null and void."
    assert lookalike_words(line) == [(read, meant)]
    assert Doubt.LOOKALIKE in doubts_about_numbers(line, line)


@pytest.mark.parametrize(
    "text",
    ["B2B invoice", "4x4 vehicle", "B737-800", "in the 1990s", "S.9", "Boeing", "49.SCHEDULES"],
)
def test_ordinary_words_are_no_misread_numbers(text: str) -> None:
    assert lookalike_words(text) == []


def test_inside_a_value_every_mixture_counts() -> None:
    assert lookalike_words("SSP S00", is_value=True) == [("S00", "500")]


@pytest.mark.parametrize(
    "number", ["7", "20,000", "1,200,000.50", "2207.10.30", "34.5", "1,2,4", "0.1234"]
)
def test_usual_grouping_is_accepted(number: str) -> None:
    assert is_well_grouped(number)


@pytest.mark.parametrize(
    "number", ["100,50", "1200,000", "20,0000", "1,00.5", "151,732.662", "430.612.290", "50.761"]
)
def test_unusual_grouping_is_doubted_even_if_both_readings_agree(number: str) -> None:
    assert not is_well_grouped(number)
    assert doubts_about_numbers(number, number) == {Doubt.GROUPING}


def test_a_different_second_reading_is_doubted() -> None:
    assert doubts_about_numbers("SSP 1,000", "SSP 7,000") == {Doubt.SECOND_READING_DIFFERS}
    assert doubts_about_numbers("SSP 1,000", "SSP 1,000") == set()


def test_numbers_that_changed_places_are_doubted() -> None:
    line, swapped = "Resident 10 Non-resident 15", "Resident 15 Non-resident 10"
    assert doubts_about_numbers(line, swapped) == {Doubt.SECOND_READING_DIFFERS}
    assert page_is_unreliable([(line, swapped)] * 3)


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("Balance -5,000 SSP", "Balance 5,000 SSP"),
        ("Balance -SSP 5,000", "Balance SSP 5,000"),
        ("Change of \u22122.5%", "Change of 2.5%"),
        ("Refund - 5,000", "Refund 5,000"),
        ("Refund -      5,000", "Refund 5,000"),
        ("Refund -    SSP    5,000", "Refund SSP 5,000"),
        ("Refund SSP-5,000", "Refund SSP 5,000"),
        ("FY 2024 -5,000", "FY 2024 5,000"),
        ("FY 2024 -SSP 5,000", "FY 2024 SSP 5,000"),
        ("Loss (5,000)", "Loss 5,000"),
        ("Loss (SSP 5,000)", "Loss SSP 5,000"),
    ],
)
def test_a_lost_minus_is_doubted(first: str, second: str) -> None:
    assert doubts_about_numbers(first, second) == {Doubt.SECOND_READING_DIFFERS}


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("the year 2023-2024", "the year 2023 2024"),
        ("2023 - 2024", "2023 \u2013 2024"),
        ("Form J-11", "Form J 11"),
        ("section (2)", "section 2"),
    ],
)
def test_a_line_between_two_numbers_is_no_minus(first: str, second: str) -> None:
    assert doubts_about_numbers(first, second) == set()


def test_a_number_without_a_second_reading_is_doubted() -> None:
    assert doubts_about_numbers("٢٠٢٤", None) == {Doubt.NO_SECOND_READING}


def test_eastern_digits_are_numbers_too() -> None:
    assert numbers_in("المادة ٢٠٫٥ و ٧") == ["20.5", "7"]


def test_text_without_numbers_is_not_doubted() -> None:
    assert doubts_about_numbers("Commissioner General", None) == set()


def test_a_page_whose_readings_often_differ_is_unreliable_as_a_whole() -> None:
    same, other = ("SSP 1,000", "SSP 1,000"), ("SSP 1,000", "SSP 7,000")
    assert page_is_unreliable([same] * 20 + [other] * 3)
    assert not page_is_unreliable([same] * 40 + [other] * 3)
    assert not page_is_unreliable([same, other, other, ("no number", "none"), ("7", None)])
