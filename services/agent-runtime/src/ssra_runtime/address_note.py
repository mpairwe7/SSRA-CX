"""Say beside an answer that the message names a web address which SSRA does not publish (ADR-069).

The note is added to the finished answer, so it changes no decision and no other word. It never repeats
the address.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from ssra_core import Answer, AnswerSegment, ChannelName, Citation, LocaleCode, fit_text

from ssra_runtime.legal_sections import LegalSection, cite_if_published
from ssra_runtime.nodes.planner import ROOM_FOR_SEVERAL
from ssra_runtime.safety_replies import (
    NOT_PASSED_ON,
    SafetyReply,
    gives_a_warning,
    safety_reply,
)
from ssra_runtime.schemas import RuntimeTurnResponse

_NOTES = (SafetyReply.ADDRESS_NOTE, SafetyReply.ADDRESS_NOTE_SHORT)
_TEXTS = frozenset(safety_reply(note, locale) for note in _NOTES for locale in LocaleCode)


def is_address_note(segment: AnswerSegment) -> bool:
    return segment.text.strip() in _TEXTS


def with_address_note(
    turn: RuntimeTurnResponse, place: Literal["first", "last"] | None, *, max_len: int
) -> RuntimeTurnResponse:
    """Return *turn* with the note at *place*, unless its answer warns of a fraud already.

    The note is never shortened. An answer is, if the two are too long and the address sounds like the
    office. Otherwise the answer stays whole without the note: the address of somebody's shop is not
    worth the figure of their estimate, and nobody can agree to an action that they cannot read.
    """
    answer = turn.answer
    if place is None or any(gives_a_warning(segment.text) for segment in answer.segments):
        return turn
    is_call = turn.channel == ChannelName.VOICE
    has_room = max_len >= ROOM_FOR_SEVERAL and not is_call
    text = safety_reply(_NOTES[0] if has_room else _NOTES[1], turn.locale)
    # A call says only the first sentences of an answer, so the note stands before them.
    is_first = place == "first" or is_call
    if has_room:
        text = f"{text}\n\n" if is_first else f"\n\n{text}"
    room = max_len - len(text) - 1
    segments = _shortened(answer.segments, room)
    may_shorten = is_first and turn.pending_confirmation is None
    if segments != answer.segments and not may_shorten:
        return turn
    # An answer without a source, such as a refusal, stays one. The page counts the sources above it.
    has_sources = bool(answer.citations or turn.citations)
    sources = (
        cite_if_published(LegalSection.CASH_FREE_COLLECTION, "cit_cashfree_2026")
        if has_sources
        else []
    )
    note = AnswerSegment(text=text, citation_ids=[source.id for source in sources])
    segments = [note, *segments] if is_first else [*segments, note]
    cited = _with_sources(answer.citations, sources)
    return turn.model_copy(
        update={
            "answer": answer.model_copy(update={"segments": segments, "citations": cited}),
            # A turn can cite more than its answer does, so each list is extended by itself.
            "citations": _with_sources(turn.citations, sources),
            "has_address_note": True,
        }
    )


def without_address_note(answer: Answer) -> Answer:
    """Return *answer* as it was before the note, for a score that is about the answer."""
    segments = [segment for segment in answer.segments if not is_address_note(segment)]
    if len(segments) == len(answer.segments):
        return answer
    cited = {source for segment in segments for source in segment.citation_ids}
    citations = [citation for citation in answer.citations if citation.id in cited]
    return answer.model_copy(update={"segments": segments, "citations": citations})


def _with_sources(citations: Sequence[Citation], sources: Sequence[Citation]) -> list[Citation]:
    known = {citation.id for citation in citations}
    return [*citations, *(source for source in sources if source.id not in known)]


def _shortened(segments: Sequence[AnswerSegment], room: int) -> list[AnswerSegment]:
    """Return as much of an answer as *room* characters hold, without cutting a figure."""
    kept: list[AnswerSegment] = []
    for segment in segments:
        if len(segment.text) > room:
            text = fit_text(segment.text, fits=lambda text, most=room: len(text) <= most).text
            # Nobody may think that an officer has the request, so this sentence goes before others.
            for sentence in NOT_PASSED_ON.values():
                if sentence in segment.text and sentence not in text:
                    text = sentence
            if len(text) <= room:
                kept.append(segment.model_copy(update={"text": text}))
            break
        kept.append(segment)
        room -= len(segment.text) + 1
    return kept
