"""Checks one document: what it is, the malware scan, the reading, and what the reading shows."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass

from ssra_documents import (
    MEDIA_TYPES,
    Advice,
    DocumentReading,
    ExtractedField,
    Legibility,
    document_legibility,
    extract_fields,
    sniff_kind,
)

from ssra_api.documents.domain import (
    MAX_CHECKS_AT_ONCE,
    DocumentReader,
    DocumentRefusedError,
    MalwareScan,
    MalwareScanner,
    Refusal,
)


@dataclass(frozen=True)
class CheckedDocument:
    malware_scan: MalwareScan
    reading: DocumentReading
    legibility: Legibility
    advice: list[Advice]
    fields: list[ExtractedField]


class DocumentChecks:
    """Runs the checks of this process. All that it keeps is how many are running."""

    def __init__(self) -> None:
        self._running = 0

    @contextmanager
    def place(self) -> Generator[None]:
        """Take one of the places. It is taken before the document arrives and fills the memory."""
        if self._running >= MAX_CHECKS_AT_ONCE:
            raise DocumentRefusedError(Refusal.BUSY)
        self._running += 1
        try:
            yield
        finally:
            self._running -= 1

    async def check(
        self,
        document: bytes,
        *,
        declared_type: str,
        language: str,
        scanner: MalwareScanner | None,
        reader: DocumentReader,
    ) -> CheckedDocument:
        kind = sniff_kind(document)
        if kind is None:
            raise DocumentRefusedError(Refusal.UNSUPPORTED_KIND)
        if declared_type and declared_type != MEDIA_TYPES[kind]:
            raise DocumentRefusedError(Refusal.KIND_DIFFERS)
        # The scan comes first, because the reader opens the document with large parsers.
        if scanner is not None:
            await scanner.scan(document)
        reading = await reader.read(document, kind)
        # A page full of digits takes the rules seconds, and other requests must not wait for them.
        legibility, advice = await asyncio.to_thread(
            document_legibility, reading, language=language
        )
        fields, has_more = await asyncio.to_thread(extract_fields, reading, language=language)
        return CheckedDocument(
            malware_scan=MalwareScan.NOT_PERFORMED if scanner is None else MalwareScan.CLAMD,
            reading=reading,
            legibility=legibility,
            advice=[*advice, Advice.MORE_VALUES] if has_more else advice,
            fields=fields,
        )
