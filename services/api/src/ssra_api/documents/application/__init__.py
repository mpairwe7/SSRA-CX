"""Checks one document, and answers questions about documents that were checked before.

A check is what the document is, the malware scan, the reading, and what the reading shows. Its text goes
to the client, sealed, and comes back with each question (ADR-061).
"""

from __future__ import annotations

import asyncio
from collections.abc import Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import timedelta

from ssra_documents import (
    MEDIA_TYPES,
    Advice,
    DocumentAnswer,
    DocumentReading,
    DocumentText,
    ExtractedField,
    Legibility,
    answer_question,
    document_legibility,
    extract_fields,
    sniff_kind,
    text_of,
)
from ssra_security import SealBrokenError, TextSealer

from ssra_api.documents.domain import (
    MAX_CHECKS_AT_ONCE,
    MAX_QUESTIONS_AT_ONCE,
    DocumentReader,
    DocumentRefusedError,
    MalwareScan,
    MalwareScanner,
    Refusal,
)

# Three of them fit into the 1 MiB that every server on the way lets through. The longest document that
# takes questions, with 200,000 letters, needs about half of this.
MAX_SEALED_TEXT = 300_000
SEALED_TEXT_LIFETIME = timedelta(minutes=60)


@dataclass(frozen=True)
class CheckedDocument:
    malware_scan: MalwareScan
    reading: DocumentReading
    legibility: Legibility
    advice: list[Advice]
    fields: list[ExtractedField]
    sealed_text: str | None
    """What questions need, or None if the document has no text or too much of it."""


class DocumentChecks:
    """Runs the checks and the questions of this process.

    All that it keeps is how many are running, and the key that seals the texts.
    """

    def __init__(self) -> None:
        self._running = 0
        self._answering = 0
        self._sealer = TextSealer(b"ssra-document-text-v1", lifetime=SEALED_TEXT_LIFETIME)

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

    @contextmanager
    def place_for_question(self) -> Generator[None]:
        """Take a place for a question. A check takes minutes, and no question has to wait for one."""
        if self._answering >= MAX_QUESTIONS_AT_ONCE:
            raise DocumentRefusedError(Refusal.BUSY)
        self._answering += 1
        try:
            yield
        finally:
            self._answering -= 1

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
        sealed_text = await asyncio.to_thread(self._seal, reading, language)
        return CheckedDocument(
            malware_scan=MalwareScan.NOT_PERFORMED if scanner is None else MalwareScan.CLAMD,
            reading=reading,
            legibility=legibility,
            advice=[*advice, Advice.MORE_VALUES] if has_more else advice,
            fields=fields,
            sealed_text=sealed_text,
        )

    def _seal(self, reading: DocumentReading, language: str) -> str | None:
        text = text_of(reading, language=language)
        if text is None:
            return None
        sealed = self._sealer.seal(text.model_dump_json().encode("utf-8"))
        return sealed if len(sealed) <= MAX_SEALED_TEXT else None

    def answer(
        self,
        question: str,
        *,
        language: str,
        just_attached: bool,
        sealed_texts: Sequence[str | None],
    ) -> DocumentAnswer:
        """Answer a question from the texts alone. It can take some seconds, so call it in a thread.

        None stands in the place of a file that could not be read.
        """
        try:
            texts = [
                None
                if sealed is None
                else DocumentText.model_validate_json(self._sealer.open(sealed))
                for sealed in sealed_texts
            ]
        except SealBrokenError:
            raise DocumentRefusedError(Refusal.SEALED_TEXT_UNKNOWN) from None
        return answer_question(
            question,
            language=language,
            just_attached=just_attached,
            texts=texts,
        )
