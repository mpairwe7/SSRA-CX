"""Node 11: egress — update running summary and write hash-chained AuditEvent (Section 6.1 & 12.3)."""

from __future__ import annotations

import logging
from typing import Any

from ssra_core import get_current_trace_id
from ssra_llm import PromptRegistry
from ssra_security import HashChainedAuditLedger

from ssra_runtime.nodes.receipts import is_receipt
from ssra_runtime.plan_trace import flag_codes, plan_trace
from ssra_runtime.state import ConversationGraphState

_audit_logger = logging.getLogger("ssra.audit")


def _stopped_by(state: ConversationGraphState) -> str | None:
    """Name the guard that kept the assistant from answering the turn itself, if one did."""
    decision = state.get("policy_decision", "ALLOW")
    ticket = state.get("handoff_state")
    if ticket is not None and ticket.reason == "GUARD_FALLBACK":
        return "input_guard" if decision == "DENY" else "output_guard"
    return None if decision == "ALLOW" else "policy_gate"


def _retrieval_record(diagnostics: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return the diagnostics with the number of sub-questions in place of their text."""
    if diagnostics is None:
        return None
    record = {k: v for k, v in diagnostics.items() if k != "decomposed_subqueries"}
    record["decomposed_subquery_count"] = len(diagnostics.get("decomposed_subqueries") or ())
    return record


def egress_node(
    state: ConversationGraphState,
    audit_ledger: HashChainedAuditLedger,
) -> dict[str, Any]:
    answer = state.get("answer")
    thread_id = state.get("thread_id", "thr_default")
    tier = state.get("tier")
    intent = state.get("intent")
    artifacts = state.get("artifacts", [])
    trace_id = get_current_trace_id()
    run = state.get("plan_run")
    trace = plan_trace(run, state.get("budget"), state.get("verdict")) if run else None

    event = audit_ledger.append(
        actor="ssra-agent-runtime",
        on_behalf_of=state.get("subject_ref"),
        action="conversation.turn.egress",
        resource=f"thread://{thread_id}",
        payload={
            "channel": str(state.get("channel")),
            "is_spoken": state.get("is_spoken", False),
            "names_foreign_address": state.get("names_foreign_address", False),
            "locale": str(state.get("locale")),
            "intent": intent.intent.value if intent else "deterministic",
            "tier": tier.value if tier else "T0",
            "policy_decision": state.get("policy_decision", "ALLOW"),
            "stopped_by": _stopped_by(state),
            "safety_flags": flag_codes(state.get("safety_flags", [])),
            "tools": list(dict.fromkeys(f"{a.server}/{a.tool}" for a in artifacts)),
            "artifact_ids": [a.id for a in artifacts],
            "citation_ids": [c.id for c in (answer.citations if answer else [])],
            "abstained": answer.abstained if answer else True,
            # Tells an answer that needs no source from one that lacks it.
            "is_receipt": is_receipt(answer, artifacts) if answer else False,
            "knowledge_snapshot": str(state.get("knowledge_snapshot_version") or "2026.10.1"),
            "knowledge_snapshot_checksum": state.get("knowledge_snapshot_checksum"),
            "prompt_version": PromptRegistry.load_default().version,
            "trace_id": trace_id,
            "generation": state.get("generation_trace"),
            "retrieval": _retrieval_record(state.get("retrieval_diagnostics")),
            "plan_trace": trace,
        },
    )
    _audit_logger.info(
        "audit_event_recorded",
        extra={
            "audit_event_id": event.id,
            "audit_event_hash": event.hash,
            "audit_payload": event.payload,
            "thread_id": thread_id,
            "trace_id": trace_id,
        },
    )

    prev_summary = state.get("running_summary", "")
    turn_note = f"[{intent.intent.value if intent else 'turn'}:{tier.value if tier else 'T0'}]"
    updated_summary = f"{prev_summary} {turn_note}".strip()[-500:]

    return {
        "running_summary": updated_summary,
        "audit_event_hash": event.hash,
        "plan_trace": trace,
    }
