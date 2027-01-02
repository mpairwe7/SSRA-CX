"""Claim-to-source groundedness, metadata integrity & attribution warrant validator (Principle 1, Section 6.1, 14.2, ClaimRAG-Law arXiv:2605.21071)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any

from ssra_core import Answer, juba_today, tokenize_for_retrieval

_DETERMINISTIC_TOOL_CITATION_IDS: frozenset[str] = frozenset(
    {
        "cit_paye_act",
        "cit_wht_act",
        "cit_customs_act",
        "cit_customs_tariff",
        "cit_ecustoms_declaration",
        "cit_cashfree_2026",
        "cit_etax_ledger",
        "cit_etax_filing",
        "cit_etax_tcc",
        "cit_help_etax",
        "cit_ussd_etax",
        "cit_l5_static_faq",
    }
)


@dataclass(frozen=True)
class GroundingResult:
    passed: bool
    reason: str | None = None


def _parse_iso_date(raw: str) -> date | None:
    try:
        return date.fromisoformat(raw.strip())
    except ValueError:
        return None


_CROSS_LINGUAL_CONCEPTS: tuple[tuple[frozenset[str], frozenset[str]], ...] = (
    (frozenset({"ضريب", "الرقم", "تسجيل", "التعريف"}), frozenset({"tin", "tax", "regist"})),
    (frozenset({"الدخل", "راتب", "شهري", "رواتب"}), frozenset({"paye", "salar", "incom", "month"})),
    (frozenset({"استقطاع", "الخصم", "المنبع"}), frozenset({"withhold", "wht"})),
    (frozenset({"امتثال", "شهاد", "خلو"}), frozenset({"tcc", "complianc", "certif"})),
    (frozenset({"جمارك", "تعرف", "جمرك"}), frozenset({"custom", "tariff", "duti", "duty"})),
    (
        frozenset({"بنك", "نقد", "دفع", "بواب", "الكترون"}),
        frozenset({"bank", "cash", "pay", "etax", "portal", "electron"}),
    ),
    (frozenset({"هيي", "ايراد"}), frozenset({"ssra", "nra", "revenu", "authorit"})),
    (frozenset({"ارباح", "اعمال", "شرك"}), frozenset({"bpt", "profit", "busi"})),
    (frozenset({"مكوس", "اعفاء", "استثن"}), frozenset({"excis", "exempt", "mofp"})),
    (
        frozenset({"اقرار", "موعد", "غرام", "تقديم"}),
        frozenset({"return", "fil", "deadlin", "penalt"}),
    ),
)


def _has_cross_lingual_concept_overlap(seg_tokens: list[str], ev_tokens: set[str]) -> bool:
    seg_set = set(seg_tokens)
    if seg_set & ev_tokens:
        return True
    for ar_terms, en_prefixes in _CROSS_LINGUAL_CONCEPTS:
        seg_ar = any(any(term in tok for term in ar_terms) for tok in seg_set)
        ev_ar = any(any(term in tok for term in ar_terms) for tok in ev_tokens)
        seg_en = any(any(tok.startswith(pfx) for pfx in en_prefixes) for tok in seg_set)
        ev_en = any(any(tok.startswith(pfx) for pfx in en_prefixes) for tok in ev_tokens)
        if (seg_ar and ev_en) or (seg_en and ev_ar):
            return True
    return False


def _has_citation_laundering_mismatch(
    seg_text: str,
    cited_chunks: list[dict[str, Any]],
) -> bool:
    """Detect citation laundering where a knowledge-grounded segment shares near-zero content tokens with its cited chunks."""
    evidence_str = " ".join(
        f"{c.get('doc_title', '')} {c.get('section_anchor', '')} {c.get('content', '')}"
        for c in cited_chunks
    )
    if not evidence_str.strip():
        return False

    seg_tokens = [t for t in tokenize_for_retrieval(seg_text, drop_stopwords=True) if len(t) >= 3]
    ev_tokens = set(tokenize_for_retrieval(evidence_str, drop_stopwords=True))
    if len(seg_tokens) < 4 or not ev_tokens:
        return False

    seg_has_ar = any("\u0600" <= ch <= "\u06ff" for ch in seg_text)
    ev_has_ar = any("\u0600" <= ch <= "\u06ff" for ch in evidence_str)
    if seg_has_ar != ev_has_ar:
        return not _has_cross_lingual_concept_overlap(seg_tokens, ev_tokens)

    ev_stems = {t[:4] for t in ev_tokens if len(t) >= 4}
    supported = sum(1 for t in seg_tokens if t in ev_tokens or (len(t) >= 4 and t[:4] in ev_stems))
    return (supported / len(seg_tokens)) < 0.25


def detect_conflicting_chunks(chunks: list[dict[str, Any]]) -> list[str]:
    """Detect conflicting active statutory chunks sharing the same (section_anchor, language) without supersession."""
    by_anchor_lang: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for chk in chunks:
        if chk.get("effective_to") is not None:
            continue
        key = (str(chk.get("section_anchor", "")), str(chk.get("language", "en")))
        if key[0]:
            by_anchor_lang.setdefault(key, []).append(chk)

    conflicts: list[str] = []
    for (anchor, lang), group in by_anchor_lang.items():
        eff_dates = {str(g.get("effective_from", "")) for g in group}
        contents = {str(g.get("content", "")) for g in group}
        if len(group) > 1 and (len(eff_dates) > 1 or len(contents) > 1):
            conflicts.append(
                f"Conflicting active chunks for section_anchor='{anchor}' (lang='{lang}'): "
                f"effective_from={sorted(eff_dates)}"
            )
    return conflicts


def validate_grounding(
    answer: Answer,
    *,
    tool_artifacts: list[dict[str, Any]] | None = None,
    as_of: date | None = None,
    text_without_source: str | None = None,
) -> GroundingResult:
    """Ensure every non-abstained Answer cites valid, temporally active sources matching turn evidence (ClaimRAG-Law 2026).

    *text_without_source* is the receipt or the warning of this turn. Only an answer with exactly these
    words may cite nothing.
    """
    if answer.abstained:
        return GroundingResult(passed=True)

    if not answer.citations:
        if [segment.text for segment in answer.segments] == [text_without_source]:
            return GroundingResult(passed=True)
        return GroundingResult(
            passed=False,
            reason="Non-abstained answer has zero citations (Principle 1: Grounded or silent)",
        )

    target_date = as_of or juba_today()
    valid_ids: set[str] = set()
    for c in answer.citations:
        if not (c.doc_title and c.section_anchor and c.snapshot_version and c.effective_from):
            continue
        eff_dt = _parse_iso_date(c.effective_from)
        if eff_dt is None or eff_dt > target_date:
            return GroundingResult(
                passed=False,
                reason=f"Citation '{c.id}' has invalid or future effective_from '{c.effective_from}' (as_of={target_date.isoformat()})",
            )
        valid_ids.add(c.id)

    if not valid_ids:
        return GroundingResult(
            passed=False,
            reason="Citations are missing required doc_title, section_anchor, snapshot_version, or effective_from",
        )

    chunks_by_id: dict[str, dict[str, Any]] = {}
    # Verify citation existence, metadata parity, and non-contradiction against current turn artifacts
    if tool_artifacts is not None:
        artifact_chunk_ids: set[str] = set()
        allowed_anchors: set[str] = set()
        for art in tool_artifacts:
            results = art.get("results")
            if isinstance(results, list):
                dict_results = [r for r in results if isinstance(r, dict)]
                conflicts = detect_conflicting_chunks(dict_results)
                if conflicts:
                    return GroundingResult(
                        passed=False,
                        reason=conflicts[0],
                    )
                for r in dict_results:
                    if "id" in r:
                        rid = str(r["id"])
                        artifact_chunk_ids.add(rid)
                        chunks_by_id[rid] = r
                    if "section_anchor" in r:
                        allowed_anchors.add(str(r["section_anchor"]))
            sec = art.get("section")
            if isinstance(sec, dict):
                if "id" in sec:
                    sid = str(sec["id"])
                    artifact_chunk_ids.add(sid)
                    chunks_by_id[sid] = sec
                if "section_anchor" in sec:
                    allowed_anchors.add(str(sec["section_anchor"]))

        allowed_evidence_ids = set(_DETERMINISTIC_TOOL_CITATION_IDS) | artifact_chunk_ids
        for cit in answer.citations:
            if artifact_chunk_ids:
                if cit.id not in allowed_evidence_ids:
                    return GroundingResult(
                        passed=False,
                        reason=f"Citation ID '{cit.id}' was not present in turn tool artifacts",
                    )
            else:
                if cit.id not in allowed_evidence_ids and cit.section_anchor not in allowed_anchors:
                    return GroundingResult(
                        passed=False,
                        reason=f"Citation '{cit.id}' ('{cit.section_anchor}') was not present in turn tool artifacts",
                    )
            matched_chunk = chunks_by_id.get(cit.id)
            if matched_chunk is not None:
                chunk_anchor = str(matched_chunk.get("section_anchor", ""))
                chunk_eff = str(matched_chunk.get("effective_from", ""))
                if chunk_anchor and cit.section_anchor != chunk_anchor:
                    return GroundingResult(
                        passed=False,
                        reason=f"Citation '{cit.id}' section_anchor mismatch ('{cit.section_anchor}' != '{chunk_anchor}')",
                    )
                if chunk_eff and cit.effective_from != chunk_eff:
                    return GroundingResult(
                        passed=False,
                        reason=f"Citation '{cit.id}' effective_from mismatch ('{cit.effective_from}' != '{chunk_eff}')",
                    )

    for seg in answer.segments:
        if not seg.text.strip():
            return GroundingResult(
                passed=False,
                reason="Answer segment text is empty",
            )
        if not seg.citation_ids or not any(cid in valid_ids for cid in seg.citation_ids):
            return GroundingResult(
                passed=False,
                reason=f"Segment '{seg.text[:40]}...' lacks a valid citation_id reference",
            )
        if chunks_by_id:
            cited_kn_chunks = [chunks_by_id[cid] for cid in seg.citation_ids if cid in chunks_by_id]
            only_kn_cits = bool(cited_kn_chunks) and all(
                cid not in _DETERMINISTIC_TOOL_CITATION_IDS for cid in seg.citation_ids
            )
            if only_kn_cits and _has_citation_laundering_mismatch(seg.text, cited_kn_chunks):
                return GroundingResult(
                    passed=False,
                    reason=(
                        f"Segment '{seg.text[:40]}...' failed claim-to-source lexical support "
                        f"against cited chunk(s) {seg.citation_ids}"
                    ),
                )
    return GroundingResult(passed=True)
