"""Limits the personal reads and the writes of one person and of one conversation (ADR-067).

The runtime chooses the number of a plan, so a limit for a plan alone stops nobody who makes a new plan
for each call. These totals count who the identity token names. The gateway keeps them in the store that
all processes share.
"""

from __future__ import annotations

import hashlib
import os
import time

from ssra_core import McpErrorCode, SSRAError
from ssra_security import SharedState

from ssra_runtime.caller_watch import caller_keys

READS_SETTING = "SSRA_GATEWAY_PERSONAL_READS_IN_TEN_MINUTES"
WRITES_SETTING = "SSRA_GATEWAY_WRITES_IN_TEN_MINUTES"
# Starting values. The security team sets them when real traffic is known.
DEFAULT_READS, DEFAULT_WRITES = 40, 5

_NAMESPACE = "totals"
# Ten minutes touch at most three pieces of five minutes. So no ten minutes ever hold more than the
# limit, and a caller who waits is served again after `WAIT_SECONDS` at the latest. The person is told so
# (`nodes/open_goals.py`).
_PIECE_SECONDS = 300
_PIECES = 3
WAIT_SECONDS = _PIECES * _PIECE_SECONDS


def _limit(setting: str, default: int) -> int:
    value = (os.environ.get(setting) or "").strip()
    if not value:
        return default
    if not (value.isascii() and value.isdecimal() and int(value)):
        # Nobody gets further by waiting if it is zero, and that is what the person would be told.
        raise SSRAError(
            McpErrorCode.UPSTREAM_UNAVAILABLE,
            f"{setting} must be a whole number from 1 up. A stop switch closes a tool (ADR-055)",
            status_code=503,
        )
    return int(value)


class PersonalTotals:
    def __init__(self, state: SharedState) -> None:
        self._state = state
        self._reads = _limit(READS_SETTING, DEFAULT_READS)
        self._writes = _limit(WRITES_SETTING, DEFAULT_WRITES)

    def take(
        self, *, is_read: bool, subject_ref: str, conversation_id: str | None, card: str | None
    ) -> bool:
        """Count one call, and tell whether the person and the conversation may still make it.

        *card* is the confirmation of an action. A person may press it again, also twice at the same
        time, and the action is still done only once. So it counts once for this person and conversation.

        The store looks and counts in one step, so two calls at the same time cannot both be the last
        one, and a refused call counts nowhere. A call can reach the store when the next piece of time
        has begun, also because the clocks of two gateways differ, so it looks at that piece too. A
        silent store raises its error, and the call is refused.
        """
        kind, limit = ("read", self._reads) if is_read else ("write", self._writes)
        now = int(time.time()) // _PIECE_SECONDS
        callers = caller_keys(subject_ref, conversation_id)
        pieces = (now, now + 1, *(now - back for back in range(1, _PIECES)))
        return self._state.count_within(
            _NAMESPACE,
            [[f"{kind}:{caller}:{piece}" for piece in pieces] for caller in callers],
            limit=limit,
            quiet_seconds=WAIT_SECONDS,
            once=None if card is None else _card_key(card, callers),
        )


def _card_key(card: str, callers: list[str]) -> str:
    return f"card:{hashlib.sha256(' '.join([card, *callers]).encode()).hexdigest()}"
