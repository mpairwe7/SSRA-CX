"""Stop switches that every process of the stack obeys within seconds (ADR-055).

An operator stops a tool, a channel or a model, or lowers the service level. The switches lie in one
record of the shared store, so no process has to start again and no evidence is lost.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import deque
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from ssra_core import RiskTier, SSRAError, metrics, utc_now
from ssra_core.deployment import is_reference_mode

from ssra_security.replay_store import (
    InMemorySecurityReplayStore,
    SharedState,
    ValkeySecurityReplayStore,
)

_log = logging.getLogger("ssra.stop_switches")

# The services may read these keys. Only the operator's own account may write them.
STOP_KEY_PREFIX = "ssra:"
_NAMESPACE, _KEY = "stop", "switches"
REFRESH_SECONDS = 2.0
GRACE_SECONDS = 60.0
EVERYTHING = "*"
WRITES = "writes"
SERVICE = "service"
LOWEST_LEVEL = 5
RETRIEVAL_ONLY_LEVEL = 4


class StopKind(StrEnum):
    TOOL = "tool"
    CHANNEL = "channel"
    MODEL = "model"
    LEVEL = "level"


class StopRecord(BaseModel):
    """Who stopped something, when and why."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    reason: str = Field(min_length=1, max_length=200)
    by: str = Field(min_length=1, max_length=80)
    at: datetime
    level: int | None = Field(default=None, ge=1, le=LOWEST_LEVEL)


# Only an operator writes this field, to say that the list of stops is complete. A store that is new
# or has lost its data does not have it.
_CONFIRMED = "confirmed"

UNREADABLE = StopRecord(
    reason="unreadable record", by="unknown", at=datetime(1970, 1, 1, tzinfo=UTC)
)


def switch_name(kind: StopKind, name: str) -> str:
    return f"{kind.value}:{name}"


_LEVEL = switch_name(StopKind.LEVEL, SERVICE)


def _stated_level(record: StopRecord | None) -> int:
    return 1 if record is None else record.level or LOWEST_LEVEL


@dataclass(frozen=True)
class Stops:
    """What is stopped at the moment.

    If the store has been silent for too long, or no operator has confirmed its list, nobody knows
    whether somebody has stopped something.
    Public answers without a model go on then, and everything that touches a taxpayer stops.
    """

    records: Mapping[str, StopRecord] = field(default_factory=dict[str, StopRecord])
    is_known: bool = True

    def _has(self, kind: StopKind, *names: str) -> bool:
        return any(switch_name(kind, name) in self.records for name in (EVERYTHING, *names))

    def stops_tool(self, server: str, tool: str, tier: RiskTier) -> bool:
        names = [f"{server}.{tool}", f"{server}.{EVERYTHING}"]
        if tier in (RiskTier.T2, RiskTier.T3):
            names.append(WRITES)
        return self._has(StopKind.TOOL, *names) or not (self.is_known or tier == RiskTier.T0)

    @property
    def has_stopped_tools(self) -> bool:
        """Tell whether a kept answer could come from a tool that is stopped now."""
        return any(name.startswith(switch_name(StopKind.TOOL, "")) for name in self.records)

    def stops_channel(self, channel: str) -> bool:
        return self._has(StopKind.CHANNEL, channel)

    def stops_model(self, model: str) -> bool:
        return not self.is_known or self._has(StopKind.MODEL, model)

    @property
    def service_level(self) -> int:
        """Return 1 for the full service up to 5 for a fixed text (`SovereignModelRouter`)."""
        stated = _stated_level(self.records.get(_LEVEL))
        return stated if self.is_known else max(stated, RETRIEVAL_ONLY_LEVEL)


def _parse(fields: Mapping[str, str]) -> dict[str, StopRecord]:
    records: dict[str, StopRecord] = {}
    for name, raw in fields.items():
        if name == _CONFIRMED:
            continue
        try:
            records[name] = StopRecord.model_validate_json(raw)
        except ValidationError:
            # Somebody wanted to stop this. A record that cannot be read does not start it again.
            records[name] = UNREADABLE
    return records


class StopSwitches:
    """Reads the switches of the shared store, at most every `REFRESH_SECONDS`."""

    def __init__(
        self,
        state: SharedState | None = None,
        *,
        needs_confirmation: bool | None = None,
        clock: Callable[[], float] = time.monotonic,
        on_change: Callable[[Stops], None] | None = None,
    ) -> None:
        self.on_change = on_change
        self._needs_confirmation = (
            not is_reference_mode() if needs_confirmation is None else needs_confirmation
        )
        self._state: SharedState = (
            state
            or ValkeySecurityReplayStore.from_env(key_prefix=STOP_KEY_PREFIX)
            or InMemorySecurityReplayStore()
        )
        self._clock = clock
        self._lock = threading.Lock()
        self._stops = Stops()
        self._unreported: deque[Stops] = deque()
        self._asked_at: float | None = None
        self._read_at: float | None = None

    def current(self) -> Stops:
        with self._lock:
            now = self._clock()
            if self._asked_at is None or now - self._asked_at >= REFRESH_SECONDS:
                self._refresh_locked(now)
                self._asked_at = self._clock()
            return self._stops

    def _refresh_locked(self, now: float) -> None:
        before = self._stops
        try:
            fields = self._state.read_fields(_NAMESPACE, _KEY)
            self._read_at = now
            if self._needs_confirmation and _CONFIRMED not in fields:
                # Nobody lifted the earlier stops, so they stay, and so does a lower service level.
                records = {**before.records, **_parse(fields)}
                level = max(records.get(_LEVEL), before.records.get(_LEVEL), key=_stated_level)
                if level is not None:
                    records[_LEVEL] = level
                self._stops = Stops(records, is_known=False)
            else:
                self._stops = Stops(_parse(fields))
        except SSRAError:
            if self._read_at is None or now - self._read_at > GRACE_SECONDS:
                self._stops = Stops(before.records, is_known=False)
        metrics.set_gauge("stop_switches_active", float(len(self._stops.records)))
        metrics.set_gauge("stop_switches_unknown", 0.0 if self._stops.is_known else 1.0)
        if self._stops != before:
            _log.warning(
                "stop_switches_changed stopped=%s known=%s",
                sorted(self._stops.records),
                self._stops.is_known,
            )
            self._unreported.append(self._stops)
        self._report()

    def _report(self) -> None:
        """Tell who wants to know about each change, in order.

        What fails is tried again at the next look. The stop counts at once. The changes that wait
        are few, because there is at most one for each look, and only an operator makes them.
        """
        try:
            while self._unreported:
                if self.on_change is not None:
                    self.on_change(self._unreported[0])
                self._unreported.popleft()
        except Exception as exc:
            _log.error("stop_switches_change_not_reported error=%s", type(exc).__name__)

    def stop(
        self, kind: StopKind, name: str, *, reason: str, by: str, level: int | None = None
    ) -> StopRecord:
        record = StopRecord(reason=reason, by=by, at=utc_now(), level=level)
        self._write(switch_name(kind, name), record.model_dump_json())
        return record

    def set_service_level(self, level: int, *, reason: str, by: str) -> StopRecord:
        return self.stop(StopKind.LEVEL, SERVICE, reason=reason, by=by, level=level)

    def resume(self, kind: StopKind, name: str) -> None:
        self._write(switch_name(kind, name), None)

    def confirm(self, *, by: str) -> None:
        """Say that the list is complete, for a store that is new or has lost its data."""
        record = StopRecord(reason="the list is complete", by=by, at=utc_now())
        self._write(_CONFIRMED, record.model_dump_json())

    def is_confirmed(self) -> bool:
        return _CONFIRMED in self._state.read_fields(_NAMESPACE, _KEY)

    def _write(self, name: str, value: str | None) -> None:
        self._state.write_field(_NAMESPACE, _KEY, name, value)
        with self._lock:
            self._asked_at = None
