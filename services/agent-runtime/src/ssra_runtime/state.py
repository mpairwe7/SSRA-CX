"""LangGraph conversation state definition (Section 6.2 & October 2026 Agentic CX)."""

from __future__ import annotations

from typing import Any, TypedDict

from ssra_core import (
    AffectiveSnapshot,
    Answer,
    AuthLevel,
    ChannelCapabilities,
    ChannelName,
    Citation,
    EnglishRouterEnvelope,
    HandoffEnvelope,
    HandoffTicket,
    Intent,
    LocaleCode,
    RiskTier,
)

from ssra_runtime.plan import PlanRun, Request, Verdict
from ssra_runtime.schemas import PendingConfirmation, ToolArtifact, TurnBudget


class ConversationGraphState(TypedDict, total=False):
    thread_id: str
    channel: ChannelName
    is_spoken: bool  # The person said the question, in whatever channel.
    names_foreign_address: bool  # Not under .gov.ss (`nodes/web_addresses.py`).
    locale: LocaleCode
    language_state: str
    language_candidate: LocaleCode | None
    capabilities: ChannelCapabilities
    auth_level: AuthLevel
    subject_ref: str | None
    step_up_verified_at: float | None  # Unix time, because checkpoints hold JSON values only
    is_anonymous: bool
    raw_user_text: str
    redacted_user_text: str
    confirmation_token_in: str | None
    repeats_the_request: bool  # The confirmed action comes from this same message.
    idempotency_key_in: str | None
    deterministic_handled: bool
    affective_state: AffectiveSnapshot | None
    english_router_envelope: EnglishRouterEnvelope | None
    prior_intent: str | None
    prior_slots: dict[str, Any]
    tax_subject_known: bool  # An earlier turn got an answer about tax, so "how much extra?" is too.
    channel_candidates: list[str]
    intent: Intent | None
    slots: dict[str, Any]
    tier: RiskTier
    plan_run: PlanRun
    requests: dict[str, Request]  # By goal: what the person asked for.
    parts: list[ConversationGraphState]  # What each pass of the turn gets in place of the whole.
    goal_ids: tuple[str, ...]  # The goals that this pass serves.
    asking_part: ConversationGraphState | None  # It asked the person for an amount.
    guide_part: ConversationGraphState | None  # It showed a step of a guide, which can go on.
    verdict: Verdict
    plan_trace: dict[str, Any] | None
    workflow_stack: list[dict[str, Any]]
    policy_decision: str  # ALLOW | DENY | STEP_UP | HANDOFF
    selected_subgraph: str
    pending_confirmation: PendingConfirmation | None
    artifacts: list[ToolArtifact]
    outcome_verification: dict[str, Any] | None
    citations: list[Citation]
    budget: TurnBudget
    safety_flags: list[str]
    handoff_state: HandoffTicket | None
    handoff_envelope: HandoffEnvelope | None
    answer: Answer | None
    regeneration_count: int
    llm_enabled: bool
    # The message has other parts too, and they need the time that a text model would take.
    shares_the_turn: bool
    # time.monotonic() by which the turn must answer (web BFF deadline minus delivery margin).
    turn_deadline_monotonic: float
    # Personal data is closed for this caller for now (`caller_watch.py`).
    is_limited: bool
    generation_trace: dict[str, Any] | None
    retrieval_diagnostics: dict[str, Any] | None
    knowledge_snapshot_version: str
    # Two states of the knowledge can have the same version, but never the same checksum.
    knowledge_snapshot_checksum: str | None
    validator_feedback: str | None
    running_summary: str
    audit_event_hash: str
