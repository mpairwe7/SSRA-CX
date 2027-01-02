"""Specialist subgraph: self_service (T1 personal reads & T2/T3 confirmed writes — Section 6.1)."""

from __future__ import annotations

from typing import Any

from ssra_core import SSRAError
from ssra_security import ApprovedStep

from ssra_runtime.arguments import Argument, from_code, from_person, sources_of, values_of
from ssra_runtime.nodes.action_summary import NO_CONTACT_NAMED, describe_action
from ssra_runtime.nodes.planner import call_planned_tools, planned_steps
from ssra_runtime.nodes.understand import (
    DEFAULT_OFFICE_CODE,
    default_appointment_slot_id,
    words_for_the_card,
)
from ssra_runtime.plan import StepOutcome, ToolStep, outcome_of
from ssra_runtime.schemas import PendingConfirmation
from ssra_runtime.state import ConversationGraphState
from ssra_runtime.tools import GovernedMcpGatewayClient


def _said(value: object, *, otherwise: str) -> Argument:
    """Return what the person said for a record, or what stands there if they said nothing."""
    return from_person(str(value), "CONFIDENTIAL_TAXPAYER") if value else from_code(otherwise)


def _write_arguments(tool: str, state: ConversationGraphState) -> dict[str, Argument]:
    slots = state.get("slots", {})
    match tool:
        case "official-channels.report_scam":
            return {
                "suspected_identifier": _said(
                    slots.get("suspected_identifier"), otherwise=NO_CONTACT_NAMED
                ),
                "summary": _said(slots.get("summary"), otherwise="Suspected collector scam report"),
            }
        case "appointments.book_appointment":
            return {
                "office_code": _said(slots.get("office_code"), otherwise=DEFAULT_OFFICE_CODE),
                "slot_id": _said(slots.get("slot_id"), otherwise=default_appointment_slot_id()),
            }
        case "cases.create_case":
            words = words_for_the_card(str(state.get("redacted_user_text", "")))
            return {
                "case_type": from_code(str(slots.get("case_type", "INQUIRY"))),
                "summary": from_person(str(slots.get("summary") or words), "CONFIDENTIAL_TAXPAYER"),
            }
        case _:
            raise ValueError(f"no arguments are known for {tool}")


def _ask_to_confirm(
    gateway: GovernedMcpGatewayClient, state: ConversationGraphState, step: ToolStep
) -> PendingConfirmation:
    """Prepare an action that runs only when this taxpayer confirms it in this conversation."""
    server, tool = step.tool.split(".", 1)
    given = _write_arguments(step.tool, state)
    arguments = values_of(given)
    run = state.get("plan_run")
    confirmation = gateway.confirmation_manager.issue_token(
        conversation_id=state.get("thread_id", "thr_default"),
        tool_name=tool,
        arguments=arguments,
        subject_ref=state.get("subject_ref"),
        approved_step=ApprovedStep(
            plan_digest=run.plan.digest,
            step_id=step.step_id,
            policy_version=run.plan.policy_version,
        )
        if run is not None
        else None,
    )
    return PendingConfirmation(
        token=confirmation.token,
        idempotency_key=confirmation.idempotency_key,
        server=server,
        tool=tool,
        arguments=arguments,
        sources=sources_of(given),
        action_digest=confirmation.action_digest,
        summary_text=describe_action(tool, arguments),
    )


def execute_self_service_subgraph(
    state: ConversationGraphState,
    gateway: GovernedMcpGatewayClient,
) -> dict[str, Any]:
    """Read the personal records that the plan names, and prepare its one action for a confirmation."""
    if state.get("pending_confirmation") is not None and state.get("confirmation_token_in"):
        return {}  # The person has confirmed it, and the confirm node runs it.
    steps = planned_steps(state)
    action = next((step for step in steps if step.effect == "write"), None)
    reads: dict[str, dict[str, Argument]] = {
        step.tool: {} for step in steps if step.effect == "read"
    }
    try:
        artifacts = call_planned_tools(state, gateway, reads)
    except SSRAError as error:
        if action is None or outcome_of(error) is StepOutcome.NOT_ALLOWED:
            raise
        artifacts = []
    result: dict[str, Any] = {"artifacts": [*state.get("artifacts", []), *artifacts]}
    if action is not None:
        result["pending_confirmation"] = _ask_to_confirm(gateway, state, action)
    return result
