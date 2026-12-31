"""Process-local CloudEvents buffer for reference mode; it is not a transactional outbox.

It keeps only the newest events and forgets the rest, so nothing may rely on it for delivery.
"""

from __future__ import annotations

import threading
from collections import deque
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict
from ssra_core import McpErrorCode, SSRAError, metrics, new_id, utc_now
from ssra_security import redact_pii

MAX_STAGED_OUTBOX_EVENTS = 4096


def _redact_outbox_value(val: Any) -> Any:
    """Recursively redact PII in strings, dicts, lists, and tuples before outbox staging."""
    if isinstance(val, str):
        return redact_pii(val).redacted_text
    if isinstance(val, dict):
        return {str(k): _redact_outbox_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_redact_outbox_value(item) for item in val]
    if isinstance(val, tuple):
        return tuple(_redact_outbox_value(item) for item in val)
    return val


def redact_outbox_data(data: dict[str, Any]) -> dict[str, Any]:
    """Sanitize a domain event payload dictionary by recursively redacting PII."""
    return {str(k): _redact_outbox_value(v) for k, v in data.items()}


_redact_outbox_data = redact_outbox_data


class OutboxCloudEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    specversion: str = "1.0"
    id: str
    source: str
    type: str
    subject: str
    time: datetime
    datacontenttype: str = "application/json"
    data: dict[str, Any]
    published_to_nats: bool = False


class InMemoryOutboxBuffer:
    """Hold the newest PII-redacted events for reference mode without claiming durable delivery.

    A full buffer drops its oldest event and counts it in `ssra_reference_outbox_dropped_total`.
    """

    def __init__(self, *, max_staged_events: int = MAX_STAGED_OUTBOX_EVENTS) -> None:
        """Initialise an in-memory event buffer with an explicit capacity."""
        if max_staged_events < 1:
            raise ValueError("max_staged_events must be at least 1")
        self._lock = threading.RLock()
        self._staged: deque[OutboxCloudEvent] = deque(maxlen=max_staged_events)
        self._active_knowledge_snapshot: str = "2026.10.1"

    @property
    def active_knowledge_snapshot(self) -> str:
        """Return the currently active published knowledge snapshot version."""
        with self._lock:
            return self._active_knowledge_snapshot

    @property
    def staged_events(self) -> tuple[OutboxCloudEvent, ...]:
        """Return an immutable snapshot of events held only in this process."""
        with self._lock:
            return tuple(self._staged)

    def stage_domain_event(
        self,
        *,
        context_name: str,
        event_type: str,
        subject: str,
        data: dict[str, Any],
    ) -> OutboxCloudEvent:
        """Stage a PII-redacted CloudEvents 1.0 event in the process-local reference buffer."""
        with self._lock:
            is_snapshot_event = (
                event_type
                in (
                    "ssra.knowledge.snapshot.published.v1",
                    "ssra.knowledge.snapshot.rolled_back.v1",
                )
                and "active_version" in data
            )
            if is_snapshot_event:
                self._active_knowledge_snapshot = str(data["active_version"])
            evt = OutboxCloudEvent(
                id=new_id("outbox"),
                source=f"urn:ssra:api:{context_name}",
                type=event_type,
                subject=subject,
                time=utc_now(),
                data=_redact_outbox_data(data),
                published_to_nats=False,
            )
            if len(self._staged) == self._staged.maxlen:
                metrics.inc("reference_outbox_dropped_total")
            self._staged.append(evt)
            return evt

    def flush_to_jetstream(self) -> int:
        """Fail closed because no NATS JetStream publisher is configured."""
        raise SSRAError(
            McpErrorCode.UPSTREAM_UNAVAILABLE,
            "NATS JetStream publisher is not configured; no events were published or removed from the buffer.",
            status_code=503,
        )


_default_outbox = InMemoryOutboxBuffer()


def get_outbox_store() -> InMemoryOutboxBuffer:
    """Return the process-local reference event buffer."""
    return _default_outbox
