"""Unit and regression tests for Phase 3 semantic 16-d vectors, calibrated judge metrics, PII/numeric guards, and retrieval."""

from __future__ import annotations

import math
from typing import Any

import pytest
from ssra_core import (
    Answer,
    AnswerSegment,
    AuthLevel,
    Citation,
    LocaleCode,
    NumericClaim,
    NumericUnit,
    RiskTier,
)
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.eval_calibration import (
    cohens_kappa,
    evaluate_judge_calibration,
    position_flip_consistency,
)
from ssra_runtime.guardrails import (
    validate_numeric_provenance,
    verify_no_cross_subject_or_unmasked_pii,
)
from ssra_runtime.memory import (
    EMBEDDING_SCHEMA_VERSION,
    QDRANT_EPISODIC_COLLECTION,
    deterministic_16d_vector,
)
from ssra_runtime.nodes.language_state import build_english_router_envelope
from ssra_runtime.nodes.understand import (
    classify_intent_deterministic,
    collapse_spaced_tax_acronyms,
)
from ssra_runtime.retrieval.hybrid import postprocess_retrieved_chunks_with_diagnostics
from ssra_runtime.retrieval.rerank import rerank_chunks
from ssra_runtime.streaming.agui import scrub_agui_stream_dlp, stream_agui_events
from ssra_testing import make_conversation_event


def test_semantic_16d_vector_similarity_and_edge_cases() -> None:
    def _cos(a: list[float], b: list[float]) -> float:
        return sum(x * y for x, y in zip(a, b, strict=True))

    v1 = deterministic_16d_vector("Checked monthly PAYE income tax estimate for employee")
    v2 = deterministic_16d_vector("Employee monthly PAYE income tax estimate checked")
    v_tin = deterministic_16d_vector("Registered TIN on SSRA eTax portal in Juba")
    v_typo = deterministic_16d_vector("Regitered TIN on SSRA eTax portl in Juba")
    v_ar_1 = deterministic_16d_vector("التسجيل للحصول على الرقم الضريبي في جنوب السودان")
    v_ar_2 = deterministic_16d_vector("خطوات التسجيل على الرقم الضريبي في جنوب السودان")
    v_unrel = deterministic_16d_vector("Booked customs appointment at Nimule border office")
    v_empty = deterministic_16d_vector("   ")
    v_one = deterministic_16d_vector("x")
    v_punct = deterministic_16d_vector("!!!")

    for vec in (v1, v_empty, v_one, v_punct):
        assert len(vec) == 16
        assert math.isclose(math.sqrt(sum(x * x for x in vec)), 1.0, rel_tol=1e-4)
    assert QDRANT_EPISODIC_COLLECTION == "ssra_episodic_memory_v2"
    assert EMBEDDING_SCHEMA_VERSION == "semantic-16d-v2"
    assert _cos(v1, v2) >= 0.75
    assert _cos(v_tin, v_typo) >= 0.70
    assert _cos(v_ar_1, v_ar_2) >= 0.75
    assert _cos(v1, v_unrel) < 0.35


def test_eval_calibration_kappa_and_position_flip_all_branches() -> None:
    human = ["PASS", "FAIL", "PASS", "FAIL"] * 40
    judge = list(human)
    judge[0] = "FAIL"
    res = evaluate_judge_calibration(
        human_labels=human,
        judge_labels=judge,
        forward_winners=["A", "B", "TIE", "A"] * 10,
        swapped_winners=["B", "A", "TIE", "B"] * 10,
        min_samples=150,
    )
    assert res.gate_approved is True
    assert res.cohens_kappa >= 0.95
    assert res.position_flip_consistency == 1.0

    h149 = ["PASS", "FAIL"] * 74 + ["PASS"]
    h150 = ["PASS", "FAIL"] * 75
    valid_fwd = ["A", "B", "TIE"] * 10
    valid_swp = ["B", "A", "TIE"] * 10
    assert (
        evaluate_judge_calibration(
            human_labels=h149,
            judge_labels=h149,
            forward_winners=valid_fwd,
            swapped_winners=valid_swp,
        ).gate_approved
        is False
    )
    assert (
        evaluate_judge_calibration(
            human_labels=h150,
            judge_labels=h150,
            forward_winners=valid_fwd,
            swapped_winners=valid_swp,
        ).gate_approved
        is True
    )
    omitted_pos = evaluate_judge_calibration(human_labels=h150, judge_labels=h150)
    assert omitted_pos.meets_kappa_gate is True
    assert omitted_pos.meets_position_gate is False
    assert omitted_pos.position_flip_consistency is None
    assert omitted_pos.gate_approved is False

    h160 = ["PASS"] * 80 + ["FAIL"] * 80
    j160 = ["PASS"] * 70 + ["FAIL"] * 10 + ["FAIL"] * 70 + ["PASS"] * 10
    c75 = evaluate_judge_calibration(
        human_labels=h160, judge_labels=j160, forward_winners=valid_fwd, swapped_winners=valid_swp
    )
    assert c75.cohens_kappa == 0.75
    assert c75.meets_kappa_gate is True
    assert c75.gate_approved is True

    h_below = ["PASS"] * 79 + ["FAIL"] * 81
    j_below = ["PASS"] * 69 + ["FAIL"] * 10 + ["FAIL"] * 71 + ["PASS"] * 10
    c_below = evaluate_judge_calibration(
        human_labels=h_below,
        judge_labels=j_below,
        forward_winners=valid_fwd,
        swapped_winners=valid_swp,
    )
    assert c_below.cohens_kappa == 0.75
    assert c_below.meets_kappa_gate is False
    assert c_below.gate_approved is False

    pos_below = evaluate_judge_calibration(
        human_labels=h150,
        judge_labels=h150,
        forward_winners=["A"] * 1019,
        swapped_winners=["B"] * 968 + ["A"] * 51,
    )
    assert pos_below.position_flip_consistency == 0.95
    assert pos_below.meets_position_gate is False
    assert pos_below.gate_approved is False

    pos_exact = evaluate_judge_calibration(
        human_labels=h150,
        judge_labels=h150,
        forward_winners=["A"] * 40,
        swapped_winners=["B"] * 38 + ["A"] * 2,
    )
    assert pos_exact.position_flip_consistency == 0.95
    assert pos_exact.meets_position_gate is True
    assert pos_exact.gate_approved is True

    too_few_pairs = evaluate_judge_calibration(
        human_labels=human,
        judge_labels=judge,
        forward_winners=["A"],
        swapped_winners=["B"],
        min_samples=150,
    )
    assert too_few_pairs.meets_position_gate is False
    assert too_few_pairs.gate_approved is False

    cal_biased = evaluate_judge_calibration(
        human_labels=human,
        judge_labels=judge,
        forward_winners=["A", "B"] * 20,
        swapped_winners=["A", "A"] * 20,
        min_samples=150,
    )
    assert cal_biased.meets_kappa_gate is True
    assert cal_biased.meets_position_gate is False
    assert cal_biased.gate_approved is False

    assert cohens_kappa(["PASS"] * 10, ["PASS"] * 10) == 0.0
    assert cohens_kappa(["PASS"] * 90 + ["FAIL"] * 10, ["PASS"] * 100) == 0.0
    assert cohens_kappa(["PASS", "FAIL"] * 20, ["FAIL", "PASS"] * 20) == -1.0
    assert position_flip_consistency(["a", " B ", "tie"], ["B", "a", "TIE"]) == 1.0
    assert position_flip_consistency(["A", "B"], ["A", "B"]) == 0.0

    with pytest.raises(ValueError):
        cohens_kappa([], [])
    with pytest.raises(ValueError):
        position_flip_consistency([], [])
    with pytest.raises(ValueError):
        position_flip_consistency(["A"], ["INVALID"])
    with pytest.raises(ValueError):
        evaluate_judge_calibration(
            human_labels=["PASS", "FAIL"],
            judge_labels=["PASS", "FAIL"],
            forward_winners=["A"],
            swapped_winners=None,
        )


def test_pii_currency_exemption_and_numeric_provenance_oq_guards() -> None:
    blocked_cases: list[tuple[str, tuple[str, ...] | None]] = [
        ("TIN 1002001234 SSP", ("1002001234",)),
        ("TIN: 1002001234 SSP", ("1002001234",)),
        ("TIN:1002001234 SSP", ("1002001234",)),
        ("TIN-1002001234 SSP", ("1002001234",)),
        ("TIN  1002001234 SSP", ("1002001234",)),
        ("TIN#1002001234 SSP", ("1002001234",)),
        ("TIN is 1002001234 SSP", ("1002001234",)),
        ("NRA-1002001234 SSP", ("1002001234",)),
        ("Namba 1002001234 SSP", ("1002001234",)),
        ("الرقم الضريبي ١٠٠٢٠٠١٢٣٤ SSP", ("1002001234",)),
        ("+211 912345678 SSP", ("912345678",)),
        ("1002001234 SSP", None),
        ("1002001234 SSP", ("50000",)),
        ("١٠٠٢٠٠١٢٣٤ SSP", None),
        ("USD 1002001234", ("1002001234",)),
    ]
    for txt, allow in blocked_cases:
        assert (
            verify_no_cross_subject_or_unmasked_pii(txt, allowed_currency_values=allow).passed
            is False
        ), f"Expected PII block for {txt!r} with allow={allow!r}"

    for ok_txt, ok_allow in (
        ("Estimated 157500000 SSP", ("", "NaN", "bad-num", "157500000")),
        ("Estimated 157500000.00 SSP", ("157500000",)),
        ("Estimated 157500000.50 SSP", ("157500000.50",)),
        ("Estimated 157,500,000 SSP", None),
    ):
        assert (
            verify_no_cross_subject_or_unmasked_pii(ok_txt, allowed_currency_values=ok_allow).passed
            is True
        )

    cit = Citation(
        id="c1",
        snapshot_version="2026.10.1",
        doc_title="SSRA Directive",
        section_anchor="Sec-1-Cash-Free-Collection",
        effective_from="2026-03-01",
    )
    ans_ok = Answer(
        segments=[AnswerSegment(text="Pending MNO confirmation OQ-007.", citation_ids=["c1"])],
        citations=[cit],
        numbers=[],
        abstained=False,
    )
    assert validate_numeric_provenance(ans_ok, tool_artifacts=[{}]).passed is True

    for bad_oq in (
        "Pay OQ-500,000 SSP now.",
        "Rate is OQ-025% today.",
        "Rate is OQ-025 % today.",
        "Pay OQ-500 SSP now.",
    ):
        ans_bad = Answer(
            segments=[AnswerSegment(text=bad_oq, citation_ids=["c1"])],
            citations=[cit],
            numbers=[NumericClaim(value="0", unit=NumericUnit.SSP, source_ref="x")],
            abstained=False,
        )
        assert validate_numeric_provenance(ans_bad, tool_artifacts=[{"v": "0"}]).passed is False

    assert (
        scrub_agui_stream_dlp("Estimated 157500000 SSP", allowed_currency_values=("157500000",))
        == "Estimated 157500000 SSP"
    )
    assert (
        scrub_agui_stream_dlp("TIN: 1002001234 SSP", allowed_currency_values=("1002001234",))
        == "TIN: [REDACTED_TIN] SSP"
    )
    assert scrub_agui_stream_dlp("Estimated 157500000 SSP") == "Estimated [REDACTED_TIN] SSP"


def test_phase3_runtime_retrieval_and_acronym_regressions() -> None:
    rt = SSRAConversationRuntime()
    t_cust = rt.run_turn(
        make_conversation_event(
            "In 2026, estimate customs duty for HS 8703.23 with CIF 35,000 USD",
            thread_id="thr_unit_cif35k",
        )
    )
    assert t_cust.answer.abstained is False
    assert any(n.value == "157500000" for n in t_cust.answer.numbers)

    import asyncio

    async def _collect_sse() -> str:
        return "".join([ev async for ev in stream_agui_events(t_cust)])

    sse_payload = asyncio.run(_collect_sse())
    assert "157500000 SSP" in sse_payload
    assert "[REDACTED_TIN]" not in sse_payload

    t_sender = rt.run_turn(
        make_conversation_event(
            "Verify sender ID SSRA for official tax portal notifications",
            thread_id="thr_unit_verify_sender",
        )
    )
    assert t_sender.answer.abstained is False
    assert any(a.tool == "verify_sender" for a in t_sender.artifacts)

    t_pga_cust = rt.run_turn(
        make_conversation_event(
            "Hal hisab ta gamarik bikun ala qima ta CIF fi Nimule?",
            locale=LocaleCode.PGA,
            thread_id="thr_unit_pga_hisab",
        )
    )
    assert t_pga_cust.tier == RiskTier.T0 and t_pga_cust.answer.abstained is False
    assert (
        "check my tax balance"
        not in build_english_router_envelope(
            "Kif hisab ta dariba ta BPT?", source_locale=LocaleCode.PGA
        ).canonical_en_query
    )
    for personal_q in ("Hisab bita\u2019i", "Kif hisab ta dariba bitai?"):
        env_bal = build_english_router_envelope(personal_q, source_locale=LocaleCode.PGA)
        assert "check my tax balance" in env_bal.canonical_en_query
        assert (
            classify_intent_deterministic(env_bal.canonical_en_query, LocaleCode.PGA).intent.value
            == "get_balance"
        )

    t_compound = rt.run_turn(
        make_conversation_event(
            "What are South Sudan excise tax rates under Chapter XV and what are customs valuation CIF rules and BPT rates?",
            thread_id="thr_unit_compound_over16",
        )
    )
    assert t_compound.answer.abstained is False
    assert t_compound.answer.ui_component is not None
    assert t_compound.answer.ui_component.props.get("partial_coverage") is True
    assert "deferred due to per-turn verification limits" in " ".join(
        s.text for s in t_compound.answer.segments
    )

    assert collapse_spaced_tax_acronyms("miss penny at in") == "miss penny at in"
    assert (
        collapse_spaced_tax_acronyms("Report a scam at https://s.s.p.example/pay")
        == "Report a scam at https://s.s.p.example/pay"
    )
    assert (
        classify_intent_deterministic(
            collapse_spaced_tax_acronyms("Report a scam at https://s.s.p.example/pay"),
            LocaleCode.EN,
        ).slots.get("suspected_identifier")
        == "https://s.s.p.example/pay"
    )
    t_scam_url = rt.run_turn(
        make_conversation_event(
            "Report a scam at https://s.s.p.example/pay",
            thread_id="thr_unit_scam_url_preserve",
        ),
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref="sub_taxpayer_amina_01",
    )
    assert t_scam_url.pending_confirmation is not None
    assert (
        t_scam_url.pending_confirmation.arguments.get("suspected_identifier")
        == "https://s.s.p.example/pay"
    )
    t_asr_paye = rt.run_turn(
        make_conversation_event(
            "CALCULATE MONTHLY P A Y E ON 250,000 SSP!!",
            thread_id="thr_unit_spaced_paye",
        )
    )
    assert any(n.value == "25000" for n in t_asr_paye.answer.numbers)

    t_asr_bpt = rt.run_turn(
        make_conversation_event(
            "What is the B P T rate in South Sudan?",
            thread_id="thr_unit_spaced_bpt",
        )
    )
    assert t_asr_bpt.answer.abstained is False
    assert any(
        c.section_anchor == "Chapter-XII-Sec-66-69-Business-Profit-Tax" for c in t_asr_bpt.citations
    )

    crag = postprocess_retrieved_chunks_with_diagnostics(
        [
            {
                "id": "c_bad",
                "doc_title": "Unrelated",
                "section_anchor": "X",
                "content": "banana mango papaya",
                "language": "en",
                "audience": "PUBLIC",
                "approval_state": "PUBLISHED",
                "snapshot_version": "2026.10.1",
                "effective_from": "2024-01-01",
                "rrf_score": 0.25,
                "retrieval_score": 0.0,
            }
        ],
        query="PAYE monthly tax brackets",
        locale="en",
        top_k=3,
        enforce_crag_abstention=True,
    )
    assert crag.abstain_recommended is True and crag.retrieval_grade == "INCORRECT"

    ranked = rerank_chunks(
        [
            {
                "id": "chk_a",
                "doc_title": "SSRA Tax Portal",
                "section_anchor": "Part-I-Sec-1-TIN-Registration",
                "content": "SSRA South Sudan tax portal",
                "language": "en",
                "rrf_score": 0.03,
            },
            {
                "id": "chk_b",
                "doc_title": "Tax Compliance Certificate",
                "section_anchor": "Part-III-Sec-4-TCC",
                "content": "Tax Compliance Certificate TCC",
                "language": "en",
                "rrf_score": 0.08,
            },
        ],
        query="SSRA Tax Compliance Certificate",
        locale="en",
        top_k=2,
    )
    assert ranked[0]["id"] == "chk_b"


@pytest.mark.parametrize("top_k", [1, 2, 3])
def test_a_different_section_is_never_chosen_in_a_translation_for_others(top_k: int) -> None:
    """The choice of different sections prefers words that differ, so it can pick the translation."""

    def version(section: str, language: str, content: str, relevance: float) -> dict[str, Any]:
        return {
            "id": f"{section}-{language}",
            "section_anchor": section,
            "language": language,
            "content": content,
            "relevance_score": relevance,
        }

    words = "register tin portal certificate identity number online"
    chunks = [
        version("Sec-TCC", "en", f"{words} compliance", 9.0),
        version("Sec-TIN", "en", f"{words} passport", 5.0),
        version("Sec-TIN", "pga", "register tin portal jinsia nas", 5.0),
    ]
    found = rerank_chunks(chunks, query="register tin portal compliance", locale="en", top_k=top_k)
    ids = [chunk["id"] for chunk in found]
    assert len(set(ids)) == len(ids) == top_k
    assert "Sec-TIN-pga" not in ids or ids.index("Sec-TIN-en") < ids.index("Sec-TIN-pga")
