"""The one place that decides what voice may do for a language (ADR-0068).

Every voice route asks `voice_access` before it does anything: recognition, the receptionist, reading
aloud and the status. A recogniser, a language or evidence that is not known is a refusal. Whether
staff have stopped voice is told by the caller, who reads the stop switches (ADR-055).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from types import MappingProxyType
from typing import Literal

from ssra_core import LocaleCode

# Launch a language on voice only after its word-error rate on SSRA test sets meets the gate (<= 0.12)
MAX_VOICE_WER_GATE: float = 0.12


@dataclass(frozen=True)
class VoiceWerEvidence:
    """A measured word-error rate for one language on a named SSRA test set (OQ-008)."""

    locale: LocaleCode
    word_error_rate: float
    test_set: str
    measured_on: date
    utterance_count: int


# Governed launch evidence for voice languages. An entry needs an SSRA-approved measurement on an
# SSRA test set (OQ-008). There is none yet, so every language routes callers to an officer.
APPROVED_VOICE_WER_EVIDENCE: Mapping[LocaleCode, VoiceWerEvidence] = MappingProxyType({})


def _wer_gate_failure(
    locale: LocaleCode, evidence: Mapping[LocaleCode, VoiceWerEvidence]
) -> str | None:
    """Return why a language may not run on voice, or None when its evidence meets the gate."""
    record = evidence.get(locale)
    if (
        record is None
        or record.locale != locale
        or record.utterance_count <= 0
        or not record.test_set.strip()
        or not math.isfinite(record.word_error_rate)
        or record.word_error_rate < 0.0
    ):
        return f"no approved word-error-rate evidence for {locale.value} (OQ-008)"
    if record.word_error_rate > MAX_VOICE_WER_GATE:
        return (
            f"{locale.value} word-error rate {record.word_error_rate:.2f} on {record.test_set} "
            f"is above the {MAX_VOICE_WER_GATE:.2f} gate"
        )
    return None


def is_voice_language_approved(
    locale: LocaleCode,
    evidence: Mapping[LocaleCode, VoiceWerEvidence] = APPROVED_VOICE_WER_EVIDENCE,
) -> bool:
    """Return whether governed word-error-rate evidence allows this language on voice."""
    return _wer_gate_failure(locale, evidence) is None


# listen: turn a recording into text. call: answer words that a caller has spoken. speak: read aloud.
VoicePurpose = Literal["listen", "call", "speak"]
VoiceReason = Literal[
    "ok",
    "stopped",
    "language_not_supported",
    "language_not_approved",
    "no_engine",
    "outside_not_agreed",
]


@dataclass(frozen=True)
class VoiceEngines:
    """The recognisers that this deployment has."""

    has_own: bool
    """SSRA's own recogniser is set up."""
    own_languages: frozenset[str] | None
    """The languages that it states. None: it has not said, so it gets no recording."""
    has_outside: bool
    """A recogniser of an outside service is switched on."""


@dataclass(frozen=True)
class VoiceAccess:
    """What voice may do for one language, one purpose and one caller."""

    allowed: bool
    place: Literal["ssra", "outside"]
    """Who would hear the voice."""
    reason: VoiceReason
    detail: str = ""
    """The reason in words, for the officer and the log."""


def voice_access(
    locale: LocaleCode,
    purpose: VoicePurpose,
    *,
    is_stopped: bool,
    evidence: Mapping[LocaleCode, VoiceWerEvidence],
    engines: VoiceEngines,
    outside_agreed: bool = False,
) -> VoiceAccess:
    """Decide in this order: the staff stop, a recogniser that lists the language, its evidence, the yes.

    - Reading aloud hears nobody, so only the staff stop counts for it.
    - In a call the words arrive as text. If SSRA has no recogniser, the telephone line has recognised
      them, and the evidence decides alone.
    - `outside_agreed` is the speaker's own yes to an outside service, given for this recording.
    """
    if is_stopped:
        return VoiceAccess(False, "ssra", "stopped", "staff have stopped the voice channel")
    if purpose == "speak":
        return VoiceAccess(True, "ssra", "ok")
    place: Literal["ssra", "outside"] = "ssra"
    if locale.value not in (engines.own_languages or ()):
        if engines.has_outside:
            place = "outside"
        elif engines.has_own and engines.own_languages is not None:
            detail = f"the recogniser does not list {locale.value}"
            return VoiceAccess(False, place, "language_not_supported", detail)
        elif engines.has_own or purpose == "listen":
            return VoiceAccess(False, place, "no_engine", "no recogniser is ready")
    if failure := _wer_gate_failure(locale, evidence):
        return VoiceAccess(False, place, "language_not_approved", failure)
    if place == "outside" and purpose == "listen" and not outside_agreed:
        detail = "the speaker has not agreed to an outside service"
        return VoiceAccess(False, place, "outside_not_agreed", detail)
    return VoiceAccess(True, place, "ok")
