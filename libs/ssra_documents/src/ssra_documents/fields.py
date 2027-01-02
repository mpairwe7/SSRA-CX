"""Takes named values out of a reading and says how far each may be used.

The rule for values that matter is fixed in code and no setting can relax it: an amount, a rate, a date
or a reference is at best `use_with_warning`, and a value that names a person, a taxpayer or an account
is always `review_required`. Only the decision of a person in the staff viewer gives `auto_use`.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Iterator
from enum import StrEnum
from typing import Annotated, NamedTuple

from pydantic import BaseModel, ConfigDict, Field

from ssra_documents.numbers import (
    Doubt,
    doubts_about_numbers,
    lookalike_words,
    western_digits,
)
from ssra_documents.reading import (
    Box,
    DocumentReading,
    PageReading,
    TextLine,
    TextSource,
)

MAX_FIELDS = 60
LOWEST_CONFIDENCE = 0.9

# Languages in which the reader was measured (docs/ai-governance/document-reading-evaluation.md).
SUPPORTED_LANGUAGES = frozenset({"en", "ar", "pga"})


class FieldName(StrEnum):
    TIN = "tin"
    ACCOUNT_NUMBER = "account_number"
    DOCUMENT_REFERENCE = "document_reference"
    AMOUNT = "amount"
    RATE = "rate"
    DATE = "date"


class FieldStatus(StrEnum):
    AUTO_USE = "auto_use"
    USE_WITH_WARNING = "use_with_warning"
    REVIEW_REQUIRED = "review_required"


class ExtractedField(BaseModel):
    """One value, in the form that the staff viewer shows (`apps/console/src/document-inspection.ts`)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: Annotated[str, Field(pattern=r"^p\d{1,5}-f\d{1,4}$")]
    name: FieldName
    value: Annotated[str, Field(min_length=1, max_length=200)]
    confidence: Annotated[float, Field(ge=0, le=1)]
    source: TextSource
    status: FieldStatus
    page: int
    bbox: Box
    doubts: list[Doubt]
    suggestion: str | None = None
    """What the value probably is, for a person to confirm. It is never used in place of `value`."""


_ALWAYS_REVIEWED = frozenset({FieldName.TIN, FieldName.ACCOUNT_NUMBER})

# A value is made of digits and the letters that look like them, so that a misread one is found too.
# Every repetition has an upper bound, because the text comes from strangers: matching stays fast, and
# no value is longer than `ExtractedField` allows.
_D = r"[\doOlIiızZsSB|]"
_N = rf"(?={_D}{{0,19}}\d){_D}{{1,20}}"
_PARTS = rf"(?:[.,]{_D}{{1,20}}){{0,6}}"
# The same as a whole word of at least two characters, as the groups of a long number are.
_GROUP = rf"(?={_D}{{0,19}}\d){_D}{{2,20}}(?![^\W_])"
_LONG_NUMBER = rf"{_GROUP}(?:[ \-]{_GROUP}){{0,6}}"
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_MINUS = r"[\-–−]?"
_CURRENCY = r"(?:SSP|USD|US\$|\$|£)"
_TIMES = r"(?:\s?(?:hundred|thousand|million|billion|trillion|mn|bn|مليون|مليار|ألف)(?![^\W_]))?"
# In "FY 2024 SSP 100" the currency belongs to 100, and in "50 SSP 100 SSP" to 50.
_ITS_OWN_NUMBER = rf"\s?{_MINUS}\s?{_N}{_PARTS}(?![.,]?{_D})(?!{_TIMES}\s?(?:SSP|USD)\b)"
_AFTER_LABEL = r"\s{0,3}(?:no\.?|number|num\.?|#)?\s{0,3}[:#.\-]{0,2}\s{0,3}"
_PATTERNS: tuple[tuple[FieldName, re.Pattern[str]], ...] = (
    (
        FieldName.TIN,
        re.compile(
            rf"(?:\bT\.?I\.?N\b|taxpayer identification|الرقم الضريبي|الرقم التعريفي الضريبي)"
            rf"\.?{_AFTER_LABEL}(?P<value>{_LONG_NUMBER})",
            re.IGNORECASE,
        ),
    ),
    (
        FieldName.ACCOUNT_NUMBER,
        re.compile(
            rf"(?:\baccount|\ba/c|\bacct?\b\.?|رقم الحساب){_AFTER_LABEL}(?P<value>{_LONG_NUMBER})",
            re.IGNORECASE,
        ),
    ),
    (
        FieldName.DOCUMENT_REFERENCE,
        re.compile(
            r"(?:\b(?:receipt|reference|ref|invoice|assessment|certificate|circular|declaration|"
            r"payment)\s{0,3}(?:no\.?|number|#)\s{0,3}[:#.\-]{0,2}\s{0,3}|رقم الإيصال\s{0,3}:?\s{0,3})"
            r"(?P<value>(?=[^\s]{0,40}\d)[A-Za-z0-9][A-Za-z0-9/.\-]{2,40})",
            re.IGNORECASE,
        ),
    ),
    (
        FieldName.DATE,
        re.compile(
            rf"(?<![\w/])(?P<value>{_D}{{1,2}}[/\-.]{_D}{{1,2}}[/\-.](?:{_D}{{4}}|{_D}{{2}})"
            rf"|{_D}{{4}}-{_D}{{2}}-{_D}{{2}}"
            rf"|{_D}{{1,2}}(?:st|nd|rd|th)?[ \-]{{0,2}}{_MONTH}[ ,\-]{{0,3}}{_D}{{2,4}}"
            rf"|{_MONTH}[ .]{{0,2}}{_D}{{1,2}}(?:st|nd|rd|th)?[ ,]{{1,3}}{_D}{{4}})(?![\w/])",
            re.IGNORECASE,
        ),
    ),
    (
        FieldName.RATE,
        re.compile(rf"(?<![\w.,|])(?P<value>{_MINUS}{_N}(?:[.,]{_D}{{1,20}})?\s?[%٪])"),
    ),
    (
        FieldName.AMOUNT,
        re.compile(
            rf"(?<![\w|])(?P<value>{_MINUS}{_CURRENCY}\s?{_MINUS}{_N}{_PARTS}{_TIMES}"
            rf"|{_MINUS}{_N}{_PARTS}{_TIMES}\s?(?:SSP|USD)\b(?!{_ITS_OWN_NUMBER}))"
        ),
    ),
)

# A value can be a piece of the number on the page: `SSP 1` of "SSP 1 250 000", `2%` of "12 1/2%".
_BETWEEN = r"\s{0,2}[.,;'’/٫٬\-–−]?\s{0,2}"
_GOES_ON_BEFORE_RE = re.compile(rf"\d{_BETWEEN}\Z")
_GOES_ON_AFTER_RE = re.compile(rf"{_BETWEEN}(?:\d|{_N}(?![^\W_]))")
_CURRENCY_FIRST_RE = re.compile(rf"{_MINUS}{_CURRENCY}")
# `_values_in` puts this in the place of each value that it has found.
_TAKEN = "\u00b7"
# Marks without a shape of their own. Those for the direction of writing can show 000,1 for 1,000.
UNSEEN_RE = re.compile(
    "[\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb"
    "\U000e0000-\U000e007f]"
)
_DASH_BEFORE_RE = re.compile(r"[\-–−—]\s*\Z")


def _has_sign_outside(name: FieldName, value: str, before: str, after: str) -> bool:
    """Tell whether a minus may belong to the value and is not in it, or is in it and joins two.

    `5,000 SSP` of "Refund - 5,000 SSP" has lost its minus. `-10%` of "5%-10%" has one too many. In
    accounts, brackets make an amount negative, but "a fine (SSP 500)" only explains.
    """
    if value[0] in "-–−" and before.endswith(_TAKEN):
        return True
    if dash := _DASH_BEFORE_RE.search(before):
        return not before[: dash.start()].rstrip().endswith(_TAKEN)
    return (
        name is FieldName.AMOUNT
        and before.rstrip().endswith("(")
        and after.lstrip().startswith(")")
        and ("," in value or (before.strip(), after.strip()) == ("(", ")"))
    )


def _is_part_of_number(name: FieldName, value: str, before: str, after: str) -> bool:
    # A quote shows the row without these marks, so "SSP 1" before one and "000" is a piece there.
    before, after = UNSEEN_RE.sub("", before), UNSEEN_RE.sub("", after)
    if name in {FieldName.AMOUNT, FieldName.RATE} and _has_sign_outside(name, value, before, after):
        return True
    if name is FieldName.AMOUNT and _CURRENCY_FIRST_RE.match(value):
        # The currency of "500 SSP 2024" may belong to the number before it.
        return _GOES_ON_AFTER_RE.match(after) is not None or before.rstrip()[-1:].isdigit()
    if name in {FieldName.AMOUNT, FieldName.RATE}:
        return _GOES_ON_BEFORE_RE.search(before) is not None
    return False


def _is_no_date(value: str) -> bool:
    """Tell whether the calendar lacks this date. SSRA writes the day before the month."""
    numbers = [int(number) for number in re.findall(r"\d+", western_digits(value))]
    month = next((i for i, name in enumerate(_MONTHS, 1) if name in value.lower()), None)
    if len(numbers) != (3 if month is None else 2):
        return True
    try:
        if month is not None:
            day, year = numbers
        elif numbers[0] > 999:
            year, month, day = numbers
        else:
            day, month, year = numbers
        return not 1900 <= datetime.date(year + 2000 * (year < 100), month, day).year <= 2100
    except ValueError:
        return True


class _Value(NamedTuple):
    """A value as it stands in a text."""

    name: FieldName
    text: str
    is_part: bool
    is_in_brackets: bool

    def is_like(self, other: _Value) -> bool:
        return self._replace(text=_plain(self.text)) == other._replace(text=_plain(other.text))


def _plain(text: str) -> str:
    return "".join(western_digits(text).split()).casefold()


def _values_in(text: str) -> list[tuple[int, _Value]]:
    """Return the values in the order in which they are printed, with the place of each."""
    left = text
    found: list[tuple[int, _Value]] = []
    for name, pattern in _PATTERNS:
        end = 0
        while match := pattern.search(left, end):
            start, end = match.span("value")
            # A value belongs to one field. In "TIN 123 SSP 50", 123 is no amount.
            left = left[:start] + _TAKEN * (end - start) + left[end:]
            value = match.group("value").strip()
            is_part = _is_part_of_number(name, value, left[:start], left[end:])
            is_in_brackets = left[:start].rstrip().endswith("(")
            found.append((start, _Value(name, value, is_part, is_in_brackets)))
    return sorted(found)


def _values_with_second(line: TextLine) -> Iterator[tuple[int, _Value, bool]]:
    """Return each value of a line, and whether the second reading has the same one at its place.

    In "tax SSP 100, penalty SSP 200" the second reading may have the two amounts the other way round.
    """
    second = _values_in(line.confirmation or "")
    for place, (start, value) in enumerate(_values_in(line.text)):
        yield start, value, place < len(second) and value.is_like(second[place][1])


def _status(name: FieldName, doubts: set[Doubt]) -> FieldStatus:
    if name in _ALWAYS_REVIEWED or doubts:
        return FieldStatus.REVIEW_REQUIRED
    return FieldStatus.USE_WITH_WARNING


class PageDoubts(NamedTuple):
    """What casts doubt on every value of a page."""

    page: PageReading
    language: str
    is_unreliable: bool
    has_arabic: bool

    @classmethod
    def of(cls, page: PageReading, reading: DocumentReading, *, language: str) -> PageDoubts:
        return cls(page, language, page.has_unreliable_numbers, reading.has_arabic_text)


class CheckedValue(NamedTuple):
    """A value of one line with its doubts."""

    start: int
    name: FieldName
    value: str
    status: FieldStatus
    doubts: list[Doubt]
    suggestion: str | None


def _doubts(found: _Value, is_confirmed: bool, line: TextLine, about: PageDoubts) -> set[Doubt]:
    name, value, is_part, _ = found
    page = about.page
    doubts = doubts_about_numbers(value, line.confirmation, is_value=True)
    if line.confirmation is not None and not is_confirmed:
        doubts.add(Doubt.SECOND_READING_DIFFERS)
    if is_part:
        doubts.add(Doubt.PART_OF_NUMBER)
    if name is FieldName.DATE and Doubt.LOOKALIKE not in doubts and _is_no_date(value):
        doubts.add(Doubt.NO_SUCH_DATE)
    if name in {FieldName.DATE, FieldName.DOCUMENT_REFERENCE, FieldName.TIN}:
        doubts.discard(Doubt.GROUPING)
    if name in _ALWAYS_REVIEWED:
        doubts.add(Doubt.IDENTITY)
    if line.confidence < LOWEST_CONFIDENCE:
        doubts.add(Doubt.LOW_CONFIDENCE)
    if about.language not in SUPPORTED_LANGUAGES:
        doubts.add(Doubt.LANGUAGE)
    if line.table is not None and not page.tables[line.table].is_regular:
        doubts.add(Doubt.IRREGULAR_TABLE)
    if page.hidden_words:
        doubts.add(Doubt.HIDDEN_TEXT)
    if about.is_unreliable:
        doubts.add(Doubt.UNRELIABLE_PAGE)
    if about.has_arabic and line.source is TextSource.OCR:
        doubts.add(Doubt.NO_SECOND_READING)
    return doubts


def _suggestion(value: str) -> str | None:
    suggested = western_digits(value)
    for word, number in lookalike_words(value, is_value=True):
        suggested = suggested.replace(word, number)
    return suggested if suggested != western_digits(value) else None


def checked_values(line: TextLine, about: PageDoubts) -> Iterator[CheckedValue]:
    """Return the values of a line in the order in which they are printed."""
    for start, found, is_confirmed in _values_with_second(line):
        doubts = _doubts(found, is_confirmed, line, about)
        yield CheckedValue(
            start=start,
            name=found.name,
            value=found.text,
            status=_status(found.name, doubts),
            doubts=sorted(doubts),
            suggestion=_suggestion(found.text),
        )


def extract_fields(reading: DocumentReading, *, language: str) -> tuple[list[ExtractedField], bool]:
    """Return the values that a person may want to use, and whether the document has more of them."""
    fields: list[ExtractedField] = []
    for page in reading.pages:
        about = PageDoubts.of(page, reading, language=language)
        for line in page.lines:
            for found in checked_values(line, about):
                if len(fields) == MAX_FIELDS:
                    return fields, True
                fields.append(
                    ExtractedField(
                        id=f"p{page.page}-f{len(fields) + 1}",
                        name=found.name,
                        value=found.value,
                        confidence=line.confidence,
                        source=line.source,
                        status=found.status,
                        page=page.page,
                        bbox=line.box,
                        doubts=found.doubts,
                        suggestion=found.suggestion,
                    )
                )
    return fields, False
