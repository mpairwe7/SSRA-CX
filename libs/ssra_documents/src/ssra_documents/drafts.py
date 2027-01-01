"""Turns readings into a draft that a person checks before any of it may enter the knowledge base.

A draft keeps the page, the place, the source and the doubts of every passage, so that a citation can
later be followed back to the picture of the page. Nothing here publishes anything: an approved
snapshot is made from the checked text only (`knowledge_admin`, four eyes).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from statistics import median
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from ssra_documents.numbers import (
    Doubt,
    doubts_about_numbers,
    is_same_text,
    numbers_in,
    with_likely_numbers,
)
from ssra_documents.reading import (
    Box,
    DocumentReading,
    ModelVersion,
    PageReading,
    Sha256,
    TextLine,
    TextSource,
)

_MARKDOWN_SIGNS = re.compile(r"([\\`*_<>\[\]|])")
# A minus would become a bullet, and `4.` the item of a list, which Markdown numbers by itself.
_LINE_START = re.compile(r"\A(\d{1,9}(?=[.)])|(?=[#+~\-]))")


class Passage(BaseModel):
    """A paragraph or one row of a table, with everything that is needed to trace it."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    page: int
    text: str
    bbox: Box
    table_row: int | None = None
    cells: list[str] | None = None
    """The same text cell by cell, because a cell may hold a bar too."""
    confidence: float
    """Of the least certain piece of text. It says nothing about numbers (ADR-058)."""
    doubts: list[Doubt]


class KnowledgeDraft(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    status: Literal["draft_not_reviewed"] = "draft_not_reviewed"
    document_sha256: Sha256
    title: Annotated[str, Field(min_length=1, max_length=300)]
    page_count: int
    pages_read: list[int]
    pages_missing: list[int]
    reading_ids: list[str]
    reader_version: str
    models: dict[str, ModelVersion]
    passages: list[Passage]


def _rows(lines: Iterable[TextLine]) -> list[list[TextLine]]:
    rows: list[list[TextLine]] = []
    for line in lines:
        if rows and rows[-1][0].row == line.row:
            rows[-1].append(line)
        else:
            rows.append([line])
    return rows


def _blocks(page: PageReading) -> list[tuple[int | None, list[TextLine]]]:
    """Return paragraphs, and table rows with their number, in the order of reading."""
    height = median([line.box.y2 - line.box.y1 for line in page.lines] or [0.0])
    blocks: list[tuple[int | None, list[TextLine]]] = []
    last_key: tuple[int, int] | None = None
    bottom = 0.0
    for row in _rows(page.lines):
        first = row[0]
        if first.table is not None and first.cell is not None:
            table_row = page.tables[first.table].cells[first.cell].row
            key = (first.table, table_row)
            if key == last_key:
                blocks[-1][1].extend(row)
            else:
                blocks.append((table_row, list(row)))
            last_key = key
            continue
        gap = first.box.y1 - bottom
        if blocks and last_key is None and -height < gap < 0.9 * height:
            blocks[-1][1].extend(row)
        else:
            blocks.append((None, list(row)))
        last_key = None
        bottom = max(line.box.y2 for line in row)
    return blocks


def _around(lines: Sequence[TextLine]) -> Box:
    return Box(
        x1=min(line.box.x1 for line in lines),
        y1=min(line.box.y1 for line in lines),
        x2=max(line.box.x2 for line in lines),
        y2=max(line.box.y2 for line in lines),
    )


def _cells(lines: Sequence[TextLine], page: PageReading) -> list[str]:
    """Return the texts of one table row by column, with empty places for merged cells."""
    table = page.tables[lines[0].table or 0]
    texts = [""] * table.columns
    for line in lines:
        column = table.cells[line.cell or 0].column
        if column < len(texts):
            texts[column] = f"{texts[column]} {line.text}".strip()
    return texts


def _doubts(line: TextLine, *, has_arabic: bool) -> set[Doubt]:
    doubts = doubts_about_numbers(line.text, line.second_text)
    if line.second_text is not None and not is_same_text(line.text, line.second_text):
        doubts.add(Doubt.SECOND_READING_DIFFERS)  # A lost "not" changes a rule as a number does.
    if has_arabic and line.source is TextSource.OCR and numbers_in(line.text):
        doubts.add(Doubt.NO_SECOND_READING)
    return doubts


def make_draft(readings: Sequence[DocumentReading], *, title: str) -> KnowledgeDraft:
    """Join the readings of one document. Raises ValueError if they do not belong together."""
    first = readings[0]
    for reading in readings:
        if (reading.document_sha256, reading.models, reading.reader_version) != (
            first.document_sha256,
            first.models,
            first.reader_version,
        ):
            raise ValueError("the readings are of different documents or from different readers")
    pages = sorted((page for reading in readings for page in reading.pages), key=lambda p: p.page)
    numbers = [page.page for page in pages]
    if len(set(numbers)) != len(numbers):
        raise ValueError("a page was read twice")
    passages: list[Passage] = []
    has_arabic = any(reading.has_arabic_text for reading in readings)
    for page in pages:
        has_unreliable_numbers = page.has_unreliable_numbers
        for index, (table_row, lines) in enumerate(_blocks(page), start=1):
            doubts = {d for line in lines for d in _doubts(line, has_arabic=has_arabic)}
            if page.hidden_words:
                doubts.add(Doubt.HIDDEN_TEXT)
            if has_unreliable_numbers and any(numbers_in(line.text) for line in lines):
                doubts.add(Doubt.UNRELIABLE_PAGE)
            if table_row is not None and not page.tables[lines[0].table or 0].is_regular:
                doubts.add(Doubt.IRREGULAR_TABLE)
            cells = None if table_row is None else _cells(lines, page)
            text = " ".join(line.text for line in lines) if cells is None else " | ".join(cells)
            passages.append(
                Passage(
                    id=f"{first.document_sha256[:12]}-p{page.page}-{index}",
                    page=page.page,
                    text=text,
                    bbox=_around(lines),
                    table_row=table_row,
                    cells=cells,
                    confidence=min(line.confidence for line in lines),
                    doubts=sorted(doubts),
                )
            )
    return KnowledgeDraft(
        document_sha256=first.document_sha256,
        title=title,
        page_count=first.page_count,
        pages_read=numbers,
        pages_missing=sorted(set(range(1, first.page_count + 1)) - set(numbers)),
        reading_ids=[reading.reading_id for reading in readings],
        reader_version=first.reader_version,
        models=first.models,
        passages=passages,
    )


def _shown(text: str) -> str:
    """Escape what Markdown would act on, and put the likely number beside each misread one."""
    return _MARKDOWN_SIGNS.sub(r"\\\1", with_likely_numbers(text))


def _ranges(pages: Sequence[int]) -> str:
    """Return 1, 2, 3, 7 as "1-3, 7"."""
    ranges: list[list[int]] = []
    for page in pages:
        if ranges and page == ranges[-1][1] + 1:
            ranges[-1][1] = page
        else:
            ranges.append([page, page])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in ranges)


def draft_as_markdown(draft: KnowledgeDraft) -> str:
    """Return the draft for the person who checks it against the pages."""
    out = [
        f"# {_shown(draft.title)}",
        "",
        "**Draft. Nobody has checked it. It must not be quoted or published.**",
        "",
        f"Document SHA-256 `{draft.document_sha256}`, read by version {draft.reader_version}.",
        "A line with (!) has numbers or cells that may be wrong: compare it with the page.",
    ]
    if draft.pages_missing:
        out += ["", f"Pages that were not read: {_ranges(draft.pages_missing)}."]
    page = 0
    in_table = False
    for passage in draft.passages:
        if passage.page != page:
            page = passage.page
            out += ["", f"## Page {page}"]
            in_table = False
        mark = " (!)" if passage.doubts else ""
        if passage.cells is None:
            out += ["", _LINE_START.sub(r"\1\\", _shown(passage.text).lstrip()) + mark]
            in_table = False
            continue
        # Markdown drops what stands behind the last bar, so the mark goes into the last cell.
        row = "| " + " | ".join(_shown(cell) for cell in passage.cells) + f"{mark} |"
        if not in_table or passage.table_row == 0:
            out += ["", row, "|" + " --- |" * len(passage.cells)]
            in_table = True
        else:
            out.append(row)
    return "\n".join(out) + "\n"
