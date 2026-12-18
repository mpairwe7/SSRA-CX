# ADR-036: December 2026 High-Stakes RAG Pipeline Hardening (Hybrid BM25+Trigram RRF, CRAG Abstention, OWASP LLM08 Defense & Claim-to-Source Verification)

- **Status:** Accepted (repository safety baseline)
- **Date:** 2026-12-17
- **Deciders:** SSRA Assist Principal Architect / Staff Engineer
- **Reversal Cost:** Low–Medium
- **Linked Open Questions:** `OQ-003`, `OQ-008`, `OQ-009`, `OQ-015`
- **References:** [`docs/00-master-prompt.md`](../00-master-prompt.md) Sections 5, 6.1, 6.3, 7, 12.2, 14.2; [ADR-006](./0006-postgresql-18-pgvector-hybrid-retrieval.md); [ADR-030](./0030-agentic-tool-security-and-reliability-hardening.md); [ADR-032](./0032-governed-sunflower-llm-route-and-cpu-only-images.md)

---

## 1. Problem Statement

An end-to-end audit of SSRA Assist's Retrieval-Augmented Generation (RAG) flows against December 2026 high-stakes legal/government AI standards (OWASP LLM08:2025 Vector & Embedding Weaknesses, OWASP Agentic ASI01/ASI06:2026, Corrective RAG / CRAG, Contextual Retrieval, Bi-Temporal Legal RAG, NDSS 2026 Semantic Cache Poisoning defenses, and ClaimRAG-Law attribution verification) uncovered eight concrete gaps:

1. **Disconnected post-retrieval pipeline & forced-answer fallback:** `services/agent-runtime/src/ssra_runtime/retrieval/hybrid.py` (`postprocess_retrieved_chunks`) was never invoked by `execute_knowledge_qa_subgraph()`, and `KnowledgeCorpusAdapter.search_knowledge()` fell back to returning arbitrary published chunks whenever zero terms matched (e.g., returning TIN registration instructions for completely out-of-corpus queries), violating Principle 1 ("Grounded or silent").
2. **Naive substring scoring & missing multilingual orthographic normalization:** Substring checks without stopword removal, BM25 IDF weighting, Arabic normalization (Alef/Hamza/Ya/Teh Marbuta/tashkeel/tatweel), or South Sudan IPA/diacritic folding caused single-digit/boilerplate collisions and degraded cross-lingual recall; `knowledge_qa.py` also discarded `english_router_envelope.canonical_en_query`.
3. **Incomplete query-time ACL & snapshot enforcement:** `filter_published_chunks()` ignored `snapshot_version` and `approval_state`, lacked `superseded_by` checks and fail-closed ISO date parsing, and `build_pgvector_hybrid_rrf_sql()` omitted `approval_state = 'PUBLISHED'` and `audience = :audience` pre-filters.
4. **Missing indirect prompt injection defense on RAG chunks & static spotlighting tags:** Neither ingestion (`ingestion.py`, `ingest_public_corpus.py`) nor retrieval (`hybrid.py`, `knowledge_qa.py`) scanned corpus chunks for indirect prompt injection, delimiter breakouts, or untrusted URLs; `PromptRegistry.build_layered_prompt()` wrapped untrusted text in static unescaped XML tags.
5. **Unbounded English-only legal chunking:** `chunk_legal_document_by_structure()` lacked Arabic statutory heading support (`الباب`/`الفصل`/`المادة`), sentence-boundary max-size splitting with overlap, contextual `indexed_text`, and collision-safe chunk IDs.
6. **Citation metadata spoofing, citation laundering & temporal-unit swaps:** `validate_grounding()` did not verify citation `effective_from <= as_of`, retrieved-artifact metadata parity, or lexical support against cited knowledge chunks; `llm_compose.py` lacked Arabic claim-support checks and English temporal-unit swap protection; golden QA did not pass `tool_artifacts` to `validate_grounding()`.
7. **Write-only, temporally blind T0 semantic cache:** `conversation.py` called `semantic_cache.put()` without ever reading it, hardcoded `"2026.10.1"`, and did not key cache entries by `Africa/Juba` `as_of` date, channel capability profile, or safety-flag cleanliness.
8. **Missing retrieval telemetry & IR metrics:** `egress_node` did not log retrieval diagnostics (CRAG grade, quarantined counts, dynamic snapshot version), and `evaluate_embedding_reranker_bakeoff()` reported only `recall@k` without `MRR` and `NDCG@k`.

---

## 2. Options Considered

1. **Patch heuristics piecemeal inside `KnowledgeCorpusAdapter` only:** Leaves `retrieval/hybrid.py` disconnected, leaves OWASP LLM08 chunk poisoning, prompt breakout, cache staleness, and citation laundering open. Rejected.
2. **Introduce heavyweight external vector/reranker/NLI model services immediately:** Adds unapproved model weights and supply-chain exposure while `OQ-003` and `OQ-018` remain open, and breaks deterministic low-latency CPU/reference testing. Rejected for the core deterministic shell (reserved for the sovereign embedding/reranker bake-off under ADR-006).
3. **Full End-to-End Deterministic RAG Hardening Across Ingestion, Retrieval, Runtime, Spotlighting, Verification & Cache (Selected):** Implements December 2026 high-stakes RAG invariants across every pipeline stage using zero new third-party dependencies, full backwards compatibility for existing ports, and deterministic auditability.

---

## 3. Decision

We adopt Option 3 across all seven stages of the RAG lifecycle:

1. **Unified Multilingual Normalization (`libs/ssra_core/src/ssra_core/synonyms.py`):** Provide shared `normalize_arabic_text`, `normalize_south_sudan_search_text`, stopword-aware `tokenize_for_retrieval` (preserving high-signal statutory acronyms while dropping bare 1-digit/stopword noise), and `char_trigrams`.
2. **Hybrid BM25F + DBSF/Dynamic-$\alpha$ RRF, Compound Query Decomposition, CRAwLeR Cross-References & CRAG Abstention (`mcp-servers/knowledge/src/ssra_mcp_knowledge/adapters.py`, `tools/__init__.py`):** Replace naive substring scoring and blind fallbacks with a precomputed **BM25F** multi-field inverted posting-list index (separate field weights & length normalizations for `doc_title`, `section_anchor`, and `content`, plus query-expansion/boilerplate weighting) fused via **Distribution-Based Score Fusion (DBSF)** with **query-adaptive dynamic $\alpha \in [0.58, 0.82]$** (exact statutory identifiers/HS codes/sections shift weight toward lexical precision) and RRF (`k=60`) over character-trigram similarity and unified `glossary.yaml` expansion. Support **compound legal query decomposition** (EN/AR multi-clause questions retrieve distinct statutory sections in one pass) and **CRAwLeR statutory cross-reference graph** lookup (`cross_ref_anchors`, `get_cross_referenced_chunks()`). Grade every retrieval as `CORRECT`, `AMBIGUOUS`, or `INCORRECT` with conformal `score_margin` and `calibrated_confidence`, returning `[]` and recommending safe abstention + handoff on `INCORRECT`. Expose optional `as_of`, CRAG, margin, dynamic-$\alpha$, sub-query, and cross-reference diagnostics in `search_knowledge`.
3. **Strict Metadata ACL, Bi-Temporal & pgvector Pre-Filtering (`services/agent-runtime/src/ssra_runtime/retrieval/filters.py`, `pgvector_hybrid.py`):** Fail closed on `snapshot_version`, `approval_state = 'PUBLISHED'`, `audience`, `superseded_by`, and malformed ISO dates. Enforce `approval_state = 'PUBLISHED'`, `audience = :audience`, and `pg_trgm` `similarity()` in `build_pgvector_hybrid_rrf_sql()`, and compute `MRR` and `NDCG@k` alongside `Recall@k` in `evaluate_embedding_reranker_bakeoff()`.
4. **Live 5-Stage Runtime Post-Retrieval Pipeline, MMR Diversity, CQC-RAG & U-Shaped Ordering (`services/agent-runtime/src/ssra_runtime/retrieval/{hybrid,rerank}.py`, `graphs/knowledge_qa.py`, `nodes/{egress,llm_compose}.py`):** Route `english_router_envelope.canonical_en_query` into `search_knowledge`, then run `postprocess_retrieved_chunks_with_diagnostics()` (Metadata ACL -> Indirect Prompt Injection Quarantine & Untrusted URL Scrubbing -> Active Bi-Temporal Conflict Quarantine -> Multilingual Hybrid Reranking with **Maximal Marginal Relevance (MMR)** deduplication -> CRAG Sufficiency Grading + **CQC-RAG** cross-query consistency + conformal `score_margin`/`calibrated_confidence`). Order multi-chunk LLM evidence via **Lost-in-the-Middle U-shaped context ordering** (`order_chunks_for_llm_context`). Record dynamic `knowledge_snapshot_version` and audit-safe `retrieval` diagnostics in `egress_node`, flagging `RAG_INDIRECT_INJECTION_QUARANTINED` or `RAG_CONFLICTING_STATUTE_QUARANTINED` when triggered.
5. **Bilingual Contextual Legal Chunking, RAGShield Ingestion Hygiene & Nonce-Framed Spotlighting (`services/workers/src/ssra_workers/ingestion.py`, `tools/ingest_public_corpus.py`, `libs/ssra_llm/src/ssra_llm/prompts.py`):** Support English and Arabic statutory headings, bounded sentence/word-boundary splitting with overlap, Contextual Retrieval `indexed_text`, and ingestion-time indirect injection rejection. Verify corpus-wide injection cleanliness, zero active conflicts, and official host URL allowlists in `ingest_public_corpus.py`. Escape embedded spotlight tags and wrap L4/L5 payloads in per-request nonce-framed delimiters while keeping `system_instructions` immutable for KV prefix caching.
6. **Claim-to-Source Verification & Arabic/Temporal-Unit Guards (`services/agent-runtime/src/ssra_runtime/guardrails/grounding.py`, `nodes/llm_compose.py`, `evals/suites/test_golden_qa.py`):** Enforce citation `effective_from <= as_of`, artifact metadata parity (`section_anchor`, `effective_from`), and anti-citation-laundering lexical support in `validate_grounding()`. Add English temporal-unit swap rejection and Arabic orthography-normalized claim/negation verification in `llm_compose.py`. Pass `tool_artifacts` into `validate_grounding()` across golden QA and eval reports.
7. **Bi-Temporal, Channel-Isolated, Anti-Poisoning T0 Semantic Cache (`libs/ssra_llm/src/ssra_llm/router.py`, `graphs/conversation.py`):** Key anonymous T0 cache entries by `(snapshot_version, as_of_date, locale, channel_profile, normalized_query)`, refuse to cache abstained/uncited/safety-flagged turns, store full provenance bundles `(answer, citations, artifacts, intent)`, and wire live pre-graph cache reads with fresh audit & replay recording.

---

## 4. Consequences

- **Positive:** Closes silent forced-answer hallucinations on out-of-corpus queries, neutralizes OWASP LLM08/ASI06 indirect prompt injection and delimiter breakouts across ingestion/retrieval/prompting, improves Arabic and South Sudan orthographic recall, prevents bi-temporal cache staleness and cross-channel leakage, and raises end-to-end citation accountability with zero new third-party dependencies.
- **Negative / Trade-offs:** Stricter CRAG thresholds require well-formed statutory terms for high-confidence retrieval and intentionally favor safe abstention over speculative matches; lexical claim-support verification remains an auditable safety floor rather than full semantic NLI entailment (which remains gated on approved sovereign model selection under `OQ-018`).

---

## 5. Reversal Cost & Migration Path

- **Reversal Cost:** Low–Medium. All retrieval and verification stages sit behind clean typed module boundaries (`KnowledgeCorpusAdapter`, `postprocess_retrieved_chunks_with_diagnostics`, `validate_grounding`, `AnonymousT0SemanticCache`), allowing seamless integration of sovereign dense embeddings/cross-encoder rerankers (ADR-006) once NCA GPU hosting (`OQ-003`) and model trust (`OQ-018`) are approved.
