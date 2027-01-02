"""agentgateway route for document readings, which our own computers make (ADR-058, ADR-063).

The core API sends the bytes of one document, and the gateway passes them to the document reader.
The address of the reader must be local or private in every mode. No setting allows a hosted service.

The core API has a token of its own for this route. That token opens no model and no tool, and the
internal token of the gateway does not open this route.

A reply is checked before it is passed on: the digest of the document, its kind, the models that read
it and the number of pages. Neither an error nor a log line repeats anything from a document.
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import os
import ssl
import time
from collections.abc import AsyncIterable, Awaitable, Callable
from enum import StrEnum

import httpx
from fastapi import FastAPI, Header, Request, Response
from fastapi.responses import JSONResponse
from pydantic import ValidationError
from ssra_core import McpErrorCode, RiskTier, SSRAError, get_active_traceparent, metrics
from ssra_core.deployment import is_reference_mode
from ssra_documents import (
    KINDS_WITHOUT_A_PICTURE,
    MAX_DOCUMENT_BYTES,
    MAX_PAGES,
    MAX_READING_BYTES,
    MEDIA_TYPES,
    READER_ROUTE,
    READINGS_ROUTE,
    DocumentKind,
    DocumentReading,
    models_for,
    sniff_kind,
)
from ssra_llm import RISK_TIER_HEADER
from ssra_security import SharedState, is_allowed_sovereign_host, read_secret_file

from ssra_runtime.spending import juba_date
from ssra_runtime.tools.gateway_link import client_tls

_logger = logging.getLogger("ssra_runtime.agentgateway")

PAGES_HEADER = "X-SSRA-Document-Pages"
STOP_NAME = "document-reader"
DEFAULT_PAGES = 5
DEFAULT_PAGES_PER_DAY = 2_000
DEFAULT_CONCURRENCY = 2
DEFAULT_TIMEOUT_SECONDS = 90
# The reader keeps its own time limit. This is for the way of the document and of the reading.
TRAVEL_SECONDS = 15
# The web server waits 150 seconds for the scan, the reading and all ways between.
LONGEST_SECONDS = 90
# A photo has one page, and so has a file that states its text. A refused one must not use up the pages
# of a long document.
_ONE_PAGE = KINDS_WITHOUT_A_PICTURE | {DocumentKind.JPEG, DocumentKind.PNG, DocumentKind.WEBP}
_RETRY_AFTER_SECONDS = 5
_SHORTEST_TOKEN = 32
# Longer than a day, so that no count ends while its day still runs.
_KEPT_SECONDS = 2 * 86_400
_KIND_OF = {media_type: kind for kind, media_type in MEDIA_TYPES.items()}
_PAGES = {str(number): number for number in range(1, MAX_PAGES + 1)}
_REASONS = frozenset(
    {
        "encrypted_or_damaged_pdf",
        "no_pages",
        "empty_page",
        "image_too_large",
        "unreadable_image",
        "unreadable_word_file",
        "too_large_to_open",
        "time_limit_exceeded",
        "unreadable_document",
    }
)


class Result(StrEnum):
    """How a request ended, for the counter `ssra_document_readings_total`."""

    OK = "ok"
    REFUSED = "refused"
    BUSY = "busy"
    FAILED = "failed"
    STOPPED = "stopped"
    OVER_BUDGET = "over_budget"


class _EndedError(SSRAError):
    """The request ends here without a reading."""

    def __init__(
        self,
        status: int,
        message: str,
        result: Result = Result.REFUSED,
        *,
        code: McpErrorCode = McpErrorCode.VALIDATION_FAILED,
        reason: str | None = None,
    ) -> None:
        super().__init__(code, message, status_code=status)
        self.result = result
        self.reason = reason


def _unavailable(message: str, result: Result = Result.FAILED, *, status: int = 503) -> _EndedError:
    return _EndedError(status, message, result, code=McpErrorCode.UPSTREAM_UNAVAILABLE)


def _unusable(failure: str) -> _EndedError:
    """Log what was wrong with the reader or its reply, without repeating any of it."""
    _logger.warning("document_reader_failed failure=%s", failure)
    return _unavailable("The document reader gave no usable reading", status=502)


def _too_slow() -> _EndedError:
    _logger.warning("document_reader_failed failure=time_limit")
    return _unavailable("The document took too long to read", status=504)


def _error(exc: SSRAError) -> JSONResponse:
    error = {"code": exc.code.value, "message": exc.message}
    headers: dict[str, str] = {}
    if isinstance(exc, _EndedError):
        if exc.reason is not None:
            error["reason"] = exc.reason
        if exc.result == Result.BUSY:
            headers["Retry-After"] = str(_RETRY_AFTER_SECONDS)
    return JSONResponse(status_code=exc.status_code, content={"error": error}, headers=headers)


def _env_number(name: str, default: int, *, least: int = 1, most: int = 1_000_000) -> int:
    """Return a limit. A limit that is no number closes the route instead of counting as another."""
    raw = (os.environ.get(name) or "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = least - 1
    if not least <= value <= most:
        raise _unavailable(f"{name} must be a whole number from {least} to {most}")
    return value


def _secret(value: str | None, path: str | None) -> str:
    return (value or "").strip() or read_secret_file(path or "")


def _is_too_short(token: str) -> bool:
    return len(token) < _SHORTEST_TOKEN and not is_reference_mode()


def _is_authorized(authorization: str | None) -> bool:
    try:
        expected = _secret(
            os.environ.get("SSRA_DOCUMENT_GATEWAY_TOKEN"),
            os.environ.get("SSRA_DOCUMENT_GATEWAY_TOKEN_FILE"),
        )
        internal = _secret(
            os.environ.get("SSRA_GATEWAY_INTERNAL_TOKEN"),
            os.environ.get("SSRA_GATEWAY_INTERNAL_TOKEN_FILE"),
        )
    except RuntimeError:
        _logger.error("document_token_refused cause=unreadable_file")
        return False
    if not expected:
        return False
    if expected == internal:
        # With one token for both, the core API could call models and tools.
        _logger.error("document_token_refused cause=same_as_internal_token")
        return False
    if _is_too_short(expected):
        _logger.error("document_token_refused cause=too_short")
        return False
    scheme, _, shown = (authorization or "").strip().partition(" ")
    return scheme.lower() == "bearer" and hmac.compare_digest(
        shown.strip().encode(), expected.encode()
    )


def _reader_address() -> httpx.URL:
    setting = (os.environ.get("SSRA_DOCUMENT_READER_URL") or "").strip()
    if not setting:
        raise _unavailable("The document reader is not configured")
    try:
        url = httpx.URL(setting.rstrip("/") + READER_ROUTE)
    except httpx.InvalidURL:
        url = None
    if url and url.scheme in {"http", "https"} and is_allowed_sovereign_host(url.host):
        if url.scheme == "http" and not is_reference_mode():
            _logger.warning("document_reader_failed failure=address_without_tls")
            raise _unavailable("The address of the document reader must start with https://")
        return url
    raise _EndedError(
        403,
        "The document reader must be a local or private endpoint",
        Result.FAILED,
        code=McpErrorCode.NOT_AUTHORIZED,
    )


def _reader_tls() -> ssl.SSLContext | bool:
    """Load the certificate for each reading, because it is replaced every day (ADR-051)."""
    try:
        link = client_tls()
    except OSError as exc:
        _logger.warning("document_reader_failed failure=certificate")
        raise _unavailable("The certificate of the gateway is unavailable") from exc
    return link.context if link else True


def _reader_headers(media_type: str) -> dict[str, str]:
    headers = {"Content-Type": media_type, "Accept-Encoding": "identity"}
    if traceparent := get_active_traceparent():
        headers["traceparent"] = traceparent
    try:
        token, *others = (
            _secret(os.environ.get(name), os.environ.get(f"{name}_FILE"))
            for name in (
                "SSRA_DOCUMENT_READER_TOKEN",
                "SSRA_DOCUMENT_GATEWAY_TOKEN",
                "SSRA_GATEWAY_INTERNAL_TOKEN",
            )
        )
    except RuntimeError as exc:
        raise _unavailable("The token file of the document reader is unavailable") from exc
    if _is_too_short(token):
        raise _unavailable("The document reader has no token of sufficient length")
    if token and token in others:
        # The reader opens files of strangers. It must not hold a key to the gateway.
        raise _unavailable("The token of the document reader opens the gateway too")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


async def _all_within(parts: AsyncIterable[bytes], most: int) -> bytes | None:
    """Return all bytes, or None as soon as more than *most* have arrived."""
    data = bytearray()
    async for part in parts:
        if len(data) + len(part) > most:
            return None
        data += part
    return bytes(data)


def _count_pages(state: SharedState, day: str, pages: int) -> int:
    return state.add_until_quiet("documents", f"pages:{day}", pages, _KEPT_SECONDS)


def _reserve_pages(state: SharedState, pages: int) -> str:
    """Count the pages before they are read and return their day, or refuse them.

    So two documents at the same time cannot both use the last pages, as in `spending.py`. A request
    that ends while the store answers leaves its pages counted: too many counted pages cost a visitor
    a wait, and too few would lift the limit.
    """
    most = _env_number("SSRA_DOCUMENT_PAGES_PER_DAY", DEFAULT_PAGES_PER_DAY, least=0)
    day = juba_date()
    if _count_pages(state, day, pages) > most:
        _count_pages(state, day, -pages)
        raise _EndedError(
            429,
            "The pages that may be read today are used up",
            Result.OVER_BUDGET,
            code=McpErrorCode.RATE_LIMITED,
        )
    return day


def _give_back(state: SharedState, day: str, pages: int) -> None:
    """Take unread pages off the count. If the store is silent, they stay counted."""
    try:
        _count_pages(state, day, -pages)
    except SSRAError as exc:
        _logger.warning("document_pages_not_given_back code=%s", exc.code.value)


def _stated_word(raw: bytes) -> str:
    """Return the word with which the reader explains an error, or an empty string."""
    try:
        word = json.loads(raw)["error"]
    except (ValueError, LookupError, TypeError, RecursionError):
        return ""
    return word if isinstance(word, str) else ""


def _checked(raw: bytes, document: bytes, kind: DocumentKind, pages: int) -> DocumentReading:
    try:
        reading = DocumentReading.model_validate_json(raw)
    except ValidationError:
        # Its text repeats the reply, so it must not become the cause of anything.
        raise _unusable("not_a_reading") from None
    if reading.document_sha256 != hashlib.sha256(document).hexdigest():
        raise _unusable("other_document")
    if reading.kind != kind:
        raise _unusable("other_kind")
    if reading.models != models_for(kind):
        raise _unusable("other_models")
    if len(reading.pages) > pages:
        raise _unusable("too_many_pages")
    return reading


def _explained(status: int, word: str) -> _EndedError:
    """Translate an error of the reader. Only fixed words of this module reach the caller."""
    if status == 422:
        reason = word if word in _REASONS else "unreadable_document"
        return _EndedError(422, "The document cannot be read", reason=reason)
    if _is_busy(status, word):
        return _unavailable("The document reader is busy", Result.BUSY)
    if status == 504:
        return _too_slow()
    return _unusable(f"status_{status}")


def _is_busy(status: int, word: str) -> bool:
    return status == 503 and word == "busy"


async def _ask_reader(
    url: httpx.URL,
    document: bytes,
    *,
    headers: dict[str, str],
    limits: dict[str, int],
    verify: ssl.SSLContext | bool,
    transport: httpx.AsyncBaseTransport | None,
) -> tuple[int, bytes]:
    """Send the document and return the status and the body of the reply."""
    async with (
        # The caller limits the whole time. A model may be silent for long before it answers.
        httpx.AsyncClient(
            timeout=httpx.Timeout(None, connect=5.0),
            trust_env=False,
            transport=transport,
            verify=verify,
        ) as client,
        client.stream("POST", url, params=limits, content=document, headers=headers) as reply,
    ):
        if "Content-Encoding" in reply.headers:
            # One small packed part could fill the memory before its size is known.
            raise _unusable("packed")
        raw = await _all_within(reply.aiter_bytes(), MAX_READING_BYTES)
        if raw is None:
            raise _unusable("too_long")
        return reply.status_code, raw


def register_document_route(
    app: FastAPI,
    *,
    is_model_stopped: Callable[[str], Awaitable[bool]],
    state: SharedState,
    transport: httpx.AsyncBaseTransport | None = None,
) -> None:
    """Add `POST /v1/document-readings` to the gateway."""
    running = 0
    for known in Result:  # Prometheus sees no increase in a series that begins at 1.
        metrics.inc("document_readings_total", 0.0, labels={"result": known.value})

    async def read(
        request: Request, *, url: httpx.URL, kind: DocumentKind, pages: int
    ) -> tuple[DocumentReading, bytes]:
        """Return the checked reading, and the same as the reader wrote it."""
        seconds = _env_number(
            "SSRA_DOCUMENT_TIMEOUT_SECONDS", DEFAULT_TIMEOUT_SECONDS, most=LONGEST_SECONDS
        )
        headers = _reader_headers(MEDIA_TYPES[kind])
        verify = _reader_tls()
        async with asyncio.timeout(seconds + TRAVEL_SECONDS):
            document = await _all_within(request.stream(), MAX_DOCUMENT_BYTES)
            if document is None:
                raise _EndedError(413, f"A document has at most {MAX_DOCUMENT_BYTES} bytes")
            if sniff_kind(document) != kind:
                raise _EndedError(415, "The document is not of the stated Content-Type")
            day = await asyncio.to_thread(_reserve_pages, state, pages)
            unread = 0  # Work that ends without a reading counts in full.
            try:
                status, raw = await _ask_reader(
                    url,
                    document,
                    headers=headers,
                    limits={"max_pages": pages, "timeout_seconds": seconds},
                    verify=verify,
                    transport=transport,
                )
                if status == 200:
                    reading = _checked(raw, document, kind, pages)
                    unread = pages - len(reading.pages)
                    return reading, raw
                word = _stated_word(raw)
                if _is_busy(status, word) or (400 <= status < 500 and status != 422):
                    unread = pages  # The reader sends these before it looks at a page.
                raise _explained(status, word)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                unread = pages  # Nothing was sent.
                raise
            finally:
                if unread:
                    await asyncio.to_thread(_give_back, state, day, unread)

    @app.post(READINGS_ROUTE)
    async def route_document_readings(
        request: Request,
        risk_tier: str | None = Header(default=None, alias=RISK_TIER_HEADER),
        authorization: str | None = Header(default=None, alias="Authorization"),
        content_type: str | None = Header(default=None, alias="Content-Type"),
        pages_wanted: str = Header(default=str(DEFAULT_PAGES), alias=PAGES_HEADER),
    ) -> Response:
        """Read one document that a visitor gave, for the public check before filing."""
        nonlocal running
        started = time.monotonic()
        result = Result.FAILED
        try:
            if not _is_authorized(authorization):
                raise _EndedError(
                    401,
                    "Valid Bearer SSRA_DOCUMENT_GATEWAY_TOKEN required",
                    code=McpErrorCode.NOT_AUTHORIZED,
                )
            if risk_tier != RiskTier.T0:
                raise _EndedError(
                    403,
                    "Only a public (T0) check may read a document",
                    code=McpErrorCode.NOT_AUTHORIZED,
                )
            kind = _KIND_OF.get(content_type or "")
            if kind is None:
                raise _EndedError(415, "Content-Type must name a kind of document that is read")
            pages = _PAGES.get(pages_wanted)
            if pages is None:
                raise _EndedError(422, f"{PAGES_HEADER} must be a number from 1 to {MAX_PAGES}")
            if kind in _ONE_PAGE:
                pages = 1
            url = _reader_address()
            if await is_model_stopped(STOP_NAME):
                raise _unavailable("The document reader is stopped", Result.STOPPED)
            if running >= _env_number("SSRA_DOCUMENT_CONCURRENCY", DEFAULT_CONCURRENCY):
                raise _unavailable("The document reader is busy", Result.BUSY)
            # Taken before the document arrives, so that waiting documents cannot fill the memory.
            running += 1
            try:
                reading, raw = await read(request, url=url, kind=kind, pages=pages)
            except TimeoutError:
                raise _too_slow() from None
            except httpx.HTTPError as exc:
                raise _unusable(type(exc).__name__) from None
            finally:
                running -= 1
            result = Result.OK
        except SSRAError as exc:
            if isinstance(exc, _EndedError):
                result = exc.result
            return _error(exc)
        finally:
            metrics.inc("document_readings_total", labels={"result": result.value})
        seconds = time.monotonic() - started
        metrics.observe("document_reading_seconds", seconds)
        _logger.info(
            "document_read reading_id=%s kind=%s pages=%d seconds=%.1f reader_version=%r",
            reading.reading_id,
            kind.value,
            len(reading.pages),
            seconds,
            reading.reader_version,
        )
        return Response(content=raw, media_type="application/json")
