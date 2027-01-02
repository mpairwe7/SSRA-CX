"""Turns what a Word or text file states into the form that crosses the gateway (ADR-063).

Such a file has no pages, and nobody draws one. So its text is one page with made-up places: one row
below the other. A file beyond the limits is refused. No part of it is left out without a word.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from reader.pages import DocumentRefusedError

# As long as a quote may be, and as many rows and letters as a document may have that takes questions
# (`ssra_documents.text`).
LONGEST_ROW = 400
MAX_ROWS = 3_000
MAX_LETTERS = 200_000
# Of the contract (`ssra_documents.reading`).
_LONGEST_LINE = 2_000
_MOST_LINES = 10_000
MAX_CELLS = _MOST_LINES
_MOST_TABLES = 200
_MOST_COLUMNS = 100

_ARABIC_RE = re.compile("[\u0600-\u06ff\u0750-\u077f\u08a0-\u08ff\ufb50-\ufdff\ufe70-\ufefc]")
# A hyphen that does not break can be a minus, and the rules for numbers know only the usual one.
_HYPHENS = str.maketrans("\u2010\u2011", "--")
# With one space between them, the numbers of two columns would look like one. No text has this mark.
_COLUMN = "\x1f"
_BETWEEN_NUMBERS_RE = re.compile(r"(?<=\d)\s+(?=\d)")
_TURNED_RE = re.compile("[\u202d\u202e]")
TURNED, TURNED_BACK = "\u202e", "\u202c"
"""Letters between these two marks are shown in the other direction: 1,000 looks like 000,1."""

_SENTENCE_END_RE = re.compile(
    r"(?P<word>[^\s.!?؟]{0,20})(?P<mark>[.!?؟])[\"'”’»)\]]{0,3} "
    r"(?=[\"'“‘«(\[]{0,3}(?P<next>[^\W\d_]))"
)
_ABBREVIATIONS = frozenset(
    "no nos mr mrs ms dr st co ltd inc jr sr vs pp vol art arts sec para cl ch fig ref tel acc acct "
    "approx dept est gen hon prof rev max min qty jan feb mar apr jun jul aug sep sept oct nov "
    "dec".split()
)
# A space between two words. Right before a number or behind it is no place to cut, so that
# "Account No. 12" and "SSP 1 250 000" stay whole.
_BETWEEN_WORDS_RE = re.compile(r"(?<=[^\W\d_][^\W\d_]) (?=[^\W\d_]{2})")
_BEFORE_A_NUMBER = 30
_BEHIND_A_NUMBER = 5


@dataclass
class Row:
    """A paragraph or a typed row. A tab or a wide gap between two numbers parts two columns."""

    text: str
    heading: int | None = None
    size: float = 0.0
    """The size of its smallest letters, in half points."""
    is_bold: bool = False
    """Whether all its letters are bold."""
    is_title: bool = False
    """Whether it is the title of the file, and not only a heading."""
    is_unclear: bool = False
    """Whether its numbers can be meant in another way too. Then nothing confirms them."""


@dataclass
class Cell:
    row: int
    column: int
    content: list[Row]
    row_span: int = 1
    column_span: int = 1


@dataclass
class Grid:
    """A table. `is_regular` is false when its rows do not have the same width."""

    rows: int
    columns: int
    is_regular: bool
    cells: list[Cell]


def _too_large() -> DocumentRefusedError:
    return DocumentRefusedError("too_large_to_open")


def kept_turned(pieces: Iterable[str]) -> Iterator[str]:
    """Put the mark that turns letters round before each later piece of a text that has it.

    It can have ended before. Then the numbers of these pieces get a doubt too many.
    """
    mark = ""
    for piece in pieces:
        yield mark + piece
        if found := _TURNED_RE.search(piece):
            mark = found.group()


def _sentence_ends(text: str) -> Iterator[int]:
    """Yield the places of the spaces between two sentences."""
    for found in _SENTENCE_END_RE.finditer(text):
        word = found["word"].casefold()
        # "J. Garang", "No. 4711" and "12. Fees" go on after the point.
        goes_on = found["mark"] == "." and (
            len(word) < 2 or word in _ABBREVIATIONS or (word.isdecimal() and len(word) < 4)
        )
        if not goes_on and not found["next"].islower():
            yield found.end() - 1


def _word_ends(text: str) -> Iterator[int]:
    """Yield the places of the spaces between two words that belong to no number."""
    for found in _BETWEEN_WORDS_RE.finditer(text):
        place = found.start()
        if not re.search(r"\d", text[max(0, place - _BEHIND_A_NUMBER) : place + _BEFORE_A_NUMBER]):
            yield place


def _short_rows(text: str) -> Iterator[str]:
    """Split a long paragraph where sentences end, or else between two words.

    A sentence full of numbers stays as it is, up to the longest line of the contract. `text_of` knows
    its values and cuts beside them.
    """
    while len(text) > LONGEST_ROW:
        near = text[: LONGEST_ROW + _BEFORE_A_NUMBER]
        places = [place for place in _sentence_ends(near) if place <= LONGEST_ROW]
        places = places or [place for place in _word_ends(near) if place <= LONGEST_ROW]
        if places:
            cut = places[-1]
        else:
            far = text[: _LONGEST_LINE + _BEFORE_A_NUMBER]
            cut = min([*_sentence_ends(far), *_word_ends(far)], default=len(text))
        if cut > _LONGEST_LINE:
            raise _too_large()
        yield text[:cut]
        text = text[cut + 1 :]
    if text:
        yield text


def _rows_of(row: Row) -> Iterator[list[str]]:
    """Yield the columns of each short row, mostly only one."""

    def gap(found: re.Match[str]) -> str:
        return " " if len(found.group()) == 1 and found.group() not in "\t\r\n" else _COLUMN

    if len(row.text) > 10 * MAX_LETTERS:
        raise _too_large()
    marked = _BETWEEN_NUMBERS_RE.sub(gap, row.text.translate(_HYPHENS))
    plain = _COLUMN.join(" ".join(column.split()) for column in marked.split(_COLUMN))
    for short in kept_turned(_short_rows(plain)):
        yield list(kept_turned(short.split(_COLUMN)))


class _Page:
    def __init__(self) -> None:
        self.lines: list[dict[str, Any]] = []
        self.tables: list[dict[str, Any]] = []
        self._height = self._row = self._letters = self._cells = 0

    def _grow(self, rows: int) -> int:
        """Make room for some rows, and return the place of the first."""
        top = self._height
        self._height += rows
        if self._height > MAX_ROWS:
            raise _too_large()
        return top

    def _add_lines(self, texts: list[str], row: Row, top: int, **place: int) -> None:
        for text in texts:
            self._letters += len(text)
            if self._letters > MAX_LETTERS or len(self.lines) == _MOST_LINES:
                raise _too_large()
            if len(text) > _LONGEST_LINE:
                raise _too_large()
            self.lines.append(
                {
                    "text": text,
                    "box": _box(top, 1),
                    "confidence": 1.0,
                    "source": "file_only",
                    "script": "arabic" if _ARABIC_RE.search(text) else "latin",
                    "row": self._row,
                    "heading": row.heading,
                    "second_text": "" if row.is_unclear else None,
                    **place,
                }
            )
        self._row += 1

    def add_row(self, row: Row) -> None:
        for texts in _rows_of(row):
            self._add_lines(texts, row, self._grow(1))

    def add_table(self, grid: Grid) -> None:
        if len(self.tables) == _MOST_TABLES or grid.columns > _MOST_COLUMNS:
            raise _too_large()
        self._cells += len(grid.cells)
        if self._cells > MAX_CELLS:
            raise _too_large()
        top = self._grow(grid.rows)
        for number, cell in enumerate(grid.cells):
            for row in cell.content:
                for texts in _rows_of(row):
                    place = {"table": len(self.tables), "cell": number}
                    self._add_lines(texts, row, top + cell.row, **place)
        self.tables.append(
            {
                "box": _box(top, grid.rows),
                "rows": grid.rows,
                "columns": grid.columns,
                "is_regular": grid.is_regular,
                "cells": [
                    {
                        "row": cell.row,
                        "column": cell.column,
                        "row_span": cell.row_span,
                        "column_span": cell.column_span,
                    }
                    for cell in grid.cells
                ],
            }
        )


def _box(top: int, rows: int) -> dict[str, int]:
    """Return a made-up place. The lowest row still is on the longest page of the contract."""
    return {"x1": 0, "y1": 6 * top, "x2": 1_000, "y2": 6 * (top + rows) - 2}


def page_with(
    blocks: Iterable[Row | Grid], *, hidden_words: int = 0, unread_pictures: int = 0
) -> dict[str, Any]:
    """Return the page with these paragraphs and tables, as the contract has it."""
    page = _Page()
    for block in blocks:
        if isinstance(block, Row):
            page.add_row(block)
        else:
            page.add_table(block)
    return {
        "page": 1,
        "width": 1_000,
        "height": 6 * MAX_ROWS,
        "origin": "native",
        "quarter_turns": 0,
        "slant_degrees": 0.0,
        "sharpness": 0.0,
        "hidden_words": hidden_words,
        "unread_pictures": unread_pictures,
        "lines": page.lines,
        "tables": page.tables,
    }
