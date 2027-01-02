"""Reads a plain text file as it was typed, and a table in it cell by cell (ADR-063).

Whatever the text is, a web page or a program, its letters are shown and nothing in it is followed.
"""

from __future__ import annotations

import csv
import io
import re
from typing import Any

from reader.pages import DocumentRefusedError
from reader.stated import MAX_LETTERS, Cell, Grid, Row, page_with

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
# The comma comes last, because it also stands in numbers and in sentences.
_SEPARATORS = "\t;|,"


def letters_in(data: bytes) -> str | None:
    """Return the text, or None if the bytes are more than text (`ssra_documents.sniff_kind`)."""
    encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    try:
        text = data.decode(encoding)
    except UnicodeDecodeError:
        return None
    return text if text and not _CONTROL_RE.search(text) else None


def _table_in(text: str) -> list[list[str]] | None:
    """Return the cells if every row has the same number of them, at least two rows with two."""
    for separator in _SEPARATORS:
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
        return page_with(Row(line) for line in re.split(r"[\r\n]+", text))
    cells = [
        Cell(row, column, [Row(content)])
        for row, contents in enumerate(table)
        for column, content in enumerate(contents)
    ]
    return page_with([Grid(len(table), len(table[0]), True, cells)])
