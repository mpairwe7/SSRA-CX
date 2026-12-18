"""PostgreSQL 18 + pgvector 0.8+ Hybrid RRF Search & Multilingual Embedding/Reranker Bake-Off (Section 7 & ADR-006).

Implements:
1. `build_pgvector_hybrid_rrf_sql`: Generates the parameterized PostgreSQL 18 + pgvector 0.8+
   hybrid query combining `ts_rank_cd` full-text search, `pg_trgm` similarity, and HNSW cosine
   distance (`<=>`) under `SET LOCAL hnsw.iterative_scan = 'relaxed_order'`, with mandatory
   query-time metadata ACL pre-filters (`snapshot_version`, `approval_state = 'PUBLISHED'`,
   `audience`, and bi-temporal valid-time bounds).
2. `reciprocal_rank_fusion`: Fuses lexical and dense candidate rankings (`k = 60`).
3. `evaluate_embedding_reranker_bakeoff`: Computes `recall@k`, `mrr`, and `ndcg@k` per language
   (`en`, `ar`, `pga`) across candidate model pairs.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

PGVECTOR_ITERATIVE_SCAN_SQL = (
    "SET LOCAL hnsw.iterative_scan = 'relaxed_order'; "
    "SET LOCAL hnsw.max_scan_tuples = 20000; "
    "SET LOCAL hnsw.scan_mem_multiplier = 2;"
)


def sanitize_fts_query_for_pg18(
    query: str,
    *,
    max_lexeme_chars: int = 64,
    max_query_chars: int = 512,
) -> str:
    """Bound FTS lexeme and query lengths per PostgreSQL 18.6 CVE-2026-14662 hardening."""
    tokens = [tok[:max_lexeme_chars] for tok in query.replace("\x00", " ").split() if tok]
    return " ".join(tokens)[:max_query_chars]


def build_pgvector_hybrid_rrf_sql() -> str:
    """Return parameterized SQL for hybrid FTS/trigram + pgvector 0.8.7 HNSW MATERIALIZED CTE retrieval."""
    return """
    WITH lexical AS (
        SELECT id,
               ROW_NUMBER() OVER (
                   ORDER BY (
                       ts_rank_cd(search_tsv, plainto_tsquery('simple', :query))
                       + (0.25 * similarity(content, :query))
                   ) DESC
               ) AS r_lex
        FROM knowledge_chunks
        WHERE snapshot_version = :snapshot_version
          AND approval_state = 'PUBLISHED'
          AND audience = :audience
          AND language = :language
          AND effective_from <= :as_of_date
          AND (effective_to IS NULL OR :as_of_date <= effective_to)
          AND (
              search_tsv @@ plainto_tsquery('simple', :query)
              OR similarity(content, :query) >= :trigram_threshold
          )
        LIMIT :candidate_pool
    ),
    dense_relaxed AS MATERIALIZED (
        SELECT id, (embedding <=> :query_embedding) AS distance
        FROM knowledge_chunks
        WHERE snapshot_version = :snapshot_version
          AND approval_state = 'PUBLISHED'
          AND audience = :audience
          AND language = :language
          AND effective_from <= :as_of_date
          AND (effective_to IS NULL OR :as_of_date <= effective_to)
        ORDER BY embedding <=> :query_embedding
        LIMIT :candidate_pool
    ),
    dense AS (
        SELECT id, ROW_NUMBER() OVER (ORDER BY distance + 0) AS r_vec
        FROM dense_relaxed
        ORDER BY distance + 0
    )
    SELECT c.id, c.doc_title, c.section_anchor, c.language, c.effective_from, c.effective_to,
           c.approval_state, c.audience, c.snapshot_version, c.content,
           COALESCE(1.0 / (:rrf_k + l.r_lex), 0.0) + COALESCE(1.0 / (:rrf_k + d.r_vec), 0.0) AS rrf_score
    FROM knowledge_chunks c
    LEFT JOIN lexical l ON c.id = l.id
    LEFT JOIN dense d ON c.id = d.id
    WHERE l.id IS NOT NULL OR d.id IS NOT NULL
    ORDER BY rrf_score DESC
    LIMIT :top_k;
    """.strip()


def reciprocal_rank_fusion(
    lexical_ids: list[str],
    dense_ids: list[str],
    *,
    rrf_k: int = 60,
    top_k: int = 5,
) -> list[tuple[str, float]]:
    """Fuse lexical and dense ranked ID lists using Reciprocal Rank Fusion (RRF)."""
    scores: dict[str, float] = {}
    for rank_idx, doc_id in enumerate(lexical_ids, start=1):
        scores[doc_id] = scores.get(doc_id, 0.0) + (1.0 / (rrf_k + rank_idx))
    for rank_idx, doc_id in enumerate(dense_ids, start=1):
        scores[doc_id] = scores.get(doc_id, 0.0) + (1.0 / (rrf_k + rank_idx))

    ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
    return [(doc_id, round(score, 6)) for doc_id, score in ranked[:top_k]]


@dataclass(frozen=True)
class BakeoffCandidateResult:
    candidate_name: str
    recall_at_k_by_locale: dict[str, float]
    mean_recall_at_k: float
    meets_parity_gate: bool
    mrr_by_locale: dict[str, float] | None = None
    ndcg_at_k_by_locale: dict[str, float] | None = None


def evaluate_embedding_reranker_bakeoff(
    candidate_runs: dict[str, list[dict[str, Any]]],
    *,
    k: int = 3,
) -> list[BakeoffCandidateResult]:
    """Evaluate embedding + reranker candidates by recall@k, MRR, and NDCG@k per language (Section 7)."""
    results: list[BakeoffCandidateResult] = []
    for name, items in candidate_runs.items():
        by_loc: dict[str, list[int]] = {}
        mrr_by_loc_raw: dict[str, list[float]] = {}
        ndcg_by_loc_raw: dict[str, list[float]] = {}
        for item in items:
            loc = str(item["locale"])
            expected_id = str(item["expected_chunk_id"])
            retrieved_top_k = list(item["retrieved_chunk_ids"])[:k]
            hit = 1 if expected_id in retrieved_top_k else 0
            by_loc.setdefault(loc, []).append(hit)
            if hit:
                rank = retrieved_top_k.index(expected_id) + 1
                mrr_by_loc_raw.setdefault(loc, []).append(1.0 / rank)
                ndcg_by_loc_raw.setdefault(loc, []).append(1.0 / math.log2(rank + 1))
            else:
                mrr_by_loc_raw.setdefault(loc, []).append(0.0)
                ndcg_by_loc_raw.setdefault(loc, []).append(0.0)

        loc_recalls = {loc: round(sum(hits) / max(1, len(hits)), 4) for loc, hits in by_loc.items()}
        loc_mrr = {
            loc: round(sum(vals) / max(1, len(vals)), 4) for loc, vals in mrr_by_loc_raw.items()
        }
        loc_ndcg = {
            loc: round(sum(vals) / max(1, len(vals)), 4) for loc, vals in ndcg_by_loc_raw.items()
        }
        mean_rec = round(
            sum(loc_recalls.values()) / max(1, len(loc_recalls)),
            4,
        )
        en_rec = loc_recalls.get("en", 1.0)
        parity_ok = all((en_rec - r) <= 0.05 for r in loc_recalls.values())
        results.append(
            BakeoffCandidateResult(
                candidate_name=name,
                recall_at_k_by_locale=loc_recalls,
                mean_recall_at_k=mean_rec,
                meets_parity_gate=parity_ok,
                mrr_by_locale=loc_mrr,
                ndcg_at_k_by_locale=loc_ndcg,
            )
        )

    results.sort(key=lambda r: r.mean_recall_at_k, reverse=True)
    return results
