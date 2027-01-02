"""What a document check may answer, and the two services that it asks (ADR-058)."""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol

from ssra_core import McpErrorCode, SSRAError
from ssra_documents import DocumentKind, DocumentReading

MAX_CHECKS_AT_ONCE = 4
MAX_QUESTIONS_AT_ONCE = 8
RETRY_AFTER_SECONDS = 10


class MalwareScan(StrEnum):
    """What was done, never more. No value claims that a document is clean without a scan."""

    CLAMD = "clamd"
    NOT_PERFORMED = "not_performed"


class ClosedBecause(StrEnum):
    OFF = "off"
    NOT_APPROVED = "not_approved"
    SCANNER_MISSING = "scanner_missing"
    MISCONFIGURED = "misconfigured"


class Refusal(StrEnum):
    """Why a document was not checked, in fixed words. The web page has a text for each."""

    IDEMPOTENCY_KEY = "idempotency_key_not_supported"
    TOO_LARGE = "too_large"
    UNSUPPORTED_KIND = "unsupported_kind"
    KIND_DIFFERS = "kind_differs_from_content_type"
    MALWARE = "malware_found"
    DAMAGED_PDF = "encrypted_or_damaged_pdf"
    NO_PAGES = "no_pages"
    EMPTY_PAGE = "empty_page"
    IMAGE_TOO_LARGE = "image_too_large"
    UNREADABLE_IMAGE = "unreadable_image"
    UNREADABLE_WORD_FILE = "unreadable_word_file"
    TOO_LARGE_TO_OPEN = "too_large_to_open"
    UNREADABLE_DOCUMENT = "unreadable_document"
    BUSY = "busy"
    DAILY_LIMIT = "daily_limit_reached"
    SCAN_UNAVAILABLE = "scan_unavailable"
    READING_UNAVAILABLE = "reading_unavailable"
    TIME_LIMIT = "time_limit_exceeded"
    SEALED_TEXT_UNKNOWN = "sealed_text_unknown"


# The words that the document reader has for a document that it cannot read.
READER_REFUSALS = frozenset(
    {
        Refusal.DAMAGED_PDF,
        Refusal.NO_PAGES,
        Refusal.EMPTY_PAGE,
        Refusal.IMAGE_TOO_LARGE,
        Refusal.UNREADABLE_IMAGE,
        Refusal.UNREADABLE_WORD_FILE,
        Refusal.TOO_LARGE_TO_OPEN,
        Refusal.UNREADABLE_DOCUMENT,
    }
)

_ANSWERS: dict[Refusal, tuple[int, str]] = {
    Refusal.IDEMPOTENCY_KEY: (
        400,
        "Answers about a document are not kept, so no Idempotency-Key is taken.",
    ),
    Refusal.TOO_LARGE: (413, "The request is larger than the limit."),
    Refusal.UNSUPPORTED_KIND: (
        415,
        "Only PDF, JPEG, PNG, WebP, TIFF, Word (.docx) and plain text documents are read.",
    ),
    Refusal.KIND_DIFFERS: (415, "The document is of another kind than its Content-Type says."),
    Refusal.MALWARE: (422, "The malware scan refused the document. It was not read."),
    Refusal.BUSY: (503, "Other documents are being checked. Try again shortly."),
    Refusal.DAILY_LIMIT: (503, "No more pages are read today."),
    Refusal.SCAN_UNAVAILABLE: (503, "The malware scan is not available. Nothing was read."),
    Refusal.READING_UNAVAILABLE: (503, "The document reader is not available."),
    Refusal.TIME_LIMIT: (504, "Reading the document took too long."),
    Refusal.SEALED_TEXT_UNKNOWN: (
        409,
        "The text of a document cannot be opened here any more. Have the document read again.",
    ),
    **dict.fromkeys(READER_REFUSALS, (422, "The document could not be read.")),
}


class DocumentRefusedError(SSRAError):
    """Ends a check or a question. Status and text belong to the word, so no text of another service gets out."""

    def __init__(self, reason: Refusal | ClosedBecause) -> None:
        if isinstance(reason, ClosedBecause):
            status, message = 503, "Documents are not checked here at present (OQ-017)."
        else:
            status, message = _ANSWERS[reason]
        super().__init__(
            McpErrorCode.UPSTREAM_UNAVAILABLE if status >= 500 else McpErrorCode.VALIDATION_FAILED,
            message,
            status_code=status,
        )
        self.reason = reason
        self.retry_after_seconds = RETRY_AFTER_SECONDS if reason is Refusal.BUSY else None


class MalwareScanner(Protocol):
    async def scan(self, document: bytes) -> None:
        """Return if the document is clean, and raise `DocumentRefusedError` in every other case."""
        ...


class DocumentReader(Protocol):
    async def read(self, document: bytes, kind: DocumentKind) -> DocumentReading:
        """Return the reading of exactly this document, or raise `DocumentRefusedError`."""
        ...
