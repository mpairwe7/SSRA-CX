"""What a person is told after a confirmed action.

A receipt says what this assistant did itself. Its number comes from the action, and no law is behind
it, so it cites nothing. The output guard lets an answer without a source pass only if it is this text.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import NamedTuple

from ssra_core import Answer, LocaleCode

from ssra_runtime.safety_replies import (
    NOT_RECEIVED_SHORT,
    NOT_SAVED_SHORT,
    SafetyReply,
    fit_officer_reply,
    safety_reply,
)
from ssra_runtime.schemas import ToolArtifact


class _Wording(NamedTuple):
    full: str
    short: str


# No status code of a tool is shown: a word such as CONFIRMED sounds like a word of SSRA.
_WORDINGS: dict[str, _Wording] = {
    "report_scam": _Wording(
        "Scam report {report_id} was not saved, and SSRA has not received it.",
        NOT_SAVED_SHORT,
    ),
    "book_appointment": _Wording(
        "Appointment {appointment_id} at office {office_code} is saved in this assistant only: "
        "SSRA has not received it.",
        NOT_RECEIVED_SHORT,
    ),
    "create_case": _Wording(
        "Support case {case_id} ({case_type}) exists only in this assistant: "
        "SSRA has not received it.",
        NOT_RECEIVED_SHORT,
    ),
}


def is_receipt(answer: Answer, artifacts: Iterable[ToolArtifact]) -> bool:
    """Tell whether *answer* names no source because it is the receipt of a confirmed action.

    The output guard has compared its words with those of the receipt.
    """
    return (
        not answer.abstained
        and not answer.citations
        and any(artifact.tool in _WORDINGS for artifact in artifacts)
    )


def receipt_text(artifacts: Iterable[ToolArtifact], *, max_len: int) -> str | None:
    """Return the receipt for the confirmed action of this turn, or None when there was none."""
    for artifact in artifacts:
        if (wording := _WORDINGS.get(artifact.tool)) is not None:
            notice = safety_reply(SafetyReply.OFFICER_NOTICE, LocaleCode.EN)
            return fit_officer_reply(
                f"{wording.full.format(**artifact.structured_content)} {notice}",
                locale=LocaleCode.EN,
                max_len=max_len,
                short=wording.short,
            )
    return None
