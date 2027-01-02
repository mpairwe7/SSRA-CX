"""Reads a plain text file as it was typed, and a table in it cell by cell (ADR-063).

Whatever the text is, a web page or a program, its letters are shown and nothing in it is followed.
"""

from __future__ import annotations

import csv
import io
import re
from typing import Any

from reader.pages import DocumentRefusedError
from reader.stated import MAX_LETTERS, Cell, Grid, Row, kept_turned, page_with

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
# The comma comes last, because it also stands in numbers and in sentences.
_SEPARATORS = "\t;|,"
_IN_QUOTES_RE = re.compile(r'(?:\A|(?<=[,\r\n]))"[^"]*(?:""[^"]*)*"')
_COMMA_IN_A_SENTENCE_RE = re.compile(r",[^\S\r\n]")
# The comma of 45,000 or of 45,50, unless it parts two cells.
_COMMA_IN_A_NUMBER_RE = re.compile(r"(?<=\d),(?=\d)")
# No cell has the amount 000, so this one is the end of 45,000.
_END_OF_A_NUMBER_RE = re.compile(r"(?<=\d),0\d\d(?!\d)")
_COMMA_BETWEEN_CELLS_RE = re.compile(r"(?<!\d),(?=\S)|,(?=[^\s\d])")


def letters_in(data: bytes) -> str | None:
    """Return the text, or None if the bytes are more than text (`ssra_documents.sniff_kind`)."""
    encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError:
        return None
    return text if text and not _CONTROL_RE.search(text) else None


def _has_other_commas(text: str) -> bool:
    """Tell whether a comma may stand in a number or in a sentence, and not between two cells."""
    bare = _IN_QUOTES_RE.sub('""', text).lstrip()
    if _COMMA_IN_A_SENTENCE_RE.search(bare) or _END_OF_A_NUMBER_RE.search(bare):
        return True
    names = re.split(r"[\r\n]", bare, maxsplit=1)[0].split(",")
    # Below the names of columns, 4,90 are two cells. Without them it may be one number.
    has_names = len(names) > 1 and all(one.strip() and not re.search(r"\d", one) for one in names)
    return not has_names and bool(_COMMA_IN_A_NUMBER_RE.search(bare))


def _may_have_cells(line: str) -> bool:
    """Tell whether a number of a typed row may be two cells, as in "Rent,100,200"."""
    bare = _IN_QUOTES_RE.sub('""', line)
    return bool(_COMMA_BETWEEN_CELLS_RE.search(bare) and _COMMA_IN_A_NUMBER_RE.search(bare))


def _table_in(text: str) -> list[list[str]] | None:
    """Return the cells if every row has the same number of them, at least two rows with two."""
    for separator in _SEPARATORS:
        if separator == "," and _has_other_commas(text):
            continue
        try:
            rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=separator))
        except csv.Error:
            continue
        rows = [row for row in rows if any(cell.strip() for cell in row)]
        if len(rows) > 1 and len(rows[0]) > 1 and len({len(row) for row in rows}) == 1:
            return rows
    return None


def text_page(data: bytes) -> dict[str, Any]:
    """Return the one page of a text file, or raise `DocumentRefusedError`."""
    text = letters_in(data)
    if text is None:
        raise DocumentRefusedError("unreadable_document")
    if len(text) > MAX_LETTERS:
        raise DocumentRefusedError("too_large_to_open")
    table = _table_in(text)
    if table is None:
        lines = re.split(r"[\r\n]+", text)
        return page_with(Row(line, is_unclear=_may_have_cells(line)) for line in lines)
    cells = [
        Cell(row, column, [Row(content)])
        for row, contents in enumerate(table)
        for column, content in enumerate(kept_turned(contents))
    ]
    return page_with([Grid(len(table), len(table[0]), True, cells)])
