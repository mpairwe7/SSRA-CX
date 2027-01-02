"""Deterministic Conversation Replay & Forensic Reconstruction Engine (Principle 9 & Gate 2).

Principle 9: 'Reconstructable. Any conversation can be replayed: inputs, decisions, prompt,
model and knowledge versions, tool calls and outputs.'
"""

from __future__ import annotations

import threading
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from ssra_core import AuthLevel, ChannelName, LocaleCode, RiskTier, utc_now
from ssra_security import redact_for_logs_and_models


class ReconstructedTurnRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    turn_index: int
    thread_id: str
    recorded_at: datetime
    channel: ChannelName
    locale: LocaleCode
    auth_level: AuthLevel
    subject_ref: str | None
    redacted_input: str
    intent_name: str
    risk_tier: RiskTier
    policy_decision: str
    prompt_version: str
    model_route: str
    knowledge_snapshot_version: str
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)
    citations: list[str] = Field(default_factory=list)
    numbers: list[dict[str, str]] = Field(default_factory=list)
    output_text: str
    abstained: bool
    is_receipt: bool = False
    """The answer is the receipt of a confirmed action, so it has no source to cite."""
    safety_flags: list[str] = Field(default_factory=list)
    audit_event_hash: str
    plan_trace: dict[str, Any] | None = None


MAX_REPLAY_THREADS = 2048
MAX_TURNS_PER_THREAD = 128


class ConversationReplayStore:
    """Stores immutable turn reconstruction records and verifies replay determinism."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._by_thread: dict[str, list[ReconstructedTurnRecord]] = {}
        self._thread_subjects: dict[str, set[str]] = {}

    def record_turn(
        self,
        *,
        thread_id: str,
        channel: ChannelName,
        locale: LocaleCode,
        auth_level: AuthLevel,
        subject_ref: str | None,
        redacted_input: str,
        intent_name: str,
        risk_tier: RiskTier,
        policy_decision: str,
        prompt_version: str,
        model_route: str,
        knowledge_snapshot_version: str,
        tool_calls: list[dict[str, Any]],
        citations: list[str],
        numbers: list[dict[str, str]],
        output_text: str,
        abstained: bool,
        safety_flags: list[str],
        audit_event_hash: str,
        plan_trace: dict[str, Any] | None = None,
        is_receipt: bool = False,
    ) -> ReconstructedTurnRecord:
        with self._lock:
            if thread_id not in self._by_thread and len(self._by_thread) >= MAX_REPLAY_THREADS:
                oldest_tid = next(iter(self._by_thread))
                self._by_thread.pop(oldest_tid, None)
                self._thread_subjects.pop(oldest_tid, None)
            if subject_ref:
                self._thread_subjects.setdefault(thread_id, set()).add(subject_ref)
            history = self._by_thread.setdefault(thread_id, [])
            rec = ReconstructedTurnRecord(
                turn_index=(history[-1].turn_index + 1) if history else 1,
                thread_id=thread_id,
                recorded_at=utc_now(),
                channel=channel,
                locale=locale,
                auth_level=auth_level,
                subject_ref=subject_ref,
                redacted_input=redact_for_logs_and_models(redacted_input),
                intent_name=intent_name,
                risk_tier=risk_tier,
                policy_decision=policy_decision,
                prompt_version=prompt_version,
                model_route=model_route,
                knowledge_snapshot_version=knowledge_snapshot_version,
                tool_calls=tool_calls,
                citations=citations,
                numbers=numbers,
                output_text=redact_for_logs_and_models(output_text),
                abstained=abstained,
                is_receipt=is_receipt,
                safety_flags=safety_flags,
                audit_event_hash=audit_event_hash,
                plan_trace=plan_trace,
            )
            history.append(rec)
            if len(history) > MAX_TURNS_PER_THREAD:
                del history[:-MAX_TURNS_PER_THREAD]
            return rec

    def forget_thread(self, thread_id: str) -> None:
        with self._lock:
            self._by_thread.pop(thread_id, None)
            self._thread_subjects.pop(thread_id, None)

    def reconstruct_thread(self, thread_id: str) -> list[ReconstructedTurnRecord]:
        with self._lock:
            return list(self._by_thread.get(thread_id, []))

    def get_bound_subjects(self, thread_id: str) -> set[str]:
        with self._lock:
            return set(self._thread_subjects.get(thread_id, set()))
