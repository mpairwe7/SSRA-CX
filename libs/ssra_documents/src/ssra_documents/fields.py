"""Takes named values out of a reading and says how far each may be used.

The rule for values that matter is fixed in code and no setting can relax it: an amount, a rate, a date
or a reference is at best `use_with_warning`, and a value that names a person, a taxpayer or an account
is always `review_required`. Only the decision of a person in the staff viewer gives `auto_use`.
"""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from ssra_documents.numbers import (
    Doubt,
    doubts_about_numbers,
    lookalike_words,
    western_digits,
)
from ssra_documents.reading import Box, DocumentReading, PageReading, TextLine, TextSource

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
_D = r"[\doOlIiızZsSB|]"
_N = rf"(?:\d{_D}*|{_D}*\d{_D}*)"
# The same as a whole word of at least two characters, as the groups of a long number are.
_GROUP = rf"(?=[^\s\-]*\d){_D}{{2,}}(?![^\W_])"
_LONG_NUMBER = rf"{_GROUP}(?:[ \-]{_GROUP}){{0,6}}"
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|"
    r"sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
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
            rf"(?:\baccount|\ba/c|رقم الحساب){_AFTER_LABEL}(?P<value>{_LONG_NUMBER})",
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
        re.compile(rf"(?<![\w.,])(?P<value>{_N}(?:[.,]{_D}+)?\s?[%٪])"),
    ),
    (
        FieldName.AMOUNT,
        re.compile(
            rf"(?<!\w)(?P<value>(?:SSP|USD|US\$|\$|£)\s?{_N}(?:[.,]{_D}+)*"
            rf"|{_N}(?:[.,]{_D}+)*\s?(?:SSP|USD)\b)"
        ),
    ),
)


def _status(name: FieldName, doubts: set[Doubt]) -> FieldStatus:
    if name in _ALWAYS_REVIEWED or doubts:
        return FieldStatus.REVIEW_REQUIRED
    return FieldStatus.USE_WITH_WARNING


def _doubts(
    name: FieldName, value: str, line: TextLine, page: PageReading, language: str
) -> set[Doubt]:
    doubts = doubts_about_numbers(value, line.second_text, is_value=True)
    if Doubt.SECOND_READING_DIFFERS in doubts and line.second_text is not None:
        # The second reading covers the whole line, so ask only whether this value is in it.
        wanted = "".join(re.findall(r"\d", western_digits(value)))
        if wanted in "".join(re.findall(r"[\d]", western_digits(line.second_text))):
            doubts.discard(Doubt.SECOND_READING_DIFFERS)
    if name in {FieldName.DATE, FieldName.DOCUMENT_REFERENCE, FieldName.TIN}:
        doubts.discard(Doubt.GROUPING)
    if name in _ALWAYS_REVIEWED:
        doubts.add(Doubt.IDENTITY)
    if line.confidence < LOWEST_CONFIDENCE:
        doubts.add(Doubt.LOW_CONFIDENCE)
    if language not in SUPPORTED_LANGUAGES:
        doubts.add(Doubt.LANGUAGE)
    if line.table is not None and not page.tables[line.table].is_regular:
        doubts.add(Doubt.IRREGULAR_TABLE)
    if page.hidden_words:
        doubts.add(Doubt.HIDDEN_TEXT)
    return doubts


def _suggestion(value: str) -> str | None:
    suggested = western_digits(value)
    for word, number in lookalike_words(value, is_value=True):
        suggested = suggested.replace(word, number)
    return suggested if suggested != western_digits(value) else None


def extract_fields(reading: DocumentReading, *, language: str) -> list[ExtractedField]:
    """Return the values that a person may want to use, in the order of reading."""
    fields: list[ExtractedField] = []
    for page in reading.pages:
        for line in page.lines:
            left = line.text
            for name, pattern in _PATTERNS:
                while match := pattern.search(left):
                    start, end = match.span("value")
                    # A value belongs to one field. In "TIN 123 SSP 50", 123 is no amount.
                    left = left[:start] + "\u00b7" * (end - start) + left[end:]
                    value = match.group("value").strip()
                    doubts = _doubts(name, value, line, page, language)
                    fields.append(
                        ExtractedField(
                            id=f"p{page.page}-f{len(fields) + 1}",
                            name=name,
                            value=value,
                            confidence=line.confidence,
                            source=line.source,
                            status=_status(name, doubts),
                            page=page.page,
                            bbox=line.box,
                            doubts=sorted(doubts),
                            suggestion=_suggestion(value),
                        )
                    )
                    if len(fields) >= MAX_FIELDS:
                        return fields
    return fields
