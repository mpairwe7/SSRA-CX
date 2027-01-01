"""Multilingual & Cross-Lingual Termbase-Enriched Hybrid Reranker for Retrieved Legal Chunks (Section 7)."""

from __future__ import annotations

import math
import re
from typing import Any, Literal

from ssra_core import (
    char_trigrams,
    expand_ssra_nra_synonyms,
    normalize_south_sudan_search_text,
    own_language_first,
    tokenize_for_retrieval,
)
from ssra_llm import load_termbase

_TRAILING_PAREN_RE = re.compile(r"\s*\([^)]*\)\s*$")
_GENERIC_RERANK_TOKENS: frozenset[str] = frozenset(
    {
        "ssra",
        "nra",
        "south",
        "sudan",
        "tax",
        "taxes",
        "taxpayer",
        "taxpayers",
        "portal",
        "etax",
        "official",
        "revenue",
        "authority",
        "national",
    }
)


def expand_query_with_multilingual_termbase(query: str) -> str:
    """Expand localized/Arabic/Creole/Nilotic tax phrases & synonyms to canonical English statutory keywords via glossary.yaml."""
    expanded = expand_ssra_nra_synonyms(query)
    norm_q = normalize_south_sudan_search_text(expanded)
    tb = load_termbase()
    extra_keywords: list[str] = []
    for entry in tb.get("terms", []):
        if not isinstance(entry, dict):
            continue
        en_term = str(entry.get("en", "")).strip()
        en_norm = normalize_south_sudan_search_text(en_term)
        if not en_term:
            continue
        matched = False
        raw_syns = entry.get("synonyms_en") or []
        if isinstance(raw_syns, list):
            for syn in raw_syns:
                syn_norm = normalize_south_sudan_search_text(str(syn))
                if syn_norm and syn_norm in norm_q:
                    matched = True
                    break
        if not matched:
            for loc_key in ("ar", "pga", "din", "nus", "bfa", "zne", "shk"):
                loc_val = str(entry.get(loc_key, "")).strip()
                if not loc_val:
                    continue
                loc_norm = normalize_south_sudan_search_text(loc_val)
                bare_norm = normalize_south_sudan_search_text(
                    _TRAILING_PAREN_RE.sub("", loc_val).strip()
                )
                if (loc_norm and loc_norm in norm_q) or (
                    len(bare_norm) >= 4 and bare_norm in norm_q
                ):
                    matched = True
                    break
        if matched and en_norm not in norm_q:
            extra_keywords.append(en_term)
    if extra_keywords:
        return f"{expanded} {' '.join(extra_keywords)}"
    return expanded


def score_chunk_relevance(
    chk: dict[str, Any],
    *,
    query_tokens: list[str],
    query_trigrams: set[str],
    locale: str,
    include_locale_bonus: bool = True,
    scoring_mode: Literal["crag", "rerank"] = "crag",
) -> float:
    """Compute a normalized cross-lingual lexical + trigram + upstream relevance score (`crag` vs Stage 4 `rerank`)."""
    title_anchor = f"{chk.get('doc_title', '')} {chk.get('section_anchor', '')}"
    content = str(chk.get("content", ""))
    ta_tokens = set(tokenize_for_retrieval(title_anchor, drop_stopwords=True))
    body_tokens = set(tokenize_for_retrieval(content, drop_stopwords=True))
    is_rerank = scoring_mode == "rerank"

    lexical_hits = 0.0
    for tok in query_tokens:
        weight = 0.25 if (is_rerank and tok in _GENERIC_RERANK_TOKENS) else 1.0
        if tok in ta_tokens:
            lexical_hits += 2.2 * weight
        elif tok in body_tokens:
            lexical_hits += 1.0 * weight

    tri_sim = 0.0
    if query_trigrams:
        chunk_trigrams = char_trigrams(f"{title_anchor} {content}")
        if chunk_trigrams:
            overlap = len(query_trigrams & chunk_trigrams)
            if overlap > 0:
                tri_sim = overlap / math.sqrt(len(query_trigrams) * len(chunk_trigrams))

    upstream_rel = 0.0
    raw_up = chk.get("retrieval_score")
    if isinstance(raw_up, (int, float)) and math.isfinite(float(raw_up)) and float(raw_up) > 0.0:
        upstream_rel = min(float(raw_up), 20.0) * (0.15 if is_rerank else 0.4)

    rrf_bonus = 0.0
    if is_rerank:
        raw_rrf = chk.get("rrf_score")
        if (
            isinstance(raw_rrf, (int, float))
            and math.isfinite(float(raw_rrf))
            and float(raw_rrf) > 0.0
        ):
            rrf_bonus = min(float(raw_rrf), 0.25) * 150.0

    base_score = lexical_hits + (6.0 * tri_sim) + upstream_rel + rrf_bonus
    if include_locale_bonus and base_score > 0.0 and chk.get("language") == locale:
        base_score += 2.5
    return round(base_score, 6)


def _chunk_similarity(a: dict[str, Any], b: dict[str, Any]) -> float:
    """Compute bounded content/anchor similarity in [0.0, 1.0] for MMR diversity selection."""
    anc_a = str(a.get("section_anchor", "")).strip()
    anc_b = str(b.get("section_anchor", "")).strip()
    if anc_a and anc_a == anc_b:
        return 0.92
    toks_a = set(tokenize_for_retrieval(str(a.get("content", "")), drop_stopwords=True))
    toks_b = set(tokenize_for_retrieval(str(b.get("content", "")), drop_stopwords=True))
    if not toks_a or not toks_b:
        return 0.0
    union_len = len(toks_a | toks_b)
    return len(toks_a & toks_b) / max(1, union_len)


def select_diverse_chunks_mmr(
    scored_chunks: list[tuple[float, dict[str, Any]]],
    *,
    top_k: int = 3,
    lambda_param: float = 0.72,
) -> list[dict[str, Any]]:
    """Select top-k chunks via Maximal Marginal Relevance (MMR) to eliminate redundant duplicates."""
    bounded_k = max(1, min(int(top_k), 10))
    if not scored_chunks:
        return []
    ordered = sorted(scored_chunks, key=lambda pair: -pair[0])
    if len(ordered) <= 1 or bounded_k == 1:
        return [ordered[0][1]]

    max_rel = max(ordered[0][0], 1e-9)
    remaining = [(sc / max_rel, chk) for sc, chk in ordered]
    selected: list[dict[str, Any]] = [remaining.pop(0)[1]]

    while remaining and len(selected) < bounded_k:
        best_idx = 0
        best_mmr = -1e9
        for idx, (norm_rel, cand) in enumerate(remaining):
            max_sim = max(_chunk_similarity(cand, sel) for sel in selected)
            mmr_score = (lambda_param * norm_rel) - ((1.0 - lambda_param) * max_sim)
            if mmr_score > best_mmr:
                best_mmr = mmr_score
                best_idx = idx
        selected.append(remaining.pop(best_idx)[1])
    return selected


def order_chunks_for_llm_context(chunks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Reorder ranked chunks in a U-shape ([1st, 3rd, ..., 4th, 2nd]) to mitigate Lost-in-the-Middle attention decay."""
    if len(chunks) <= 2:
        return list(chunks)
    front: list[dict[str, Any]] = []
    back: list[dict[str, Any]] = []
    for idx, chk in enumerate(chunks):
        if idx % 2 == 0:
            front.append(chk)
        else:
            back.append(chk)
    return [*front, *reversed(back)]


def rerank_chunks(
    chunks: list[dict[str, Any]],
    *,
    query: str,
    locale: str,
    top_k: int = 3,
    use_mmr: bool = True,
) -> list[dict[str, Any]]:
    """Rerank filtered chunks with multilingual termbase expansion, normalization, trigram similarity, and MMR."""
    expanded = expand_query_with_multilingual_termbase(query)
    terms = list(dict.fromkeys(tokenize_for_retrieval(expanded, drop_stopwords=True)))
    q_trigrams = char_trigrams(expanded)
    bounded_top_k = max(1, min(int(top_k), 10))

    scored = [
        (
            score_chunk_relevance(
                chk,
                query_tokens=terms,
                query_trigrams=q_trigrams,
                locale=locale,
                scoring_mode="rerank",
            ),
            chk,
        )
        for chk in chunks
    ]
    scored.sort(key=lambda pair: (-pair[0], str(pair[1].get("id", ""))))
    ranked = [chk for _sc, chk in scored]
    if use_mmr:
        chosen = select_diverse_chunks_mmr(scored, top_k=bounded_top_k)
        # Diversity can pick a translation for other readers alone, so the rest stays in the list.
        ranked = [*chosen, *(chk for chk in ranked if not any(chk is one for one in chosen))]
    places = own_language_first(
        [(str(chk.get("section_anchor", "")), str(chk.get("language", ""))) for chk in ranked],
        locale,
    )
    return [ranked[place] for place in places[:bounded_top_k]]
