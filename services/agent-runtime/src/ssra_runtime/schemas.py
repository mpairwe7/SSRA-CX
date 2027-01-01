"""Typed schemas for tool artifacts, confirmations, and turn budgets (Section 6.2)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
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

from ssra_runtime.plan import Plan


class TurnBudget(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_tool_calls: int = 16
    tool_calls_used: int = 0
    # `time.monotonic()` after which no further tool call begins.
    deadline_monotonic: float | None = None
    max_identical_tool_calls: int = 2
    tool_call_counts: dict[str, int] = Field(default_factory=dict)
    memoized_read_artifacts: dict[str, dict[str, Any]] = Field(default_factory=dict)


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
    action_digest: str
    summary_text: str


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
    audit_event_hash: str
