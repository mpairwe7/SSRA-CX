"""Node 2: deterministic_router — handle non-LLM flows first (OTP, USSD, STOP/HELP/AGENT)."""

from __future__ import annotations

from typing import Any

from ssra_core import (
    Answer,
    AnswerSegment,
    ChannelName,
    Citation,
    HandoffTicket,
    LocaleCode,
    RiskTier,
)

from ssra_runtime.safety_replies import SafetyReply, safety_reply
from ssra_runtime.state import ConversationGraphState


def deterministic_router_node(state: ConversationGraphState) -> dict[str, Any]:
    raw = state.get("raw_user_text", "").strip()
    upper = raw.upper()
    thread_id = state.get("thread_id", "thr_default")
    channel = state.get("channel", ChannelName.WEB)

    # 1. Consent STOP keyword (Section 6.1 & 11)
    if upper in ("STOP", "UNSUBSCRIBE"):
        return {
            "deterministic_handled": True,
            "tier": RiskTier.T0,
            "policy_decision": "ALLOW",
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=(
                            "SSRA Assist sends no notifications from this chat, so there is "
                            "nothing to stop. Reply HELP at any time."
                        ),
                        citation_ids=[],
                    )
                ],
                citations=[],
                numbers=[],
                is_estimate=False,
                abstained=True,
            ),
        }

    # 1b. Deterministic HELP keyword (Section 11: SMS HELP, AGENT and STOP keywords)
    if upper in ("HELP", "MENU"):
        cit = Citation(
            id="cit_help_etax",
            snapshot_version="2026.10.1",
            doc_title="SSRA e-Tax Portal Guide",
            section_anchor="Part-I-Sec-1-TIN-Registration",
            effective_from="2021-07-01",
            url="https://etax.nra.gov.ss/",
        )
        return {
            "deterministic_handled": True,
            "tier": RiskTier.T0,
            "policy_decision": "ALLOW",
            "citations": [cit],
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        # At most 160 characters, so that one SMS holds all of it.
                        text=(
                            "SSRA Assist Help: Ask about TIN registration, PAYE, WHT or payments. "
                            "Portal: https://etax.nra.gov.ss/. "
                            "Reply AGENT to read how to reach an SSRA officer."
                        ),
                        citation_ids=["cit_help_etax"],
                    )
                ],
                citations=[cit],
                numbers=[],
                is_estimate=False,
                abstained=False,
            ),
        }

    # 2. Immediate human escalation keyword AGENT (Principle 6 & Section 11)
    if upper in ("AGENT", "HUMAN", "OFFICER"):
        ticket = HandoffTicket(
            conversation_id=thread_id,
            reason="USER_REQUEST",
            queue="DOMESTIC_TAX",
            summary="User requested immediate human agent via deterministic keyword.",
            citations=[],
            priority="NORMAL",
        )
        return {
            "deterministic_handled": True,
            "tier": RiskTier.T0,
            "policy_decision": "HANDOFF",
            "handoff_state": ticket,
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=safety_reply(
                            SafetyReply.OFFICER_NOTICE, state.get("locale", LocaleCode.EN)
                        ),
                        citation_ids=[],
                    )
                ],
                citations=[],
                numbers=[],
                is_estimate=False,
                abstained=True,
            ),
        }

    # 2b. The page and its call button send this phrase. A search would answer it with a cited page
    # first, and one SMS would then not hold the contact.
    if upper.rstrip(" ?.") == "HOW TO CONTACT SSRA":
        cit = Citation(
            id="cit_contact_etax",
            snapshot_version="2026.10.1",
            doc_title="SSRA e-Tax Portal Guide",
            section_anchor="Part-I-Sec-1-TIN-Registration",
            effective_from="2021-07-01",
            url="https://etax.nra.gov.ss/",
        )
        return {
            "deterministic_handled": True,
            "tier": RiskTier.T0,
            "policy_decision": "ALLOW",
            "citations": [cit],
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=safety_reply(
                            SafetyReply.CONTACT_SSRA, state.get("locale", LocaleCode.EN)
                        ),
                        citation_ids=[cit.id],
                    )
                ],
                citations=[cit],
                numbers=[],
                is_estimate=False,
                abstained=False,
            ),
        }

    # 3. USSD synchronous deterministic menu path (<2s, no LLM in path — Section 11)
    if channel == ChannelName.USSD:
        cit = Citation(
            id="cit_ussd_etax",
            snapshot_version="2026.10.1",
            doc_title="SSRA e-Tax Portal Guide",
            section_anchor="Part-I-Sec-1-TIN-Registration",
            effective_from="2021-07-01",
            url="https://etax.nra.gov.ss/",
        )
        menu_text = (
            "SSRA Official Menu:\n"
            "1. TIN & eTax (etax.nra.gov.ss)\n"
            "2. Bank-Only Payment Rules\n"
            "3. Verify SSRA Sender\n"
            "Officers cannot be reached here yet. Contact SSRA: etax.nra.gov.ss"
        )[:182]
        return {
            "deterministic_handled": True,
            "tier": RiskTier.T0,
            "policy_decision": "ALLOW",
            "citations": [cit],
            "answer": Answer(
                segments=[AnswerSegment(text=menu_text, citation_ids=["cit_ussd_etax"])],
                citations=[cit],
                numbers=[],
                is_estimate=False,
                abstained=False,
            ),
        }

    return {"deterministic_handled": False}
