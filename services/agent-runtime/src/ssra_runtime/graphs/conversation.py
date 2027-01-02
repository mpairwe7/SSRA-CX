"""Supervisor Conversation Graph built on LangGraph 1.2.x (Section 6.1).

Executes the 11-node deterministic shell in strict order:
1. ingress -> 2. deterministic_router -> 3. input_guard -> 4. understand
-> for each part of the message (`parts.py`): 5. policy_gate -> 6/7. specialist subgraph + tool_exec
   -> 10. confirm -> 8. compose -> 9. output_guard
-> 11. egress
"""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from datetime import datetime
from itertools import islice
from typing import Any, Literal, NamedTuple

from langgraph.checkpoint.memory import InMemorySaver
from pydantic import BaseModel
from ssra_core import (
    Answer,
    AnswerSegment,
    AuthLevel,
    ChannelBulkhead,
    ChannelName,
    Citation,
    ConversationEvent,
    GenerativeUIComponent,
    GenerativeUIComponentName,
    HandoffTicket,
    Intent,
    IntentName,
    LocaleCode,
    McpErrorCode,
    RiskTier,
    SSRAError,
    build_agentic_cx_span_attributes,
    build_genai_evaluation_event,
    build_genai_span_attributes,
    ensure_w3c_traceparent,
    get_active_traceparent,
    juba_today,
    otlp_exporter,
)
from ssra_llm import AnonymousT0SemanticCache, PromptRegistry, SovereignModelRouter
from ssra_security import (
    LOWEST_LEVEL,
    HashChainedAuditLedger,
    IdentityRefusedError,
    Stops,
    record_refusal,
    redact_pii,
)

from ssra_runtime.caller_watch import Signal
from ssra_runtime.graphs.parts import run_parts, was_model_called
from ssra_runtime.guardrails.injection import check_prompt_injection
from ssra_runtime.legal_sections import LegalSection, cite_if_published
from ssra_runtime.memory import SubjectPreferenceMemoryStore
from ssra_runtime.nodes import (
    ActiveWorkflowCursor,
    deterministic_router_node,
    egress_node,
    ingress_node,
    input_guard_node,
    policy_gate_node,
    understand_node,
)
from ssra_runtime.nodes.goals import GUIDES
from ssra_runtime.nodes.llm_compose import compose_mode
from ssra_runtime.nodes.planner import MAX_WORKFLOW_STACK_DEPTH
from ssra_runtime.nodes.receipts import is_receipt
from ssra_runtime.nodes.understand import CALCULATION_SLOT_KEYS
from ssra_runtime.plan import PlanRun, StepOutcome
from ssra_runtime.plan_trace import plan_trace, rebuild_plan
from ssra_runtime.replay import ConversationReplayStore, ReconstructedTurnRecord
from ssra_runtime.safety_replies import SafetyReply, fit_officer_reply, safety_reply
from ssra_runtime.schemas import PendingConfirmation, RuntimeTurnResponse, ToolArtifact
from ssra_runtime.state import ConversationGraphState
from ssra_runtime.tools import GovernedMcpGatewayClient, acting_with

_audit_logger = logging.getLogger("ssra.audit")

# The web BFF aborts /api/turns after 15 s (apps/web/server.js); answer inside 13 s.
TURN_DEADLINE_SECONDS = 13.0

_CARRYOVER_SLOT_KEYS: tuple[str, ...] = (
    *sorted(CALCULATION_SLOT_KEYS),
    "verification_mode",
    "office_code",
)
_SAFE_THREAD_ID_RE = re.compile(r"^[A-Za-z0-9_:-]{1,128}$")
MAX_TRACKED_RUNTIME_THREADS: int = 2048
MAX_FORGOTTEN_THREADS: int = 10_000
# Stands in audit events for an id that failed its check. No valid thread id has these characters.
_UNSAFE_THREAD_ID = "<unsafe-id>"


class SubjectAccessError(SSRAError):
    """The caller does not prove to be the taxpayer that the request or the conversation is about."""

    def __init__(self, reason_code: str, message: str) -> None:
        super().__init__(McpErrorCode.NOT_AUTHORIZED, message, status_code=403)
        self.reason_code = reason_code


class ThreadIdFilter:
    """Remember thread ids in fixed memory (a Bloom filter).

    It never forgets an id. It can claim to know a new one: about 1 in 100 after 400,000 ids. So use
    it only where a wrong "yes" is safe, such as keeping a question inside the runtime.
    """

    _BITS = 1 << 22
    _HASHES = 7

    def __init__(self) -> None:
        self._bits = bytearray(self._BITS // 8)

    def _positions(self, thread_id: str) -> list[int]:
        digest = hashlib.blake2b(thread_id.encode(), digest_size=4 * self._HASHES).digest()
        return [
            int.from_bytes(digest[i : i + 4], "big") % self._BITS for i in range(0, len(digest), 4)
        ]

    def add(self, thread_id: str) -> None:
        for position in self._positions(thread_id):
            self._bits[position // 8] |= 1 << (position % 8)

    def __contains__(self, thread_id: str) -> bool:
        return all(self._bits[p // 8] & (1 << (p % 8)) for p in self._positions(thread_id))


def validate_safe_thread_id(thread_id: str) -> str:
    """Validate thread_id format per CVE-2026-48776 to prevent path traversal or key injection."""
    cleaned = thread_id.strip()
    if not _SAFE_THREAD_ID_RE.match(cleaned):
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            f"Unsafe or malformed thread_id '{thread_id[:32]}' rejected (CVE-2026-48776)",
            status_code=400,
        )
    return cleaned


def validate_safe_subject_ref(subject_ref: str, *, auth_level: AuthLevel) -> str:
    """Validate subject_ref format and block anonymous subject-binding smuggling (ASI03)."""
    if auth_level == AuthLevel.ANONYMOUS:
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            "Anonymous turns cannot bind a non-null subject_ref (ASI03 Confused-Deputy guard)",
            status_code=401,
        )
    cleaned = subject_ref.strip()
    if not _SAFE_THREAD_ID_RE.match(cleaned):
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            f"Unsafe or malformed subject_ref '{subject_ref[:32]}' rejected (ASI03)",
            status_code=400,
        )
    return cleaned


def verify_checkpoint_primitives_only(value: Any) -> bool:
    """Verify state values are JSON-safe primitives or Pydantic models (CVE-2026-48775 / CVE-2026-27794)."""
    if value is None or isinstance(value, (str, int, float, bool, BaseModel)):
        return True
    if isinstance(value, (list, tuple)):
        return all(verify_checkpoint_primitives_only(v) for v in value)
    if isinstance(value, dict):
        return all(
            isinstance(k, str) and verify_checkpoint_primitives_only(v) for k, v in value.items()
        )
    return False


class _Pending(NamedTuple):
    """An action that waits for the person, and the message that asked for it."""

    confirmation: PendingConfirmation
    intent: Intent | None
    tier: RiskTier
    message_digest: str


def _outcome_verified(verdict: Mapping[str, Any] | None, answer: Answer) -> bool | None:
    """Tell whether everything that was asked is done, or None when there is nothing to verify yet."""
    if verdict is None or (answer.abstained and not verdict["faults"]):
        return None
    waits = [goal["open_because"] == StepOutcome.AWAITS_PERSON for goal in verdict["open_goals"]]
    if waits and all(waits) and not (verdict["faults"] or verdict["is_cut"]):
        return None
    return verdict["status"] == "complete"


def _goal_outcome(
    resp: RuntimeTurnResponse,
) -> (
    Literal[
        "autonomous_resolved",
        "partly_resolved",
        "async_continued",
        "t4_mandatory_handoff",
        "abstained",
    ]
    | None
):
    """Return how the turn ended for the statistics, or None for a fixed reply, which has no goal."""
    open_goals = resp.verdict["open_goals"] if resp.verdict is not None else []
    if resp.tier == RiskTier.T4:
        return "t4_mandatory_handoff"
    if any(goal["open_because"] == StepOutcome.AWAITS_PERSON for goal in open_goals):
        return "async_continued"
    if resp.answer.abstained:
        return "abstained"
    if resp.verdict is None:
        return None
    is_complete = resp.verdict["status"] == "complete" and resp.handoff_ticket is None
    return "autonomous_resolved" if is_complete else "partly_resolved"


class TurnFaithfulness(NamedTuple):
    prometheus_score: float | None
    otel_score: float
    otel_label: str


def compute_turn_faithfulness(resp: RuntimeTurnResponse) -> TurnFaithfulness:
    """Compute grounding faithfulness metrics shared by Prometheus and OTel."""
    has_guard_failure = any(
        flag.startswith(
            (
                "GROUNDING_FAILED:",
                "NUMERIC_PROVENANCE_FAILED:",
                "NEUTRALITY_GUARD_FAILED:",
                "PII_GUARD_FAILED:",
            )
        )
        for flag in resp.safety_flags
    )
    if resp.answer.abstained:
        if has_guard_failure:
            return TurnFaithfulness(0.0, 0.0, "guard_rejected")
        return TurnFaithfulness(None, 1.0, "abstained")
    segs = resp.answer.segments
    cited_segs = sum(1 for seg in segs if seg.citation_ids)
    seg_ratio = cited_segs / len(segs) if segs else 0.0
    has_citations = bool(resp.citations or resp.answer.citations)
    if is_receipt(resp.answer, resp.artifacts):
        return TurnFaithfulness(None, 1.0, "receipt")
    if not has_citations or seg_ratio == 0.0:
        return TurnFaithfulness(0.0, 0.0, "ungrounded")
    # An answer that serves only some of the requests is still grounded. A faulty tool result is not.
    if resp.verdict is None or not resp.verdict["faults"]:
        score = round(seg_ratio, 4)
        return TurnFaithfulness(
            score, score, ("grounded" if score >= 1.0 else "partially_grounded")
        )
    score = round(0.5 * seg_ratio, 4)
    return TurnFaithfulness(score, score, "partially_grounded")


_TAX_SERVERS = frozenset({"customs", "knowledge", "ledger", "tax-facts", "taxpayer"})


def _is_about_tax(answer: object, artifacts: Sequence[ToolArtifact]) -> bool:
    """Tell whether an answer shows that the conversation is about tax. A check of a sender does not."""
    # The tax facts beside a conditional answer come from the section it guessed.
    is_conditional = any(art.structured_content.get("subject_unclear") for art in artifacts)
    return (
        isinstance(answer, Answer)
        and not answer.abstained
        and not is_conditional
        and any(art.server in _TAX_SERVERS for art in artifacts)
    )


class SSRAConversationRuntime:
    """Deterministic LangGraph supervisor runtime with checkpointer and governed MCP gateway."""

    def __init__(
        self,
        *,
        gateway: GovernedMcpGatewayClient | None = None,
        audit_ledger: HashChainedAuditLedger | None = None,
        replay_store: ConversationReplayStore | None = None,
    ) -> None:
        self.gateway = gateway or GovernedMcpGatewayClient()
        self.audit_ledger = audit_ledger or HashChainedAuditLedger.from_env()
        self.gateway.stop_switches.on_change = self._record_stops
        self.gateway.watch.audit_ledger = self.audit_ledger
        self.replay_store = replay_store or ConversationReplayStore()
        self.preference_store = SubjectPreferenceMemoryStore()
        self.model_router = SovereignModelRouter()
        self.semantic_cache = AnonymousT0SemanticCache()
        self.channel_bulkhead = ChannelBulkhead()
        self.checkpointer = InMemorySaver()
        self._state_lock = threading.RLock()
        self._thread_subject_binding: dict[str, str] = {}
        self._ever_bound = ThreadIdFilter()
        self._running_turns: Counter[str] = Counter()
        self._pending_by_thread: dict[str, _Pending] = {}
        self._workflow_stack_by_thread: dict[str, list[dict[str, Any]]] = {}
        self._checkpoint_state_by_thread: dict[str, dict[str, Any]] = {}
        self._last_cached_snapshot: str | None = None
        # A question can arrive, or its answer can end, after its conversation was deleted.
        self._forgotten_threads: OrderedDict[str, None] = OrderedDict()

    def _record_stops(self, stops: Stops) -> None:
        self.audit_ledger.append(
            actor="ssra-agent-runtime",
            action="service.stops.changed",
            resource="service://stop-switches",
            payload={
                "is_known": stops.is_known,
                "service_level": stops.service_level,
                "stopped": {
                    name: record.model_dump(mode="json", exclude_none=True)
                    for name, record in sorted(stops.records.items())
                },
            },
        )

    def forget_threads(self, thread_ids: list[str]) -> None:
        """Delete everything kept to continue or replay these conversations. Repeating it is harmless.

        The thread id is the key to an anonymous conversation only. If one of these is tied to a
        taxpayer, nothing is deleted. The audit log stays: it holds ids and routes, not the messages.
        It also gets an event for each deletion before it happens, and one for a refusal.
        """
        safe_ids = list(dict.fromkeys(validate_safe_thread_id(tid) for tid in thread_ids))
        with self._state_lock:
            tied_id = next((tid for tid in safe_ids if self._is_tied_to_a_taxpayer(tid)), None)
            if tied_id is not None:
                self._append_refusal_event(
                    action="conversation.thread.forget_refused",
                    resource=f"thread://{tied_id}",
                    payload={"reason_code": "THREAD_TIED_TO_SUBJECT", "count": len(safe_ids)},
                )
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    "A conversation tied to a taxpayer cannot be deleted by its thread id",
                    status_code=403,
                )
            for safe_id in safe_ids:
                self.audit_ledger.append(
                    actor="ssra-agent-runtime",
                    action="conversation.thread.forgotten",
                    resource=f"thread://{safe_id}",
                    payload={
                        "replay_record_count": len(self.replay_store.reconstruct_thread(safe_id))
                    },
                )
                # Marked first, so that nobody can replay it even if dropping its state fails.
                self._forgotten_threads[safe_id] = None
                self._forgotten_threads.move_to_end(safe_id)
                self._drop_thread_state(safe_id)
            while len(self._forgotten_threads) > MAX_FORGOTTEN_THREADS:
                self._forgotten_threads.popitem(last=False)

    def _append_refusal_event(
        self,
        *,
        action: str,
        resource: str,
        payload: dict[str, Any],
        on_behalf_of: str | None = None,
    ) -> None:
        record_refusal(
            self.audit_ledger,
            actor="ssra-agent-runtime",
            action=action,
            resource=resource,
            payload=payload,
            on_behalf_of=on_behalf_of,
        )

    def _is_tied_to_a_taxpayer(self, safe_id: str) -> bool:
        return safe_id in self._thread_subject_binding or bool(
            self.replay_store.get_bound_subjects(safe_id)
        )

    def _drop_thread_state(self, safe_id: str) -> None:
        self._drop_working_state(safe_id)
        self.replay_store.forget_thread(safe_id)

    def _drop_working_state(self, safe_id: str) -> None:
        for by_thread in (
            self._thread_subject_binding,
            self._pending_by_thread,
            self._workflow_stack_by_thread,
            self._checkpoint_state_by_thread,
        ):
            by_thread.pop(safe_id, None)
        self.checkpointer.delete_thread(safe_id)

    def _evict_overflow_threads(self) -> None:
        """Enforce `MAX_TRACKED_RUNTIME_THREADS` FIFO eviction across per-thread dictionaries (`ASI08`)."""
        # Without its tie, a taxpayer's conversation would pass for an anonymous one. So the tie goes
        # together with the working state, and stays while a turn of that conversation runs.
        excess = max(0, len(self._thread_subject_binding) - MAX_TRACKED_RUNTIME_THREADS)
        idle = (tid for tid in self._thread_subject_binding if tid not in self._running_turns)
        for safe_id in list(islice(idle, excess)):
            self._drop_working_state(safe_id)
        for s in (
            self._pending_by_thread,
            self._workflow_stack_by_thread,
            self._checkpoint_state_by_thread,
        ):
            while len(s) > MAX_TRACKED_RUNTIME_THREADS:
                s.pop(next(iter(s)), None)

    def apply_officer_handback_resolution(
        self,
        *,
        thread_id: str,
        approved_next_intent: IntentName,
        return_to_ai_step: int = 1,
        resolution_summary: str = "",
    ) -> ActiveWorkflowCursor:
        """Seed a conversation thread's `workflow_stack` with an officer's verified hand-back cursor."""
        safe_id = validate_safe_thread_id(thread_id)
        cursor = ActiveWorkflowCursor(
            workflow_id=f"wf_{safe_id}",
            journey_intent=approved_next_intent,
            current_step=max(1, return_to_ai_step),
            total_steps=3,
            status="ACTIVE",
            officer_note=redact_pii(resolution_summary).redacted_text[:200],
        )
        stack = self._workflow_stack_by_thread.setdefault(safe_id, [])
        stack.append(cursor.model_dump(mode="json"))
        if len(stack) > MAX_WORKFLOW_STACK_DEPTH:
            del stack[:-MAX_WORKFLOW_STACK_DEPTH]
        return cursor

    def _emit_turn_telemetry(
        self,
        resp: RuntimeTurnResponse,
        *,
        model_route: str,
        snapshot: str,
        was_model_called: bool = False,
    ) -> None:
        """Emit non-blocking OTel GenAI v0.1.0 invoke_agent span and grounding evaluation event."""
        active_tp = ensure_w3c_traceparent(get_active_traceparent())
        verdict = resp.verdict or {}
        # Nobody reports how many tokens a model used, so then the span names no number.
        tokens = None if was_model_called else 0
        gen_span = build_genai_span_attributes(
            model=model_route,
            input_tokens=tokens,
            output_tokens=tokens,
            channel=resp.channel,
            locale=resp.locale,
            intent=resp.intent.intent if resp.intent else "deterministic",
            tier=resp.tier,
            knowledge_snapshot=snapshot,
            conversation_id=resp.thread_id,
            plan_digest=resp.plan.digest if resp.plan is not None else None,
            plan_verdict=verdict.get("status"),
            plan_goal_count=len(resp.plan.goals) if resp.plan is not None else None,
            plan_open_goal_count=len(verdict["open_goals"]) if verdict else None,
        )
        attributes = gen_span.to_otel_dict()
        if goal_outcome := _goal_outcome(resp):
            cx_span = build_agentic_cx_span_attributes(
                goal_id=f"goal_{resp.thread_id}",
                goal_step_count=max(1, len(resp.artifacts)),
                goal_outcome=goal_outcome,
                locale=resp.locale,
            )
            attributes |= cx_span.to_otel_dict()
        otlp_exporter.emit_span(
            name="invoke_agent ssra-assist",
            attributes=attributes,
            traceparent=active_tp,
        )
        faithfulness = compute_turn_faithfulness(resp)
        eval_ev = build_genai_evaluation_event(
            evaluation_name="ssra.grounding_faithfulness",
            score_value=faithfulness.otel_score,
            score_label=faithfulness.otel_label,
            conversation_id=resp.thread_id,
            traceparent=active_tp,
        )
        otlp_exporter.emit_log_event(
            event_name=eval_ev["event_name"],
            attributes=eval_ev["attributes"],
            traceparent=eval_ev["traceparent"],
        )

    def reconstruct_conversation(self, thread_id: str) -> list[ReconstructedTurnRecord]:
        """Reconstruct the immutable turn-by-turn forensic history for a validated thread_id."""
        safe_id = validate_safe_thread_id(thread_id)
        with self._state_lock:
            # An answer that was being written during the deletion is recorded until its turn ends.
            if safe_id in self._forgotten_threads and not self._is_tied_to_a_taxpayer(safe_id):
                return []
        return self.replay_store.reconstruct_thread(safe_id)

    def get_thread_bound_subjects(self, thread_id: str) -> set[str]:
        """Return subject identifiers bound to a thread independently of turn history trimming or eviction."""
        safe_id = validate_safe_thread_id(thread_id)
        subjects = self.replay_store.get_bound_subjects(safe_id)
        with self._state_lock:
            runtime_subject = self._thread_subject_binding.get(safe_id)
        if runtime_subject is not None:
            subjects.add(runtime_subject)
        return subjects

    def _execute_graph_fast(
        self,
        initial_state: ConversationGraphState,
        safe_thread_id: str,
    ) -> ConversationGraphState:
        """Execute the 11-node deterministic state machine on the calling thread without per-turn ThreadPoolExecutor churn."""
        with self._state_lock:
            # A taxpayer may have tied the conversation since this turn began.
            self._refuse_other_callers(safe_thread_id, initial_state.get("subject_ref"))
            prev_chk = self._checkpoint_state_by_thread.get(safe_thread_id, {})
        state: dict[str, Any] = {
            **{
                k: prev_chk[k]
                for k in (
                    "affective_state",
                    "language_candidate",
                    "language_state",
                    "prior_intent",
                    "prior_slots",
                    "running_summary",
                    "tax_subject_known",
                )
                if k in prev_chk
            },
            **initial_state,
        }
        state.update(ingress_node(state))  # pyright: ignore[reportArgumentType]
        state.update(deterministic_router_node(state))  # pyright: ignore[reportArgumentType]
        if not state.get("deterministic_handled"):
            state.update(input_guard_node(state))  # pyright: ignore[reportArgumentType]
            if state.get("policy_decision") == "DENY":
                self.gateway.watch.note(
                    Signal.BLOCKED_MESSAGE,
                    subject_ref=initial_state.get("subject_ref"),
                    conversation_id=safe_thread_id,
                )
            else:
                state.update(understand_node(state))  # pyright: ignore[reportArgumentType]
                run: PlanRun = state["plan_run"]
                try:
                    turn = run_parts(
                        state,  # pyright: ignore[reportArgumentType]
                        run=run,
                        parts=state["parts"],
                        gateway=self.gateway,
                        audit_ledger=self.audit_ledger,
                    )
                except SSRAError as error:
                    error.plan_trace = plan_trace(run, state.get("budget"))
                    raise
                state.update(turn)
        state.update(egress_node(state, self.audit_ledger))  # pyright: ignore[reportArgumentType]
        with self._writing(safe_thread_id, initial_state.get("subject_ref")):
            # The next message may answer the part that asked for an amount.
            asked_last = state.get("asking_part") or state
            cur_intent = asked_last.get("intent")
            cur_slots = asked_last.get("slots") or {}
            prev_slots = dict(prev_chk.get("prior_slots") or {})
            next_prior_slots = {
                **prev_slots,
                **{k: cur_slots[k] for k in _CARRYOVER_SLOT_KEYS if k in cur_slots},
            }
            # These belong to one calculation, so they lapse when a turn does not use them.
            for key in CALCULATION_SLOT_KEYS:
                if key not in cur_slots:
                    next_prior_slots.pop(key, None)
            next_prior_intent = (
                cur_intent.intent.value
                if isinstance(cur_intent, Intent)
                else prev_chk.get("prior_intent")
            )
            self._checkpoint_state_by_thread[safe_thread_id] = {
                **{
                    k: state[k]
                    for k in ("affective_state", "language_candidate", "language_state")
                    if k in state
                },
                "prior_intent": next_prior_intent,
                "prior_slots": next_prior_slots,
                # Another turn of this conversation may have ended since this one began.
                "tax_subject_known": bool(
                    self._checkpoint_state_by_thread.get(safe_thread_id, {}).get(
                        "tax_subject_known"
                    )
                )
                or _is_about_tax(state.get("answer"), state.get("artifacts") or []),
                "running_summary": str(state.get("running_summary", ""))[:280],
            }
            self._evict_overflow_threads()
        return state  # pyright: ignore[reportReturnType]

    def run_turn(
        self,
        event: ConversationEvent,
        *,
        is_spoken: bool = False,
        auth_level: AuthLevel = AuthLevel.ANONYMOUS,
        subject_ref: str | None = None,
        step_up_verified_at: datetime | None = None,
        identity_token: str | None = None,
        confirmation_token: str | None = None,
        idempotency_key: str | None = None,
    ) -> RuntimeTurnResponse:
        """Execute one turn, and leave nothing behind when its conversation was deleted.

        A turn that ends with an error leaves a `conversation.turn.refused` audit event.
        `is_spoken` says that the person said the question, in whatever channel. It counts for the
        staff stop of voice and for the audit, and the answer is the same as for a typed question.
        `step_up_verified_at` says when the taxpayer signed in for a step-up action. Without it, no
        such action runs. `identity_token` is the proof that the gateway asks for.
        """
        safe_id = _UNSAFE_THREAD_ID
        stage = "thread_id_check"
        try:
            safe_id = validate_safe_thread_id(event.subject)
            stage = "subject_check"
            if subject_ref is not None:
                subject_ref = validate_safe_subject_ref(subject_ref, auth_level=auth_level)
            stage = "thread_access"
            is_anonymous = self._enter_thread(
                safe_id, auth_level=auth_level, subject_ref=subject_ref
            )
            stage = "turn"
            try:
                with acting_with(identity_token):
                    return self._run_turn(
                        event,
                        is_spoken=is_spoken,
                        safe_thread_id=safe_id,
                        is_anonymous=is_anonymous,
                        auth_level=auth_level,
                        subject_ref=subject_ref,
                        step_up_verified_at=step_up_verified_at,
                        confirmation_token=confirmation_token,
                        idempotency_key=idempotency_key,
                    )
            finally:
                self._leave_thread(safe_id)
        except Exception as exc:
            self.record_refused_turn(
                exc,
                thread_id=safe_id,
                stage=stage,
                channel=event.data.channel,
                is_spoken=is_spoken,
                auth_level=auth_level,
                # Only a subject that entered the conversation is the one it is tied to.
                on_behalf_of=subject_ref if stage == "turn" else None,
            )
            raise

    def record_refused_turn(
        self,
        exc: Exception,
        *,
        thread_id: str | None,
        stage: str,
        channel: ChannelName,
        is_spoken: bool,
        auth_level: AuthLevel,
        on_behalf_of: str | None = None,
    ) -> None:
        """Leave a `conversation.turn.refused` audit event for a turn that ended with this error."""
        try:
            safe_id = validate_safe_thread_id(thread_id or "")
        except SSRAError:
            safe_id = _UNSAFE_THREAD_ID
        refusal = exc if isinstance(exc, SSRAError) else None
        payload: dict[str, Any] = {
            "error_code": refusal.code.value if refusal else "INTERNAL_ERROR",
            "status_code": refusal.status_code if refusal else 500,
            "stage": stage,
            "channel": channel.value,
            "is_spoken": is_spoken,
            "auth_level": auth_level.value,
        }
        if isinstance(exc, (SubjectAccessError, IdentityRefusedError)):
            payload["reason_code"] = exc.reason_code
        if refusal is None:
            payload["exception_class"] = type(exc).__name__
        elif refusal.plan_trace is not None:
            payload["plan_trace"] = refusal.plan_trace
        self._append_refusal_event(
            action="conversation.turn.refused",
            resource=f"thread://{safe_id}",
            payload=payload,
            on_behalf_of=on_behalf_of,
        )

    def record_refused_access(self, exc: SSRAError, *, resource: str) -> None:
        """Leave an `identity.access.refused` audit event for a request outside a turn."""
        payload: dict[str, Any] = {
            "error_code": exc.code.value,
            "status_code": exc.status_code,
            "stage": "identity_check",
        }
        if isinstance(exc, (SubjectAccessError, IdentityRefusedError)):
            payload["reason_code"] = exc.reason_code
        self._append_refusal_event(
            action="identity.access.refused", resource=resource, payload=payload
        )

    def _refuse_other_callers(self, safe_id: str, subject_ref: str | None) -> None:
        """Raise unless the conversation is tied to nobody, or to this subject only (ASI03)."""
        if self.get_thread_bound_subjects(safe_id) <= {subject_ref}:
            return
        if subject_ref is None:
            raise SubjectAccessError(
                "SUBJECT_MISSING",
                "This conversation is tied to a taxpayer, and the request names no subject (ASI03)",
            )
        raise SubjectAccessError(
            "SUBJECT_MISMATCH",
            f"Cross-subject thread hijacking blocked on thread '{safe_id}' (ASI03)",
        )

    @contextmanager
    def _writing(self, safe_id: str, subject_ref: str | None) -> Generator[None]:
        """Hold the lock for a write to a conversation that the caller may still enter.

        A taxpayer can tie the conversation while an anonymous turn runs. That turn then changes
        nothing any more, and it ends with a refusal.
        """
        with self._state_lock:
            self._refuse_other_callers(safe_id, subject_ref)
            yield

    def _record_turn(self, **record: Any) -> None:
        with self._writing(record["thread_id"], record["subject_ref"]):
            self.replay_store.record_turn(**record)

    def _enter_thread(
        self, safe_thread_id: str, *, auth_level: AuthLevel, subject_ref: str | None
    ) -> bool:
        """Let the caller into a conversation and tie it to their subject (ASI03 / ASI06).

        A conversation that is tied to a taxpayer opens only for a request that names them. The
        return value tells whether the conversation is anonymous. A caller who was let in ends the
        turn with `_leave_thread`.

        `_ever_bound` refuses nobody, because it can claim to know a new id. A conversation that only
        it remembers lost its working state together with its tie.
        """
        with self._state_lock:
            self._refuse_other_callers(safe_thread_id, subject_ref)
            is_anonymous = (
                auth_level == AuthLevel.ANONYMOUS
                and subject_ref is None
                and safe_thread_id not in self._ever_bound
            )
            if subject_ref is not None:
                # Move it to the end, so that the conversation that was quiet longest is dropped first.
                self._thread_subject_binding.pop(safe_thread_id, None)
                self._thread_subject_binding[safe_thread_id] = subject_ref
                self._ever_bound.add(safe_thread_id)
            self._running_turns[safe_thread_id] += 1
            return is_anonymous

    def _leave_thread(self, safe_id: str) -> None:
        """End a turn. It leaves nothing behind when its conversation was deleted."""
        with self._state_lock:
            self._running_turns -= Counter([safe_id])
            if safe_id in self._forgotten_threads and not self._is_tied_to_a_taxpayer(safe_id):
                self._drop_thread_state(safe_id)
            self._evict_overflow_threads()

    def _run_turn(
        self,
        event: ConversationEvent,
        *,
        is_spoken: bool,
        safe_thread_id: str,
        is_anonymous: bool,
        auth_level: AuthLevel,
        subject_ref: str | None,
        step_up_verified_at: datetime | None,
        confirmation_token: str | None,
        idempotency_key: str | None,
    ) -> RuntimeTurnResponse:
        """Execute a turn of a caller who was let in, with stop switches and forensic replay."""
        stops = self.gateway.stop_switches.current()
        self.model_router.set_degradation_level(stops.service_level)
        text_parts = [p.value for p in event.data.parts if p.kind == "text"]
        user_text = " ".join(text_parts).strip()

        # Hydrate consented accessibility/low-data preferences & 4-tier active goals if stored for subject_ref (Section 6.5)
        capabilities = event.data.capabilities
        seed_slots: dict[str, Any] = {}
        for meta_k in (
            "voice_barge_in_count",
            "voice_rms_energy_delta",
            "voice_speech_rate_ratio",
            "consecutive_low_confidence_turns",
            "repeated_clarification_count",
        ):
            if meta_k in event.data.metadata:
                seed_slots[meta_k] = event.data.metadata[meta_k]
        if event.data.metadata.get("eq_preemptive_escalate") == "true":
            seed_slots["eq_preemptive_escalate"] = True

        if subject_ref is not None:
            hydrated = self.preference_store.hydrate_subject_context(subject_ref)
            if hydrated.preferences is not None and hydrated.preferences.low_data_mode:
                capabilities = capabilities.model_copy(update={"rich_ui": False})
            if hydrated.active_goals:
                seed_slots["resumable_goal_id"] = hydrated.active_goals[0].goal_id

        # A stopped channel and the lowest service level get a fixed text.
        is_channel_paused = stops.stops_channel(event.data.channel.value) or (
            is_spoken and stops.stops_channel(ChannelName.VOICE.value)
        )
        if is_channel_paused or stops.service_level == LOWEST_LEVEL:
            reason_code = (
                "CHANNEL_PAUSED_KILL_SWITCH" if is_channel_paused else "DEGRADATION_L5_STATIC_FAQ"
            )
            faq_citations = cite_if_published(LegalSection.TIN_REGISTRATION, "cit_l5_static_faq")
            faq_ids = [citation.id for citation in faq_citations]
            fallback_text = fit_officer_reply(
                f"SSRA Assist Safe Mode ({reason_code}): Visit the official portal at "
                "https://etax.nra.gov.ss/ for TIN registration, return filing, and designated bank "
                "payment instructions. For anything else, an SSRA officer has to handle your request. "
                f"{safety_reply(SafetyReply.CONTACT_SSRA, LocaleCode.EN)}",
                locale=event.data.locale,
                max_len=capabilities.max_len,
            )
            ticket = HandoffTicket(
                conversation_id=safe_thread_id,
                reason="GUARD_FALLBACK",
                queue="DOMESTIC_TAX",
                summary=(
                    f"Safe-mode fallback ({reason_code}): an SSRA officer has to handle this request."
                ),
                citations=faq_ids,
                priority="HIGH",
            )
            ans = Answer(
                segments=[AnswerSegment(text=fallback_text, citation_ids=faq_ids)],
                citations=faq_citations,
                numbers=[],
                ui_component=GenerativeUIComponent(
                    name=GenerativeUIComponentName.HANDOFF_CARD,
                    props={
                        "reason": ticket.reason,
                        "queue": ticket.queue,
                        "priority": ticket.priority,
                    },
                )
                if capabilities.rich_ui
                else None,
                is_estimate=False,
                abstained=True,
            )
            aud_ev = self.audit_ledger.append(
                actor="ssra-agent-runtime",
                on_behalf_of=subject_ref,
                action="conversation.turn.safe_mode_egress",
                resource=f"thread://{safe_thread_id}",
                payload={
                    "reason": reason_code,
                    "channel": event.data.channel.value,
                    "is_spoken": is_spoken,
                },
            )
            route_decision = self.model_router.select_route(node_name="compose", tier=RiskTier.T0)
            resp = RuntimeTurnResponse(
                thread_id=safe_thread_id,
                channel=event.data.channel,
                locale=event.data.locale,
                auth_level=auth_level,
                tier=RiskTier.T0,
                policy_decision="HANDOFF",
                intent=None,
                answer=ans,
                artifacts=[],
                citations=faq_citations,
                pending_confirmation=None,
                handoff_ticket=ticket,
                safety_flags=[reason_code],
                audit_event_hash=aud_ev.hash,
            )
            self._record_turn(
                thread_id=resp.thread_id,
                channel=resp.channel,
                locale=resp.locale,
                auth_level=resp.auth_level,
                subject_ref=subject_ref,
                redacted_input=redact_pii(user_text).redacted_text,
                intent_name="safe_mode_fallback",
                risk_tier=resp.tier,
                policy_decision=resp.policy_decision,
                prompt_version=PromptRegistry.load_default().version,
                model_route=route_decision.selected_model,
                knowledge_snapshot_version="2026.10.1",
                tool_calls=[],
                citations=[citation.section_anchor for citation in faq_citations],
                numbers=[],
                output_text=fallback_text,
                abstained=True,
                safety_flags=[reason_code],
                audit_event_hash=aud_ev.hash,
            )
            self._emit_turn_telemetry(
                resp,
                model_route=route_decision.selected_model,
                snapshot="2026.10.1",
            )
            return resp

        # Restore pending confirmation context & check stateless T0 cache (bi-temporal + anti-poisoning)
        restored_pending: PendingConfirmation | None = None
        restored_intent: Intent | None = None
        restored_tier: RiskTier | None = None
        asked_with: str | None = None
        message_digest = hashlib.sha256(user_text.encode()).hexdigest()
        with self._state_lock:
            if confirmation_token and safe_thread_id in self._pending_by_thread:
                restored_pending, restored_intent, restored_tier, asked_with = (
                    self._pending_by_thread[safe_thread_id]
                )
            wf_stack_copy = list(self._workflow_stack_by_thread.get(safe_thread_id, []))
            has_prior_context = bool(
                wf_stack_copy or self._checkpoint_state_by_thread.get(safe_thread_id)
            )

        today_juba = juba_today().isoformat()
        is_default_web_profile = (
            event.data.channel == ChannelName.WEB
            and capabilities.max_len >= 4000
            and capabilities.rich_ui is True
            and compose_mode() == "off"
            and self.model_router.degradation_level == 1
        )
        cache_profile = (
            None
            if is_default_web_profile
            else (
                f"{event.data.channel.value}:{capabilities.max_len}:"
                f"{int(capabilities.rich_ui)}:{compose_mode()}:{self.model_router.degradation_level}"
            )
        )
        active_knowledge_snapshot = self.gateway.get_active_knowledge_snapshot_version()
        if (
            self._last_cached_snapshot
            and active_knowledge_snapshot
            and self._last_cached_snapshot != active_knowledge_snapshot
        ):
            self.semantic_cache.invalidate_snapshot(self._last_cached_snapshot)
            self._last_cached_snapshot = active_knowledge_snapshot

        can_use_t0_cache = (
            auth_level == AuthLevel.ANONYMOUS
            and subject_ref is None
            and confirmation_token is None
            and not has_prior_context
            and not seed_slots
            and not stops.has_stopped_tools
            and event.data.channel != ChannelName.USSD
            and bool(user_text)
            and bool(active_knowledge_snapshot)
            and user_text.upper()
            not in ("STOP", "UNSUBSCRIBE", "HELP", "MENU", "AGENT", "HUMAN", "OFFICER")
            and not check_prompt_injection(user_text).is_blocked
        )
        if can_use_t0_cache:
            # Always classify intent and enforce OPA policy BEFORE serving any T0 cache hit
            # so T4 disputes/waivers or whitespace variants can never bypass HANDOFF.
            redacted_for_precheck = redact_pii(user_text).redacted_text
            pre_state: ConversationGraphState = {
                "thread_id": safe_thread_id,
                "channel": event.data.channel,
                "locale": event.data.locale,
                "auth_level": AuthLevel.ANONYMOUS,
                "subject_ref": None,
                "raw_user_text": user_text,
                "redacted_user_text": redacted_for_precheck,
                "slots": {},
                "workflow_stack": [],
            }
            pre_understood = understand_node(pre_state)
            pre_run = pre_understood.get("plan_run")
            pre_intent = pre_understood.get("intent")
            pre_tier = pre_understood.get("tier", RiskTier.T0)
            pre_slots = pre_understood.get("slots", {})
            pre_policy_state: ConversationGraphState = {
                "thread_id": safe_thread_id,
                "channel": event.data.channel,
                "locale": event.data.locale,
                "auth_level": AuthLevel.ANONYMOUS,
                "subject_ref": None,
                "raw_user_text": user_text,
                "redacted_user_text": redacted_for_precheck,
                "intent": pre_intent,
                "tier": pre_tier,
                "slots": pre_slots,
                "workflow_stack": [],
            }
            pre_policy = policy_gate_node(pre_policy_state)
            t0_cache_authorized = (
                pre_policy.get("policy_decision") == "ALLOW"
                and pre_policy.get("selected_subgraph") == "knowledge_qa"
                and pre_tier == RiskTier.T0
                and pre_intent is not None
                and pre_intent.intent == IntentName.KNOWLEDGE_QA
                and not pre_slots.get("hs_code")
                and pre_run is not None
                and len(pre_run.plan.goals) == 1
            )
            cached_bundle = (
                self.semantic_cache.get_bundle(
                    snapshot_version=active_knowledge_snapshot,
                    locale=event.data.locale,
                    query=user_text,
                    tier=RiskTier.T0,
                    auth_level=AuthLevel.ANONYMOUS,
                    as_of_date=today_juba,
                    channel_profile=cache_profile,
                )
                if t0_cache_authorized
                else None
            )
            if cached_bundle is not None:
                cached_answer = Answer.model_validate(cached_bundle["answer"])
                cached_citations = [Citation.model_validate(c) for c in cached_bundle["citations"]]
                cached_artifacts = [
                    ToolArtifact.model_validate(a) for a in cached_bundle["artifacts"]
                ]
                cached_intent = (
                    Intent.model_validate(cached_bundle["intent"])
                    if cached_bundle.get("intent")
                    else None
                )
                cached_trace = cached_bundle.get("plan_trace")
                cached_verdict = (cached_trace or {}).get("verdict")
                cached_snap = str(
                    cached_bundle.get("snapshot_version") or active_knowledge_snapshot
                )
                cached_locale = LocaleCode(
                    str(cached_bundle.get("locale", event.data.locale.value))
                )
                aud_ev = self.audit_ledger.append(
                    actor="ssra-agent-runtime",
                    on_behalf_of=None,
                    action="conversation.turn.cache_hit_egress",
                    resource=f"thread://{safe_thread_id}",
                    payload={
                        "channel": event.data.channel.value,
                        "is_spoken": is_spoken,
                        "locale": cached_locale.value,
                        "intent": cached_intent.intent.value if cached_intent else "knowledge_qa",
                        "tier": RiskTier.T0.value,
                        "citation_ids": [c.id for c in cached_citations],
                        "knowledge_snapshot": cached_snap,
                        "knowledge_snapshot_checksum": cached_bundle.get("snapshot_checksum"),
                        "as_of": today_juba,
                        "cache_hit": True,
                        "plan_trace": cached_trace,
                    },
                )
                self._record_turn(
                    thread_id=safe_thread_id,
                    channel=event.data.channel,
                    locale=cached_locale,
                    auth_level=AuthLevel.ANONYMOUS,
                    subject_ref=None,
                    redacted_input=redact_pii(user_text).redacted_text,
                    intent_name=cached_intent.intent.value if cached_intent else "knowledge_qa",
                    risk_tier=RiskTier.T0,
                    policy_decision="ALLOW",
                    prompt_version=PromptRegistry.load_default().version,
                    model_route="cache:t0-verified-bundle",
                    knowledge_snapshot_version=cached_snap,
                    tool_calls=[
                        {
                            "id": a.id,
                            "server": a.server,
                            "tool": a.tool,
                            "provenance": a.provenance,
                        }
                        for a in cached_artifacts
                    ],
                    citations=[c.section_anchor for c in cached_citations],
                    numbers=[
                        {"value": n.value, "unit": n.unit.value, "source_ref": n.source_ref}
                        for n in cached_answer.numbers
                    ],
                    output_text=" ".join(s.text for s in cached_answer.segments),
                    abstained=cached_answer.abstained,
                    safety_flags=[],
                    audit_event_hash=aud_ev.hash,
                    plan_trace=cached_trace,
                )
                cached_resp = RuntimeTurnResponse(
                    thread_id=safe_thread_id,
                    channel=event.data.channel,
                    locale=cached_locale,
                    auth_level=AuthLevel.ANONYMOUS,
                    tier=RiskTier.T0,
                    policy_decision="ALLOW",
                    intent=cached_intent,
                    answer=cached_answer,
                    artifacts=cached_artifacts,
                    citations=cached_citations,
                    pending_confirmation=None,
                    handoff_ticket=None,
                    plan=rebuild_plan(cached_trace) if cached_trace else None,
                    verdict=cached_verdict,
                    outcome_verified=_outcome_verified(cached_verdict, cached_answer),
                    safety_flags=[],
                    audit_event_hash=aud_ev.hash,
                )
                if _is_about_tax(cached_answer, cached_artifacts):
                    with self._writing(safe_thread_id, subject_ref):
                        checkpoint = self._checkpoint_state_by_thread.setdefault(safe_thread_id, {})
                        checkpoint["tax_subject_known"] = True
                        self._evict_overflow_threads()
                self._emit_turn_telemetry(
                    cached_resp,
                    model_route="semantic_cache_t0",
                    snapshot=cached_snap,
                )
                return cached_resp

        initial_state: ConversationGraphState = {
            "thread_id": safe_thread_id,
            "channel": event.data.channel,
            "is_spoken": is_spoken,
            "locale": event.data.locale,
            "capabilities": capabilities,
            "auth_level": auth_level,
            "subject_ref": subject_ref,
            "step_up_verified_at": (
                step_up_verified_at.timestamp() if step_up_verified_at else None
            ),
            "is_anonymous": is_anonymous,
            "raw_user_text": user_text,
            "slots": seed_slots,
            "workflow_stack": wf_stack_copy,
            "confirmation_token_in": confirmation_token,
            "repeats_the_request": asked_with == message_digest,
            "idempotency_key_in": idempotency_key,
            "answer": None,
            "artifacts": [],
            "citations": [],
            "safety_flags": [],
            "pending_confirmation": restored_pending,
            "handoff_state": None,
            # Degradation ladder decides whether the text model may be called at all this turn.
            "llm_enabled": self.model_router.select_route(
                node_name="compose", tier=RiskTier.T0
            ).llm_enabled,
            "generation_trace": None,
            "turn_deadline_monotonic": time.monotonic() + TURN_DEADLINE_SECONDS,
        }
        if restored_intent is not None:
            initial_state["intent"] = restored_intent
        if restored_tier is not None:
            initial_state["tier"] = restored_tier

        assert verify_checkpoint_primitives_only(initial_state)

        self.channel_bulkhead.acquire(event.data.channel)
        try:
            final_state: ConversationGraphState = self._execute_graph_fast(
                initial_state,
                safe_thread_id,
            )
        finally:
            self.channel_bulkhead.release(event.data.channel)

        out_pending = final_state.get("pending_confirmation")
        with self._writing(safe_thread_id, subject_ref):
            if out_pending is not None:
                self._pending_by_thread[safe_thread_id] = _Pending(
                    out_pending,
                    final_state.get("intent"),
                    final_state.get("tier", RiskTier.T2),
                    message_digest,
                )
                self._evict_overflow_threads()
            else:
                self._pending_by_thread.pop(safe_thread_id, None)

        run = final_state.get("plan_run")
        trace = final_state.get("plan_trace") or {}
        answer = final_state["answer"]  # pyright: ignore[reportTypedDictNotRequiredAccess]
        assert answer is not None
        resp = RuntimeTurnResponse(
            thread_id=safe_thread_id,
            channel=final_state.get("channel", ChannelName.WEB),
            locale=final_state.get("locale", LocaleCode.EN),
            auth_level=final_state.get("auth_level", AuthLevel.ANONYMOUS),
            tier=final_state.get("tier", RiskTier.T0),
            policy_decision=final_state.get("policy_decision", "ALLOW"),  # type: ignore[arg-type]
            intent=final_state.get("intent"),
            answer=answer,
            artifacts=final_state.get("artifacts", []),
            citations=final_state.get("citations", []),
            pending_confirmation=final_state.get("pending_confirmation"),
            handoff_ticket=final_state.get("handoff_state"),
            handoff_envelope=final_state.get("handoff_envelope"),
            affective_state=final_state.get("affective_state"),
            english_router_envelope=final_state.get("english_router_envelope"),
            plan=run.plan if run is not None else None,
            verdict=trace.get("verdict"),
            # What only an officer may decide is not done when the turn ends.
            outcome_verified=(
                None
                if final_state.get("tier") == RiskTier.T4
                else _outcome_verified(trace.get("verdict"), answer)
            ),
            safety_flags=final_state.get("safety_flags", []),
            audit_event_hash=final_state.get("audit_event_hash", ""),
        )
        # The guide can be any of the things that the message asked for.
        guide_part = final_state.get("guide_part") or final_state
        guide = guide_part.get("intent")
        if guide is not None and guide.intent in GUIDES:
            step_num = int((guide_part.get("slots") or {}).get("guided_step_number", 1))
            total_s = 3 if guide.intent == IntentName.GUIDED_TIN_REGISTRATION else 2
            cursor = ActiveWorkflowCursor(
                workflow_id=f"wf_{safe_thread_id}",
                journey_intent=guide.intent,
                current_step=min(max(1, step_num), total_s),
                total_steps=total_s,
                status="COMPLETED" if step_num >= total_s else "PAUSED_FOR_DELEGATION",
            )
            with self._writing(safe_thread_id, subject_ref):
                stack = self._workflow_stack_by_thread.setdefault(safe_thread_id, [])
                if stack and stack[-1].get("journey_intent") == guide.intent.value:
                    stack[-1] = cursor.model_dump(mode="json")
                else:
                    stack.append(cursor.model_dump(mode="json"))
                if len(stack) > MAX_WORKFLOW_STACK_DEPTH:
                    del stack[:-MAX_WORKFLOW_STACK_DEPTH]

        if subject_ref is not None and resp.intent is not None:
            blockers = (final_state.get("outcome_verification") or {}).get("blocker_codes") or []
            self.preference_store.record_episode(
                subject_ref=subject_ref,
                channel=resp.channel,
                locale=resp.locale,
                intent=resp.intent.intent,
                outcome_status=(
                    "ESCALATED"
                    if resp.handoff_ticket is not None
                    else "PENDING_ASYNC"
                    if resp.pending_confirmation is not None
                    else "RESOLVED"
                    if resp.outcome_verified
                    else "NOT_RESOLVED"
                ),
                raw_summary=" ".join(s.text for s in resp.answer.segments)[:240],
                unresolved_blocker_code=str(blockers[0]) if blockers else None,
            )
            if guide is not None and guide.intent in GUIDES:
                self.preference_store.upsert_active_goal(
                    subject_ref=subject_ref,
                    goal_type=guide.intent,
                    current_step_index=1,
                    total_steps=3 if guide.intent == IntentName.GUIDED_TIN_REGISTRATION else 2,
                    completed_steps=["step_1_guided_briefing"],
                    resume_channel=resp.channel,
                    status="IN_PROGRESS",
                )
            elif resp.pending_confirmation is not None:
                tool_goal_map = {
                    "create_case": IntentName.CREATE_CASE,
                    "book_appointment": IntentName.BOOK_APPOINTMENT,
                    "report_scam": IntentName.REPORT_SCAM,
                }
                pending_goal_type = tool_goal_map.get(
                    resp.pending_confirmation.tool,
                    resp.intent.intent,
                )
                self.preference_store.upsert_active_goal(
                    subject_ref=subject_ref,
                    goal_type=pending_goal_type,
                    goal_id=f"goal_{pending_goal_type.value}",
                    current_step_index=1,
                    total_steps=2,
                    completed_steps=[a.tool for a in resp.artifacts],
                    resume_channel=resp.channel,
                    status="WAITING_ASYNC",
                )
            elif confirmation_token is not None and resp.artifacts:
                target_gid = f"goal_{resp.intent.intent.value}"
                for active_g in self.preference_store.list_active_goals(subject_ref):
                    if active_g.status == "WAITING_ASYNC" and (
                        active_g.goal_id == target_gid or active_g.goal_type == resp.intent.intent
                    ):
                        merged_steps = [
                            *active_g.completed_steps,
                            *(
                                a.tool
                                for a in resp.artifacts
                                if a.tool not in active_g.completed_steps
                            ),
                        ]
                        self.preference_store.upsert_active_goal(
                            subject_ref=subject_ref,
                            goal_type=active_g.goal_type,
                            goal_id=active_g.goal_id,
                            current_step_index=active_g.total_steps,
                            total_steps=active_g.total_steps,
                            completed_steps=merged_steps,
                            resume_channel=resp.channel,
                            status="COMPLETED",
                        )
        route_decision = self.model_router.select_route(node_name="compose", tier=resp.tier)
        active_snapshot = str(
            final_state.get("knowledge_snapshot_version")
            or active_knowledge_snapshot
            or "2026.10.1"
        )
        is_cacheable_knowledge = (
            can_use_t0_cache
            and resp.intent is not None
            and resp.intent.intent
            in (
                IntentName.KNOWLEDGE_QA,
                IntentName.GUIDED_TIN_REGISTRATION,
                IntentName.GUIDED_FILING_AND_PAYMENT,
                IntentName.GUIDED_TCC,
            )
            and not resp.intent.slots.get("hs_code")
            and resp.handoff_ticket is None
            and resp.pending_confirmation is None
            and resp.policy_decision == "ALLOW"
            and resp.outcome_verified is True
            and resp.plan is not None
            and len(resp.plan.goals) == 1
        )
        if is_cacheable_knowledge:
            bundle_payload = (
                {
                    "answer": resp.answer.model_dump(mode="json"),
                    "citations": [c.model_dump(mode="json") for c in resp.citations],
                    "artifacts": [a.model_dump(mode="json") for a in resp.artifacts],
                    "intent": resp.intent.model_dump(mode="json") if resp.intent else None,
                    # The time and the calls that were left belong to the turn that made the answer.
                    "plan_trace": {**trace, "limits": None},
                    "snapshot_version": active_snapshot,
                    "snapshot_checksum": final_state.get("knowledge_snapshot_checksum"),
                    "locale": resp.locale.value,
                }
                if resp.intent is not None and resp.intent.intent == IntentName.KNOWLEDGE_QA
                else None
            )
            if self.semantic_cache.put(
                snapshot_version=active_snapshot,
                locale=event.data.locale,
                query=user_text,
                tier=resp.tier,
                auth_level=resp.auth_level,
                answer=resp.answer,
                as_of_date=today_juba,
                channel_profile=cache_profile,
                safety_flags=resp.safety_flags,
                bundle=bundle_payload,
            ):
                self._last_cached_snapshot = active_snapshot
        self._record_turn(
            thread_id=resp.thread_id,
            channel=resp.channel,
            locale=resp.locale,
            auth_level=resp.auth_level,
            subject_ref=subject_ref,
            redacted_input=final_state.get("redacted_user_text", user_text),
            intent_name=resp.intent.intent.value if resp.intent else "deterministic",
            risk_tier=resp.tier,
            policy_decision=resp.policy_decision,
            prompt_version=PromptRegistry.load_default().version,
            model_route=str(
                (final_state.get("generation_trace") or {}).get("model_route")
                or route_decision.selected_model
            ),
            knowledge_snapshot_version=active_snapshot,
            tool_calls=[
                {
                    "id": a.id,
                    "server": a.server,
                    "tool": a.tool,
                    "provenance": a.provenance,
                }
                for a in resp.artifacts
            ],
            citations=[c.section_anchor for c in resp.citations],
            numbers=[
                {"value": n.value, "unit": n.unit.value, "source_ref": n.source_ref}
                for n in resp.answer.numbers
            ],
            output_text=" ".join(s.text for s in resp.answer.segments),
            abstained=resp.answer.abstained,
            is_receipt=is_receipt(resp.answer, resp.artifacts),
            safety_flags=resp.safety_flags,
            audit_event_hash=resp.audit_event_hash,
            plan_trace=final_state.get("plan_trace"),
        )
        self._emit_turn_telemetry(
            resp,
            model_route=str(
                (final_state.get("generation_trace") or {}).get("model_route")
                or route_decision.selected_model
            ),
            snapshot=active_snapshot,
            was_model_called=was_model_called(final_state.get("generation_trace")),
        )
        return resp
