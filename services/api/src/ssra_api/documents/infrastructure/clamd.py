"""Asks a clamd over TCP. Nothing of ClamAV is part of this program: it is a service of the operator.

The protocol is described in the manual page clamd(8). Each command gets a connection of its own.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import UTC, datetime, timedelta

from ssra_core import record_security_event, utc_now

from ssra_api.documents.domain import DocumentRefusedError, Refusal

CONNECT_SECONDS = 3.0
SCAN_SECONDS = 30.0
MAX_REPLY_BYTES = 1_024
_CHUNK_BYTES = 64 * 1024
# The date of the signatures has no time zone, so a right one may look up to a day too new.
_MOST_AHEAD = timedelta(days=1)
_VERSION_RE = re.compile(r"ClamAV [^/]+/\d+/(?P<date>[^/]+)")
_FOUND_RE = re.compile(r"stream: (?P<signature>.+) FOUND", re.DOTALL)
_UNSAFE_IN_LOG_RE = re.compile(r"[^A-Za-z0-9._:/()-]")

logger = logging.getLogger("ssra_api.documents")


class _ScanFailedError(Exception):
    """The scanner gave no answer that can be trusted. The text is fixed and goes to the log."""


class ClamdScanner:
    def __init__(self, host: str, port: int, *, max_age: timedelta) -> None:
        self._host = host
        self._port = port
        self._max_age = max_age

    async def scan(self, document: bytes) -> None:
        """Return if clamd calls the document clean, and raise `DocumentRefusedError` otherwise."""
        try:
            async with asyncio.timeout(SCAN_SECONDS):
                self._check_signatures(await self._ask(b"zVERSION\0"))
                reply = await self._ask(b"zINSTREAM\0", document)
            found = _FOUND_RE.fullmatch(reply)
            if not found and reply != "stream: OK":
                raise _ScanFailedError("unknown_reply")
        except (OSError, EOFError, asyncio.LimitOverrunError, _ScanFailedError) as exc:
            cause = str(exc) if isinstance(exc, _ScanFailedError) else type(exc).__name__
            logger.warning("document_scan_failed cause=%s", cause)
            raise DocumentRefusedError(Refusal.SCAN_UNAVAILABLE) from None
        if found:
            signature = _UNSAFE_IN_LOG_RE.sub("_", found["signature"])[:100]
            record_security_event("document_malware_found", reason=signature)
            raise DocumentRefusedError(Refusal.MALWARE)

    def _check_signatures(self, version: str) -> None:
        """Refuse a scanner that knows old malware only."""
        stated = _VERSION_RE.fullmatch(version)
        try:
            date = datetime.strptime(stated["date"] if stated else "", "%a %b %d %H:%M:%S %Y")
        except ValueError:
            raise _ScanFailedError("signatures_without_date") from None
        age = utc_now() - date.replace(tzinfo=UTC)
        if age > self._max_age:
            raise _ScanFailedError("signatures_too_old")
        if age < -_MOST_AHEAD:
            raise _ScanFailedError("signatures_from_the_future")

    async def _ask(self, command: bytes, document: bytes = b"") -> str:
        async with asyncio.timeout(CONNECT_SECONDS):
            reader, writer = await asyncio.open_connection(
                self._host, self._port, limit=MAX_REPLY_BYTES
            )
        try:
            writer.write(command)
            if document:
                for start in range(0, len(document), _CHUNK_BYTES):
                    chunk = document[start : start + _CHUNK_BYTES]
                    writer.write(len(chunk).to_bytes(4, "big") + chunk)
                    await writer.drain()
                writer.write(bytes(4))
            return (await reader.readuntil(b"\0"))[:-1].decode("ascii", "replace")
        finally:
            # `close` would wait until a silent scanner has taken the rest of the document.
            writer.transport.abort()
