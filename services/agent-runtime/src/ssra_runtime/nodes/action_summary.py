"""Says in words what a confirmed action will send (ADR-052)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, NamedTuple

from ssra_runtime.guardrails import (
    validate_neutrality_and_promises,
    verify_no_cross_subject_or_unmasked_pii,
)
from ssra_runtime.safety_replies import NOT_SENT_NOTICE

NO_CONTACT_NAMED = "+211-UNVERIFIED-COLLECTOR"

_SLOT_ID_RE = re.compile(r"slot_(\d{4})_(\d{2})_(\d{2})_(\d{2})(\d{2})", re.IGNORECASE)


class _Wording(NamedTuple):
    """The usual words, and the ones for a message with little room."""

    full: str
    brief: str


_TITLES = {
    "report_scam": _Wording("It is not saved either. Report of a scam", "Not saved. Scam report"),
    "book_appointment": _Wording("Appointment, saved here only", "Appointment, saved here only"),
    "create_case": _Wording("Support case, saved here only", "Support case, saved here only"),
}
WORDS = "summary"  # the argument that holds the person's own words
FROM_THE_PERSON = {WORDS, "suspected_identifier"}
_LABELS = {
    "suspected_identifier": _Wording("Reported contact", "Contact"),
    "office_code": _Wording("Office", "Office"),
    "slot_id": _Wording("Time", "Time"),
    "case_type": _Wording("Type", "Type"),
    WORDS: _Wording("Your words", "Words"),
}


def _may_be_said(text: str) -> bool:
    """Tell whether the output guard lets the assistant write this, also when it only repeats it."""
    return (
        validate_neutrality_and_promises(text).passed
        and verify_no_cross_subject_or_unmasked_pii(text).passed
    )


def _in_words(value: Any) -> str:
    text = str(value)
    if slot := _SLOT_ID_RE.fullmatch(text):
        return "{}-{}-{} {}:{}".format(*slot.groups())
    if text == NO_CONTACT_NAMED:
        return "none named"
    if not _may_be_said(text):
        return _withheld(text)
    return text


def _withheld(text: str) -> str:
    return f"{len(text)} characters from your message that I may not repeat here"


def describe_action(
    tool: str, arguments: Mapping[str, Any], *, brief: bool = False, quote_words: bool = True
) -> str:
    """Name every argument with its value. One without a label shows its own name.

    A person's own words come last, because a short message cuts the end.
    """

    def wording(table: Mapping[str, _Wording], name: str) -> str:
        known = table.get(name, _Wording(name, name))
        return known.brief if brief else known.full

    def shown(name: str, value: Any) -> str:
        return _withheld(str(value)) if name == WORDS and not quote_words else _in_words(value)

    ordered = sorted(arguments.items(), key=lambda item: item[0] == WORDS)
    details = (f"{wording(_LABELS, name)}: {shown(name, value)}." for name, value in ordered)
    return " ".join((f"{NOT_SENT_NOTICE} {wording(_TITLES, tool)}.", *details))
