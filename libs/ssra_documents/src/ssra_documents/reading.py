"""What the document reader returns, exactly as it crosses the gateway (ADR-058, ADR-063).

A reading is untrusted data. It states what a page shows, not what is true, and no model of SSRA
Assist gets it as an instruction. `second_text` is another reading of the same place: for scanned
text by another model, for text that the file states by the model that looked at the page. An empty
one means that other readings exist and none of them confirms the numbers of the line.

A Word or text file has no pages and no picture. Its reading is one page with made-up places, no model
took part in it, and each line says that only the file states it.
"""

from __future__ import annotations

import codecs
import json
import re
from enum import StrEnum
from functools import cache
from importlib.resources import files
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from ssra_documents.numbers import page_is_unreliable

CONTRACT_VERSION = "1"
READINGS_ROUTE = "/v1/document-readings"
READER_ROUTE = "/v1/read"

MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
MAX_PAGES = 20
MAX_READING_BYTES = 8 * 1024 * 1024
MAX_LINES_PER_PAGE = 10_000
MAX_ROWS_PER_TABLE = 3_000
# A page that a person could look at has less: lines, tables, rows of a table and cells of a table.
_MOST_ON_A_REAL_PAGE = (3_000, 50, 500, 5_000)

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Share = Annotated[float, Field(ge=0, le=1)]
Position = Annotated[float, Field(ge=-50, le=20_000)]


class DocumentKind(StrEnum):
    PDF = "pdf"
    JPEG = "jpeg"
    PNG = "png"
    WEBP = "webp"
    TIFF = "tiff"
    DOCX = "docx"
    TEXT = "text"


MEDIA_TYPES: dict[DocumentKind, str] = {
    DocumentKind.PDF: "application/pdf",
    DocumentKind.JPEG: "image/jpeg",
    DocumentKind.PNG: "image/png",
    DocumentKind.WEBP: "image/webp",
    DocumentKind.TIFF: "image/tiff",
    DocumentKind.DOCX: "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    DocumentKind.TEXT: "text/plain",
}
# Files that state their text and have no page that a model could look at.
KINDS_WITHOUT_A_PICTURE = frozenset({DocumentKind.DOCX, DocumentKind.TEXT})

_LIST_OF_A_ZIP_FILE = b"PK\x05\x06"
# An entry in that list has 46 bytes before its name.
_PARTS_OF_A_WORD_FILE = (
    re.compile(rb"PK\x01\x02.{42}\[Content_Types\]\.xml", re.DOTALL),
    re.compile(rb"PK\x01\x02.{42}word/document\d{0,3}\.xml", re.DOTALL),
)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
# The reader takes no text that is longer, and it looks at each letter itself.
_ENOUGH_OF_A_TEXT = 1024 * 1024


def _is_word_file(data: bytes) -> bool:
    """Tell whether a zip file lists the parts of a Word file. Nothing is unpacked for that.

    The reader looks at everything else, in a process that reaches nothing.
    """
    end = data.rfind(_LIST_OF_A_ZIP_FILE)
    if not data.startswith(b"PK\x03\x04") or end < 0:
        return False
    listed = data[int.from_bytes(data[end + 16 : end + 20], "little") : end]
    return all(part.search(listed) for part in _PARTS_OF_A_WORD_FILE)


def _is_text(data: bytes) -> bool:
    """Tell whether the bytes are letters and nothing else, as far as a text may go."""
    encoding = "utf-16" if data[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig"
    try:
        text = codecs.getincrementaldecoder(encoding)().decode(
            data[:_ENOUGH_OF_A_TEXT], final=len(data) <= _ENOUGH_OF_A_TEXT
        )
    except UnicodeDecodeError:
        return False
    return bool(text) and _CONTROL_RE.search(text) is None


def sniff_kind(data: bytes) -> DocumentKind | None:
    """Return the kind that the bytes state. File names and headers of a sender do not count.

    HTML, RTF and programs that are text are text here. They are shown as they were typed.
    """
    if data.startswith(b"%PDF-"):
        return DocumentKind.PDF
    if data.startswith(b"\xff\xd8\xff"):
        return DocumentKind.JPEG
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return DocumentKind.PNG
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return DocumentKind.WEBP
    if data[:4] in (b"II*\x00", b"MM\x00*"):
        return DocumentKind.TIFF
    if _is_word_file(data):
        return DocumentKind.DOCX
    return DocumentKind.TEXT if _is_text(data) else None


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Box(_Strict):
    """Position on the upright page, in pixels from its top left corner."""

    x1: Position
    y1: Position
    x2: Position
    y2: Position


class TextSource(StrEnum):
    VECTOR_GLYPH = "vector_glyph"
    """The file states the text, and the page shows the same."""
    OCR = "ocr_inset"
    """A model read the text from the picture of the page."""
    FILE_ONLY = "file_only"
    """The file states the text, and nobody looked at a page. Only Word and text files have it."""


class Script(StrEnum):
    LATIN = "latin"
    ARABIC = "arabic"


# Letters after such a mark stand in the other direction: 1,000 looks like 000,1.
_TURNED_RE = re.compile("[\u202d\u202e]")


class TextLine(_Strict):
    """One piece of printed text. Pieces with the same `row` stand on one printed line."""

    text: Annotated[str, Field(min_length=1, max_length=2_000)]
    box: Box
    confidence: Share
    source: TextSource
    script: Script
    row: Annotated[int, Field(ge=0)]
    second_text: Annotated[str, Field(max_length=2_000)] | None = None
    table: Annotated[int, Field(ge=0)] | None = None
    cell: Annotated[int, Field(ge=0)] | None = None
    heading: Annotated[int, Field(ge=1, le=9)] | None = None
    """The level of a heading, with 1 for the title and the main parts. Only a Word file states it."""

    @property
    def confirmation(self) -> str | None:
        """What confirms the numbers of the line, or None if nothing does.

        Nobody can misread what only the file states, so it confirms itself, unless the reader says
        that the numbers can be meant in another way too.
        """
        if self.source is not TextSource.FILE_ONLY or self.second_text is not None:
            return self.second_text
        return "" if _TURNED_RE.search(self.text) else self.text


class TableCell(_Strict):
    row: Annotated[int, Field(ge=0, le=MAX_ROWS_PER_TABLE)]
    column: Annotated[int, Field(ge=0, le=100)]
    row_span: Annotated[int, Field(ge=1, le=MAX_ROWS_PER_TABLE)] = 1
    column_span: Annotated[int, Field(ge=1, le=100)] = 1


class Table(_Strict):
    """A table whose lines are printed. Its text is in the lines that name it and a cell."""

    box: Box
    rows: Annotated[int, Field(ge=1, le=MAX_ROWS_PER_TABLE)]
    columns: Annotated[int, Field(ge=1, le=100)]
    is_regular: bool
    cells: Annotated[list[TableCell], Field(max_length=MAX_LINES_PER_PAGE)]


class PageOrigin(StrEnum):
    SCAN = "scan"
    NATIVE = "native"
    MIXED = "mixed"


class PageReading(_Strict):
    page: Annotated[int, Field(ge=1, le=10_000)]
    width: Annotated[int, Field(ge=1, le=20_000)]
    height: Annotated[int, Field(ge=1, le=20_000)]
    origin: PageOrigin
    quarter_turns: Annotated[int, Field(ge=0, le=3)]
    slant_degrees: Annotated[float, Field(ge=-10, le=10)]
    sharpness: Annotated[float, Field(ge=0)]
    hidden_words: Annotated[int, Field(ge=0)]
    """Words that the file states but the page does not show. Their text is never passed on."""
    unread_pictures: Annotated[int, Field(ge=0)] = 0
    """Pictures in a Word file. Nobody has looked for words in them."""
    lines: Annotated[list[TextLine], Field(max_length=MAX_LINES_PER_PAGE)]
    tables: Annotated[list[Table], Field(max_length=200)]

    def has_more_than(self, lines: int, tables: int, rows: int, cells: int) -> bool:
        return (
            len(self.lines) > lines
            or len(self.tables) > tables
            or any(one.rows > rows or len(one.cells) > cells for one in self.tables)
            or any(max(c.row, c.row_span) > rows for one in self.tables for c in one.cells)
        )

    @property
    def has_unreliable_numbers(self) -> bool:
        return page_is_unreliable(
            (line.text, line.second_text)
            for line in self.lines
            if line.source is not TextSource.FILE_ONLY  # No print that is too small for a model.
        )

    @model_validator(mode="after")
    def _cells_exist(self) -> Self:
        for line in self.lines:
            if (line.table is None) != (line.cell is None):
                raise ValueError("a line names a table and a cell, or neither")
            if line.table is not None and line.cell is not None:
                if line.table >= len(self.tables):
                    raise ValueError("a line names a table that is not there")
                if line.cell >= len(self.tables[line.table].cells):
                    raise ValueError("a line names a cell that is not there")
        return self


class ModelVersion(_Strict):
    name: Annotated[str, Field(min_length=1, max_length=120)]
    sha256: Sha256


class DocumentReading(_Strict):
    contract_version: Literal["1"] = CONTRACT_VERSION
    reading_id: Annotated[str, Field(pattern=r"^rdg_[0-9a-f]{32}$")]
    document_sha256: Sha256
    kind: DocumentKind
    page_count: Annotated[int, Field(ge=1, le=100_000)]
    reader_version: Annotated[str, Field(min_length=1, max_length=40)]
    models: dict[str, ModelVersion]
    pages: Annotated[list[PageReading], Field(min_length=1, max_length=MAX_PAGES)]

    @property
    def has_arabic_text(self) -> bool:
        """Both models for Latin print take the Arabic digit five for a zero, and agree about it.

        So in such a document no number has a second reading, also on a page that has only numbers.
        """
        return any(line.script is Script.ARABIC for page in self.pages for line in page.lines)

    @model_validator(mode="after")
    def _source_fits_the_kind(self) -> Self:
        has_no_picture = self.kind in KINDS_WITHOUT_A_PICTURE
        for page in self.pages:
            if any((line.source is TextSource.FILE_ONLY) != has_no_picture for line in page.lines):
                raise ValueError("a line has a source that its kind of document does not have")
            if not has_no_picture and any(line.heading is not None for line in page.lines):
                raise ValueError("a picture states no headings")
            if not has_no_picture and page.has_more_than(*_MOST_ON_A_REAL_PAGE):
                raise ValueError("a reading has more than a page shows")
        if has_no_picture and (self.page_count, len(self.pages)) != (1, 1):
            raise ValueError("a file without pages counts as one page")
        return self


@cache
def _locked_models() -> dict[str, Any]:
    raw = files("ssra_documents").joinpath("models.lock.json").read_text(encoding="utf-8")
    return dict(json.loads(raw)["models"])


def models_for(kind: DocumentKind) -> dict[str, ModelVersion]:
    """Return the models that a reading of this kind must name: all, or none for a file without pages."""
    return {} if kind in KINDS_WITHOUT_A_PICTURE else approved_model_versions()


def approved_model_versions() -> dict[str, ModelVersion]:
    """Return the only models whose readings are accepted, by their part in the work."""
    return {
        role: ModelVersion(name=model["name"], sha256=model["files"]["inference.onnx"])
        for role, model in _locked_models().items()
    }
