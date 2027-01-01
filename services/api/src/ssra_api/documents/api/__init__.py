"""API router for documents bounded context: may documents be checked here, check one, ask about it."""

from __future__ import annotations

import asyncio
import os
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from ssra_core import LocaleCode, metrics
from ssra_documents import (
    MAX_DOCUMENT_BYTES,
    MEDIA_TYPES,
    SUPPORTED_LANGUAGES,
    Advice,
    DocumentAnswer,
    ExtractedField,
    Legibility,
)
from ssra_documents.asking import MAX_QUESTION
from ssra_documents.questions import MAX_FILES
from ssra_documents.reading import ModelVersion

from ssra_api.documents.application import MAX_SEALED_TEXT, CheckedDocument, DocumentChecks
from ssra_api.documents.application.settings import (
    DEFAULT_MAX_PAGES,
    DocumentSettings,
    read_settings,
)
from ssra_api.documents.domain import ClosedBecause, DocumentRefusedError, MalwareScan, Refusal
from ssra_api.documents.infrastructure.clamd import ClamdScanner
from ssra_api.documents.infrastructure.gateway import GatewayReader

# The web server holds the whole request before it sends it, so a slow sender is no visitor.
UPLOAD_SECONDS = 30
MAX_QUESTION_BYTES = 1024 * 1024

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
    """What the document shows, not what is true.

    Apart from the values it has none of the text. `sealed_text` has the printed rows, and only this
    process can open it, for an hour.
    """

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
    sealed_text: Annotated[str, Field(max_length=MAX_SEALED_TEXT)] | None


class DocumentQuestion(BaseModel):
    """A question about documents that were checked before, with the `sealed_text` of each.

    A document without such a text has null in its place, so that "the second file" stays the second.
    """

    model_config = ConfigDict(extra="forbid")

    question: Annotated[str, Field(min_length=1, max_length=MAX_QUESTION)]
    language: LocaleCode
    just_attached: bool = False
    files: Annotated[
        list[Annotated[str, Field(min_length=1, max_length=MAX_SEALED_TEXT)] | None],
        Field(min_length=1, max_length=MAX_FILES),
    ]

    @field_validator("files")
    @classmethod
    def _has_a_text(cls, files: list[str | None]) -> list[str | None]:
        if not any(files):
            raise ValueError("at least one document needs its sealed text")
        return files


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


async def _read_body(request: Request, *, most: int) -> bytes:
    """Read the body, and stop as soon as it is too large or takes too long."""
    body = bytearray()
    try:
        async with asyncio.timeout(UPLOAD_SECONDS):
            async for chunk in request.stream():
                body += chunk
                if len(body) > most:
                    raise DocumentRefusedError(Refusal.TOO_LARGE)
    except TimeoutError:
        raise DocumentRefusedError(Refusal.TIME_LIMIT) from None
    return bytes(body)


def _open_settings(request: Request) -> DocumentSettings:
    """Return the settings, or refuse the request if documents are not checked here."""
    settings = read_settings(os.environ)
    if isinstance(settings, ClosedBecause):
        raise DocumentRefusedError(settings)
    if "idempotency-key" in request.headers:
        # The middleware would keep the answer, with the values of the document, for a second request.
        raise DocumentRefusedError(Refusal.IDEMPOTENCY_KEY)
    return settings


async def _check(request: Request, language: str) -> CheckedDocument:
    settings = _open_settings(request)
    checks: DocumentChecks = request.app.state.document_checks
    with checks.place():
        document = await _read_body(request, most=MAX_DOCUMENT_BYTES)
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
        sealed_text=checked.sealed_text,
    )


def _answer(checks: DocumentChecks, body: bytes) -> DocumentAnswer:
    try:
        asked = DocumentQuestion.model_validate_json(body)
    except ValidationError as exc:
        # The errors would repeat the question, so only their places go on.
        errors = exc.errors(include_url=False, include_context=False, include_input=False)
        raise RequestValidationError(errors) from None
    return checks.answer(
        asked.question,
        language=asked.language.value,
        just_attached=asked.just_attached,
        sealed_texts=asked.files,
    )


_QUESTION: dict[str, Any] = {
    "requestBody": {
        "required": True,
        "content": {
            "application/json": {
                "schema": {
                    name: value
                    for name, value in DocumentQuestion.model_json_schema(
                        ref_template="#/components/schemas/{model}"
                    ).items()
                    # `LocaleCode` is among the schemas of the whole API already.
                    if name != "$defs"
                }
            }
        },
    }
}


@router.post(
    "/ask",
    response_model=DocumentAnswer,
    openapi_extra=_QUESTION,
    responses={
        400: {"description": "An Idempotency-Key was sent, but no answer is kept."},
        409: {"description": "A sealed text is too old, altered or from another process."},
        413: {"description": "The request is too large."},
        422: {"description": "The body is no question about one to three documents."},
        503: {"description": "Closed or busy."},
        504: {"description": "The request took too long to arrive."},
    },
)
async def ask_about_documents(request: Request, response: Response) -> DocumentAnswer:
    """Answer a question with printed rows of the documents. No model takes part, and nothing is stored.

    Each refusal apart from 422 has a fixed word in `reason`.
    """
    _open_settings(request)
    checks: DocumentChecks = request.app.state.document_checks
    with checks.place_for_question():
        body = await _read_body(request, most=MAX_QUESTION_BYTES)
        answer = await asyncio.to_thread(_answer, checks, body)
    metrics.inc(
        "document_questions_total", labels={"kind": answer.kind.value, "about": answer.about.value}
    )
    response.headers["Cache-Control"] = "no-store"
    return answer
