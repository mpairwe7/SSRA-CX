"""Node 10: confirm — T2/T3 action confirmation interrupt & single-use token binding (Section 6.1 & 8.3)."""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import UTC, datetime
from typing import Any

from ssra_core import (
    Answer,
    AnswerSegment,
    AuthLevel,
    ChannelCapabilities,
    GenerativeUIComponent,
    GenerativeUIComponentName,
    McpErrorCode,
    RiskTier,
    SSRAError,
    compute_sms_segments,
)
from ssra_core.channel_text import OMISSION_MARKER
from ssra_security import AuditEvent, HashChainedAuditLedger

from ssra_runtime.nodes.action_summary import describe_action
from ssra_runtime.nodes.guards import output_guard_node
from ssra_runtime.schemas import PendingConfirmation, ToolArtifact
from ssra_runtime.state import ConversationGraphState
from ssra_runtime.tools import GovernedMcpGatewayClient

_audit_logger = logging.getLogger("ssra.audit")
_RECORD_ID_RE = re.compile(r"[A-Za-z0-9_:-]{1,128}")
_RESULT_STATUS_RE = re.compile(r"[A-Z][A-Z0-9_]{0,63}")


def _record_id(artifact: ToolArtifact) -> str | None:
    """Return the id that the tool gave its record, unless it does not look like an id."""
    record_id = str(artifact.structured_content.get("record_id") or "")
    return record_id if _RECORD_ID_RE.fullmatch(record_id) else None


def _result_status(artifact: ToolArtifact) -> str | None:
    """Return the status code of the tool's result, such as NOT_SAVED_NOT_FORWARDED, if it is one."""
    status = artifact.structured_content.get("status")
    return status if isinstance(status, str) and _RESULT_STATUS_RE.fullmatch(status) else None


class _WriteAudit:
    """The two audit events of one tool write: the intent before the call, the outcome after it."""

    def __init__(
        self,
        ledger: HashChainedAuditLedger | None,
        *,
        pending: PendingConfirmation,
        tier: RiskTier,
        thread_id: str,
        subject_ref: str | None,
        confirmation_token: str,
    ) -> None:
        self._ledger = ledger
        self._thread_id = thread_id
        self._subject_ref = subject_ref
        self._payload: dict[str, Any] = {
            "tool": pending.tool,
            "server": pending.server,
            "tier": tier.value,
            "thread_id": thread_id,
            "confirmation_ref": hashlib.sha256(confirmation_token.encode()).hexdigest()[:16],
        }

    def _append(
        self, ledger: HashChainedAuditLedger, action: str, extra: dict[str, Any]
    ) -> AuditEvent:
        return ledger.append(
            actor="ssra-agent-runtime",
            on_behalf_of=self._subject_ref,
            action=action,
            resource=f"thread://{self._thread_id}",
            payload={**self._payload, **extra},
        )

    def record_intent(self) -> str:
        """Store the intent and return its event id. Raise when it cannot be stored."""
        try:
            if self._ledger is None:
                raise RuntimeError("no audit ledger")
            return self._append(self._ledger, "tool.write.intent", {}).id
        except Exception as exc:
            _audit_logger.error(
                "audit_event_not_recorded action=tool.write.intent error=%s", type(exc).__name__
            )
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                "The action was not carried out, because its audit record could not be stored",
                status_code=503,
            ) from exc

    def record_outcome(
        self, *, intent_event_id: str, status: str, artifact: ToolArtifact | None = None
    ) -> None:
        """Store the outcome. The tool has run, so a failure here is logged and not raised.

        `status` says how the call went, and `result_status` what the tool did.
        """
        try:
            if self._ledger is None:
                raise RuntimeError("no audit ledger")
            self._append(
                self._ledger,
                "tool.write.outcome",
                {
                    "intent_event_id": intent_event_id,
                    "status": status,
                    "result_status": _result_status(artifact) if artifact else None,
                    "record_id": _record_id(artifact) if artifact else None,
                },
            )
        except Exception as exc:
            _audit_logger.error(
                "audit_event_not_recorded action=tool.write.outcome intent_event_id=%s error=%s",
                intent_event_id,
                type(exc).__name__,
            )


def _confirmation_text(tier: RiskTier, pending: PendingConfirmation, *, max_len: int) -> str:
    """Ask for the confirmation. When that is too long, use fewer words, then cut the end.

    The length counts as in an SMS, where a character such as "~" takes the room of two.
    """
    opening = f"Confirmation Required ({tier.value}): "
    closing = " Please confirm to proceed."

    def fits(text: str) -> bool:
        return int(compute_sms_segments(text)["septet_or_code_unit_count"]) <= max_len

    text = f"{opening}{pending.summary_text}{closing}"
    if fits(text):
        return text
    summary = describe_action(pending.tool, pending.arguments, brief=True)
    text = f"{opening}{summary}{closing}"
    kept = min(len(summary), max_len)
    while kept > 0 and not fits(text):
        kept -= 1
        text = f"{opening}{summary[:kept]}{OMISSION_MARKER}{closing}"
    return text


def _card(pending: PendingConfirmation, tier: RiskTier, *, max_len: int) -> Answer:
    return Answer(
        segments=[
            AnswerSegment(
                text=_confirmation_text(tier, pending, max_len=max_len),
                citation_ids=[],
            )
        ],
        citations=[],
        numbers=[],
        ui_component=GenerativeUIComponent(
            name=GenerativeUIComponentName.CONFIRM_ACTION_SHEET,
            props={
                "confirmation_token": pending.token,
                "idempotency_key": pending.idempotency_key,
                "tool": f"{pending.server}.{pending.tool}",
                "action_digest": pending.action_digest,
                "summary": pending.summary_text,
            },
        ),
        is_estimate=False,
        abstained=True,
    )


def ask_after_the_answer_node(
    state: ConversationGraphState, gateway: GovernedMcpGatewayClient
) -> dict[str, Any]:
    """Put the card of a prepared action behind the answer to the first part of the request.

    "Check my balance and open a case" reads at once, and asks before it writes. The answer has passed
    the output guard, and the card passes it by itself. If it does not, or if the message has no room
    left for it, `drop_unseen_confirmation` takes the action back.
    """
    pending, answer = state.get("pending_confirmation"), state.get("answer")
    if pending is None or answer is None or answer.abstained:
        return {}
    said = " ".join(segment.text for segment in answer.segments)
    room = state.get("capabilities", ChannelCapabilities()).max_len - len(said) - 1
    tier = gateway.servers[pending.server].tools[pending.tool].tier
    card = _card(pending, tier, max_len=room)
    if len(card.segments[0].text) > room or _is_stopped(state, card):
        return {}
    return {
        "answer": answer.model_copy(
            update={
                "segments": [*answer.segments, *card.segments],
                "ui_component": card.ui_component,
            }
        )
    }


def _is_stopped(state: ConversationGraphState, card: Answer) -> bool:
    alone: ConversationGraphState = {**state, "answer": card}
    return "answer" in output_guard_node(alone)


def _shows_card(answer: Answer | None, pending: PendingConfirmation) -> bool:
    component = answer.ui_component if answer else None
    return (
        component is not None
        and component.name == GenerativeUIComponentName.CONFIRM_ACTION_SHEET
        and component.props.get("confirmation_token") == pending.token
    )


def drop_unseen_confirmation(state: ConversationGraphState) -> dict[str, Any]:
    """Take back a confirmation whose card did not pass the checks. Nobody can agree to it."""
    pending = state.get("pending_confirmation")
    if pending is None or _shows_card(state.get("answer"), pending):
        return {}
    return {"pending_confirmation": None}


def confirm_or_execute_write_node(
    state: ConversationGraphState,
    gateway: GovernedMcpGatewayClient,
    audit_ledger: HashChainedAuditLedger | None = None,
) -> dict[str, Any]:
    """For T2/T3 intents, issue a PendingConfirmation interrupt unless confirmation_token_in is provided.

    A confirmed write needs an audit ledger: without a stored intent event, the tool is not called.
    """
    tier = state.get("tier", RiskTier.T0)
    if tier not in (RiskTier.T2, RiskTier.T3):
        return {}

    pending = state.get("pending_confirmation")
    if pending is None:
        return {}

    token_in = state.get("confirmation_token_in")
    idem_in = state.get("idempotency_key_in")
    if not token_in or not idem_in:
        # Pause execution and return ConfirmActionSheet to the user
        max_len = state.get("capabilities", ChannelCapabilities()).max_len
        return {"answer": _card(pending, tier, max_len=max_len)}

    # User confirmed: verify thread binding on confirmation_token before invoking T2/T3 MCP tool
    thread_id = state.get("thread_id", "thr_default")
    stored_rec = gateway.confirmation_manager.get_record(token_in)
    if stored_rec is not None and stored_rec.conversation_id != thread_id:
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            "confirmation_token conversation_id mismatch (cross-thread replay blocked)",
            status_code=403,
        )

    budget = state.get("budget")
    audit = _WriteAudit(
        audit_ledger,
        pending=pending,
        tier=tier,
        thread_id=thread_id,
        subject_ref=state.get("subject_ref"),
        confirmation_token=token_in,
    )
    step_up_time = state.get("step_up_verified_at")
    intent_event_id = audit.record_intent()
    try:
        art = gateway.invoke_tool(
            server_name=pending.server,
            tool_name=pending.tool,
            arguments={
                **pending.arguments,
                "confirmation_token": token_in,
                "idempotency_key": idem_in,
            },
            auth_level=state.get("auth_level", AuthLevel.ANONYMOUS),
            subject_ref=state.get("subject_ref"),
            step_up_verified_at=(
                datetime.fromtimestamp(step_up_time, UTC) if step_up_time else None
            ),
            conversation_id=thread_id,
            budget=budget,
        )
    except Exception as exc:
        audit.record_outcome(
            intent_event_id=intent_event_id,
            status=exc.code.value if isinstance(exc, SSRAError) else "INTERNAL_ERROR",
        )
        raise
    audit.record_outcome(intent_event_id=intent_event_id, status="ok", artifact=art)
    artifacts = [*list(state.get("artifacts", [])), art]
    return {
        "artifacts": artifacts,
        "pending_confirmation": None,
        "budget": budget,
    }


__all__ = [
    "PendingConfirmation",
    "ask_after_the_answer_node",
    "confirm_or_execute_write_node",
    "drop_unseen_confirmation",
]
