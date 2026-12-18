"""Retrieval package."""

from ssra_runtime.retrieval.filters import filter_published_chunks
from ssra_runtime.retrieval.hybrid import (
    RetrievalGrade,
    RetrievalPostprocessResult,
    postprocess_retrieved_chunks,
    postprocess_retrieved_chunks_with_diagnostics,
    verify_cross_query_consistency,
)
from ssra_runtime.retrieval.pgvector_hybrid import (
    PGVECTOR_ITERATIVE_SCAN_SQL,
    BakeoffCandidateResult,
    build_pgvector_hybrid_rrf_sql,
    evaluate_embedding_reranker_bakeoff,
    reciprocal_rank_fusion,
    sanitize_fts_query_for_pg18,
)
from ssra_runtime.retrieval.rerank import (
    expand_query_with_multilingual_termbase,
    order_chunks_for_llm_context,
    rerank_chunks,
    score_chunk_relevance,
    select_diverse_chunks_mmr,
)

__all__ = [
    "PGVECTOR_ITERATIVE_SCAN_SQL",
    "BakeoffCandidateResult",
    "RetrievalGrade",
    "RetrievalPostprocessResult",
    "build_pgvector_hybrid_rrf_sql",
    "evaluate_embedding_reranker_bakeoff",
    "expand_query_with_multilingual_termbase",
    "filter_published_chunks",
    "order_chunks_for_llm_context",
    "postprocess_retrieved_chunks",
    "postprocess_retrieved_chunks_with_diagnostics",
    "reciprocal_rank_fusion",
    "rerank_chunks",
    "sanitize_fts_query_for_pg18",
    "score_chunk_relevance",
    "select_diverse_chunks_mmr",
    "verify_cross_query_consistency",
]
