"""Finds numbers that were probably misread.

On SSRA's own pages both text models read `2010` as `2oio` and `60` as `6o`, with a confidence of up to
1.00 (ADR-058). So the confidence of a model decides nothing here. The checks are fixed rules on the
characters, and a comparison with the second reading of the same place.
"""

from __future__ import annotations

import re
from collections import Counter
from enum import StrEnum

LOOKALIKES = str.maketrans("oOlIiızZsSB|", "001111225581")
_EASTERN_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬", "01234567890123456789.,")

NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
# A whole word of digits and letters that look like digits, with at least one of each. "4x4" and
# "B2B" are no such words, because other letters stand in them or no digit does.
_MIXED_RE = re.compile(
    r"(?<![^\W_])(?=[^\s]*\d)(?=[^\s]*[oOlIiızZsSB|])"
    r"[\doOlIiızZsSB|]+(?:[.,][\doOlIiızZsSB|]+)*(?![^\W_])"
)
# Ordinary words that match by accident: units and ordinals such as "5s", "1990s" or "1B", sections
# such as "S.9", and codes such as "B737" or "B2B".
_ORDINARY_RE = re.compile(r"\d+[sBSz]|\d{1,3}[lI]|[sSIiB]\.\d+|[BSZI]\d+|[A-Z]\d[A-Z]")
_PLAIN_RE = re.compile(r"\d+(?:\.\d+)?")
_GROUPED_RE = re.compile(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?")
_DOTTED_RE = re.compile(r"\d+(?:\.\d+){2,}")
_LIST_RE = re.compile(r"\d{1,3}(?:,\d{1,3}){2,}")


class Doubt(StrEnum):
    """Why a person has to look at a value."""

    LOOKALIKE = "lookalike_letters"
    GROUPING = "unusual_grouping"
    SECOND_READING_DIFFERS = "second_reading_differs"
    NO_SECOND_READING = "no_second_reading"
    LOW_CONFIDENCE = "low_confidence"
    IDENTITY = "identity_value"
    LANGUAGE = "language_not_supported"
    IRREGULAR_TABLE = "irregular_table"
    HIDDEN_TEXT = "hidden_text_on_page"


def western_digits(text: str) -> str:
    return text.translate(_EASTERN_DIGITS)


def numbers_in(text: str) -> list[str]:
    return NUMBER_RE.findall(western_digits(text))


def lookalike_words(text: str, *, is_value: bool = False) -> list[tuple[str, str]]:
    """Return each word that mixes digits and letters, with the number that it probably is.

    Running text has codes such as `B737`. Inside a value (`is_value`) every mixture counts.
    """
    return [
        (word, word.translate(LOOKALIKES))
        for word in _MIXED_RE.findall(western_digits(text))
        if is_value or not _ORDINARY_RE.fullmatch(word)
    ]


def is_well_grouped(number: str) -> bool:
    """Tell whether commas and points stand where people write them.

    `100,50` is two numbers whose space was lost, or a number with a lost digit.
    """
    return any(
        pattern.fullmatch(number) for pattern in (_PLAIN_RE, _GROUPED_RE, _DOTTED_RE, _LIST_RE)
    )


def doubts_about_numbers(
    text: str, second_text: str | None, *, is_value: bool = False
) -> set[Doubt]:
    """Return why the numbers in one piece of text may be wrong. Nothing is corrected silently."""
    found = numbers_in(text)
    mixed = lookalike_words(text, is_value=is_value)
    doubts: set[Doubt] = set()
    if mixed:
        doubts.add(Doubt.LOOKALIKE)
    if not found and not mixed:
        return doubts
    if any(not is_well_grouped(number) for number in found):
        doubts.add(Doubt.GROUPING)
    if second_text is None:
        doubts.add(Doubt.NO_SECOND_READING)
    elif Counter(found) != Counter(numbers_in(second_text)):
        doubts.add(Doubt.SECOND_READING_DIFFERS)
    return doubts
