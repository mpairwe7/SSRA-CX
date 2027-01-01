"""Node 8: compose — Grounded answer assembly with citations, numeric claims, and Generative UI cards (Section 6.1-6.3, 9.3)."""

from __future__ import annotations

from typing import Any

from ssra_core import (
    Answer,
    AnswerSegment,
    ChannelCapabilities,
    Citation,
    GenerativeUIComponent,
    GenerativeUIComponentName,
    HandoffTicket,
    IntentName,
    LocaleCode,
    NumericClaim,
    NumericUnit,
    RiskTier,
    fit_text,
)
from ssra_llm import PromptRegistry

from ssra_runtime.guardrails.eq_detector import build_empathetic_preamble
from ssra_runtime.nodes.llm_compose import compose_with_llm
from ssra_runtime.safety_replies import (
    NOT_RECEIVED_SHORT,
    NOT_SAVED_SHORT,
    SafetyReply,
    channel_guidance,
    fit_officer_reply,
    safety_reply,
)
from ssra_runtime.state import ConversationGraphState


def fit_and_structure_answer_text(text: str, max_len: int) -> str:
    """Fit answer text within *max_len* by whole sentences/words without ever splitting a figure (`AUD-041`)."""
    if len(text) <= max_len:
        return text
    return fit_text(text, fits=lambda candidate: len(candidate) <= max_len).text


_ASK_CUSTOMS_OFFICER = "Ask an SSRA customs officer for the official figures before you pay."

# What to say when a calculator has no usable figure, by calculator and by what is missing.
_AMOUNT_REQUESTS: dict[tuple[str, str], str] = {
    ("PAYE", "AMOUNT"): (
        "Please tell me the gross monthly salary in South Sudanese pounds (SSP), as one figure in "
        "digits. I need it to estimate PAYE."
    ),
    ("PAYE", "SSP"): (
        "I can only estimate PAYE on a salary in South Sudanese pounds (SSP). "
        "Please tell me the gross monthly salary in SSP, in digits."
    ),
    ("PAYE", "MONTHLY"): (
        "PAYE is estimated on monthly pay. "
        "Please tell me the gross salary for a single month in SSP, in digits."
    ),
    ("WHT", "AMOUNT"): (
        "Please tell me the gross payment in South Sudanese pounds (SSP), as one figure in digits. "
        "I need it to estimate withholding tax."
    ),
    ("WHT", "SSP"): (
        "I can only estimate withholding tax on a payment in South Sudanese pounds (SSP). "
        "Please tell me the gross payment in SSP, in digits."
    ),
    ("CUSTOMS_DUTY", "AMOUNT"): (
        "Please tell me the CIF value in US dollars (USD), as one figure in digits. "
        "I need it to estimate customs duty."
    ),
    ("CUSTOMS_DUTY", "USD"): (
        "I can only estimate customs duty on a CIF value in US dollars (USD). "
        "Please tell me the CIF value in USD, in digits."
    ),
}


def _ask_for_amount(slots: dict[str, Any], capabilities: ChannelCapabilities) -> Answer:
    calculator = str(slots["amount_needed_for"])
    return Answer(
        segments=[
            AnswerSegment(
                text=fit_and_structure_answer_text(
                    _AMOUNT_REQUESTS[calculator, str(slots["amount_needed"])],
                    capabilities.max_len,
                ),
                citation_ids=[],
            )
        ],
        citations=[],
        numbers=[],
        # The calculator card shows a result. No registered card asks for an amount.
        ui_component=None,
        is_estimate=False,
        abstained=True,
    )


def compose_node(state: ConversationGraphState) -> dict[str, Any]:
    """Assemble a grounded Answer with citations, numeric claims, and Generative UI cards."""
    # If an earlier deterministic node, policy gate, or confirmation sheet already produced the Answer, keep it
    if state.get("answer") is not None:
        return {}

    capabilities = state.get("capabilities", ChannelCapabilities())
    validator_fb = state.get("validator_feedback")
    prev_gen_outcome = (state.get("generation_trace") or {}).get("outcome")
    if validator_fb and prev_gen_outcome != "ACCEPTED":
        ticket = HandoffTicket(
            conversation_id=state.get("thread_id", "thr_default"),
            reason="GUARD_FALLBACK",
            queue="DOMESTIC_TAX",
            summary=f"Output guard intercepted unverified claim: {validator_fb}",
            citations=[],
            priority="HIGH",
        )
        return {
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=fit_officer_reply(
                            "I could not verify that answer against published SSRA sources. "
                            f"{safety_reply(SafetyReply.OFFICER_NOTICE, LocaleCode.EN)}",
                            locale=LocaleCode.EN,
                            max_len=capabilities.max_len,
                        ),
                        citation_ids=[],
                    )
                ],
                citations=[],
                numbers=[],
                ui_component=GenerativeUIComponent(
                    name=GenerativeUIComponentName.HANDOFF_CARD,
                    props={"reason": "VALIDATOR_REGEN_ABSTAIN"},
                )
                if capabilities.rich_ui
                else None,
                is_estimate=False,
                abstained=True,
            ),
            "validator_feedback": None,
            "handoff_state": ticket,
        }

    intent = state.get("intent")
    intent_name = intent.intent if intent else IntentName.KNOWLEDGE_QA
    locale = state.get("locale", LocaleCode.EN)
    artifacts = list(state.get("artifacts", []))
    citations = list(state.get("citations", []))

    # Build L0-L5 spotlighted prompt envelope for audit/trace reconstructability
    registry = PromptRegistry.load_default()
    _envelope = registry.build_layered_prompt(
        prompt_id="compose_v1",
        locale=locale,
        capabilities=capabilities,
        user_input_redacted=state.get("redacted_user_text", ""),
        retrieved_evidence=[c.model_dump(mode="json") for c in citations],
        tool_artifacts=[a.structured_content for a in artifacts],
    )

    # 1. Out-of-scope abstention (Section 14.2 >= 95% abstention gate)
    if intent_name == IntentName.OUT_OF_SCOPE:
        return {
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=fit_officer_reply(
                            safety_reply(SafetyReply.OUT_OF_SCOPE, locale),
                            locale=locale,
                            max_len=capabilities.max_len,
                            short=safety_reply(SafetyReply.OUT_OF_SCOPE_SHORT, locale),
                        ),
                        citation_ids=[],
                    )
                ],
                citations=[],
                numbers=[],
                ui_component=GenerativeUIComponent(
                    name=GenerativeUIComponentName.HANDOFF_CARD,
                    props={"reason": "OUT_OF_SCOPE"},
                )
                if capabilities.rich_ui
                else None,
                is_estimate=False,
                abstained=True,
            )
        }

    slots = state.get("slots", {})
    if slots.get("amount_needed") and state.get("selected_subgraph") == "knowledge_qa":
        return {"answer": _ask_for_amount(slots, capabilities)}

    # 1b. Stage 9 Quiet-Fault Gate for calculator/customs estimates (arXiv:2610.10062 & ADR-028)
    verif_top = state.get("outcome_verification") or {}
    top_blockers = [str(b) for b in verif_top.get("blocker_codes", [])]
    if any(b.startswith("QUIET_FAULT_DETECTED:") for b in top_blockers):
        return {
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=fit_officer_reply(
                            "I could not safely verify the calculated tax figure. "
                            f"{safety_reply(SafetyReply.OFFICER_NOTICE, LocaleCode.EN)}",
                            locale=LocaleCode.EN,
                            max_len=capabilities.max_len,
                        ),
                        citation_ids=[],
                    )
                ],
                citations=[],
                numbers=[],
                ui_component=GenerativeUIComponent(
                    name=GenerativeUIComponentName.HANDOFF_CARD,
                    props={"reason": "CALCULATOR_VERIFICATION_FAILED"},
                )
                if capabilities.rich_ui
                else None,
                is_estimate=True,
                abstained=True,
            )
        }
    step_failed_suffix = (
        " Note: a secondary calculation step was unavailable; please retry or check https://etax.nra.gov.ss/."
        if any(b.startswith("STEP_FAILED:") for b in top_blockers)
        else ""
    )

    def _append_secondary_customs_clause(
        cits_out: list[Citation],
        nums_out: list[NumericClaim],
    ) -> str:
        duty_comp = next((a for a in artifacts if a.tool == "estimate_duties"), None)
        if duty_comp is not None:
            dsc = duty_comp.structured_content
            cits_out.append(
                Citation(
                    id="cit_customs_act",
                    snapshot_version="2026.10.1",
                    doc_title="Customs Service Act 2013 & Financial Act 2024/2025 Tariff Schedule",
                    section_anchor="Part-V-Sec-12-Customs-Valuation-FX",
                    effective_from="2024-12-02",
                    url="https://customs.eservices.gov.ss/",
                )
            )
            c_usd = str(dsc["cif_value_usd"])
            c_fx = str(dsc["boss_official_fx_rate_ssp_per_usd"])
            c_ssp = str(dsc["customs_value_ssp"])
            c_rate = str(dsc["duty_rate_percent"])
            c_duty = str(dsc["estimated_duty_ssp"])
            nums_out.extend(
                [
                    NumericClaim(
                        value=c_usd,
                        unit=NumericUnit.USD,
                        source_ref=f"{duty_comp.id}.cif_value_usd",
                    ),
                    NumericClaim(
                        value=c_fx,
                        unit=NumericUnit.SSP,
                        source_ref=f"{duty_comp.id}.boss_official_fx_rate_ssp_per_usd",
                    ),
                    NumericClaim(
                        value=c_ssp,
                        unit=NumericUnit.SSP,
                        source_ref=f"{duty_comp.id}.customs_value_ssp",
                    ),
                    NumericClaim(
                        value=c_rate,
                        unit=NumericUnit.PERCENT,
                        source_ref=f"{duty_comp.id}.duty_rate_percent",
                    ),
                    NumericClaim(
                        value=c_duty,
                        unit=NumericUnit.SSP,
                        source_ref=f"{duty_comp.id}.estimated_duty_ssp",
                    ),
                ]
            )
            return (
                f" Sample customs figures, not official rates: for HS {dsc['hs_code']} with CIF "
                f"{c_usd} USD ({c_fx} SSP/USD = {c_ssp} SSP), customs duty at {c_rate}% is {c_duty} SSP. "
                f"{_ASK_CUSTOMS_OFFICER}"
            )
        tariff_comp = next((a for a in artifacts if a.tool == "lookup_tariff"), None)
        if tariff_comp is not None:
            tsc = tariff_comp.structured_content
            cits_out.append(
                Citation(
                    id="cit_customs_tariff",
                    snapshot_version="2026.10.1",
                    doc_title="Customs Service Act 2013 & Financial Act 2024/2025 Tariff Schedule",
                    section_anchor="Part-V-Sec-12-Customs-Valuation-FX",
                    effective_from="2024-12-02",
                    url="https://customs.eservices.gov.ss/",
                )
            )
            t_duty = str(tsc["duty_rate_percent"])
            t_exc = str(tsc["excise_rate_percent"])
            t_fx = str(tsc["boss_official_fx_rate_ssp_per_usd"])
            nums_out.extend(
                [
                    NumericClaim(
                        value=t_duty,
                        unit=NumericUnit.PERCENT,
                        source_ref=f"{tariff_comp.id}.duty_rate_percent",
                    ),
                    NumericClaim(
                        value=t_exc,
                        unit=NumericUnit.PERCENT,
                        source_ref=f"{tariff_comp.id}.excise_rate_percent",
                    ),
                    NumericClaim(
                        value=t_fx,
                        unit=NumericUnit.SSP,
                        source_ref=f"{tariff_comp.id}.boss_official_fx_rate_ssp_per_usd",
                    ),
                ]
            )
            return (
                f" Sample customs figures, not official rates: for HS {tsc['hs_code']} "
                f"({tsc['description']}), customs duty rate is {t_duty}% and excise rate is {t_exc}% "
                f"({t_fx} SSP/USD). {_ASK_CUSTOMS_OFFICER}"
            )
        return ""

    # 2. PAYE Calculator response (`CalculatorForm` generative UI card) — including compound PAYE + WHT/Customs
    paye_art = next((a for a in artifacts if a.tool == "calculate_paye_estimate"), None)
    if paye_art is not None:
        sc = paye_art.structured_content
        if not citations:
            citations = [
                Citation(
                    id="cit_paye_act",
                    snapshot_version=str(sc.get("snapshot_version", "2026.10.1")),
                    doc_title="Taxation Act 2009 (as amended by Financial Act 2024/2025)",
                    section_anchor="Part-IV-Sec-18-PAYE",
                    effective_from="2024-07-01",
                    url="https://etax.nra.gov.ss/",
                )
            ]
        numbers = [NumericClaim.model_validate(n) for n in sc.get("numeric_claims", [])]
        gross = sc["gross_monthly_ssp"]
        tax = sc["estimated_tax_ssp"]
        net = sc["net_monthly_ssp"]
        eff = sc["effective_rate_percent"]
        due_day = sc["filing_deadline_day"]

        if locale == LocaleCode.AR:
            text = (
                f"تقدير فقط (ليس تقييماً رسمياً — ESTIMATE ONLY): لراتب شهري إجمالي قدره {gross} SSP، "
                f"تُقدَّر ضريبة الدخل الشخصي الشهرية (PAYE) بمبلغ {tax} SSP (بنسبة فعلية {eff}%)، "
                f"بصافي راتب شهري يُقدَّر بمبلغ {net} SSP. تُقدَّم إقرارات PAYE الشهرية وتُسدد عبر "
                f"https://etax.nra.gov.ss/ بحلول اليوم {due_day} من الشهر التالي (بتوقيت جوبا Africa/Juba)."
            )
        else:
            text = (
                f"ESTIMATE ONLY (Not an official assessment): For a gross monthly salary of {gross} SSP, "
                f"the estimated monthly PAYE tax is {tax} SSP (effective rate {eff}%), leaving an estimated "
                f"net monthly pay of {net} SSP. Monthly PAYE returns and bank payments via "
                f"https://etax.nra.gov.ss/ are due by day {due_day} of the following month (Africa/Juba time)."
            )
        wht_comp = next((a for a in artifacts if a.tool == "calculate_withholding_estimate"), None)
        if wht_comp is not None:
            wsc = wht_comp.structured_content
            wht_cit = Citation(
                id="cit_wht_act",
                snapshot_version=str(wsc.get("snapshot_version", "2026.10.1")),
                doc_title="Taxation Act 2009 (as amended by Financial Act 2024/2025)",
                section_anchor="Part-IX-Withholding-Tax",
                effective_from="2024-07-01",
                url="https://etax.nra.gov.ss/",
            )
            citations.append(wht_cit)
            numbers.extend(NumericClaim.model_validate(n) for n in wsc.get("numeric_claims", []))
            text += (
                f" Additionally, for a gross payment of {wsc['gross_amount_ssp']} SSP ({wsc['category']}), "
                f"the withholding tax at {wsc['rate_percent']}% is {wsc['withholding_tax_ssp']} SSP, "
                f"with {wsc['net_payable_ssp']} SSP net payable."
            )
        text += _append_secondary_customs_clause(citations, numbers)
        wf_stack = state.get("workflow_stack") or []
        if wf_stack and wf_stack[-1].get("status") != "COMPLETED" and capabilities.max_len >= 240:
            paused_step = int(wf_stack[-1].get("current_step", 1))
            text += f" (Guided journey paused at Step {paused_step} — reply 'continue' to resume.)"
        text += step_failed_suffix
        return {
            "citations": citations,
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=fit_and_structure_answer_text(text, capabilities.max_len),
                        citation_ids=[c.id for c in citations],
                    )
                ],
                citations=citations,
                numbers=numbers,
                ui_component=GenerativeUIComponent(
                    name=GenerativeUIComponentName.CALCULATOR_FORM,
                    props={
                        "calculator_type": "PAYE",
                        "gross_monthly_ssp": gross,
                        "estimated_tax_ssp": tax,
                        "net_monthly_ssp": net,
                        "effective_rate_percent": eff,
                        "filing_deadline_day": due_day,
                        "is_estimate": True,
                    },
                )
                if capabilities.rich_ui
                else None,
                is_estimate=True,
                abstained=False,
            ),
        }

    # 3. Withholding Tax Calculator response — including compound WHT + Customs
    wht_art = next((a for a in artifacts if a.tool == "calculate_withholding_estimate"), None)
    if wht_art is not None:
        sc = wht_art.structured_content
        wht_cits = [
            Citation(
                id="cit_wht_act",
                snapshot_version=str(sc.get("snapshot_version", "2026.10.1")),
                doc_title="Taxation Act 2009 (as amended by Financial Act 2024/2025)",
                section_anchor="Part-IX-Withholding-Tax",
                effective_from="2024-07-01",
                url="https://etax.nra.gov.ss/",
            )
        ]
        numbers = [NumericClaim.model_validate(n) for n in sc.get("numeric_claims", [])]
        gross = sc["gross_amount_ssp"]
        rate = sc["rate_percent"]
        wht = sc["withholding_tax_ssp"]
        net = sc["net_payable_ssp"]
        if locale == LocaleCode.AR:
            text = (
                f"تقدير فقط (ESTIMATE ONLY): لمبلغ إجمالي قدره {gross} SSP ({sc['category']})، "
                f"تُقدَّر ضريبة الاستقطاع بنسبة {rate}% بمبلغ {wht} SSP، وصافي المبلغ المستحق للدفع هو {net} SSP."
            )
        else:
            text = (
                f"ESTIMATE ONLY: For a gross payment of {gross} SSP ({sc['category']}), "
                f"the withholding tax at {rate}% is {wht} SSP, with {net} SSP net payable."
            )
        text += _append_secondary_customs_clause(wht_cits, numbers)
        text += step_failed_suffix
        return {
            "citations": wht_cits,
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=fit_and_structure_answer_text(text, capabilities.max_len),
                        citation_ids=[c.id for c in wht_cits],
                    )
                ],
                citations=wht_cits,
                numbers=numbers,
                ui_component=GenerativeUIComponent(
                    name=GenerativeUIComponentName.CALCULATOR_FORM,
                    props=sc,
                )
                if capabilities.rich_ui
                else None,
                is_estimate=True,
                abstained=False,
            ),
        }

    # 3b. Customs Duty Estimate (`estimate_duties`) & Tariff Lookup (`lookup_tariff`)
    duty_art = next((a for a in artifacts if a.tool == "estimate_duties"), None)
    if duty_art is not None:
        sc = duty_art.structured_content
        cit = Citation(
            id="cit_customs_act",
            snapshot_version="2026.10.1",
            doc_title="Customs Service Act 2013 & Financial Act 2024/2025 Tariff Schedule",
            section_anchor="Part-V-Sec-12-Customs-Valuation-FX",
            effective_from="2024-12-02",
            url="https://customs.eservices.gov.ss/",
        )
        cif_usd = str(sc["cif_value_usd"])
        fx_rate = str(sc["boss_official_fx_rate_ssp_per_usd"])
        cif_ssp = str(sc["customs_value_ssp"])
        duty_rate = str(sc["duty_rate_percent"])
        duty_ssp = str(sc["estimated_duty_ssp"])
        numbers = [
            NumericClaim(
                value=cif_usd,
                unit=NumericUnit.USD,
                source_ref=f"{duty_art.id}.cif_value_usd",
            ),
            NumericClaim(
                value=fx_rate,
                unit=NumericUnit.SSP,
                source_ref=f"{duty_art.id}.boss_official_fx_rate_ssp_per_usd",
            ),
            NumericClaim(
                value=cif_ssp,
                unit=NumericUnit.SSP,
                source_ref=f"{duty_art.id}.customs_value_ssp",
            ),
            NumericClaim(
                value=duty_rate,
                unit=NumericUnit.PERCENT,
                source_ref=f"{duty_art.id}.duty_rate_percent",
            ),
            NumericClaim(
                value=duty_ssp,
                unit=NumericUnit.SSP,
                source_ref=f"{duty_art.id}.estimated_duty_ssp",
            ),
        ]
        text = (
            f"ESTIMATE ONLY (sample figures, not official rates): For HS {sc['hs_code']} with CIF "
            f"value {cif_usd} USD (converted at {fx_rate} SSP/USD = {cif_ssp} SSP), "
            f"the customs duty at {duty_rate}% is {duty_ssp} SSP. {_ASK_CUSTOMS_OFFICER} "
            f"Remit exclusively through https://etax.nra.gov.ss/ into designated commercial banks."
        )
        return {
            "citations": [cit],
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=fit_and_structure_answer_text(text, capabilities.max_len),
                        citation_ids=[cit.id],
                    )
                ],
                citations=[cit],
                numbers=numbers,
                ui_component=GenerativeUIComponent(
                    name=GenerativeUIComponentName.CALCULATOR_FORM,
                    props={
                        "calculator_type": "CUSTOMS_DUTY",
                        **sc,
                    },
                )
                if capabilities.rich_ui
                else None,
                is_estimate=True,
                abstained=False,
            ),
        }

    tariff_art = next((a for a in artifacts if a.tool == "lookup_tariff"), None)
    if tariff_art is not None:
        sc = tariff_art.structured_content
        cit = Citation(
            id="cit_customs_tariff",
            snapshot_version="2026.10.1",
            doc_title="Customs Service Act 2013 & Financial Act 2024/2025 Tariff Schedule",
            section_anchor="Part-V-Sec-12-Customs-Valuation-FX",
            effective_from="2024-12-02",
            url="https://customs.eservices.gov.ss/",
        )
        duty_rate = str(sc["duty_rate_percent"])
        excise_rate = str(sc["excise_rate_percent"])
        fx_rate = str(sc["boss_official_fx_rate_ssp_per_usd"])
        numbers = [
            NumericClaim(
                value=duty_rate,
                unit=NumericUnit.PERCENT,
                source_ref=f"{tariff_art.id}.duty_rate_percent",
            ),
            NumericClaim(
                value=excise_rate,
                unit=NumericUnit.PERCENT,
                source_ref=f"{tariff_art.id}.excise_rate_percent",
            ),
            NumericClaim(
                value=fx_rate,
                unit=NumericUnit.SSP,
                source_ref=f"{tariff_art.id}.boss_official_fx_rate_ssp_per_usd",
            ),
        ]
        text = (
            f"Sample figures, not official rates: for HS {sc['hs_code']} ({sc['description']}), the "
            f"customs duty rate is {duty_rate}% and the excise tax rate is {excise_rate}% "
            f"({fx_rate} SSP/USD). {_ASK_CUSTOMS_OFFICER} "
            f"Declarations are filed via https://customs.eservices.gov.ss/ and paid via https://etax.nra.gov.ss/."
        )
        return {
            "citations": [cit],
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=fit_and_structure_answer_text(text, capabilities.max_len),
                        citation_ids=[cit.id],
                    )
                ],
                citations=[cit],
                numbers=numbers,
                ui_component=GenerativeUIComponent(
                    name=GenerativeUIComponentName.CITATION_LIST,
                    props={"citations": [cit.model_dump(mode="json")], "tariff": sc},
                )
                if capabilities.rich_ui
                else None,
                is_estimate=False,
                abstained=False,
            ),
        }

    # 4. Official channel verification (`PaymentInstructionsCard`)
    verify_art = next(
        (a for a in artifacts if a.tool in ("verify_payment_account", "verify_sender")),
        None,
    )
    if verify_art is not None:
        sc = verify_art.structured_content
        guidance = channel_guidance(
            identifier=sc["identifier"], status=sc["status"], guidance=sc["guidance"], locale=locale
        )
        cit = Citation(
            id="cit_cashfree_2026",
            snapshot_version="2026.10.1",
            doc_title="March 2026 Directive on Exclusive National e-Tax & Cash-Free Bank Collection",
            section_anchor="Sec-1-Cash-Free-Collection",
            effective_from="2026-03-01",
            url="https://etax.nra.gov.ss/",
        )
        return {
            "citations": [cit],
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=fit_and_structure_answer_text(
                            f"{sc['status']}: {guidance}",
                            capabilities.max_len,
                        ),
                        citation_ids=[cit.id],
                    )
                ],
                citations=[cit],
                numbers=[],
                ui_component=GenerativeUIComponent(
                    name=GenerativeUIComponentName.PAYMENT_INSTRUCTIONS_CARD,
                    props={
                        "identifier": sc["identifier"],
                        "status": sc["status"],
                        "guidance": guidance,
                        "official_portal": "https://etax.nra.gov.ss/",
                    },
                )
                if capabilities.rich_ui
                else None,
                is_estimate=False,
                abstained=False,
            ),
        }

    # 5. Authenticated T1 Balance (`BalanceCard`) — including multi-step compound T1 plan outcomes
    bal_art = next((a for a in artifacts if a.tool == "get_balance"), None)
    if bal_art is not None:
        sc = bal_art.structured_content
        amt = str(sc["total_outstanding_ssp"])
        tin_masked = str(sc["tin_masked"])
        as_of = str(sc["as_of"])
        cit = Citation(
            id="cit_etax_ledger",
            snapshot_version="2026.10.1",
            doc_title="SSRA National e-Tax Ledger Record",
            section_anchor=f"Ledger-{tin_masked}",
            effective_from=as_of,
            url="https://etax.nra.gov.ss/",
        )
        num_claim = NumericClaim(
            value=amt,
            unit=NumericUnit.SSP,
            source_ref=f"{bal_art.id}.total_outstanding_ssp",
        )
        cits_bal = [cit]
        nums_bal = [num_claim]
        extra_clauses: list[str] = []
        filing_comp = next((a for a in artifacts if a.tool == "get_filing_status"), None)
        if filing_comp is not None:
            fsc = filing_comp.structured_content
            cits_bal.append(
                Citation(
                    id="cit_etax_filing",
                    snapshot_version="2026.10.1",
                    doc_title="SSRA National e-Tax Filing Record",
                    section_anchor=f"Filing-{fsc.get('tin_masked', tin_masked)}",
                    effective_from=str(fsc.get("as_of", as_of)),
                    url="https://etax.nra.gov.ss/",
                )
            )
            extra_clauses.append(
                f"Last filed period: {fsc.get('last_filed_period', 'N/A')} ({fsc.get('filing_status', sc['filing_status'])})."
            )
        dec_comp_bal = next((a for a in artifacts if a.tool == "get_declaration_status"), None)
        if dec_comp_bal is not None:
            dsc = dec_comp_bal.structured_content
            d_ref = str(dsc["declaration_ref_masked"])
            d_duty = str(dsc["assessed_duty_ssp"])
            d_as_of = str(dsc["as_of"])
            cits_bal.append(
                Citation(
                    id="cit_ecustoms_declaration",
                    snapshot_version="2026.10.1",
                    doc_title="SSRA National e-Customs Declaration Record",
                    section_anchor=f"Customs-{d_ref}",
                    effective_from=d_as_of,
                    url="https://customs.eservices.gov.ss/",
                )
            )
            nums_bal.append(
                NumericClaim(
                    value=d_duty,
                    unit=NumericUnit.SSP,
                    source_ref=f"{dec_comp_bal.id}.assessed_duty_ssp",
                )
            )
            extra_clauses.append(
                f"Customs declaration {d_ref} at {dsc['port_of_entry']}: {dsc['status']} "
                f"(Assessed duty: {d_duty} SSP as of {d_as_of})."
            )
        tcc_comp = next((a for a in artifacts if a.tool == "get_tcc_status"), None)
        if tcc_comp is not None:
            tsc = tcc_comp.structured_content
            cits_bal.append(
                Citation(
                    id="cit_etax_tcc",
                    snapshot_version="2026.10.1",
                    doc_title="SSRA National e-Tax TCC Registry",
                    section_anchor=f"TCC-{tsc.get('tin_masked', tin_masked)}",
                    effective_from=str(tsc.get("as_of", as_of)),
                    url="https://etax.nra.gov.ss/",
                )
            )
            extra_clauses.append(f"TCC status: {tsc.get('tcc_status', 'UNKNOWN')}.")
        verif = state.get("outcome_verification") or {}
        for note in verif.get("remediation_notes", []):
            extra_clauses.append(str(note))
        suffix = f" {' '.join(extra_clauses)}" if extra_clauses else ""
        affective = state.get("affective_state")
        raw_preamble = (
            build_empathetic_preamble(affective, locale_code=locale.value)
            if affective is not None and capabilities.max_len >= 240
            else ""
        )
        core_bal_text = (
            f"For TIN {tin_masked}, your outstanding e-Tax balance is {amt} SSP as of {as_of} "
            f"(Filing status: {sc['filing_status']}). Pay exclusively through "
            f"https://etax.nra.gov.ss/ into designated commercial banks.{suffix}"
        )
        preamble = (
            raw_preamble
            if raw_preamble and len(raw_preamble) + len(core_bal_text) <= capabilities.max_len
            else ""
        )
        text = f"{preamble}{core_bal_text}"
        return {
            "citations": cits_bal,
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=fit_and_structure_answer_text(text, capabilities.max_len),
                        citation_ids=[c.id for c in cits_bal],
                    )
                ],
                citations=cits_bal,
                numbers=nums_bal,
                ui_component=GenerativeUIComponent(
                    name=GenerativeUIComponentName.BALANCE_CARD,
                    props={
                        "tin_masked": tin_masked,
                        "total_outstanding_ssp": amt,
                        "currency": "SSP",
                        "filing_status": sc["filing_status"],
                        "as_of": as_of,
                    },
                )
                if capabilities.rich_ui
                else None,
                is_estimate=False,
                abstained=False,
            ),
        }

    # 5b. Authenticated T1 Filing Status (`FilingStatusTimeline`), Customs Declaration & TCC Status
    filing_art = next((a for a in artifacts if a.tool == "get_filing_status"), None)
    if filing_art is not None:
        sc = filing_art.structured_content
        tin_masked = str(sc["tin_masked"])
        as_of = str(sc["as_of"])
        cit = Citation(
            id="cit_etax_filing",
            snapshot_version="2026.10.1",
            doc_title="SSRA National e-Tax Filing Record",
            section_anchor=f"Filing-{tin_masked}",
            effective_from=as_of,
            url="https://etax.nra.gov.ss/",
        )
        cits = [cit]
        nums: list[NumericClaim] = []
        verif = state.get("outcome_verification") or {}
        extra_filing_clauses: list[str] = [str(n) for n in verif.get("remediation_notes", [])]
        dec_comp = next((a for a in artifacts if a.tool == "get_declaration_status"), None)
        if dec_comp is not None:
            dsc = dec_comp.structured_content
            d_ref = str(dsc["declaration_ref_masked"])
            d_duty = str(dsc["assessed_duty_ssp"])
            d_as_of = str(dsc["as_of"])
            cits.append(
                Citation(
                    id="cit_ecustoms_declaration",
                    snapshot_version="2026.10.1",
                    doc_title="SSRA National e-Customs Declaration Record",
                    section_anchor=f"Customs-{d_ref}",
                    effective_from=d_as_of,
                    url="https://customs.eservices.gov.ss/",
                )
            )
            nums.append(
                NumericClaim(
                    value=d_duty,
                    unit=NumericUnit.SSP,
                    source_ref=f"{dec_comp.id}.assessed_duty_ssp",
                )
            )
            extra_filing_clauses.append(
                f"Customs declaration {d_ref} at {dsc['port_of_entry']}: {dsc['status']} "
                f"(Assessed duty: {d_duty} SSP as of {d_as_of})."
            )
        tcc_comp = next((a for a in artifacts if a.tool == "get_tcc_status"), None)
        if tcc_comp is not None:
            tsc = tcc_comp.structured_content
            cits.append(
                Citation(
                    id="cit_etax_tcc",
                    snapshot_version="2026.10.1",
                    doc_title="SSRA National e-Tax TCC Registry",
                    section_anchor=f"TCC-{tsc.get('tin_masked', tin_masked)}",
                    effective_from=str(tsc.get("as_of", as_of)),
                    url="https://etax.nra.gov.ss/",
                )
            )
            extra_filing_clauses.append(f"TCC status: {tsc.get('tcc_status', 'UNKNOWN')}.")
        suffix = f" {' '.join(extra_filing_clauses)}" if extra_filing_clauses else ""
        base_filing = (
            f"TIN {tin_masked} filing: {sc['filing_status']} ({sc['last_filed_period']}) via https://etax.nra.gov.ss/."
            if capabilities.max_len <= 182 and extra_filing_clauses
            else f"For TIN {tin_masked}, your e-Tax filing status is {sc['filing_status']} "
            f"(Last filed period: {sc['last_filed_period']}) as of {as_of} via https://etax.nra.gov.ss/."
        )
        text = f"{base_filing}{suffix}"
        return {
            "citations": cits,
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=fit_and_structure_answer_text(text, capabilities.max_len),
                        citation_ids=[c.id for c in cits],
                    )
                ],
                citations=cits,
                numbers=nums,
                ui_component=GenerativeUIComponent(
                    name=GenerativeUIComponentName.FILING_STATUS_TIMELINE,
                    props={
                        "tin_masked": tin_masked,
                        "filing_status": sc["filing_status"],
                        "last_filed_period": sc["last_filed_period"],
                        "as_of": as_of,
                    },
                )
                if capabilities.rich_ui
                else None,
                is_estimate=False,
                abstained=False,
            ),
        }

    dec_art = next((a for a in artifacts if a.tool == "get_declaration_status"), None)
    if dec_art is not None:
        sc = dec_art.structured_content
        dec_ref = str(sc["declaration_ref_masked"])
        port = str(sc["port_of_entry"])
        status = str(sc["status"])
        duty_ssp = str(sc["assessed_duty_ssp"])
        as_of = str(sc["as_of"])
        cit = Citation(
            id="cit_ecustoms_declaration",
            snapshot_version="2026.10.1",
            doc_title="SSRA National e-Customs Declaration Record",
            section_anchor=f"Customs-{dec_ref}",
            effective_from=as_of,
            url="https://customs.eservices.gov.ss/",
        )
        cits = [cit]
        num_claim = NumericClaim(
            value=duty_ssp,
            unit=NumericUnit.SSP,
            source_ref=f"{dec_art.id}.assessed_duty_ssp",
        )
        verif = state.get("outcome_verification") or {}
        extra_dec_clauses: list[str] = [str(n) for n in verif.get("remediation_notes", [])]
        tcc_comp = next((a for a in artifacts if a.tool == "get_tcc_status"), None)
        if tcc_comp is not None:
            tsc = tcc_comp.structured_content
            cits.append(
                Citation(
                    id="cit_etax_tcc",
                    snapshot_version="2026.10.1",
                    doc_title="SSRA National e-Tax TCC Registry",
                    section_anchor=f"TCC-{tsc.get('tin_masked', '••••')}",
                    effective_from=str(tsc.get("as_of", as_of)),
                    url="https://etax.nra.gov.ss/",
                )
            )
            extra_dec_clauses.append(f"TCC status: {tsc.get('tcc_status', 'UNKNOWN')}.")
        suffix = f" {' '.join(extra_dec_clauses)}" if extra_dec_clauses else ""
        base_dec = (
            f"Declaration {dec_ref} ({port}): {status}, duty {duty_ssp} SSP. Pay via https://etax.nra.gov.ss/."
            if capabilities.max_len <= 182 and extra_dec_clauses
            else f"Customs declaration {dec_ref} at {port} has status {status} "
            f"(Assessed duty: {duty_ssp} SSP as of {as_of}). "
            f"Pay exclusively through https://etax.nra.gov.ss/ into designated commercial banks."
        )
        text = f"{base_dec}{suffix}"
        return {
            "citations": cits,
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=fit_and_structure_answer_text(text, capabilities.max_len),
                        citation_ids=[c.id for c in cits],
                    )
                ],
                citations=cits,
                numbers=[num_claim],
                ui_component=GenerativeUIComponent(
                    name=GenerativeUIComponentName.CITATION_LIST,
                    props={"citations": [c.model_dump(mode="json") for c in cits]},
                )
                if capabilities.rich_ui
                else None,
                is_estimate=False,
                abstained=False,
            ),
        }

    tcc_art = next((a for a in artifacts if a.tool == "get_tcc_status"), None)
    if tcc_art is not None:
        sc = tcc_art.structured_content
        tin_masked = str(sc["tin_masked"])
        as_of = str(sc["as_of"])
        cit = Citation(
            id="cit_etax_tcc",
            snapshot_version="2026.10.1",
            doc_title="SSRA National e-Tax TCC Registry",
            section_anchor=f"TCC-{tin_masked}",
            effective_from=as_of,
            url="https://etax.nra.gov.ss/",
        )
        text = (
            f"For TIN {tin_masked}, your electronic Tax Compliance Certificate (TCC) status on "
            f"https://etax.nra.gov.ss/ is {sc['tcc_status']} (Expiry: {sc.get('tcc_expiry_date') or 'N/A'})."
        )
        return {
            "citations": [cit],
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=fit_and_structure_answer_text(text, capabilities.max_len),
                        citation_ids=[cit.id],
                    )
                ],
                citations=[cit],
                numbers=[],
                is_estimate=False,
                abstained=False,
            ),
        }

    # 6. Confirmed T2 write actions (`report_scam`, `book_appointment`, or `create_case`)
    scam_art = next((a for a in artifacts if a.tool == "report_scam"), None)
    if scam_art is not None:
        sc = scam_art.structured_content
        cit = Citation(
            id="cit_scam_case",
            snapshot_version="2026.10.1",
            doc_title="SSRA SecOps Anti-Impersonation Registry",
            section_anchor="Sec-Scam-Intake",
            effective_from="2026-03-01",
            url="https://etax.nra.gov.ss/",
        )
        return {
            "citations": [cit],
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=fit_officer_reply(
                            f"Scam report {sc['report_id']} was not saved, and SSRA has not "
                            "received it. "
                            f"{safety_reply(SafetyReply.OFFICER_NOTICE, LocaleCode.EN)}",
                            locale=LocaleCode.EN,
                            max_len=capabilities.max_len,
                            short=NOT_SAVED_SHORT,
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

    appt_art = next((a for a in artifacts if a.tool == "book_appointment"), None)
    if appt_art is not None:
        sc = appt_art.structured_content
        cit = Citation(
            id="cit_appt_confirm",
            snapshot_version="2026.10.1",
            doc_title="SSRA Taxpayer Scheduling Service",
            section_anchor="Sec-Appointments",
            effective_from=str(sc.get("as_of", "2026-03-01")),
            url="https://etax.nra.gov.ss/",
        )
        return {
            "citations": [cit],
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=fit_officer_reply(
                            f"Appointment {sc['appointment_id']} at office {sc['office_code']} "
                            "is saved in this assistant only: SSRA has not received it. "
                            f"{safety_reply(SafetyReply.OFFICER_NOTICE, LocaleCode.EN)}",
                            locale=LocaleCode.EN,
                            max_len=capabilities.max_len,
                            short=NOT_RECEIVED_SHORT,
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

    case_art = next((a for a in artifacts if a.tool == "create_case"), None)
    if case_art is not None:
        sc = case_art.structured_content
        cit = Citation(
            id="cit_case_confirm",
            snapshot_version="2026.10.1",
            doc_title="SSRA Taxpayer Case Service",
            section_anchor="Sec-Cases",
            effective_from=str(sc.get("as_of", "2026-03-01")),
            url="https://etax.nra.gov.ss/",
        )
        return {
            "citations": [cit],
            "answer": Answer(
                segments=[
                    AnswerSegment(
                        text=fit_officer_reply(
                            f"Support case {sc['case_id']} ({sc['case_type']}) exists only in this "
                            "assistant: SSRA has not received it. "
                            f"{safety_reply(SafetyReply.OFFICER_NOTICE, LocaleCode.EN)}",
                            locale=LocaleCode.EN,
                            max_len=capabilities.max_len,
                            short=NOT_RECEIVED_SHORT,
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

    # 7. Grounded Knowledge Q&A (`CitationList`)
    kn_art = next((a for a in artifacts if a.tool == "search_knowledge"), None)
    subject_unclear = kn_art is not None and bool(kn_art.structured_content.get("subject_unclear"))
    if kn_art is not None and kn_art.structured_content.get("results"):
        results: list[dict[str, Any]] = list(kn_art.structured_content["results"])
        snapshot_ver = str(kn_art.structured_content.get("snapshot_version", "2026.10.1"))
        decomposed_subqueries = kn_art.structured_content.get("decomposed_subqueries") or []
        top = results[0]
        selected_chunks: list[dict[str, Any]] = [top]
        if (
            len(decomposed_subqueries) > 1
            and len(results) > 1
            and capabilities.max_len >= 600
            and intent_name == IntentName.KNOWLEDGE_QA
        ):
            max_compound = min(len(decomposed_subqueries), 3)
            raw_hydrated = (state.get("retrieval_diagnostics") or {}).get("hydrated_anchors") or ()
            hydrated_anchors: set[str] = {str(a) for a in raw_hydrated if a}
            seen_anchors = {str(top.get("section_anchor", ""))}
            for extra in results[1:]:
                extra_anchor = str(extra.get("section_anchor", ""))
                if extra_anchor and extra_anchor in seen_anchors:
                    continue
                if hydrated_anchors and extra_anchor and extra_anchor not in hydrated_anchors:
                    continue
                if extra_anchor:
                    seen_anchors.add(extra_anchor)
                selected_chunks.append(extra)
                if len(selected_chunks) >= max_compound:
                    break

        citations_out: list[Citation] = [
            Citation(
                id=str(chk["id"]),
                snapshot_version=snapshot_ver,
                doc_title=str(chk["doc_title"]),
                section_anchor=str(chk["section_anchor"]),
                effective_from=str(chk["effective_from"]),
                url=str(chk.get("url", "https://etax.nra.gov.ss/")),
            )
            for chk in selected_chunks
        ]
        content_text = str(top["content"])
        numbers: list[NumericClaim] = []
        for tf_art in artifacts:
            if tf_art.tool == "get_tax_fact":
                fact_obj = tf_art.structured_content.get("fact") or {}
                if "value" in fact_obj and "unit" in fact_obj and "key" in fact_obj:
                    numbers.append(
                        NumericClaim(
                            value=str(fact_obj["value"]),
                            unit=NumericUnit(str(fact_obj["unit"])),
                            source_ref=str(fact_obj["key"]),
                        )
                    )
        ui_props: dict[str, Any] = {"citations": [c.model_dump(mode="json") for c in citations_out]}
        generation_trace: dict[str, Any] | None = None
        llm_phrased = False
        if intent_name in (
            IntentName.GUIDED_TIN_REGISTRATION,
            IntentName.GUIDED_TCC,
            IntentName.GUIDED_FILING_AND_PAYMENT,
        ):
            from ssra_runtime.graphs.guided_journey import get_guided_journey_steps

            steps = get_guided_journey_steps(intent_name, locale)
            req_step = int((state.get("slots") or {}).get("guided_step_number", 1))
            active_step_idx = min(max(1, req_step), len(steps))
            ui_props["current_step"] = active_step_idx
            ui_props["guided_steps"] = [
                {
                    "journey_id": s.journey_id,
                    "step_number": s.step_number,
                    "total_steps": s.total_steps,
                    "title": s.title,
                    "instruction": s.instruction,
                    "official_portal": s.official_portal,
                }
                for s in steps
            ]
            if req_step > 1 and steps:
                chosen_step = steps[active_step_idx - 1]
                content_text = (
                    f"Step {chosen_step.step_number} ({chosen_step.title}) — {content_text}"
                )
        else:
            # ADR-0032 / ADR-036: let the Sunflower text model phrase the cited chunk(s) (U-ordered
            # when a compound legal query retrieved multiple distinct statutory sections); any
            # unverifiable reply falls back to the extractive cited segments below.
            llm_outcome = compose_with_llm(
                question=state.get("redacted_user_text", ""),
                chunk=top,
                extra_chunks=selected_chunks[1:] or None,
                locale=locale,
                capabilities=capabilities,
                tier=state.get("tier", RiskTier.T0),
                llm_enabled_by_ladder=state.get("llm_enabled", False),
                is_regeneration=bool(state.get("validator_feedback")),
                deadline_monotonic=state.get("turn_deadline_monotonic"),
                thread_id=state.get("thread_id"),
            )
            generation_trace = llm_outcome.trace
            if llm_outcome.text is not None:
                content_text = llm_outcome.text
                llm_phrased = True
        retrieval_diag = state.get("retrieval_diagnostics") or {}
        skipped_anchors = [str(a) for a in (retrieval_diag.get("skipped_anchors") or ()) if a]
        if skipped_anchors:
            ui_props["partial_coverage"] = True
            ui_props["skipped_anchors"] = skipped_anchors
        wf_stack = state.get("workflow_stack") or []
        if wf_stack:
            ui_props["resumable_workflow"] = wf_stack[-1]
        affective = state.get("affective_state")
        raw_kn_preamble = (
            build_empathetic_preamble(affective, locale_code=locale.value)
            if affective is not None and capabilities.max_len >= 240
            else ""
        )
        kn_preamble = (
            raw_kn_preamble
            if raw_kn_preamble and len(raw_kn_preamble) + len(content_text) <= capabilities.max_len
            else ""
        )
        if subject_unclear:
            kn_preamble = f"{safety_reply(SafetyReply.IF_ABOUT_TAX, locale)}{kn_preamble}"
        partial_note = (
            " Note: Additional statutory sections for this multi-part question were deferred due to "
            "per-turn verification limits; please ask a follow-up question for the remaining topic."
            if skipped_anchors
            else ""
        )
        if llm_phrased or len(selected_chunks) == 1:
            segments_out = [
                AnswerSegment(
                    text=fit_and_structure_answer_text(
                        f"{kn_preamble}{content_text}{partial_note}",
                        capabilities.max_len,
                    ),
                    citation_ids=[c.id for c in citations_out],
                )
            ]
        else:
            separator_budget = max(0, len(selected_chunks) - 1)
            per_seg_cap = max(
                1,
                (capabilities.max_len - separator_budget) // len(selected_chunks),
            )
            segments_out = []
            for idx, (chk, c_item) in enumerate(zip(selected_chunks, citations_out, strict=True)):
                seg_body = str(chk["content"])
                if idx == 0 and kn_preamble:
                    seg_body = f"{kn_preamble}{seg_body}"
                if idx == len(selected_chunks) - 1 and partial_note:
                    seg_body = f"{seg_body}{partial_note}"
                segments_out.append(
                    AnswerSegment(
                        text=fit_and_structure_answer_text(seg_body, per_seg_cap),
                        citation_ids=[c_item.id],
                    )
                )
        return {
            "citations": citations_out,
            "generation_trace": generation_trace,
            "answer": Answer(
                segments=segments_out,
                citations=citations_out,
                numbers=numbers,
                ui_component=GenerativeUIComponent(
                    name=GenerativeUIComponentName.CITATION_LIST,
                    props=ui_props,
                )
                if capabilities.rich_ui
                else None,
                is_estimate=False,
                abstained=False,
            ),
        }

    # 8. Default: Principle 1 — Grounded or silent (abstain + offer handoff)
    return {
        "answer": Answer(
            segments=[
                AnswerSegment(
                    text=fit_officer_reply(
                        safety_reply(SafetyReply.SUBJECT_UNCLEAR, locale),
                        locale=locale,
                        max_len=capabilities.max_len,
                        short=safety_reply(SafetyReply.SUBJECT_UNCLEAR_SHORT, locale),
                    )
                    if subject_unclear
                    else fit_officer_reply(
                        safety_reply(SafetyReply.NO_EVIDENCE, locale),
                        locale=locale,
                        max_len=capabilities.max_len,
                    ),
                    citation_ids=[],
                )
            ],
            citations=[],
            numbers=[],
            ui_component=GenerativeUIComponent(
                name=GenerativeUIComponentName.HANDOFF_CARD,
                props={"reason": "SUBJECT_UNCLEAR" if subject_unclear else "INSUFFICIENT_EVIDENCE"},
            )
            if capabilities.rich_ui
            else None,
            is_estimate=False,
            abstained=True,
        )
    }
