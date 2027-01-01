"""Has a document read through agentgateway, the only way to the document reader (ADR-058)."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import ssl
from pathlib import Path

import httpx
from pydantic import BaseModel, ValidationError
from ssra_core import RiskTier, ensure_w3c_traceparent, get_active_traceparent
from ssra_documents import (
    MAX_READING_BYTES,
    MEDIA_TYPES,
    READINGS_ROUTE,
    DocumentKind,
    DocumentReading,
)

from ssra_api.documents.domain import READER_REFUSALS, DocumentRefusedError, Refusal

_CONNECT_SECONDS = 5.0
# The setting limits the reading itself, and the gateway adds 15 seconds for the way. Whoever gives up
# before the gateway does loses a document that was read.
TRAVEL_SECONDS = 20

logger = logging.getLogger("ssra_api.documents")


class _ReadingFailedError(Exception):
    """The gateway gave no usable reading. The text is fixed and goes to the log."""


class _ErrorBody(BaseModel):
    reason: str = ""


class _ErrorReply(BaseModel):
    error: _ErrorBody


def _refusal(response: httpx.Response, body: bytes) -> Refusal:
    """Choose one of our own words. What the gateway wrote is compared and never passed on."""
    try:
        stated = _ErrorReply.model_validate_json(body).error.reason
    except ValidationError:
        stated = ""
    match response.status_code:
        case 413:
            return Refusal.TOO_LARGE
        case 415:
            return Refusal.UNSUPPORTED_KIND
        case 422:
            known = {word.value: word for word in (*READER_REFUSALS, Refusal.TIME_LIMIT)}
            return known.get(stated, Refusal.UNREADABLE_DOCUMENT)
        case 429:
            return Refusal.DAILY_LIMIT
        case 503 if "retry-after" in response.headers:
            return Refusal.BUSY
        case 504:
            return Refusal.TIME_LIMIT
        case _:
            return Refusal.READING_UNAVAILABLE


def _tls(folder: Path | None) -> ssl.SSLContext | bool:
    """Load the certificate for each reading, because it is replaced every day (ADR-051)."""
    if folder is None:
        return True
    context = ssl.create_default_context(cafile=str(folder / "ca.crt"))
    context.minimum_version = ssl.TLSVersion.TLSv1_3
    context.load_cert_chain(folder / "client.crt", folder / "client.key")
    return context


class GatewayReader:
    def __init__(
        self,
        url: str,
        *,
        token: str,
        pki: Path | None,
        max_pages: int,
        timeout_seconds: int,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._url = url + READINGS_ROUTE
        self._token = token
        self._pki = pki
        self._max_pages = max_pages
        self._seconds = timeout_seconds + TRAVEL_SECONDS
        self._transport = transport

    async def read(self, document: bytes, kind: DocumentKind) -> DocumentReading:
        """Return the reading of exactly this document, or raise `DocumentRefusedError`."""
        try:
            async with asyncio.timeout(self._seconds):
                response, body = await self._send(document, kind)
            if response.status_code == 200:
                reading = await asyncio.to_thread(DocumentReading.model_validate_json, body)
                if reading.document_sha256 != hashlib.sha256(document).hexdigest():
                    raise _ReadingFailedError("another_document")
                return reading
            refusal, cause = _refusal(response, body), f"status_{response.status_code}"
        except TimeoutError:
            refusal, cause = Refusal.TIME_LIMIT, "TimeoutError"
        except (httpx.HTTPError, OSError, ValidationError, _ReadingFailedError) as exc:
            # A validation error repeats the text of the document, so only its type is used.
            cause = str(exc) if isinstance(exc, _ReadingFailedError) else type(exc).__name__
            refusal = Refusal.READING_UNAVAILABLE
        logger.warning("document_reading_failed cause=%s", cause)
        raise DocumentRefusedError(refusal)

    async def _send(self, document: bytes, kind: DocumentKind) -> tuple[httpx.Response, bytes]:
        headers = {
            "Accept-Encoding": "identity",
            "Authorization": f"Bearer {self._token}",
            "Content-Type": MEDIA_TYPES[kind],
            "X-SSRA-Risk-Tier": RiskTier.T0.value,
            "X-SSRA-Document-Pages": str(self._max_pages),
            "traceparent": ensure_w3c_traceparent(get_active_traceparent()),
        }
        reply = bytearray()
        async with (
            httpx.AsyncClient(
                timeout=httpx.Timeout(self._seconds, connect=_CONNECT_SECONDS),
                trust_env=False,
                transport=self._transport,
                verify=_tls(self._pki),
            ) as client,
            client.stream("POST", self._url, content=document, headers=headers) as response,
        ):
            async for part in response.aiter_bytes():
                reply += part
                if len(reply) > MAX_READING_BYTES:
                    raise _ReadingFailedError("reply_too_large")
        return response, bytes(reply)
