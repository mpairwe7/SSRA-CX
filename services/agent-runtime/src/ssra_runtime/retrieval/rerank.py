"""Multilingual & Cross-Lingual Termbase-Enriched Hybrid Reranker for Retrieved Legal Chunks (Section 7)."""

from __future__ import annotations

import math
import re
from typing import Any

from ssra_core import (
    char_trigrams,
    expand_ssra_nra_synonyms,
    normalize_south_sudan_search_text,
    tokenize_for_retrieval,
)
from ssra_llm import load_termbase

_TRAILING_PAREN_RE = re.compile(r"\s*\([^)]*\)\s*$")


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
) -> float:
    """Compute a normalized cross-lingual lexical + trigram + upstream-RRF relevance score."""
    title_anchor = f"{chk.get('doc_title', '')} {chk.get('section_anchor', '')}"
    content = str(chk.get("content", ""))
    ta_tokens = set(tokenize_for_retrieval(title_anchor, drop_stopwords=True))
    body_tokens = set(tokenize_for_retrieval(content, drop_stopwords=True))

    lexical_hits = 0.0
    for tok in query_tokens:
        if tok in ta_tokens:
            lexical_hits += 2.2
        elif tok in body_tokens:
            lexical_hits += 1.0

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
        upstream_rel = min(float(raw_up), 20.0) * 0.4

    base_score = lexical_hits + (6.0 * tri_sim) + upstream_rel
    if base_score > 0.0 and chk.get("language") == locale:
        base_score += 2.5
    return round(base_score, 6)


def rerank_chunks(
    chunks: list[dict[str, Any]],
    *,
    query: str,
    locale: str,
    top_k: int = 3,
) -> list[dict[str, Any]]:
    """Rerank filtered chunks with multilingual termbase expansion, Arabic/SS normalization, and trigram similarity."""
    expanded = expand_query_with_multilingual_termbase(query)
    terms = list(dict.fromkeys(tokenize_for_retrieval(expanded, drop_stopwords=True)))
    q_trigrams = char_trigrams(expanded)
    bounded_top_k = max(1, min(int(top_k), 10))

    def _score_key(chk: dict[str, Any]) -> tuple[float, str]:
        sc = score_chunk_relevance(
            chk,
            query_tokens=terms,
            query_trigrams=q_trigrams,
            locale=locale,
        )
        return (-sc, str(chk.get("id", "")))

    ranked = sorted(chunks, key=_score_key)
    return ranked[:bounded_top_k]
