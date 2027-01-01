"""API router for documents bounded context: may documents be checked here, and check one."""

from __future__ import annotations

import asyncio
import os
from typing import Any, Literal

from fastapi import APIRouter, Request, Response
from pydantic import BaseModel, ConfigDict
from ssra_core import LocaleCode, metrics
from ssra_documents import (
    MAX_DOCUMENT_BYTES,
    MEDIA_TYPES,
    SUPPORTED_LANGUAGES,
    Advice,
    ExtractedField,
    Legibility,
)
from ssra_documents.reading import ModelVersion

from ssra_api.documents.application import CheckedDocument, DocumentChecks
from ssra_api.documents.application.settings import (
    DEFAULT_MAX_PAGES,
    DocumentSettings,
    read_settings,
)
from ssra_api.documents.domain import ClosedBecause, DocumentRefusedError, MalwareScan, Refusal
from ssra_api.documents.infrastructure.clamd import ClamdScanner
from ssra_api.documents.infrastructure.gateway import GatewayReader

# The web server holds the whole document before it sends it, so a slow sender is no visitor.
UPLOAD_SECONDS = 30

router = APIRouter(prefix="/v1/documents", tags=["documents"])


class DocumentCapability(BaseModel):
    """Whether documents are checked here. It names no setting, host or token."""

    model_config = ConfigDict(extra="forbid")

    available: bool
    closed_because: ClosedBecause | None
    malware_scan: MalwareScan | None
    max_bytes: int
    max_pages: int
    media_types: list[str]
    languages: list[str]


class DocumentCheck(BaseModel):
    """What the document shows, not what is true. Apart from the values it has none of the text."""

    model_config = ConfigDict(extra="forbid")

    reading_id: str
    document_sha256: str
    malware_scan: MalwareScan
    legibility: Legibility
    advice: list[Advice]
    page_count: int
    pages_read: int
    fields: list[ExtractedField]
    reader_version: str
    models: dict[str, ModelVersion]
    kept: Literal[False] = False


@router.get("/capability", response_model=DocumentCapability)
async def get_document_capability() -> DocumentCapability:
    """Say whether documents are checked here, and within which limits."""
    settings = read_settings(os.environ)
    is_open = isinstance(settings, DocumentSettings)
    scan = None
    if is_open:
        scan = MalwareScan.CLAMD if settings.scanner else MalwareScan.NOT_PERFORMED
    return DocumentCapability(
        available=is_open,
        closed_because=None if is_open else settings,
        malware_scan=scan,
        max_bytes=MAX_DOCUMENT_BYTES,
        max_pages=settings.max_pages if is_open else DEFAULT_MAX_PAGES,
        media_types=list(MEDIA_TYPES.values()),
        languages=sorted(SUPPORTED_LANGUAGES),
    )


async def _read_upload(request: Request) -> bytes:
    """Read the document, and stop as soon as it is too large."""
    document = bytearray()
    async for chunk in request.stream():
        document += chunk
        if len(document) > MAX_DOCUMENT_BYTES:
            raise DocumentRefusedError(Refusal.TOO_LARGE)
    return bytes(document)


async def _check(request: Request, language: str) -> CheckedDocument:
    settings = read_settings(os.environ)
    if isinstance(settings, ClosedBecause):
        raise DocumentRefusedError(settings)
    if "idempotency-key" in request.headers:
        # The middleware would keep the answer, with the values of the document, for a second request.
        raise DocumentRefusedError(Refusal.IDEMPOTENCY_KEY)
    checks: DocumentChecks = request.app.state.document_checks
    with checks.place():
        try:
            async with asyncio.timeout(UPLOAD_SECONDS):
                document = await _read_upload(request)
        except TimeoutError:
            raise DocumentRefusedError(Refusal.TIME_LIMIT) from None
        return await checks.check(
            document,
            declared_type=request.headers.get("content-type", "").partition(";")[0].strip().lower(),
            language=language,
            scanner=ClamdScanner(*settings.scanner, max_age=settings.scanner_max_age)
            if settings.scanner
            else None,
            reader=GatewayReader(
                settings.gateway_url,
                token=settings.gateway_token,
                pki=settings.gateway_pki,
                max_pages=settings.max_pages,
                timeout_seconds=settings.timeout_seconds,
                transport=request.app.state.document_gateway_transport,
            ),
        )


_RAW_DOCUMENT: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            media_type: {"schema": {"type": "string", "format": "binary"}}
            for media_type in MEDIA_TYPES.values()
        },
    }
}


@router.post(
    "/check",
    response_model=DocumentCheck,
    openapi_extra=_RAW_DOCUMENT,
    responses={
        400: {"description": "An Idempotency-Key was sent, but no answer is kept."},
        413: {"description": "The document is too large."},
        415: {"description": "The kind is not supported, or differs from the Content-Type."},
        422: {"description": "Malware was found, or the document cannot be read."},
        503: {"description": "Closed, busy, or a service that the check needs is not available."},
        504: {"description": "Reading took too long."},
    },
)
async def check_document(
    request: Request, response: Response, language: LocaleCode
) -> DocumentCheck:
    """Scan one document for malware, read it, and say what it shows. Nothing is stored.

    The body is the document itself. Each problem has a fixed word in `reason`.
    """
    try:
        checked = await _check(request, language.value)
    except DocumentRefusedError as exc:
        metrics.inc("document_checks_total", labels={"result": exc.reason.value})
        raise
    metrics.inc("document_checks_total", labels={"result": "ok"})
    response.headers["Cache-Control"] = "no-store"
    reading = checked.reading
    return DocumentCheck(
        reading_id=reading.reading_id,
        document_sha256=reading.document_sha256,
        malware_scan=checked.malware_scan,
        legibility=checked.legibility,
        advice=checked.advice,
        page_count=reading.page_count,
        pages_read=len(reading.pages),
        fields=checked.fields,
        reader_version=reading.reader_version,
        models=reading.models,
    )
