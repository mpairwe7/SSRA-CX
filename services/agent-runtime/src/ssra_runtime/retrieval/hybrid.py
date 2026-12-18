"""Hybrid retrieval post-processor: Metadata ACL -> Injection Quarantine -> Conflict Quarantine -> Rerank -> CRAG Grading."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from typing import Any, Literal

from ssra_core import char_trigrams, juba_today, tokenize_for_retrieval
from ssra_mcp import scrub_untrusted_urls_and_cap_length

from ssra_runtime.guardrails.grounding import detect_conflicting_chunks
from ssra_runtime.guardrails.injection import check_prompt_injection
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
) -> RetrievalPostprocessResult:
    """Run all 5 post-retrieval defense & CRAG stages and return chunks plus audit-safe diagnostics."""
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

    if not safe_chunks:
        return RetrievalPostprocessResult(
            chunks=[],
            retrieval_grade="INCORRECT",
            top_relevance_score=0.0,
            abstain_recommended=True,
            filtered_out_count=filtered_out,
            quarantined_injection_ids=tuple(quarantined_inj),
            quarantined_conflict_anchors=tuple(quarantined_anchors),
        )

    # Stage 4: Cross-lingual termbase-enriched hybrid rerank
    ranked = rerank_chunks(safe_chunks, query=query, locale=locale, top_k=top_k)

    # Stage 5: Corrective RAG (CRAG) sufficiency grading
    expanded = expand_query_with_multilingual_termbase(query)
    q_tokens = list(dict.fromkeys(tokenize_for_retrieval(expanded, drop_stopwords=True)))
    q_trigrams = char_trigrams(expanded)
    top_score = score_chunk_relevance(
        ranked[0],
        query_tokens=q_tokens,
        query_trigrams=q_trigrams,
        locale=locale,
    )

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
        )

    return RetrievalPostprocessResult(
        chunks=ranked,
        retrieval_grade=grade,
        top_relevance_score=round(top_score, 4),
        abstain_recommended=False,
        filtered_out_count=filtered_out,
        quarantined_injection_ids=tuple(quarantined_inj),
        quarantined_conflict_anchors=tuple(quarantined_anchors),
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
