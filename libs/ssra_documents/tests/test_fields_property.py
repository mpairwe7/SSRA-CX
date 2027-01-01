"""Lines made at random: what one reading has differently must never pass without a doubt."""

from __future__ import annotations

import re

from hypothesis import assume, given, settings
from hypothesis import strategies as st
from ssra_documents import ExtractedField, extract_fields
from test_fields import reading

NUMBERS = ("5", "18", "2.5", "37", "100", "2024", "1,250", "250,000", "1,250,000.50")
LABELS = ("Beer", "Refund", "Loss", "Act 2023", "FY 2024", "of", "no 7")
SIGNS = ("{}", "{}", "-{}", "- {}", "\u2013 {}", "({})")


def put(form: str, number: str) -> str:
    return form.format(number)


def with_sign(sign: str, value: str) -> tuple[str, str]:
    """Return the value as it is printed, and without its sign."""
    return sign.format(value), value


rates = st.sampled_from(("5%", "18%", "2.5%", "37%"))
amounts = st.builds(put, st.sampled_from(("SSP {}", "USD {}", "{} SSP")), st.sampled_from(NUMBERS))
signed = st.builds(with_sign, st.sampled_from(SIGNS), amounts | rates)
lines = st.lists(st.tuples(st.sampled_from(LABELS), signed), min_size=1, max_size=3)


def fields_of(first: str, second: str) -> list[ExtractedField]:
    line = {"text": first, "second_text": second}
    return extract_fields(reading(line), language="en")[0]


def bare(value: str) -> str:
    return value.strip("-\u2013 ")


@settings(max_examples=400, deadline=None)
@given(lines)
def test_each_value_is_found_and_none_is_made_up(parts: list[tuple[str, tuple[str, str]]]) -> None:
    text = " ".join(f"{label} {shown}" for label, (shown, _) in parts)
    found = fields_of(text, text)
    assert {bare(field.value) for field in found if not field.doubts} <= {v for _, (_, v) in parts}
    assert {v for _, (_, v) in parts} <= {bare(field.value) for field in found}


@settings(max_examples=800, deadline=None)
@given(lines, st.data())
def test_a_value_that_one_reading_has_differently_is_doubted(
    parts: list[tuple[str, tuple[str, str]]], data: st.DataObject
) -> None:
    index = data.draw(st.integers(0, len(parts) - 1))
    shown, value = parts[index][1]
    other, _ = data.draw(signed)
    # Another dash, or a space after it, is the same sign.
    assume(re.sub(r"[-\u2013] ?", "-", shown) != re.sub(r"[-\u2013] ?", "-", other))
    first = [f"{label} {text}" for label, (text, _) in parts]
    second = [*first]
    second[index] = f"{parts[index][0]} {other}"
    found = fields_of(" ".join(first), " ".join(second))
    changed = [field for field in found if bare(field.value) == value]
    assert any(field.doubts for field in changed)
