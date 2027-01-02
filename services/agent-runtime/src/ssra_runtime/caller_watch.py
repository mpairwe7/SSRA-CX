"""Notices a caller who keeps trying, and closes personal data for them (ADR-055).

Each refused message looks harmless alone. What tells an attacker apart is the number of refusals
for one taxpayer account or in one conversation. All kinds of refusals count in one score, so mixing
them does not help. Public answers go on, so that a person who was misunderstood still gets help.
"""

from __future__ import annotations

import hashlib
import logging
from enum import StrEnum

from ssra_core import McpErrorCode, SSRAError, metrics
from ssra_core.observability import record_security_event
from ssra_security import (
    HashChainedAuditLedger,
    InMemorySecurityReplayStore,
    SharedState,
    record_refusal,
)

_log = logging.getLogger("ssra.caller_watch")
_NAMESPACE = "watch"
QUIET_SECONDS = 3600  # Without a refusal for so long, the count begins again at 0.


class Signal(StrEnum):
    BLOCKED_MESSAGE = "blocked_message"
    REFUSED_LOOKUP = "refused_lookup"


# A person mistypes a number now and then, so a refused lookup counts less than a blocked message.
LIMIT = 10
POINTS = {Signal.BLOCKED_MESSAGE: 2, Signal.REFUSED_LOOKUP: 1}


def caller_keys(subject_ref: str | None, conversation_id: str | None) -> list[str]:
    """Name the account and the conversation. A visitor may choose the id of a conversation, and it
    must never count for an account of the same name."""
    named = (("account", subject_ref), ("conversation", conversation_id))
    return [
        f"{kind}:{hashlib.sha256(name.encode()).hexdigest()[:32]}" for kind, name in named if name
    ]


class CallerWatch:
    """Counts the refusals of each caller, in the store that all processes share."""

    def __init__(self, state: SharedState | None = None) -> None:
        self._state: SharedState = state or InMemorySecurityReplayStore()
        self.audit_ledger: HashChainedAuditLedger | None = None
        for signal in Signal:  # Prometheus sees no increase in a series that begins at 1.
            metrics.inc("callers_limited_total", 0.0, labels={"signal": signal.value})

    def _add(self, caller: str, points: int) -> int:
        return self._state.add_until_quiet(_NAMESPACE, caller, points, QUIET_SECONDS)

    def note(self, signal: Signal, *, subject_ref: str | None, conversation_id: str | None) -> None:
        """Count one refusal. The one that reaches the limit is reported."""
        has_reached_limit = False
        points = POINTS[signal]
        for caller in caller_keys(subject_ref, conversation_id):
            try:
                has_reached_limit |= LIMIT <= self._add(caller, points) < LIMIT + points
            except SSRAError as exc:
                _log.warning("caller_watch_not_counted code=%s", exc.code.value)
        if not has_reached_limit:
            return
        metrics.inc("callers_limited_total", labels={"signal": signal.value})
        record_security_event("caller_limited", reason=signal.value)
        if self.audit_ledger is not None:
            record_refusal(
                self.audit_ledger,
                actor="ssra-caller-watch",
                on_behalf_of=subject_ref,
                action="conversation.caller.limited",
                resource=f"thread://{conversation_id or 'unknown'}",
                payload={
                    "stage": "caller_watch",
                    "reason_code": signal.value,
                    "quiet_seconds": QUIET_SECONDS,
                },
            )

    def is_limited(self, *, subject_ref: str | None, conversation_id: str | None) -> bool:
        """Tell whether personal data is closed for the account or the conversation.

        A silent store raises its error, so there is no personal data either, and nobody is told
        about refusals that may not exist.
        """
        return any(self._add(c, 0) >= LIMIT for c in caller_keys(subject_ref, conversation_id))


def too_many_refusals() -> SSRAError:
    return SSRAError(
        McpErrorCode.RATE_LIMITED,
        "Personal data is closed for this caller for an hour after repeated refusals",
        status_code=429,
    )
