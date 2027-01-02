"""Specialist subgraph: handoff & T4 human-only routing with HandoffEnvelope v3 (Section 4 & 6.1)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ssra_core import (
    AffectiveSnapshot,
    Answer,
    AnswerSegment,
    AuthLevel,
    ChannelCapabilities,
    ChannelName,
    GenerativeUIComponent,
    GenerativeUIComponentName,
    HandoffEnvelope,
    HandoffGoal,
    HandoffTicket,
    LocaleCode,
    RiskTier,
)
from ssra_security import mask_tin

from ssra_runtime.plan import PlanRun, StepOutcome, Verdict
from ssra_runtime.safety_replies import (
    STEP_UP_SHORT,
    SafetyReply,
    fit_officer_reply,
    safety_reply,
)
from ssra_runtime.schemas import ToolArtifact
from ssra_runtime.state import ConversationGraphState


def _build_localized_suggested_opener(locale: LocaleCode) -> str:
    """Return a taxpayer-friendly, localized officer opener without exposing internal queue/reason codes."""
    if locale == LocaleCode.AR:
        return (
            "مرحباً، أنا موظف في هيئة الإيرادات (SSRA) ولدي ملخص المحادثة الكامل من المساعد "
            "الذكي حتى لا تضطر لإعادة شرح طلبك."
        )
    if locale == LocaleCode.PGA:
        return (
            "Salam, ana muwazaf min SSRA wa indi kullu tafasil mawdu taki min SSRA Assist "
            "ashan ma ta'id كلامك من الأول."
        )
    return (
        "Hello, I am an SSRA officer and I already have the context from SSRA Assist so "
        "you do not need to repeat yourself."
    )


def _evidence(artifacts: Sequence[ToolArtifact]) -> dict[str, Any]:
    return {
        "verified_tool_artifacts": [
            {"id": a.id, "server": a.server, "tool": a.tool} for a in artifacts
        ],
        "evidence_ids": [a.id for a in artifacts],
    }


def complete_envelope(
    envelope: HandoffEnvelope,
    run: PlanRun,
    artifacts: Sequence[ToolArtifact],
    verdict: Verdict | None = None,
) -> HandoffEnvelope:
    """Say how far each goal of the turn got. Call it again when every part has run."""
    verdict = verdict or run.verdict()
    return envelope.model_copy(
        update={
            **_evidence(artifacts),
            "plan_digest": run.plan.digest,
            "goals": [
                HandoffGoal(
                    goal_id=goal.goal_id,
                    intent=goal.intent,
                    state="open" if goal.open_because else "reached",
                    reason=goal.open_because,
                )
                for goal in verdict.goals
            ],
            "limits_reached": any(
                run.outcome(step) in {StepOutcome.OVER_BUDGET, StepOutcome.OVER_TOTAL}
                for step in run.plan.steps
            ),
        }
    )


def execute_handoff_subgraph(state: ConversationGraphState) -> dict[str, Any]:
    """Build a structured HandoffTicket and HandoffEnvelope v3 for human officer escalation."""
    if state.get("answer") is not None:
        return {}

    thread_id = state.get("thread_id", "thr_default")
    tier = state.get("tier", RiskTier.T0)
    decision = state.get("policy_decision", "HANDOFF")
    capabilities = state.get("capabilities", ChannelCapabilities())
    channel = state.get("channel", ChannelName.WEB)
    locale = state.get("locale", LocaleCode.EN)
    auth_level = state.get("auth_level", AuthLevel.ANONYMOUS)
    affective = state.get("affective_state") or AffectiveSnapshot()
    raw_lang_state = state.get("language_state", "LOCKED")
    lang_state = (
        raw_lang_state
        if raw_lang_state in ("LOCKED", "CODE_SWITCHING", "CANDIDATE_SHIFT", "FALLBACK_EN")
        else "LOCKED"
    )

    if decision == "STEP_UP":
        text = fit_officer_reply(
            f"Verification Required ({tier.value}): Accessing personal taxpayer records or "
            "performing this action requires OTP verification bound to your TIN. Please complete "
            "OTP verification to continue. If you cannot, an SSRA officer has to help you. "
            f"{safety_reply(SafetyReply.CONTACT_SSRA, LocaleCode.EN)}",
            locale=LocaleCode.EN,
            max_len=capabilities.max_len,
            short=STEP_UP_SHORT,
        )
        ticket = HandoffTicket(
            conversation_id=thread_id,
            reason="USER_REQUEST",
            queue="ETAX_TECH",
            summary="Step-up OTP + TIN verification required for T1-T3 request.",
            citations=[],
            priority="NORMAL",
        )
    elif decision == "DENY" and state.get("is_limited"):
        text = safety_reply(SafetyReply.PERSONAL_DATA_CLOSED, locale)
        ticket = HandoffTicket(
            conversation_id=thread_id,
            reason="GUARD_FALLBACK",
            queue="SCAM_REPORT",
            summary="Personal data is closed for an hour after repeated refusals.",
            citations=[],
            priority="HIGH",
        )
    elif tier == RiskTier.T4:
        text = fit_officer_reply(
            safety_reply(SafetyReply.OFFICER_REQUIRED, locale),
            locale=locale,
            max_len=capabilities.max_len,
        )
        ticket = HandoffTicket(
            conversation_id=thread_id,
            reason="T4_POLICY",
            queue="DOMESTIC_TAX",
            summary="Tier T4 human-only request (waiver/remission/dispute/ruling).",
            citations=[],
            priority="HIGH",
        )
    else:
        is_eq = affective.primary_emotion in ("distressed", "frustrated") and (
            affective.intensity >= 0.80 or affective.frustration_velocity >= 0.45
        )
        text = safety_reply(SafetyReply.OFFICER_NOTICE, locale)
        ticket = HandoffTicket(
            conversation_id=thread_id,
            reason="EQ_ESCALATION" if is_eq else "USER_REQUEST",
            queue="DOMESTIC_TAX",
            summary=(
                f"Empathetic priority handoff ({affective.primary_emotion})."
                if is_eq
                else "Taxpayer requested human handoff."
            ),
            citations=[],
            priority="HIGH" if is_eq else "NORMAL",
        )

    artifacts = state.get("artifacts", [])
    subject_ref = state.get("subject_ref")
    envelope = HandoffEnvelope(
        ticket=ticket,
        source_channel=channel,
        target_channel=ChannelName.CONSOLE,
        locale=locale,
        language_state=lang_state,
        subject_ref_masked=mask_tin(subject_ref) if subject_ref else None,
        auth_level=auth_level,
        affective_state=affective,
        **_evidence(artifacts),
        suggested_opener=_build_localized_suggested_opener(locale),
        return_to_ai_eligible=(tier != RiskTier.T4),
    )
    if run := state.get("plan_run"):
        envelope = complete_envelope(envelope, run, artifacts)

    return {
        "handoff_state": ticket,
        "handoff_envelope": envelope,
        "answer": Answer(
            segments=[AnswerSegment(text=text[: capabilities.max_len], citation_ids=[])],
            citations=[],
            numbers=[],
            ui_component=GenerativeUIComponent(
                name=GenerativeUIComponentName.HANDOFF_CARD,
                props={
                    "queue": ticket.queue,
                    "reason": ticket.reason,
                    "priority": ticket.priority,
                },
            )
            if capabilities.rich_ui
            else None,
            is_estimate=False,
            abstained=True,
        ),
    }
