"""The printed rows of a document, as the questions about it need them (ADR-061, ADR-063).

A row keeps what was read, with the values and doubts that `fields.py` finds. It is data of a stranger:
the rules compare its words and quote it, and nothing acts on what it says.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from collections.abc import Iterator, Sequence
from itertools import pairwise
from statistics import median
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from ssra_documents.fields import (
    LOWEST_CONFIDENCE,
    SUPPORTED_LANGUAGES,
    UNSEEN_RE,
    CheckedValue,
    FieldName,
    FieldStatus,
    PageDoubts,
    checked_values,
)
from ssra_documents.numbers import (
    Doubt,
    doubts_about_numbers,
    is_same_text,
    lookalike_words,
    numbers_in,
)
from ssra_documents.reading import DocumentReading, PageReading, TextLine, TextSource

MAX_QUOTE = 400
# A page of dense print has about 5,000 letters. Beyond these limits a document takes no questions, so
# that one question never keeps a processor busy for long.
MAX_LETTERS = 200_000
MAX_VALUES = 3_000
MAX_ROWS = 3_000

# The first rows of the first page, where a paper says what it is.
_ROWS_AT_THE_TOP = 8
_LARGE_PRINT = 1.3
# Between two cells of a file without a picture. With a space, 100 200 300 would look like one number.
_BAR = " | "
_ENDS_AS_NUMBER_RE = re.compile(r"\d[.,]?$")

_BREAKS_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class QuotedValue(_Strict):
    """A value in a quote. `suggestion` is for a person to confirm and never replaces `value`."""

    name: FieldName
    value: Annotated[str, Field(min_length=1, max_length=200)]
    status: FieldStatus
    doubts: list[Doubt]
    suggestion: str | None


class PrintedRow(_Strict):
    page: Annotated[int, Field(ge=1)]
    text: Annotated[str, Field(min_length=1, max_length=MAX_QUOTE)]
    is_doubted: bool
    values: list[QuotedValue]
    may_name_paper: bool = False
    """Whether it stands at the top of the first page or is larger than the other print."""
    heading: int | None = None
    """The level of a heading, with 1 for the title, the main parts and large print."""
    header: int | None = None
    """For a row of a table with several cells: the place of the row that names its columns."""


class DocumentText(_Strict):
    version: Literal["1"] = "1"
    reader_version: str
    rows: Annotated[list[PrintedRow], Field(min_length=1)]


def without_unseen(text: str) -> str:
    """Return what a person sees on the paper: no control characters and no marks of direction."""
    return UNSEEN_RE.sub("", _BREAKS_RE.sub(" ", text)).strip()


def _printed_lines(page: PageReading) -> list[list[TextLine]]:
    """Return the pieces of each printed line, and those of each row of a table, in reading order."""
    lines: list[list[TextLine]] = []
    last: tuple[int | None, int] | None = None
    for line in page.lines:
        if line.table is not None and line.cell is not None:
            place = (line.table, page.tables[line.table].cells[line.cell].row)
        else:
            place = (None, line.row)
        if place == last:
            lines[-1].append(line)
        else:
            lines.append([line])
        last = place
    return lines


def _middle(line: TextLine) -> float:
    return (line.box.y1 + line.box.y2) / 2


def _is_only_a_value(text: str) -> bool:
    return bool(numbers_in(text)) and len(text.split()) <= 4


def _with_values_beside(lines: list[list[TextLine]]) -> list[list[TextLine]]:
    """Join a label with the value that is printed beside it.

    The reader takes "Total paid" and "SSP 45,500" at two edges of a page for two columns, and then
    gives them different rows. Only a label that ends with a colon, or a short one beside a number, is
    joined. So two columns of sentences stay apart.
    """
    free = {i: line[0] for i, line in enumerate(lines) if len(line) == 1 and line[0].table is None}
    by_height = sorted((_middle(line), i) for i, line in free.items())
    joined: dict[int, int] = {}
    taken: set[int] = set()
    for i, label in free.items():
        text = label.text.rstrip()
        if i in taken or numbers_in(text) or len(text.split()) > 5:
            continue
        reach = 0.5 * (label.box.y2 - label.box.y1)
        first = bisect_left(by_height, (_middle(label) - reach, -1))
        beside: list[tuple[float, int]] = []
        for height, k in by_height[first : first + 8]:
            other = free[k]
            gap = max(other.box.x1 - label.box.x2, label.box.x1 - other.box.x2)
            if (
                height <= _middle(label) + reach
                and gap > 0
                and k not in taken
                and k not in joined
                and (
                    _is_only_a_value(other.text)
                    or (text.endswith(":") and not other.text.rstrip().endswith(":"))
                )
            ):
                beside.append((gap, k))
        if beside:
            joined[i] = min(beside)[1]
            taken.add(joined[i])
    return [
        [*line, *(lines[joined[i]] if i in joined else [])]
        for i, line in enumerate(lines)
        if i not in taken
    ]


def _places_to_cut(text: str, values: list[CheckedValue]) -> Iterator[tuple[int, int, bool]]:
    """Yield the parts of a line that fit into a quote, and whether one begins or ends inside a word.

    No part ends inside a value, because each value is shorter than a part.
    """
    inside = {
        place
        for value in values
        for place in range(value.start + 1, value.start + len(value.value))
    }
    start, was_cut = 0, False
    while len(text) - start > MAX_QUOTE:
        places = [p for p in range(start + MAX_QUOTE, start, -1) if p not in inside]
        space = next((place for place in places if text[place] == " "), None)
        end, is_cut = (places[0], True) if space is None else (space, False)
        yield start, end, is_cut or was_cut
        start, was_cut = end, is_cut
    yield start, len(text), was_cut


class _Part:
    """A piece of a printed line that is short enough for a quote."""

    def __init__(
        self, text: str, values: list[CheckedValue], is_doubted: bool, column: int | None
    ) -> None:
        self.text = text
        self.values = values
        self.is_doubted = is_doubted or any(value.doubts for value in values)
        self.column = column
        """The cell or the column, if the file states it. Without a picture nobody sees the gap."""


def _gap(before: _Part, after: _Part) -> str:
    if before.column != after.column:
        return _BAR
    # One cell may have "100" and below it "200", and that is not 100 200.
    are_numbers = _ENDS_AS_NUMBER_RE.search(before.text) and after.text[0].isdigit()
    return _BAR if before.column is not None and are_numbers else " "


def _joined(parts: Sequence[_Part]) -> str:
    return parts[0].text + "".join(_gap(a, b) + b.text for a, b in pairwise(parts))


def _has_number(text: str) -> bool:
    return bool(numbers_in(text) or lookalike_words(text))


def _may_be_misread(line: TextLine, about: PageDoubts) -> tuple[bool, bool]:
    """Say whether the words of a line may be wrong, and whether its numbers may be."""
    second = line.confirmation
    words = line.confidence < LOWEST_CONFIDENCE or about.language not in SUPPORTED_LANGUAGES
    if second is not None and not is_same_text(line.text, second):
        words = True
    numbers = (
        bool(doubts_about_numbers(line.text, second))
        or about.is_unreliable
        or bool(about.page.hidden_words)
        or (about.has_arabic and line.source is TextSource.OCR)
        or (line.table is not None and not about.page.tables[line.table].is_regular)
    )
    return words, numbers


def _parts(line: TextLine, nth: int, about: PageDoubts) -> Iterator[_Part]:
    """Yield the parts of a piece of text, which is the nth of its printed line."""
    column = None
    if line.source is TextSource.FILE_ONLY:
        column = nth if line.cell is None else line.cell
    values = list(checked_values(line, about))
    words_doubted, numbers_doubted = _may_be_misread(line, about)
    for start, end, is_cut in _places_to_cut(line.text, values):
        text = without_unseen(line.text[start:end])
        if text:
            yield _Part(
                text,
                [value for value in values if start <= value.start < end],
                is_cut or words_doubted or (numbers_doubted and _has_number(text)),
                column,
            )


def _quotable(parts: Iterator[_Part]) -> Iterator[list[_Part]]:
    """Put as many parts of one printed line together as a quote may have."""
    together: list[_Part] = []
    length = 0
    for part in parts:
        gap = len(_gap(together[-1], part)) if together else 0
        if together and length + gap + len(part.text) > MAX_QUOTE:
            yield together
            together, length, gap = [], 0, 0
        together.append(part)
        length += gap + len(part.text)
    if together:
        yield together


def _header_of(lines: list[list[TextLine]], page: PageReading) -> dict[int, int]:
    """Return the line with the names of the columns for each table that has one."""
    headers: dict[int, int] = {}
    for i, line in enumerate(lines):
        first = line[0]
        if first.table is None or first.cell is None or first.table in headers:
            continue
        if (
            page.tables[first.table].cells[first.cell].row == 0
            and len({piece.cell for piece in line}) > 1
            and not any(_has_number(piece.text) for piece in line)
        ):
            headers[first.table] = i
    return headers


def text_of(reading: DocumentReading, *, language: str) -> DocumentText | None:
    """Return the printed rows of a reading, or None if it has none or is too long for questions."""
    if sum(len(line.text) for page in reading.pages for line in page.lines) > MAX_LETTERS:
        return None
    rows: list[PrintedRow] = []
    values = 0
    for page in reading.pages:
        about = PageDoubts.of(page, reading, language=language)
        lines = _with_values_beside(_printed_lines(page))
        headers = _header_of(lines, page)
        height = median([line.box.y2 - line.box.y1 for line in page.lines] or [0.0])
        places: dict[int, int] = {}
        for i, line in enumerate(lines):
            table = line[0].table
            header = headers.get(table) if table is not None else None
            is_large = max(p.box.y2 - p.box.y1 for p in line) > _LARGE_PRINT * height
            heading = min((p.heading for p in line if p.heading), default=1 if is_large else None)
            for together in _quotable(
                part for nth, piece in enumerate(line) for part in _parts(piece, nth, about)
            ):
                places.setdefault(i, len(rows))
                values += sum(len(part.values) for part in together)
                if values > MAX_VALUES or len(rows) == MAX_ROWS:
                    return None
                rows.append(
                    PrintedRow(
                        page=page.page,
                        text=_joined(together),
                        is_doubted=any(part.is_doubted for part in together),
                        values=[
                            QuotedValue(
                                name=value.name,
                                value=without_unseen(value.value),
                                status=value.status,
                                doubts=value.doubts,
                                suggestion=value.suggestion,
                            )
                            for part in together
                            for value in part.values
                        ],
                        may_name_paper=is_large
                        or (page is reading.pages[0] and i < _ROWS_AT_THE_TOP),
                        heading=heading,
                        # In a row of two cells the left one is the name of the right one.
                        header=places.get(header)
                        if header is not None
                        and header != i
                        and len({piece.cell for piece in line}) > 2
                        else None,
                    )
                )
    return DocumentText(reader_version=reading.reader_version, rows=rows) if rows else None
