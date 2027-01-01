"""The contract and the rules for what was read from a document (ADR-058)."""

from ssra_documents.drafts import KnowledgeDraft, draft_as_markdown, make_draft
from ssra_documents.fields import (
    SUPPORTED_LANGUAGES,
    ExtractedField,
    FieldName,
    FieldStatus,
    extract_fields,
)
from ssra_documents.legibility import Advice, Legibility, document_legibility, page_legibility
from ssra_documents.numbers import (
    Doubt,
    doubts_about_numbers,
    is_well_grouped,
    lookalike_words,
    numbers_in,
    page_is_unreliable,
)
from ssra_documents.reading import (
    MAX_DOCUMENT_BYTES,
    MAX_PAGES,
    MAX_READING_BYTES,
    MEDIA_TYPES,
    READER_ROUTE,
    READINGS_ROUTE,
    DocumentKind,
    DocumentReading,
    PageReading,
    Table,
    TextLine,
    approved_model_versions,
    sniff_kind,
)

__all__ = [
    "MAX_DOCUMENT_BYTES",
    "MAX_PAGES",
    "MAX_READING_BYTES",
    "MEDIA_TYPES",
    "READER_ROUTE",
    "READINGS_ROUTE",
    "SUPPORTED_LANGUAGES",
    "Advice",
    "DocumentKind",
    "DocumentReading",
    "Doubt",
    "ExtractedField",
    "FieldName",
    "FieldStatus",
    "KnowledgeDraft",
    "Legibility",
    "PageReading",
    "Table",
    "TextLine",
    "approved_model_versions",
    "document_legibility",
    "doubts_about_numbers",
    "draft_as_markdown",
    "extract_fields",
    "is_well_grouped",
    "lookalike_words",
    "make_draft",
    "numbers_in",
    "page_is_unreliable",
    "page_legibility",
    "sniff_kind",
]
