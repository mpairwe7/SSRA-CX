"""The measure itself: it must not call a right value wrong, nor a cut number right."""

from typing import Any

import measure
import pytest

FEES = "FINANCIAL_Act_FY_2023_2024_MAIL_97b32cab38.pdf"


def test_the_key_keeps_the_columns_of_a_table_apart() -> None:
    """Page 145 has `SSP 25` in one column and `100` in another, with one space in the PDF's text."""
    stated = measure.render(measure.CORPUS / FEES, 145)[1].text
    assert "SSP 25\t100" in stated
    assert measure.right_values(["SSP 25"], stated) == [True]


def test_the_key_has_no_text_from_outside_the_page() -> None:
    """The running head of this page stands a second time where no reader can see it."""
    act = "TAXATION_ACT_2021_R_E_CONSOLIDATED_f4f9ed8876.pdf"
    assert measure.render(measure.CORPUS / act, 36)[1].text.count("2009 R.E. 2021") == 1


@pytest.mark.parametrize(
    ("value", "stated"),
    [
        ("SSP 1", "pay SSP 1 250 000 now"),
        ("SSP 1", "pay SSP 1,250"),
        ("2%", "a rate of 12%"),
        ("2%", "a rate of 1.2%"),
        ("SSP 25", "SSP\t100"),
        ("SSP 100", "a refund of -SSP 100"),
        ("SSP 100", "a refund of - SSP 100"),
        ("SSP 100", "a refund of -      SSP 100"),
        ("250 SSP", "a fee of 1 250 SSP"),
        ("SSP 100", "SSP\t100"),
        ("SSP 25100", "SSP 25\t100"),
    ],
)
def test_a_piece_of_a_number_is_not_the_value(value: str, stated: str) -> None:
    assert measure.right_values([value], stated) == [False]


@pytest.mark.parametrize(
    ("value", "stated"),
    [
        ("SSP 1250000", "pay SSP 1 250 000 now"),
        ("-SSP 100", "a refund of \u2212SSP 100"),
        ("12/10/2026", "on 12/10/2026."),
        ("20%", "Rent\t20 %"),
    ],
)
def test_a_whole_value_is_found(value: str, stated: str) -> None:
    assert measure.right_values([value], stated) == [True]


def table(*cells: tuple[int, int, str]) -> dict[str, Any]:
    return {
        "lines": [{"table": 0, "cell": i, "text": text} for i, (_, _, text) in enumerate(cells)],
        "tables": [{"cells": [{"row": row, "column": column} for row, column, _ in cells]}],
    }


def test_a_rate_in_the_wrong_column_is_wrong() -> None:
    key = [["", "Pension income", "", "10%"]]
    assert measure.check_table(table((0, 1, "Pension income"), (0, 3, "10%")), key) == (1, [])
    assert measure.check_table(table((0, 1, "Pension income"), (0, 2, "10%")), key)[0] == 0


def rates(beer: str, wine: str) -> dict[str, Any]:
    """Return a reading of a price list, in which both models agree."""
    lines = [
        {
            "text": f"{name}   {rate}",
            "second_text": f"{name}   {rate}",
            "box": {"x1": 100, "y1": 100 + 50 * row, "x2": 400, "y2": 130 + 50 * row},
            "confidence": 0.99,
            "source": "ocr_inset",
            "script": "latin",
            "row": row,
            "table": None,
            "cell": None,
        }
        for row, (name, rate) in enumerate([("Beer rate", beer), ("Wine rate", wine)])
    ]
    return {
        "page": 1,
        "width": 1000,
        "height": 1400,
        "origin": "scan",
        "quarter_turns": 0,
        "slant_degrees": 0.0,
        "sharpness": 50.0,
        "hidden_words": 0,
        "lines": lines,
        "tables": [],
    }


def stated_rates() -> measure.Key:
    """Return the key: 18% in the first line and 20% in the second, in the middle of each line."""
    text, places = "", []
    for row, line in enumerate(["Beer rate\t18%\n", "Wine rate\t20%\n"]):
        for column, letter in enumerate(line):
            text += letter
            place = (110 + 20 * column - 500.0, 115 + 50 * row - 700.0)
            places.append(None if letter.isspace() else place)
    return measure.Key(text, places)


def test_two_right_numbers_at_each_others_places_are_two_mistakes() -> None:
    key = stated_rates()
    right, _ = measure.compare(key, rates("18%", "20%"), 1)
    swapped, silent = measure.compare(key, rates("20%", "18%"), 1)
    assert (right["numbers_right"], right["silent_wrong"]) == (2, 0)
    assert (swapped["numbers_right"], swapped["silent_wrong"], len(silent)) == (0, 2, 2)


def test_the_key_of_a_line_is_in_the_order_of_the_print() -> None:
    """The chart on page 8 of the execution report stores each amount before its label."""
    label, amount = "Transfer (3%)", "34,153.24"
    places = [(float(400 + 10 * i), 0.0) for i in range(len(amount))]
    places += [(float(10 * i), 0.0) for i in range(len(label))]
    line = {"x1": 0, "y1": 90, "x2": 1000, "y2": 110}
    key = measure.Key(amount + label, [*places])
    assert key.at(line, {"width": 200, "height": 200}, 1) == f"{label}\t{amount}"


def test_two_right_values_at_each_others_places_are_two_mistakes() -> None:
    key = stated_rates()
    right, _ = measure.compare_values(key, rates("18%", "20%"), 1)
    swapped, _ = measure.compare_values(key, rates("20%", "18%"), 1)
    assert (right["values_found"], right["silent_wrong_values"]) == (2, 0)
    assert (swapped["values_found"], swapped["silent_wrong_values"]) == (0, 2)


def one_line(stated: str, read: str, *, until: str) -> tuple[measure.Key, dict[str, Any]]:
    """Return a key of one line, and a reading whose box ends in the middle of the last letter of `until`."""
    places = [None if c == " " else (20.0 * i - 500, 0.0) for i, c in enumerate(stated)]
    box = {"x1": 0.0, "y1": 699.0, "x2": 20.0 * (len(until) - 1), "y2": 701.0}
    page = rates("", "")
    page["lines"] = [{**page["lines"][0], "text": read, "second_text": read, "box": box}]
    return measure.Key(stated, [*places]), page


@pytest.mark.parametrize(
    ("stated", "until", "read", "numbers", "values"),
    [
        ("SSP 1250", "SSP 1", "SSP 1", 1, 1),
        ("SSP 1250", "SSP 1250", "SSP 1", 1, 1),
        ("SSP 1250", "SSP 1", "SSP 1250", 0, 0),
        ("SSP 1 250 000", "SSP 1", "SSP 1", 0, 1),
        ("18%/20%", "18%", "20%", 1, 1),
        # A moved number stays a mistake when another number of the line is wrong or missing.
        ("18% 20% 30%", "18% 20% 30%", "20% 18% 40%", 3, 3),
        ("18% 20% 30%", "18% 20% 30%", "20% 18%", 2, 2),
        ("18% 20% 30%", "18% 20% 30%", "20% 30%", 0, 0),
        ("18%/20%", "18%", "18%", 0, 0),
        ("SSP 100 20", "SSP 1", "SSP 20", 1, 1),
        ("beer 18% wine 20%", "beer 18% wine 20%", "beer 20% wine 18%", 2, 2),
        ("beer 18% wine 20%", "beer 18% wine 20%", "beer 18% wine 20%", 0, 0),
        ("10% 18% 10%", "10% 18% 10%", "18% 10%", 0, 0),
    ],
)
def test_only_the_whole_number_at_its_place_is_right(
    stated: str, until: str, read: str, numbers: int, values: int
) -> None:
    key, page = one_line(stated, read, until=until)
    assert measure.compare(key, page, 1)[0]["silent_wrong"] == numbers
    assert measure.compare_values(key, page, 1)[0]["silent_wrong_values"] == values


@pytest.mark.parametrize(
    ("stated", "since", "read", "mistakes"),
    [
        ("-10%", "10%", "10%", 1),
        ("-10%", "10%", "-10%", 0),
        ("a refund of – SSP 100", "SSP", "SSP 100", 1),
        ("a refund of -      SSP 100", "SSP", "SSP 100", 1),
        ("1 250 SSP", "250", "250 SSP", 1),
        ("FY 2024 250 SSP", "250", "250 SSP", 0),
        ("18%-20%", "20%", "20%", 0),
    ],
)
def test_what_stands_just_before_the_box_still_belongs_to_the_value(
    stated: str, since: str, read: str, mistakes: int
) -> None:
    key, page = one_line(stated, read, until=stated)
    page["lines"][0]["box"]["x1"] = 20.0 * stated.index(since) - 5
    assert measure.compare_values(key, page, 1)[0]["silent_wrong_values"] == mistakes


def part(number: int, *, of: int = 2, pages: str = "unseen") -> dict[str, Any]:
    counts = {"words": 10, "words_read": 10, "numbers_read": 5}
    good = {"counts": counts, "seconds": [1.0], "silent_wrong": []}
    return {
        "models": {},
        "pages": 2,
        "page_set": pages,
        "part": number,
        "parts": of,
        "conditions": {"clean": good, "poor": good},
        "scan_table": {"rows": 1, "right": 1, "wrong": []},
    }


@pytest.mark.parametrize(
    ("counts", "passes"),
    [
        ({"numbers_read": 1_200, "silent_wrong": 6}, True),
        ({"numbers_read": 1_190, "silent_wrong": 6}, False),  # 0.504 %, and 0.5 % is the limit.
        ({"words": 100_000, "words_read": 96_996}, False),
    ],
)
def test_a_limit_is_not_rounded_away(counts: dict[str, int], passes: bool) -> None:
    given = part(0, of=1)
    given["conditions"]["clean"] = {
        **given["conditions"]["clean"],
        "counts": {**given["conditions"]["clean"]["counts"], **counts},
    }
    assert measure.merge([given])["passes"] is passes


def test_a_measurement_passes_only_with_all_its_parts() -> None:
    assert measure.merge([part(1), part(0)])["passes"]
    for parts in ([part(0)], [part(0), part(0)], [part(0), part(1, pages="native")]):
        with pytest.raises(ValueError, match="part"):
            measure.merge(parts)
