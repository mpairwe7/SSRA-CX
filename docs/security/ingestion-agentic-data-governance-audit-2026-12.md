# Data Ingestion, Agentic Security & Data Governance Audit — December 2026

**Review Date:** 2026-12-18 (`Africa/Juba`)  
**Baseline Commit:** `df5c9ad` (`origin/main`)  
**Standards & Verified Research Applied:**
- **OWASP Top 10 for Agentic Applications 2026 (`ASI01`–`ASI10`)** (published Dec 2025, 2026 baseline) & **OWASP RAG Security Cheat Sheet (2026)**
- **Split-View PDFs (`arXiv:2606.15020v2`)**, **CrackedPDFs (`arXiv:2607.19396v2`)**, and **Hidden-in-Plain-Text (`arXiv:2601.10923`)** — Unicode Tag block (`U+E0000`–`U+E007F`), zero-width/bidi steganography, and hidden CSS/HTML prompt injection in RAG pipelines
- **ISO/IEC 42001:2023 Annex A.7 (Data Acquisition, Quality, Provenance & Preparation)**, **NIST AI RMF 1.0 & AI 600-1 (`GOVERN 1.4`, `MAP 4.1`/`4.2`)**, **EU AI Act Articles 10, 12, 15(5) & 50**, and **CycloneDX v1.6 (`ECMA-424`) ML-BOM & Data-BOM**
- **Stateless MCP `2026-07-28`** (`MCP01`–`MCP10`, RFC 9728 / RFC 8707 / RFC 8693 / RFC 9449 DPoP)

---

## 1. Phased Audit Findings & Remediations

| Phase | ID | Severity | Area | Gap Found | Remediation Implemented |
|---|---|---|---|---|---|
| **Phase 1 — Ingestion Pipeline** | `ING-01` | S1 | `services/workers/src/ssra_workers/ingestion.py` | `_INGESTION_INJECTION_RE` scanned raw un-normalized chunk text; Unicode Tag steganography (`U+E0000`–`U+E007F`), zero-width/bidi overrides, hidden CSS (`display:none`, `font-size:0`, `opacity:0`), HTML comments, Cyrillic homoglyphs, and unredacted personal TINs/secrets could enter `PUBLIC` statutory chunks. | Added `sanitise_ingestion_text()` enforcing Unicode Tag steganography rejection, hidden CSS rejection, 6-pass canonical injection detection (HTML unescape, comment strip, zero-width/bidi strip, NFKC, NFD/homoglyph folding), and `PUBLIC` PII/secret blocking before chunk hashing. |
| **Phase 1 — Corpus Publishing** | `ING-02` | S2 | `tools/ingest_public_corpus.py` | Corpus manifest generator verified PDF hashes, active JS, numerical rates, and chunk injection, but lacked explicit lineage (`doc_id` foreign-key check vs `knowledge/sources.yaml`), unique chunk ID check, bi-temporal date ordering (`effective_to >= effective_from`), steganography check, and `PUBLIC` PII/secret scan. | Added `_verify_data_governance_and_lineage()` enforcing ISO/IEC 42001 Annex A.7 & EU AI Act Art. 10 checks across all 35 chunks & 16 sources, emitting structured `data_governance` provenance inside `knowledge/snapshot-manifest-2026.10.1.json`. |
| **Phase 2 — Agentic Input & MCP Egress** | `SEC-AG-01` | S1 | `services/agent-runtime/src/ssra_runtime/guardrails/injection.py` & `libs/ssra_mcp/src/ssra_mcp/sanitiser.py` | Neither the runtime prompt-injection guard nor the MCP tool-output sanitiser detected or decoded **Unicode Tag block (`U+E0000`–`U+E007F`)** ASCII-smuggling steganography; MCP sanitiser also lacked HTML comment & zero-width stripping prior to `MCP06` contextual injection checks. | Upgraded `injection.py` to 7-pass normalization (`_decode_unicode_tag_steganography` + immediate `UNICODE_TAG_STEGANOGRAPHY` flag) and hardened `sanitiser.py` (`_BIDI_AND_STEGO_RE`, `_HTML_COMMENT_RE`, expanded `MCP06` patterns). |
| **Phase 2 — Agentic Memory (`ASI06`)** | `SEC-AG-02` | S1 | `services/agent-runtime/src/ssra_runtime/memory.py` | `strip_financial_figures_for_memory()` redacted PII, delimiters, and currency figures, but did not block prompt-injection / goal-hijack instructions or Unicode Tag steganography from persisting inside Tier 2 episodic memory (`EpisodicMemoryRecord` / Qdrant). | Hardened `strip_financial_figures_for_memory()` to invoke `check_prompt_injection()` and strip steganography; adversarial summaries are replaced with `[REDACTED_ADVERSARIAL_MEMORY_CONTENT]` before persistence (`OWASP ASI06`). |
| **Phase 3 — Data Governance & Data-BOM** | `GOV-01` | S2 | `tools/generate_sbom.py` | CycloneDX 1.6 `ssra-knowledge-snapshot` Data-BOM entry omitted dataset classification, `governance.owners`, locales, and ISO 42001 A.7 / RAGShield verification properties, and omitted `ssra-tax-facts-registry` as a hashed Data-BOM component. | Enriched `ssra-knowledge-snapshot` with full CycloneDX 1.6 `data[]` dataset governance metadata and added `ssra-tax-facts-registry` with immutable SHA-256 digest and owner metadata. |
| **Phase 4 — Falsification Gap Closure** | `GAP-01..03`, `GAP-05b` | S1/S2 | `injection.py`, `ingestion.py`, `sanitiser.py`, `memory.py`, `ingest_public_corpus.py` | Independent falsification reproduced `RAG-Pull` (`arXiv:2510.11195v2`) Unicode `Cf` soft-hyphen (`U+00AD`) bypasses, CSS hex escape (`\64 isplay:none`) bypass, unstripped Variation Selectors (`U+FE00`–`U+FE0F`, `U+E0100`–`U+E01EF`), and split payment-diversion memory fragments. | Enforced full Unicode category `Cf` + Variation Selector stripping & `UNICODE_VARIATION_SELECTOR_STEGO` blocking, CSS Syntax Level 3 hex-escape decoding + `aria-hidden`/`<style>` blocking, and split-instruction `ASI06` memory neutralization across all boundaries. |

---

## 2. Residual Open Governance Dependencies (Truthful Disposition)

The following controls remain **fail-closed (`503`/`403`)** in `SSRA_RUNTIME_MODE=production` pending formal SSRA sign-off:
- **`OQ-009` (Legal Retention & Taxpayer Secrecy):** Statutory retention periods, recording consent wording, and legal approval of `KnowledgeSnapshot` / `TaxFact` lifecycle remain pending SSRA Legal sign-off.
- **`OQ-015` (Durable Checkpoints & Authoritative Stores):** PostgreSQL RLS-enforced conversation checkpoints (`AsyncPostgresSaver`), durable outbox delivery, and production memory/audit persistence remain gated behind `SSRA_RUNTIME_MODE=production` fail-closed `503`.
- **`OQ-018` (Artifact & Model Trust Roots):** Production container targets and prod Compose remain weightless until SSRA ICT/SecOps approves sovereign signing roots and independent model provenance.
- **`OQ-019` (Offline Statutory Snapshot Lifecycle):** Browser-side signed offline statutory snapshots remain excluded pending SSRA signing/revocation authority.
