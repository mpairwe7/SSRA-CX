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
    ChannelCapabilities,
    GenerativeUIComponent,
    GenerativeUIComponentName,
    McpErrorCode,
    RiskTier,
    SSRAError,
    compute_sms_segments,
)
from ssra_core.channel_text import OMISSION_MARKER
from ssra_security import ApprovedStep, AuditEvent, HashChainedAuditLedger

from ssra_runtime.arguments import from_person, rejoin
from ssra_runtime.nodes.action_summary import FROM_THE_PERSON, WORDS, describe_action
from ssra_runtime.nodes.guards import output_guard_node
from ssra_runtime.nodes.planner import call_planned_tool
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
        approved_step: ApprovedStep | None,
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
            # The egress event of the turn that showed the card has the whole plan with this digest.
            "approved_step": approved_step.model_dump() if approved_step else None,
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


_LEAST_OF_THE_PERSON = 20
_TOO_LONG = "Nothing was done. It does not fit into one message. Use the web chat."
_TOO_LONG_ANSWER = Answer(
    segments=[AnswerSegment(text=_TOO_LONG, citation_ids=[])],
    citations=[],
    numbers=[],
    is_estimate=False,
    abstained=True,
)


def _length(text: str) -> int:
    """Count as in an SMS, where a character such as "~" takes the room of two."""
    return int(compute_sms_segments(text)["septet_or_code_unit_count"])


def _confirmation_text(
    tier: RiskTier, pending: PendingConfirmation, *, max_len: int, quote_words: bool
) -> str | None:
    """Ask for the confirmation. When that is too long, use fewer words, then cut the person's own.

    The action and its other details are never cut. Without room for them and for the beginning of
    what the person wrote, there is no question.
    """
    opening = f"Confirmation Required ({tier.value}): "
    closing = " Please confirm to proceed."

    def described(*, brief: bool, arguments: dict[str, Any] = pending.arguments) -> str:
        return describe_action(pending.tool, arguments, brief=brief, quote_words=quote_words)

    for brief in (False, True):
        text = f"{opening}{described(brief=brief)}{closing}"
        if _length(text) <= max_len:
            return text
    summary = described(brief=True)
    details = {k: v for k, v in pending.arguments.items() if k not in FROM_THE_PERSON}
    least = len(described(brief=True, arguments=details)) + _LEAST_OF_THE_PERSON
    for kept in range(min(len(summary), max_len), least, -1):
        text = f"{opening}{summary[:kept]}{OMISSION_MARKER}{closing}"
        if _length(text) <= max_len:
            return text
    return None


def _card(
    pending: PendingConfirmation, tier: RiskTier, *, max_len: int, quote_words: bool = True
) -> Answer | None:
    text = _confirmation_text(tier, pending, max_len=max_len, quote_words=quote_words)
    if text is None:
        return None
    return Answer(
        segments=[AnswerSegment(text=text, citation_ids=[])],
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
    the output guard, and the card passes it by itself, because a question needs no citation. If the
    card does not pass, or if the message has no room left for it, `drop_unseen_confirmation` takes it
    back, and the turn says that the action was not prepared (`open_goals.py`).
    """
    pending, answer = state.get("pending_confirmation"), state.get("answer")
    if pending is None or answer is None or answer.abstained:
        return {}
    max_len = state.get("capabilities", ChannelCapabilities()).max_len
    room = max_len - _length(" ".join(segment.text for segment in answer.segments)) - 1
    # Beside an answer, a figure from the person's own words would look like one of SSRA.
    has_figure = any(character.isnumeric() for character in str(pending.arguments.get(WORDS, "")))
    card = _card(pending, _tier(pending, gateway), max_len=room, quote_words=not has_figure)
    if card is None or _is_stopped(state, card):
        return {}
    return {
        "answer": answer.model_copy(
            update={
                "segments": [*answer.segments, *card.segments],
                "ui_component": card.ui_component,
            }
        )
    }


def _tier(pending: PendingConfirmation, gateway: GovernedMcpGatewayClient) -> RiskTier:
    return gateway.servers[pending.server].tools[pending.tool].tier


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
    """Ask the person to confirm a prepared action, or run it when they have confirmed it.

    Behind a record that was read, `ask_after_the_answer_node` asks. A confirmed write needs an audit
    ledger: without a stored intent event, the tool is not called.
    """
    pending = state.get("pending_confirmation")
    if pending is None:
        return {}

    tier = _tier(pending, gateway)
    token_in = state.get("confirmation_token_in")
    idem_in = state.get("idempotency_key_in")
    if not token_in or not idem_in:
        if state.get("artifacts"):
            return {}
        # Pause execution and return ConfirmActionSheet to the user
        max_len = state.get("capabilities", ChannelCapabilities()).max_len
        return {"answer": _card(pending, tier, max_len=max_len) or _TOO_LONG_ANSWER}

    # User confirmed: verify thread binding on confirmation_token before invoking T2/T3 MCP tool
    thread_id = state.get("thread_id", "thr_default")
    stored_rec = gateway.confirmation_manager.get_record(token_in)
    if stored_rec is not None and stored_rec.conversation_id != thread_id:
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            "confirmation_token conversation_id mismatch (cross-thread replay blocked)",
            status_code=403,
        )
    approved = stored_rec.approved_step if stored_rec is not None else None
    run = state.get("plan_run")
    if (
        stored_rec is not None
        and run is not None
        and (approved is None or approved.policy_version != run.plan.policy_version)
    ):
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            "The rules for tools changed after this action was shown, so it needs a new confirmation",
            status_code=403,
        )

    audit = _WriteAudit(
        audit_ledger,
        pending=pending,
        tier=tier,
        thread_id=thread_id,
        subject_ref=state.get("subject_ref"),
        confirmation_token=token_in,
        approved_step=approved,
    )
    step_up_time = state.get("step_up_verified_at")
    intent_event_id = audit.record_intent()
    try:
        art = call_planned_tool(
            state,
            gateway,
            f"{pending.server}.{pending.tool}",
            {
                **rejoin(pending.arguments, pending.sources),
                "confirmation_token": from_person(token_in),
                "idempotency_key": from_person(idem_in),
            },
            step_up_verified_at=(
                datetime.fromtimestamp(step_up_time, UTC) if step_up_time else None
            ),
            conversation_id=thread_id,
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
    }


__all__ = [
    "PendingConfirmation",
    "ask_after_the_answer_node",
    "confirm_or_execute_write_node",
    "drop_unseen_confirmation",
]
