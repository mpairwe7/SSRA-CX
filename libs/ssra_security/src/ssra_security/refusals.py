"""One audit event and one log line for each refused request."""

from __future__ import annotations

import logging
from typing import Any

from ssra_security.audit import HashChainedAuditLedger

_audit_logger = logging.getLogger("ssra.audit")


def record_refusal(
    ledger: HashChainedAuditLedger,
    *,
    actor: str,
    action: str,
    resource: str,
    payload: dict[str, Any],
    on_behalf_of: str | None = None,
) -> None:
    """Record a refusal and log its code. A failure to record it does not hide the refusal."""
    _audit_logger.warning(
        "access_refused action=%s stage=%s reason=%s",
        action,
        payload.get("stage", ""),
        payload.get("reason_code", payload.get("error_code", "")),
    )
    try:
        ledger.append(
            actor=actor,
            on_behalf_of=on_behalf_of,
            action=action,
            resource=resource,
            payload=payload,
        )
    except Exception as exc:
        _audit_logger.error(
            "audit_event_not_recorded action=%s error=%s", action, type(exc).__name__
        )
