"""Typed schemas for tool artifacts, confirmations, and turn budgets (Section 6.2)."""

from __future__ import annotations

import time
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from ssra_core import (
    AffectiveSnapshot,
    Answer,
    AuthLevel,
    ChannelName,
    Citation,
    EnglishRouterEnvelope,
    HandoffEnvelope,
    HandoffTicket,
    Intent,
    LocaleCode,
    RiskTier,
)
from ssra_security import ArgumentSource

from ssra_runtime.plan import Plan, TurnIsOverError


class TurnBudget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_tool_calls: int = 16
    tool_calls_used: int = 0
    # `time.monotonic()` after which no further tool call begins.
    deadline_monotonic: float | None = None
    # The same for the part of the message that is being answered, so that the parts after it get time.
    part_ends_monotonic: float | None = None
    max_identical_tool_calls: int = 2
    tool_call_counts: dict[str, int] = Field(default_factory=dict)
    memoized_read_artifacts: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @property
    def ends_monotonic(self) -> float | None:
        ends = [e for e in (self.deadline_monotonic, self.part_ends_monotonic) if e is not None]
        return min(ends, default=None)

    @property
    def has_room(self) -> bool:
        return self.tool_calls_used < self.max_tool_calls and not self.is_late

    @property
    def is_late(self) -> bool:
        ends = self.ends_monotonic
        return ends is not None and time.monotonic() > ends

    def refuse_if_late(self, tool: str) -> None:
        if self.is_late:
            raise TurnIsOverError(tool)

    def let_the_part_finish(self) -> None:
        """Its source answers. A part that was cut off now would throw away what it has read."""
        self.part_ends_monotonic = None

    def begin_part(self, parts_left: int) -> None:
        """Give the next part an equal share of the time that is left. What it leaves goes to the others."""
        now = time.monotonic()
        if self.deadline_monotonic is not None and parts_left > 1:
            self.part_ends_monotonic = now + max(0.0, self.deadline_monotonic - now) / parts_left
        else:
            self.part_ends_monotonic = None


class ToolArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    server: str
    tool: str
    tier: RiskTier
    structured_content: dict[str, Any]
    provenance: dict[str, Any]
    data_classification: str


class PendingConfirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str
    idempotency_key: str
    server: str
    tool: str
    arguments: dict[str, Any]
    sources: tuple[ArgumentSource, ...] = Field(exclude=True)
    """Where each argument came from when the card was made. It stays in this process."""
    action_digest: str
    summary_text: str

    @model_validator(mode="after")
    def _knows_where_each_argument_comes_from(self) -> Self:
        if sorted(self.arguments) != sorted(source.name for source in self.sources):
            raise ValueError("each argument needs exactly one source")
        return self


class RuntimeTurnResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    thread_id: str
    channel: ChannelName
    locale: LocaleCode
    auth_level: AuthLevel
    tier: RiskTier
    policy_decision: Literal["ALLOW", "DENY", "STEP_UP", "HANDOFF"]
    intent: Intent | None = None
    answer: Answer
    artifacts: list[ToolArtifact] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    pending_confirmation: PendingConfirmation | None = None
    handoff_ticket: HandoffTicket | None = None
    handoff_envelope: HandoffEnvelope | None = None
    affective_state: AffectiveSnapshot | None = None
    english_router_envelope: EnglishRouterEnvelope | None = None
    plan: Plan | None = None
    verdict: dict[str, Any] | None = None
    """What was reached, as in the audit log. A fixed reply has none."""
    outcome_verified: bool | None = None
    """True when everything that was asked is done. Nothing when there was nothing to verify."""
    safety_flags: list[str] = Field(default_factory=list)
    has_address_note: bool = False
    """True when the answer says that a web address in the message is not one of SSRA (ADR-069)."""
    speech_proof: str | None = None
    """Lets `/v1/voice/tts` read this answer aloud for a few minutes: the texts of its segments joined
    with one space, in `locale`."""
    audit_event_hash: str
