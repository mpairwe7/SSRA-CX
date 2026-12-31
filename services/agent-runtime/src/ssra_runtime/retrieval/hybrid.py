"""Hybrid retrieval post-processor: Metadata ACL -> Injection Quarantine -> Conflict Quarantine -> Rerank -> CRAG Grading."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from ssra_core import char_trigrams, juba_today, tokenize_for_retrieval
from ssra_mcp import scrub_untrusted_urls_and_cap_length

from ssra_runtime.guardrails.grounding import detect_conflicting_chunks
from ssra_runtime.guardrails.injection import check_prompt_injection
from ssra_runtime.retrieval.evidence_decisions import EvidenceGate, EvidenceVerdict
from ssra_runtime.retrieval.filters import filter_published_chunks
from ssra_runtime.retrieval.rerank import (
    expand_query_with_multilingual_termbase,
    rerank_chunks,
    score_chunk_relevance,
)

RetrievalGrade = Literal["CORRECT", "AMBIGUOUS", "INCORRECT"]

_CRAG_MIN_SCORE = 0.85
_CRAG_STRONG_SCORE = 2.4


@dataclass(frozen=True)
class RetrievalPostprocessResult:
    """Structured result of the 5-stage December 2026 RAG post-retrieval defense & CRAG gate."""

    chunks: list[dict[str, Any]]
    retrieval_grade: RetrievalGrade
    top_relevance_score: float
    abstain_recommended: bool
    filtered_out_count: int
    quarantined_injection_ids: tuple[str, ...]
    quarantined_conflict_anchors: tuple[str, ...]
    score_margin: float = 0.0
    calibrated_confidence: float = 0.0
    cross_query_consistent: bool = True
    evidence_decision: dict[str, Any] = field(default_factory=dict[str, Any])


def verify_cross_query_consistency(
    chunks: list[dict[str, Any]],
    *,
    raw_query: str,
    expanded_query: str,
    locale: str,
) -> tuple[bool, str | None, str | None]:
    """CQC-RAG (arXiv:2606.03902): check rank-1 statutory anchor stability between raw and expanded queries.

    For cross-lingual queries where raw tokens score <= 0.0 before termbase translation,
    consistency defaults to True so multilingual termbase expansion is never penalized.
    """
    if not chunks:
        return True, None, None
    raw_tokens = list(dict.fromkeys(tokenize_for_retrieval(raw_query, drop_stopwords=True)))
    exp_tokens = list(dict.fromkeys(tokenize_for_retrieval(expanded_query, drop_stopwords=True)))
    if not raw_tokens or raw_tokens == exp_tokens:
        anchor = str(chunks[0].get("section_anchor") or chunks[0].get("id") or "") or None
        return True, anchor, anchor

    raw_trigrams = char_trigrams(raw_query)
    exp_trigrams = char_trigrams(expanded_query)
    raw_scored = sorted(
        (
            (
                score_chunk_relevance(
                    chk, query_tokens=raw_tokens, query_trigrams=raw_trigrams, locale=locale
                ),
                str(chk.get("section_anchor") or chk.get("id") or ""),
            )
            for chk in chunks
        ),
        key=lambda pair: (-pair[0], pair[1]),
    )
    exp_scored = sorted(
        (
            (
                score_chunk_relevance(
                    chk, query_tokens=exp_tokens, query_trigrams=exp_trigrams, locale=locale
                ),
                str(chk.get("section_anchor") or chk.get("id") or ""),
            )
            for chk in chunks
        ),
        key=lambda pair: (-pair[0], pair[1]),
    )
    top_raw_score, top_raw_anchor = raw_scored[0]
    _top_exp_score, top_exp_anchor = exp_scored[0]
    if top_raw_score <= 0.0:
        return True, top_raw_anchor or None, top_exp_anchor or None
    return (
        top_raw_anchor == top_exp_anchor,
        top_raw_anchor or None,
        top_exp_anchor or None,
    )


def _sanitize_and_quarantine_chunks(
    chunks: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[str]]:
    """Quarantine chunks carrying indirect prompt injections or delimiter breakouts (OWASP LLM08 / ASI06)."""
    clean: list[dict[str, Any]] = []
    quarantined: list[str] = []
    for chk in chunks:
        cid = str(chk.get("id", "unknown"))
        combined = (
            f"{chk.get('doc_title', '')}\n{chk.get('section_anchor', '')}\n{chk.get('content', '')}"
        )
        scan = check_prompt_injection(combined)
        if scan.is_blocked:
            quarantined.append(cid)
            continue
        sanitized = dict(chk)
        if "content" in sanitized and isinstance(sanitized["content"], str):
            sanitized["content"] = scrub_untrusted_urls_and_cap_length(sanitized["content"])
        clean.append(sanitized)
    return clean, quarantined


def postprocess_retrieved_chunks_with_diagnostics(
    raw_chunks: list[dict[str, Any]],
    *,
    query: str,
    locale: str,
    snapshot_version: str = "2026.10.1",
    as_of: date | None = None,
    audience: str = "PUBLIC",
    top_k: int = 3,
    enforce_crag_abstention: bool = True,
    judge: EvidenceGate | None = None,
) -> RetrievalPostprocessResult:
    """Run all 5 post-retrieval defense & CRAG stages and return chunks plus audit-safe diagnostics.

    *judge* is the optional decision-model check (ADR-041). It sees only sections that passed the
    deterministic filters, and can remove them or move them forward, never add one.
    """
    target_date = as_of or juba_today()

    # Stage 1: Metadata, snapshot, approval_state, audience ACL, and bi-temporal valid-time filter
    filtered = filter_published_chunks(
        raw_chunks,
        snapshot_version=snapshot_version,
        as_of=target_date,
        audience=audience,
    )
    filtered_out = len(raw_chunks) - len(filtered)

    # Stage 2: Indirect prompt injection & untrusted URL defense (OWASP LLM08 / ASI06)
    safe_chunks, quarantined_inj = _sanitize_and_quarantine_chunks(filtered)

    # Stage 3: Bi-temporal active conflict quarantine
    conflicts = detect_conflicting_chunks(safe_chunks)
    quarantined_anchors: list[str] = []
    if conflicts:
        by_anchor_lang: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for chk in safe_chunks:
            if chk.get("effective_to") is not None:
                continue
            key = (str(chk.get("section_anchor", "")), str(chk.get("language", "en")))
            if key[0]:
                by_anchor_lang.setdefault(key, []).append(chk)
        conflicted_keys = {
            key
            for key, group in by_anchor_lang.items()
            if len(group) > 1
            and (
                len({str(g.get("effective_from", "")) for g in group}) > 1
                or len({str(g.get("content", "")) for g in group}) > 1
            )
        }
        quarantined_anchors = sorted({anchor for anchor, _ in conflicted_keys})
        safe_chunks = [
            chk
            for chk in safe_chunks
            if (str(chk.get("section_anchor", "")), str(chk.get("language", "en")))
            not in conflicted_keys
        ]

    verdict = judge(query, safe_chunks) if judge is not None and safe_chunks else EvidenceVerdict()
    quarantined_inj.extend(sorted(verdict.injected))
    safe_chunks = [chk for chk in safe_chunks if str(chk.get("id")) not in verdict.removed]

    if not safe_chunks:
        return RetrievalPostprocessResult(
            chunks=[],
            retrieval_grade="INCORRECT",
            top_relevance_score=0.0,
            abstain_recommended=True,
            filtered_out_count=filtered_out,
            quarantined_injection_ids=tuple(quarantined_inj),
            quarantined_conflict_anchors=tuple(quarantined_anchors),
            evidence_decision=verdict.trace,
        )

    # Stage 4: Cross-lingual termbase-enriched hybrid rerank with MMR diversity selection
    # An answering section moves to the front before the list is cut, so it needs the whole ranking.
    ranked = rerank_chunks(
        safe_chunks,
        query=query,
        locale=locale,
        top_k=len(safe_chunks) if verdict.answering else top_k,
        use_mmr=True,
    )
    ranked.sort(key=lambda chk: str(chk.get("id")) not in verdict.answering)
    ranked = ranked[: max(1, top_k)]

    # Stage 5: Corrective RAG (CRAG) sufficiency grading, conformal margin & CQC-RAG consistency
    # Exclude the language-preference bonus from CRAG sufficiency so locale match alone never clears the gate.
    expanded = expand_query_with_multilingual_termbase(query)
    q_tokens = list(dict.fromkeys(tokenize_for_retrieval(expanded, drop_stopwords=True)))
    q_trigrams = char_trigrams(expanded)
    scored_ranked = [
        (
            score_chunk_relevance(
                chk,
                query_tokens=q_tokens,
                query_trigrams=q_trigrams,
                locale=locale,
                include_locale_bonus=False,
            ),
            chk,
        )
        for chk in ranked
    ]
    top_score = scored_ranked[0][0]
    top_anchor = str(ranked[0].get("section_anchor") or ranked[0].get("id") or "")
    runner_up_score = 0.0
    for sc, chk in scored_ranked[1:]:
        cand_anchor = str(chk.get("section_anchor") or chk.get("id") or "")
        if cand_anchor != top_anchor:
            runner_up_score = sc
            break
    score_margin = round(max(0.0, top_score - runner_up_score), 4)
    cqc_ok, _raw_anc, _exp_anc = verify_cross_query_consistency(
        safe_chunks,
        raw_query=query,
        expanded_query=expanded,
        locale=locale,
    )
    raw_conf = 1.0 / (1.0 + math.exp(-((top_score - _CRAG_MIN_SCORE) + (0.35 * score_margin))))
    if not cqc_ok:
        raw_conf *= 0.85
    calibrated_confidence = round(min(1.0, max(0.0, raw_conf)), 4)

    if top_score >= _CRAG_STRONG_SCORE:
        grade: RetrievalGrade = "CORRECT"
    elif top_score >= _CRAG_MIN_SCORE:
        grade = "AMBIGUOUS"
    else:
        grade = "INCORRECT"

    if enforce_crag_abstention and grade == "INCORRECT":
        return RetrievalPostprocessResult(
            chunks=[],
            retrieval_grade="INCORRECT",
            top_relevance_score=round(top_score, 4),
            abstain_recommended=True,
            filtered_out_count=filtered_out,
            quarantined_injection_ids=tuple(quarantined_inj),
            quarantined_conflict_anchors=tuple(quarantined_anchors),
            score_margin=score_margin,
            calibrated_confidence=calibrated_confidence,
            cross_query_consistent=cqc_ok,
            evidence_decision=verdict.trace,
        )

    return RetrievalPostprocessResult(
        chunks=ranked,
        retrieval_grade=grade,
        top_relevance_score=round(top_score, 4),
        abstain_recommended=False,
        filtered_out_count=filtered_out,
        quarantined_injection_ids=tuple(quarantined_inj),
        quarantined_conflict_anchors=tuple(quarantined_anchors),
        score_margin=score_margin,
        calibrated_confidence=calibrated_confidence,
        cross_query_consistent=cqc_ok,
        evidence_decision=verdict.trace,
    )


def postprocess_retrieved_chunks(
    raw_chunks: list[dict[str, Any]],
    *,
    query: str,
    locale: str,
    snapshot_version: str = "2026.10.1",
    as_of: date | None = None,
    top_k: int = 3,
) -> list[dict[str, Any]]:
    """Post-process retrieved chunks through ACL, injection quarantine, conflict quarantine, rerank, and CRAG gate."""
    return postprocess_retrieved_chunks_with_diagnostics(
        raw_chunks,
        query=query,
        locale=locale,
        snapshot_version=snapshot_version,
        as_of=as_of,
        top_k=top_k,
    ).chunks
