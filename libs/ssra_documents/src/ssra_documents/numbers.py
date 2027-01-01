"""Finds numbers that were probably misread.

On SSRA's own pages both text models read `2010` as `2oio` and `60` as `6o`, with a confidence of up to
1.00 (ADR-058). So the confidence of a model decides nothing here. The checks are fixed rules on the
characters, and a comparison with the second reading of the same place.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from enum import StrEnum

LOOKALIKES = str.maketrans("oOlIiızZsSB|", "001111225581")
_EASTERN_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬", "01234567890123456789.,")

MOST_DIFFERING_SHARE = 0.1

NUMBER_RE = re.compile(r"\d+(?:[.,]\d+)*")
# A whole word of digits and letters that look like digits, with at least one of each. "4x4" and
# "B2B" are no such words, because other letters stand in them or no digit does.
_MIXED_RE = re.compile(
    r"(?<![^\W_])(?<![|.,])(?=[^\s]{0,60}\d)(?=[^\s]{0,60}[oOlIiızZsSB|])"
    r"[\doOlIiızZsSB|]{1,30}(?:[.,][\doOlIiızZsSB|]{1,30}){0,8}(?![^\W_])"
)
# Ordinary words that match by accident: units and ordinals such as "5s", "1990s" or "1B", sections
# such as "S.9", and codes such as "B737" or "B2B".
_ORDINARY_RE = re.compile(r"\d+[sBSz]|\d{1,3}[lI]|[sSIiB]\.\d+|[BSZI]\d+|[A-Z]\d[A-Z]")
# A point followed by exactly three digits is a comma that was misread more often than a fraction.
_FRACTION = r"(?:\.(?!\d{3}(?!\d))\d+)?"
_PLAIN_RE = re.compile(rf"\d+{_FRACTION}")
_GROUPED_RE = re.compile(rf"\d{{1,3}}(?:,\d{{3}})+{_FRACTION}")
_DOTTED_RE = re.compile(r"(?!\d{1,3}(?:\.\d{3})+$)\d+(?:\.\d+){2,}")
_LIST_RE = re.compile(r"\d{1,3}(?:,\d{1,3}){2,}")
# A minus that belongs to a number, as in "-5,000", "- 5,000", "-SSP 5,000" and "2024 -5,000". In
# "2023-2024" and "2023 - 2024" it joins two.
_CURRENCY = r"(?:(?:SSP|USD|US\$|\$|£)\s?)?"
_MINUS_BEFORE_RE = re.compile(
    rf"(?:(?:(?<!\w)|(?<=SSP)|(?<=USD))(?<!\d\s)[\-–−—]\s?|(?<=\s)[\-–−—]){_CURRENCY}\Z",
    re.IGNORECASE,
)
_BRACKET_BEFORE_RE = re.compile(rf"\(\s?{_CURRENCY}\Z", re.IGNORECASE)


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
    UNRELIABLE_PAGE = "numbers_of_page_unreliable"
    PART_OF_NUMBER = "part_of_longer_number"
    NO_SUCH_DATE = "no_such_date"


def western_digits(text: str) -> str:
    return text.translate(_EASTERN_DIGITS)


def numbers_in(text: str) -> list[str]:
    return NUMBER_RE.findall(western_digits(text))


def _is_negative(text: str, start: int, end: int) -> bool:
    """Tell whether the number from `start` to `end` has a minus, also before its currency.

    In accounts, brackets around an amount such as (5,000) are a minus. Those of section (2) are not.
    """
    before = text[max(0, start - 10) : start]
    return _MINUS_BEFORE_RE.search(before) is not None or (
        "," in text[start:end]
        and text[end : end + 1] == ")"
        and _BRACKET_BEFORE_RE.search(before) is not None
    )


def _signed_numbers_in(text: str) -> list[str]:
    # No number has a space in it, so a wide gap between it and its minus can be made narrow.
    western = " ".join(western_digits(text).split())
    return [
        ("-" if _is_negative(western, *found.span()) else "") + found.group()
        for found in NUMBER_RE.finditer(western)
    ]


def is_same_text(first: str, second: str) -> bool:
    """Tell whether two readings have the same letters and digits, apart from look-alikes."""

    def plain(text: str) -> str:
        return re.sub(r"[^\w%]|_", "", western_digits(text)).translate(LOOKALIKES).casefold()

    return plain(first) == plain(second)


def with_likely_numbers(text: str) -> str:
    """Put the likely number beside each misread one, as in "2oio (probably 2010)"."""

    def explained(found: re.Match[str]) -> str:
        likely = lookalike_words(found.group())
        return f"{found.group()} (probably {likely[0][1]})" if likely else found.group()

    return _MIXED_RE.sub(explained, text)


def lookalike_words(text: str, *, is_value: bool = False) -> list[tuple[str, str]]:
    """Return each word that mixes digits and letters, with the number that it probably is.

    Running text has codes such as `B737`. Inside a value (`is_value`) every mixture counts.
    """
    return [
        (word, word.translate(LOOKALIKES))
        for word in _MIXED_RE.findall(western_digits(text))
        if word != word.translate(LOOKALIKES) and (is_value or not _ORDINARY_RE.fullmatch(word))
    ]


def is_well_grouped(number: str, *, is_value: bool = False) -> bool:
    """Tell whether commas and points stand where people write them.

    `100,50` is two numbers whose space was lost, or a number with a lost digit. `151,732.662` has a
    point where the page has a comma. A list such as `12,13,14` stands in running text only. As an
    amount, `75,000,00` is a number with a lost digit.
    """
    patterns = (
        (_PLAIN_RE, _GROUPED_RE) if is_value else (_PLAIN_RE, _GROUPED_RE, _DOTTED_RE, _LIST_RE)
    )
    return any(pattern.fullmatch(number) for pattern in patterns)


def doubts_about_numbers(
    text: str, second_text: str | None, *, is_value: bool = False
) -> set[Doubt]:
    """Return why the numbers in one piece of text may be wrong. Nothing is corrected silently.

    `second_text` is the second reading of the whole line. For a value from that line (`is_value`) it
    may hold further numbers. Numbers are compared whole: 1,000 is not in 11,000.
    """
    found = numbers_in(text)
    mixed = lookalike_words(text, is_value=is_value)
    doubts: set[Doubt] = set()
    if mixed:
        doubts.add(Doubt.LOOKALIKE)
    if not found and not mixed:
        return doubts
    if any(not is_well_grouped(number, is_value=is_value) for number in found):
        doubts.add(Doubt.GROUPING)
    if second_text is None:
        doubts.add(Doubt.NO_SECOND_READING)
        return doubts
    if is_value:
        differs = bool(Counter(found) - Counter(numbers_in(second_text)))
    else:
        # The numbers of a whole line must also stand in the same order, or two amounts were swapped.
        differs = _signed_numbers_in(text) != _signed_numbers_in(second_text)
    if differs:
        doubts.add(Doubt.SECOND_READING_DIFFERS)
    return doubts


def page_is_unreliable(readings: Iterable[tuple[str, str | None]]) -> bool:
    """Tell whether the two readings of a page disagree so often that their agreement proves nothing.

    Both models see the same pixels. Where the print is too small for them, they often differ, and now
    and then they make the same mistake. On SSRA's tiniest printed table, photographed badly, they
    differed in three of four numbers and were wrong together in one of twelve (ADR-058).
    """
    with_numbers = differing = 0
    for text, second_text in readings:
        if second_text is None or not (numbers_in(text) or numbers_in(second_text)):
            continue
        with_numbers += 1
        differing += _signed_numbers_in(text) != _signed_numbers_in(second_text)
    return differing >= 3 and differing > MOST_DIFFERING_SHARE * with_numbers
