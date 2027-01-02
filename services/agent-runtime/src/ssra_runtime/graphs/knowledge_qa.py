"""Specialist subgraph: knowledge_qa, calculator, guided_journey, and verify_official (Section 6.1)."""

from __future__ import annotations

from itertools import batched
from typing import Any

from ssra_core import (
    IntentName,
    LocaleCode,
    McpErrorCode,
    SSRAError,
    juba_today,
)

from ssra_runtime.arguments import Argument, from_code, from_person, from_tool
from ssra_runtime.nodes.channel_candidates import UNVERIFIED_ACCOUNT
from ssra_runtime.nodes.planner import (
    ROOM_FOR_SEVERAL,
    call_planned_tool,
    call_planned_tools,
    planned_steps,
)
from ssra_runtime.retrieval import postprocess_retrieved_chunks_with_diagnostics
from ssra_runtime.retrieval.evidence_decisions import evidence_gate
from ssra_runtime.safety_replies import UNVERIFIED_CONTACT
from ssra_runtime.schemas import ToolArtifact
from ssra_runtime.state import ConversationGraphState
from ssra_runtime.tools import GovernedMcpGatewayClient
from ssra_runtime.tools.mcp_client import MAX_TOOL_LIST_ITEMS

# Deterministic mapping from knowledge section_anchor to authoritative TaxFact keys
_ANCHOR_TO_TAX_FACT_KEYS: dict[str, tuple[str, ...]] = {
    "Part-IV-Sec-18-PAYE-Filing": (
        "paye.bracket.1.max_monthly_ssp",
        "paye.bracket.1.rate_percent",
        "paye.bracket.2.max_monthly_ssp",
        "paye.bracket.2.rate_percent",
        "paye.bracket.3.max_monthly_ssp",
        "paye.bracket.3.rate_percent",
        "paye.bracket.4.rate_percent",
        "paye.filing.deadline_day",
    ),
    "Module-2-Slides-1-19-Declaration-And-Filing": ("etax.filing_and_einvoice.fee_ssp",),
    "Slides-1-18-B2B-EInvoice-Generation-And-Validation": ("etax.filing_and_einvoice.fee_ssp",),
    "Sec-4-FAQs-TIN-Validity-Confidentiality-And-Cancellation": (
        "tin.status_change_notification.deadline_days",
    ),
    "Reg-1.21-1.22-1.36-1.40-Penalties-Extensions-And-Installments": (
        "penalty.late_filing_or_payment.rate_percent",
        "filing.extension.max_months",
        "payment.installment.max_months",
        "payment.installment.min_downpayment_percent",
    ),
    "Chapter-XI-PIT-Exemptions-And-8-Percent-NSIF-Deduction": (
        "pit.nsif_pension_deduction.rate_percent",
    ),
    "Chapter-XII-Sec-74-84-Depreciation-And-Quarterly-Advance-Tax": (
        "bpt.depreciation.cat1_buildings.rate_percent",
        "bpt.depreciation.cat2_vehicles_computers.rate_percent",
        "bpt.depreciation.cat3_other_property.rate_percent",
    ),
    "Chapter-XII-Sec-66-69-Business-Profit-Tax": (
        "bpt.standard.rate_percent",
        "bpt.imported_goods_advance.rate_percent",
        "bpt.rental_investment.rate_percent",
        "fiscal.year.start_month",
    ),
    "Chapter-XIV-Sec-92-Withholding-Tax": (
        "wht.goods_and_services.rate_percent",
        "wht.rent.rate_percent",
        "wht.technical_fees.rate_percent",
        "wht.government_contractors_resident.rate_percent",
        "wht.government_contractors_non_resident.rate_percent",
        "wht.mobile_money_commissions.rate_percent",
        "wht.end_of_service_benefits.rate_percent",
    ),
    "Chapter-XV-Excise-Tax-Schedule": (
        "excise.mineral_water_2201.rate_percent",
        "excise.beer_2203.rate_percent",
        "excise.wine_fermented_2204_2206.rate_percent",
        "excise.spirits_2207_2208.rate_percent",
        "excise.tobacco_2402_2404.rate_percent",
        "excise.perfumes_cosmetics_3303_3307.rate_percent",
        "excise.buses_8702.rate_percent",
        "excise.passenger_cars_8703.rate_percent",
        "excise.goods_vehicles_8704.rate_percent",
        "excise.vehicle_bodies_8707.rate_percent",
        "excise.motorcycles_8711.rate_percent",
        "gaming.excise.rate_percent",
        "gaming.gross_gaming_tax.rate_percent",
        "gaming.platform_royalty.rate_percent",
        "paye.filing.deadline_day",
    ),
    "Part-V-Sec-12-Customs-Valuation-FX": (
        "customs.passenger_baggage_exemption.max_usd",
        "customs.meat_ch02.rate_percent",
        "customs.fish_ch03.rate_percent",
        "customs.beverages_ch22.rate_percent",
        "customs.tobacco_ch24.rate_percent",
        "customs.plastics_primary_3901_3908.rate_percent",
        "customs.plastics_articles_3909_3926.rate_percent",
        "customs.leather_ch41_43.rate_percent",
        "customs.banknotes_over_10k_usd_ch49.rate_percent",
        "customs.banknotes_threshold_ch49.max_usd",
        "customs.precious_metals_ch71.rate_percent",
        "customs.exports_ch99.rate_percent",
        "customs.re_export_strategic_ch100.rate_percent",
        "customs.iron_steel_raw_ch101.rate_percent",
        "customs.medical_optical_ch102.rate_percent",
    ),
}

# Fixed retrieval query for each guided journey: English, then the Arabic addition.
_GUIDED_QUERIES: dict[IntentName, tuple[str, str]] = {
    IntentName.GUIDED_TIN_REGISTRATION: ("TIN registration e-Tax", "تسجيل الرقم الضريبي"),
    IntentName.GUIDED_TCC: ("Tax Compliance Certificate TCC", "شهادة الامتثال الضريبي"),
    IntentName.GUIDED_FILING_AND_PAYMENT: (
        "how to file and pay tax return e-Tax",
        "تقديم الإقرار ودفع الضريبة",
    ),
}
# What each guide is about. A question that names another topic as well is about that topic.
_GUIDE_TOPICS: dict[IntentName, str] = {
    IntentName.GUIDED_TIN_REGISTRATION: "ssra:tin-registration",
    IntentName.GUIDED_TCC: "ssra:tax-compliance-certificate",
}
_SEARCH = "knowledge.search_knowledge"
_ACCESS_ERROR_CODES = frozenset({McpErrorCode.NOT_AUTHORIZED, McpErrorCode.STEP_UP_REQUIRED})


def execute_knowledge_qa_subgraph(
    state: ConversationGraphState,
    gateway: GovernedMcpGatewayClient,
) -> dict[str, Any]:
    """Run the public T0 tools. When one refuses or is switched off, abstain and offer an officer."""
    try:
        return _run_public_tools(state, gateway)
    except SSRAError as exc:
        if exc.code in _ACCESS_ERROR_CODES:
            raise
        return {"artifacts": list(state.get("artifacts", []))}


def _contact(candidate: str) -> Argument:
    """Return a contact to check. Fixed code puts a name there for one that the person only describes."""
    is_ours = candidate in {UNVERIFIED_CONTACT, UNVERIFIED_ACCOUNT}
    return from_code(candidate) if is_ours else from_person(candidate)


def _calculator_arguments(tool: str, slots: dict[str, Any]) -> dict[str, Argument]:
    match tool:
        case "tax-facts.calculate_paye_estimate":
            return {"gross_monthly_ssp": from_person(str(slots["amount_ssp"]))}
        case "tax-facts.calculate_withholding_estimate":
            # In a request for both, `amount_ssp` is the salary.
            amount = slots["wht_amount_ssp" if slots.get("compound_wht") else "amount_ssp"]
            category = slots.get("wht_category")
            return {
                "gross_amount_ssp": from_person(str(amount)),
                "category": (
                    from_code("goods_and_services")
                    if category is None
                    else from_person(str(category))
                ),
            }
        case "customs.estimate_duties":
            return {
                "hs_code": from_person(str(slots["hs_code"])),
                "cif_value_usd": from_person(str(slots["cif_value_usd"])),
            }
        case _:
            return {"hs_code": from_person(str(slots["hs_code"]))}


def _run_public_tools(
    state: ConversationGraphState,
    gateway: GovernedMcpGatewayClient,
) -> dict[str, Any]:
    """Execute public T0 knowledge search, calculators, and official-channel verification tools."""
    intent = state.get("intent")
    intent_name = intent.intent if intent else IntentName.KNOWLEDGE_QA
    slots = state.get("slots", {})
    locale = state.get("locale", LocaleCode.EN)
    artifacts: list[ToolArtifact] = list(state.get("artifacts", []))

    if intent_name == IntentName.OUT_OF_SCOPE or slots.get("amount_needed"):
        return {"artifacts": artifacts}

    if intent_name == IntentName.VERIFY_OFFICIAL_CHANNEL:
        if slots.get("verification_mode") == "sender":
            tool, argument = "official-channels.verify_sender", "sender_id_or_url"
        else:
            tool, argument = "official-channels.verify_payment_account", "account_or_portal"
        checks = [
            call_planned_tool(state, gateway, tool, {argument: _contact(candidate)})
            for candidate in state.get("channel_candidates") or [str(slots["candidate_channel"])]
        ]
        # The answer reports the first check, so one unofficial item outweighs any official ones.
        checks.sort(key=lambda art: art.structured_content["status"] == "OFFICIAL_VERIFIED")
        return {"artifacts": [*artifacts, *checks]}

    tools = [step.tool for step in planned_steps(state)]
    if tools and _SEARCH not in tools:
        calls = {tool: _calculator_arguments(tool, slots) for tool in tools}
        return {"artifacts": [*artifacts, *call_planned_tools(state, gateway, calls)]}

    # Default: search published knowledge corpus using canonical English-Router query when available
    router_env = state.get("english_router_envelope")
    raw_query = (state.get("redacted_user_text") or state.get("raw_user_text", "")).strip()
    query = (router_env.canonical_en_query.strip() if router_env is not None else "") or raw_query
    # The router also has words for an empty message, and nobody said those.
    asked = from_person(query[:500]) if raw_query else from_code("SSRA eTax")
    as_of_today = juba_today()

    def search(text: Argument) -> ToolArtifact:
        return call_planned_tool(
            state,
            gateway,
            _SEARCH,
            {
                "query": text,
                "language": from_code(locale.value),
                "top_k": from_code(5),
                "as_of": from_code(as_of_today.isoformat()),
                "subject_is_known": from_code(
                    bool(guided_query) or state.get("tax_subject_known", False)
                ),
            },
        )

    # The Arabic chunks match only on Arabic words, so the English query alone finds another
    # language's translation.
    guided_queries = _GUIDED_QUERIES.get(intent_name, ())
    guided_query = " ".join(guided_queries if locale == LocaleCode.AR else guided_queries[:1])
    if guided_query and slots.get("guided_step_number"):
        # "Next step" says nothing to search for.
        asked = from_code(guided_query)
    kn_art = search(asked)
    linked_topics = kn_art.structured_content.get("linked_topics", [])
    if (
        guided_query
        and asked.value != guided_query
        and {_GUIDE_TOPICS.get(intent_name)}.issuperset(linked_topics)
    ):
        asked = from_code(guided_query)
        kn_art = search(asked)

    # 5-stage December 2026 post-retrieval defense & CRAG gate:
    # Metadata/Snapshot/Approval ACL -> Indirect Injection Quarantine -> Conflict Quarantine -> Rerank -> CRAG
    snapshot_version = str(kn_art.structured_content.get("snapshot_version", "2026.10.1"))
    raw_results = list(kn_art.structured_content.get("results", []))
    post_res = postprocess_retrieved_chunks_with_diagnostics(
        raw_results,
        query=asked.value,
        locale=locale.value,
        snapshot_version=snapshot_version,
        as_of=as_of_today,
        audience="PUBLIC",
        top_k=3,
        enforce_crag_abstention=True,
        judge=evidence_gate(locale=locale.value, is_anonymous=state.get("is_anonymous", False)),
    )

    sanitized_sc = dict(kn_art.structured_content)
    sanitized_sc["results"] = post_res.chunks
    sanitized_sc["retrieval_grade"] = post_res.retrieval_grade
    sanitized_sc["abstention_recommended"] = post_res.abstain_recommended
    sanitized_sc["top_relevance_score"] = post_res.top_relevance_score
    sanitized_sc["score_margin"] = post_res.score_margin
    sanitized_sc["calibrated_confidence"] = post_res.calibrated_confidence
    sanitized_sc["cross_query_consistent"] = post_res.cross_query_consistent
    sanitized_kn_art = kn_art.model_copy(update={"structured_content": sanitized_sc})
    artifacts.append(sanitized_kn_art)

    safety_flags = list(state.get("safety_flags", []))
    if post_res.quarantined_injection_ids:
        safety_flags.append("RAG_INDIRECT_INJECTION_QUARANTINED")
    if post_res.quarantined_conflict_anchors:
        safety_flags.append("RAG_CONFLICTING_STATUTE_QUARANTINED")

    retrieval_diagnostics: dict[str, Any] = {
        "snapshot_version": snapshot_version,
        "as_of": as_of_today.isoformat(),
        "retrieval_grade": post_res.retrieval_grade,
        "top_relevance_score": post_res.top_relevance_score,
        "score_margin": post_res.score_margin,
        "calibrated_confidence": post_res.calibrated_confidence,
        "cross_query_consistent": post_res.cross_query_consistent,
        "lexical_alpha": kn_art.structured_content.get("lexical_alpha"),
        "decomposed_subqueries": list(kn_art.structured_content.get("decomposed_subqueries", [])),
        "cross_ref_anchors": list(kn_art.structured_content.get("cross_ref_anchors", [])),
        "abstain_recommended": post_res.abstain_recommended,
        "filtered_out_count": post_res.filtered_out_count,
        "quarantined_injection_count": len(post_res.quarantined_injection_ids),
        "quarantined_conflict_anchors": list(post_res.quarantined_conflict_anchors),
        "result_count": len(post_res.chunks),
        "linked_topics": list(kn_art.structured_content.get("linked_topics", [])),
        "unsourced_topic": bool(kn_art.structured_content.get("unsourced_topic", False)),
        "subject_unclear": bool(kn_art.structured_content.get("subject_unclear", False)),
        "evidence_decision": post_res.evidence_decision,
    }

    top_results = post_res.chunks
    if top_results:
        decomposed = kn_art.structured_content.get("decomposed_subqueries") or []
        capabilities = state.get("capabilities")
        max_len = capabilities.max_len if capabilities is not None else 4000
        allow_multi_anchor = (
            len(decomposed) > 1
            and max_len >= ROOM_FOR_SEVERAL
            and intent_name == IntentName.KNOWLEDGE_QA
        )
        anchor_limit = min(len(decomposed), 3) if allow_multi_anchor else 1
        sections = dict.fromkeys(
            str(chunk["section_anchor"]) for chunk in top_results if chunk.get("section_anchor")
        )
        hydrated_anchors = list(sections)[:anchor_limit]
        fact_keys = dict.fromkeys(
            key for anchor in hydrated_anchors for key in _ANCHOR_TO_TAX_FACT_KEYS.get(anchor, ())
        )
        # A longer result would lose the facts after this length.
        for keys in batched(fact_keys, MAX_TOOL_LIST_ITEMS):
            artifacts.append(
                call_planned_tool(
                    state,
                    gateway,
                    "tax-facts.list_tax_facts",
                    # The sections that the search found choose the keys.
                    {"keys": from_tool(_SEARCH, list(keys))},
                )
            )
        retrieval_diagnostics["hydrated_anchors"] = hydrated_anchors

    return {
        "artifacts": artifacts,
        "safety_flags": sorted(set(safety_flags)),
        "retrieval_diagnostics": retrieval_diagnostics,
        "knowledge_snapshot_version": snapshot_version,
        "knowledge_snapshot_checksum": kn_art.structured_content.get("snapshot_checksum") or None,
    }
