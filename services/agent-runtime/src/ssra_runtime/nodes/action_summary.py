"""Says in words what a confirmed action will send (ADR-051)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from ssra_runtime.safety_replies import NOT_SENT_NOTICE

_SLOT_ID_RE = re.compile(r"slot_(\d{4})_(\d{2})_(\d{2})_(\d{2})(\d{2})", re.IGNORECASE)
_TITLES = {
    "report_scam": "It is not saved either. Report of a scam",
    "book_appointment": "Appointment, saved here only",
    "create_case": "Support case, saved here only",
}
_LABELS = {
    "suspected_identifier": "Reported contact",
    "office_code": "Office",
    "slot_id": "Time",
    "case_type": "Type",
    "summary": "Your words",
}


def _in_words(value: Any) -> str:
    slot = _SLOT_ID_RE.fullmatch(str(value))
    return "{}-{}-{} {}:{}".format(*slot.groups()) if slot else str(value)


def describe_action(tool: str, arguments: Mapping[str, Any]) -> str:
    """Name every argument with its value. One without a label shows its own name.

    A person's own words come last, because a short message cuts the end.
    """
    ordered = sorted(arguments.items(), key=lambda item: item[0] == "summary")
    details = (f"{_LABELS.get(name, name)}: {_in_words(value)}." for name, value in ordered)
    return " ".join((f"{NOT_SENT_NOTICE} {_TITLES.get(tool, tool)}.", *details))
