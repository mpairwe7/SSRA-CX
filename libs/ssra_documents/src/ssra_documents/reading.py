"""What the document reader returns, exactly as it crosses the gateway (ADR-058).

A reading is untrusted data. It states what a page shows, not what is true, and no model of SSRA
Assist gets it as an instruction. `second_text` is another reading of the same place: for scanned
text by another model, for text that the file states by the model that looked at the page. An empty
one means that other readings exist and none of them confirms the numbers of the line.
"""

from __future__ import annotations

import json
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
MAX_LINES_PER_PAGE = 3_000

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Share = Annotated[float, Field(ge=0, le=1)]
Position = Annotated[float, Field(ge=-50, le=20_000)]


class DocumentKind(StrEnum):
    PDF = "pdf"
    JPEG = "jpeg"
    PNG = "png"
    WEBP = "webp"
    TIFF = "tiff"


MEDIA_TYPES: dict[DocumentKind, str] = {
    DocumentKind.PDF: "application/pdf",
    DocumentKind.JPEG: "image/jpeg",
    DocumentKind.PNG: "image/png",
    DocumentKind.WEBP: "image/webp",
    DocumentKind.TIFF: "image/tiff",
}


def sniff_kind(data: bytes) -> DocumentKind | None:
    """Return the kind that the first bytes state. File names and headers of a sender do not count."""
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
    return None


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


class Script(StrEnum):
    LATIN = "latin"
    ARABIC = "arabic"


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


class TableCell(_Strict):
    row: Annotated[int, Field(ge=0, le=500)]
    column: Annotated[int, Field(ge=0, le=100)]
    row_span: Annotated[int, Field(ge=1, le=500)] = 1
    column_span: Annotated[int, Field(ge=1, le=100)] = 1


class Table(_Strict):
    """A table whose lines are printed. Its text is in the lines that name it and a cell."""

    box: Box
    rows: Annotated[int, Field(ge=1, le=500)]
    columns: Annotated[int, Field(ge=1, le=100)]
    is_regular: bool
    cells: Annotated[list[TableCell], Field(max_length=5_000)]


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
    lines: Annotated[list[TextLine], Field(max_length=MAX_LINES_PER_PAGE)]
    tables: Annotated[list[Table], Field(max_length=50)]

    @property
    def has_unreliable_numbers(self) -> bool:
        return page_is_unreliable((line.text, line.second_text) for line in self.lines)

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


@cache
def _locked_models() -> dict[str, Any]:
    raw = files("ssra_documents").joinpath("models.lock.json").read_text(encoding="utf-8")
    return dict(json.loads(raw)["models"])


def approved_model_versions() -> dict[str, ModelVersion]:
    """Return the only models whose readings are accepted, by their part in the work."""
    return {
        role: ModelVersion(name=model["name"], sha256=model["files"]["inference.onnx"])
        for role, model in _locked_models().items()
    }
