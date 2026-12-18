"""Knowledge retrieval adapter backed by published seed snapshot with Hybrid BM25+Trigram RRF, CRAG grading & bi-temporal supersession filtering."""

from __future__ import annotations

import functools
import json
import math
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any, Literal

import yaml
from ssra_core import (
    McpErrorCode,
    SSRAError,
    char_trigrams,
    expand_ssra_nra_synonyms,
    juba_today,
    normalize_south_sudan_search_text,
    tokenize_for_retrieval,
)

_SEED_CORPUS = Path(__file__).resolve().parents[4] / "knowledge" / "corpus" / "seed-documents.json"
_SOURCES_YAML = Path(__file__).resolve().parents[4] / "knowledge" / "sources.yaml"
_TERMBASE_YAML = Path(__file__).resolve().parents[4] / "ai" / "termbase" / "glossary.yaml"
_MANIFEST_JSON = (
    Path(__file__).resolve().parents[4] / "knowledge" / "snapshot-manifest-2026.10.1.json"
)
MAX_SEARCH_QUERY_CHARS = 512
MAX_SEARCH_TOP_K = 10

RetrievalGrade = Literal["CORRECT", "AMBIGUOUS", "INCORRECT"]

_BM25_K1 = 1.5
_BM25_B = 0.75
_RRF_K = 60
_MIN_TRIGRAM_SIMILARITY = 0.16
_MIN_BM25_RELEVANCE = 1.15
_STRONG_BM25_RELEVANCE = 2.6

# High-frequency corpus boilerplate words that alone cannot justify a non-abstained legal citation
_GENERIC_CORPUS_TERMS: frozenset[str] = frozenset(
    {
        "south",
        "sudan",
        "juba",
        "ssra",
        "nra",
        "revenue",
        "authority",
        "government",
        "national",
        "official",
        "tax",
        "taxes",
        "taxpayer",
        "taxpayers",
        "system",
        "act",
        "law",
        "south-sudan",
        "جنوب",
        "السودان",
        "هيئه",
        "ضريبه",
        "الضريبه",
        "ضرائب",
        "داريبا",
        "dariba",
        "ssra/nra",
    }
)


@dataclass(frozen=True)
class KnowledgeSearchResult:
    """Structured retrieval outcome with Corrective RAG (CRAG) sufficiency grading."""

    results: list[dict[str, Any]]
    retrieval_grade: RetrievalGrade
    top_relevance_score: float
    abstention_recommended: bool
    candidate_count: int


@functools.lru_cache(maxsize=2)
def _load_cached_termbase_terms(termbase_file: Path) -> tuple[dict[str, Any], ...]:
    raw = (
        yaml.safe_load(termbase_file.read_text(encoding="utf-8")) or {}
        if termbase_file.exists()
        else {}
    )
    return tuple(t for t in raw.get("terms", []) if isinstance(t, dict))


def _expand_query_with_termbase(query: str, termbase_file: Path = _TERMBASE_YAML) -> str:
    """Expand SSRA/NRA synonyms, English synonyms, Arabic variants, and South Sudan vernaculars via glossary.yaml."""
    expanded = expand_ssra_nra_synonyms(query)
    norm_q = normalize_south_sudan_search_text(expanded)
    extra: list[str] = []
    for entry in _load_cached_termbase_terms(termbase_file):
        en_term = str(entry.get("en", "")).strip()
        en_norm = normalize_south_sudan_search_text(en_term)
        if not en_term:
            continue
        matched = False
        # Match English synonyms_en
        raw_syns = entry.get("synonyms_en") or []
        if isinstance(raw_syns, list):
            for syn in raw_syns:
                syn_norm = normalize_south_sudan_search_text(str(syn))
                if syn_norm and syn_norm in norm_q:
                    matched = True
                    break
        # Match localized terms across Arabic (normalized), Juba Arabic, and Tier-C languages (folded)
        if not matched:
            for loc_key in ("ar", "pga", "din", "nus", "bfa", "zne", "shk"):
                loc_raw = str(entry.get(loc_key, "")).strip()
                if not loc_raw:
                    continue
                loc_norm = normalize_south_sudan_search_text(loc_raw)
                bare_norm = normalize_south_sudan_search_text(loc_raw.split("(", 1)[0].strip())
                if (loc_norm and loc_norm in norm_q) or (
                    len(bare_norm) >= 4 and bare_norm in norm_q
                ):
                    matched = True
                    break
        if matched and en_norm not in norm_q:
            extra.append(en_term)
    return f"{expanded} {' '.join(extra)}" if extra else expanded


@functools.lru_cache(maxsize=4)
def _load_cached_corpus_and_sources(
    corpus_file: Path, sources_file: Path
) -> tuple[str, tuple[dict[str, Any], ...], dict[str, dict[str, Any]]]:
    raw = json.loads(corpus_file.read_text(encoding="utf-8"))
    snapshot_version = str(raw.get("snapshot_version", "2026.10.1"))
    chunks = tuple(raw.get("chunks", []))
    sources_by_id: dict[str, dict[str, Any]] = {}
    if sources_file.exists():
        src_raw = yaml.safe_load(sources_file.read_text(encoding="utf-8")) or {}
        for s in src_raw.get("sources", []):
            if isinstance(s, dict) and "id" in s:
                sources_by_id[str(s["id"])] = s
    return snapshot_version, chunks, sources_by_id


@dataclass(frozen=True)
class _IndexedChunk:
    chunk: dict[str, Any]
    title_anchor_counts: Counter[str]
    content_counts: Counter[str]
    doc_len: int
    trigrams: frozenset[str]
    all_tokens: frozenset[str]


def _parse_iso_date_safe(raw: object) -> date | None:
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _compute_anchor_domain_boost(norm_query: str, anchor: str) -> float:
    """Compute bounded domain-anchor precision boost for South Sudan statutory sub-topics."""
    boost = 0.0
    is_tin_faq_query = any(
        k in norm_query
        for k in (
            "expire",
            "confidential",
            "cancel",
            "two tins",
            "legal status",
            "تنتهي صلاحيه",
            "سريه",
            "bikhlas",
            "sirri",
        )
    )
    is_tin_query = (
        any(
            k in norm_query
            for k in ("tin", "tasjil", "register", "الرقم الضريبي", "الرقم التعريفي")
        )
        and not is_tin_faq_query
    )
    is_tcc_query = any(
        k in norm_query
        for k in (
            "tcc",
            "tax compliance certificate",
            "tax clearance certificate",
            "شهاده الامتثال",
            "shahada ta imtisal",
        )
    )
    is_customs_query = any(
        k in norm_query
        for k in (
            "customs",
            "exchange rate",
            "boss",
            "جمارك",
            "سعر الصرف",
            "gamarik",
            "accreditation permit",
            "trade.eservices.gov.ss",
            "passenger baggage",
        )
    )
    is_bpt_query = any(
        k in norm_query
        for k in (
            "business profit tax",
            "bpt",
            "advance bpt",
            "rental investment",
            "ضريبه ارباح الاعمال",
            "dariba ta arbah",
        )
    )
    is_wht_query = any(
        k in norm_query
        for k in (
            "withholding tax",
            "government contractor",
            "mobile money commission",
            "end of service",
            "eosb",
        )
    )
    is_excise_query = any(
        k in norm_query
        for k in ("excise", "beer", "cigarettes", "tobacco", "perfumes", "passenger cars")
    )
    is_support_tools_query = any(
        k in norm_query for k in ("support@nra.gov.ss", "e-invoice-search", "helpdesk", "918806493")
    )
    is_einvoice_query = any(
        k in norm_query for k in ("b2b e-invoice", "e-invoice", "qr code", "purchases")
    )
    is_filing_manual_query = any(
        k in norm_query for k in ("forgot your tin", "excel", "tax-code template", "switch between")
    )
    is_ecustoms_manual_query = any(
        k in norm_query
        for k in (
            "customs.eservices.gov.ss",
            "ecustoms",
            "sad form 17a",
            "release note",
            "declaration stages",
            "customs declaration",
        )
    )
    is_faq_penalty_query = any(
        k in norm_query
        for k in (
            "installment",
            "extension",
            "late filing",
            "late payment",
            "underestimation",
            "penalty",
            "غرامه التاخير",
            "gharama",
        )
    )
    is_depreciation_query = any(
        k in norm_query
        for k in (
            "depreciation",
            "tangible property",
            "intangible property",
            "15 april",
            "quarterly advance",
        )
    )
    is_pit_nsif_query = any(
        k in norm_query
        for k in ("nsif", "social insurance", "pension deduction", "diplomatic", "8%")
    )

    if is_tin_faq_query and "FAQs-TIN-Validity-Confidentiality" in anchor:
        boost += 7.5
    if (
        is_tin_query
        and "TIN-Registration" in anchor
        and not is_tcc_query
        and not is_ecustoms_manual_query
        and not is_einvoice_query
    ):
        boost += 6.0
    if is_tcc_query and "TCC" in anchor:
        boost += 7.0
    if is_customs_query and "Customs-Valuation-FX" in anchor and not is_ecustoms_manual_query:
        boost += 6.5
    if is_bpt_query and "Business-Profit-Tax" in anchor:
        boost += 6.5
    if is_wht_query and "Withholding-Tax" in anchor:
        boost += 6.5
    if is_excise_query and "Excise-Tax-Schedule" in anchor:
        boost += 6.5
    if is_support_tools_query and "Official-Support-And-Verification-Tools" in anchor:
        boost += 6.5
    if is_einvoice_query and "B2B-EInvoice" in anchor:
        boost += 7.0
    if is_filing_manual_query and "Declaration-And-Filing" in anchor:
        boost += 7.0
    if is_ecustoms_manual_query and "eCustoms-Declaration" in anchor:
        boost += 7.5
    if is_faq_penalty_query and "Penalties-Extensions-And-Installments" in anchor:
        boost += 7.5
    if is_depreciation_query and "Depreciation-And-Quarterly-Advance-Tax" in anchor:
        boost += 7.5
    if is_pit_nsif_query and "PIT-Exemptions-And-8-Percent-NSIF" in anchor:
        boost += 7.5
    return boost


class KnowledgeCorpusAdapter:
    def __init__(self, corpus_path: Path | None = None, sources_path: Path | None = None) -> None:
        target = (corpus_path or _SEED_CORPUS).resolve()
        src_file = (sources_path or _SOURCES_YAML).resolve()
        snap_ver, chunks, sources_by_id = _load_cached_corpus_and_sources(target, src_file)
        self.snapshot_version: str = snap_ver
        self._chunks: list[dict[str, Any]] = list(chunks)
        self._sources_by_id: dict[str, dict[str, Any]] = dict(sources_by_id)
        self._indexed: list[_IndexedChunk] = []
        self._df: Counter[str] = Counter()
        self._avg_doc_len: float = 1.0
        self._build_hybrid_index()

    def _build_hybrid_index(self) -> None:
        """Build in-memory BM25 term-frequency and character-trigram indexes over normalized corpus chunks."""
        indexed: list[_IndexedChunk] = []
        df: Counter[str] = Counter()
        total_len = 0
        for chk in self._chunks:
            ta_text = f"{chk.get('doc_title', '')} {chk.get('section_anchor', '')}"
            content_text = str(chk.get("content", ""))
            ta_tokens = tokenize_for_retrieval(ta_text, drop_stopwords=True)
            content_tokens = tokenize_for_retrieval(content_text, drop_stopwords=True)
            ta_counts = Counter(ta_tokens)
            content_counts = Counter(content_tokens)
            all_toks = frozenset(ta_counts.keys()) | frozenset(content_counts.keys())
            for tok in all_toks:
                df[tok] += 1
            doc_len = max(1, len(ta_tokens) + len(content_tokens))
            total_len += doc_len
            trigrams = frozenset(char_trigrams(f"{ta_text} {content_text}"))
            indexed.append(
                _IndexedChunk(
                    chunk=chk,
                    title_anchor_counts=ta_counts,
                    content_counts=content_counts,
                    doc_len=doc_len,
                    trigrams=trigrams,
                    all_tokens=all_toks,
                )
            )
        self._indexed = indexed
        self._df = df
        self._avg_doc_len = total_len / max(1, len(indexed))

    def verify_manifest_integrity(self, manifest_path: Path | None = None) -> bool:
        """Verify loaded snapshot_version and chunk count against the published RAGShield manifest."""
        target = manifest_path or _MANIFEST_JSON
        if not target.exists():
            return False
        try:
            manifest = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        return (
            str(manifest.get("snapshot_version", "")) == self.snapshot_version
            and str(manifest.get("approval_state", "")) == "PUBLISHED"
            and int(manifest.get("counts", {}).get("chunks", -1)) == len(self._chunks)
            and len(str(manifest.get("checksum_sha256", ""))) == 64
        )

    def is_temporally_valid(self, chk: dict[str, Any], as_of: date) -> bool:
        """Enforce fail-closed bi-temporal validity & supersession filtering (MemStrata arXiv:2606.26511)."""
        approval_state = chk.get("approval_state")
        if approval_state is not None and str(approval_state).strip().upper() != "PUBLISHED":
            return False
        if chk.get("superseded_by"):
            return False
        eff_from_raw = chk.get("effective_from")
        if eff_from_raw is not None:
            eff_from = _parse_iso_date_safe(eff_from_raw)
            if eff_from is None or eff_from > as_of:
                return False
        eff_to_raw = chk.get("effective_to")
        if eff_to_raw is not None and str(eff_to_raw).strip() != "":
            eff_to = _parse_iso_date_safe(eff_to_raw)
            if eff_to is None or eff_to < as_of:
                return False

        doc_id = str(chk.get("doc_id", ""))
        src = self._sources_by_id.get(doc_id)
        if src is not None:
            if src.get("approval_state") != "PUBLISHED":
                return False
            s_from_raw = src.get("effective_from")
            if s_from_raw is not None:
                s_from = _parse_iso_date_safe(s_from_raw)
                if s_from is None or s_from > as_of:
                    return False
            s_to_raw = src.get("effective_to")
            if s_to_raw is not None and str(s_to_raw).strip() != "":
                s_to = _parse_iso_date_safe(s_to_raw)
                if s_to is None or s_to < as_of:
                    return False
        return True

    def _bm25_score(
        self,
        raw_query_tokens: list[str],
        expanded_tokens: list[str],
        item: _IndexedChunk,
    ) -> tuple[float, set[str]]:
        """Compute field-weighted Okapi BM25+ score with query-expansion & boilerplate weighting."""
        n_docs = max(1, len(self._indexed))
        raw_set = set(raw_query_tokens)
        score = 0.0
        matched_tokens: set[str] = set()
        seen_q = list(dict.fromkeys(expanded_tokens))
        for tok in seen_q:
            tf = (2.2 * item.title_anchor_counts.get(tok, 0)) + item.content_counts.get(tok, 0)
            if tf <= 0.0:
                continue
            matched_tokens.add(tok)
            df = self._df.get(tok, 1)
            idf = math.log(((n_docs - df + 0.5) / (df + 0.5)) + 1.0)
            denom = tf + _BM25_K1 * (1.0 - _BM25_B + _BM25_B * (item.doc_len / self._avg_doc_len))
            if tok in _GENERIC_CORPUS_TERMS:
                q_weight = 0.2
            elif tok in raw_set:
                q_weight = 1.0
            else:
                q_weight = 0.65
            score += q_weight * idf * ((tf * (_BM25_K1 + 1.0)) / max(1e-9, denom))
        return score, matched_tokens

    def search_knowledge_with_diagnostics(
        self,
        *,
        query: str,
        language: str = "en",
        top_k: int = 3,
        as_of: date | None = None,
        audience: str = "PUBLIC",
    ) -> KnowledgeSearchResult:
        """Execute Hybrid BM25 + Character-Trigram RRF retrieval with CRAG sufficiency grading & safe abstention."""
        target_date = as_of or juba_today()
        bounded_query = query.strip()[:MAX_SEARCH_QUERY_CHARS]
        bounded_top_k = max(1, min(int(top_k), MAX_SEARCH_TOP_K))
        if not bounded_query:
            return KnowledgeSearchResult(
                results=[],
                retrieval_grade="INCORRECT",
                top_relevance_score=0.0,
                abstention_recommended=True,
                candidate_count=0,
            )

        expanded_q = _expand_query_with_termbase(bounded_query)
        norm_expanded = normalize_south_sudan_search_text(expanded_q)
        raw_query_tokens = tokenize_for_retrieval(bounded_query, drop_stopwords=True)
        expanded_tokens = tokenize_for_retrieval(expanded_q, drop_stopwords=True)
        query_trigrams = char_trigrams(expanded_q)

        if not expanded_tokens and not query_trigrams:
            return KnowledgeSearchResult(
                results=[],
                retrieval_grade="INCORRECT",
                top_relevance_score=0.0,
                abstention_recommended=True,
                candidate_count=0,
            )

        # Discriminative tokens from the user's raw query (excluding corpus-wide boilerplate)
        discriminative_raw = [t for t in raw_query_tokens if t not in _GENERIC_CORPUS_TERMS]
        discriminative_expanded = [t for t in expanded_tokens if t not in _GENERIC_CORPUS_TERMS]

        bm25_candidates: list[tuple[float, str, _IndexedChunk, set[str], float]] = []
        trigram_candidates: list[tuple[float, str, _IndexedChunk]] = []

        for item in self._indexed:
            chk = item.chunk
            if str(chk.get("audience", "PUBLIC")).strip().upper() != audience.strip().upper():
                continue
            if not self.is_temporally_valid(chk, target_date):
                continue

            cid = str(chk.get("id", ""))
            bm25, matched = self._bm25_score(raw_query_tokens, expanded_tokens, item)
            anchor_boost = _compute_anchor_domain_boost(
                norm_expanded, str(chk.get("section_anchor", ""))
            )

            # Character-trigram cosine similarity for Arabic clitics & South Sudan orthography variants
            tri_sim = 0.0
            if query_trigrams and item.trigrams:
                overlap = len(query_trigrams & item.trigrams)
                if overlap > 0:
                    tri_sim = overlap / math.sqrt(len(query_trigrams) * len(item.trigrams))

            # Reject candidates that only match generic corpus boilerplate or a single incidental
            # non-statutory word out of a multi-term out-of-corpus query (CRAG precision gate)
            matched_discriminative = matched - _GENERIC_CORPUS_TERMS
            disc_coverage = (
                len(matched_discriminative & set(discriminative_raw)) / len(discriminative_raw)
                if discriminative_raw
                else 1.0
            )
            passes_discriminative_gate = bool(
                anchor_boost > 0.0
                or not discriminative_raw
                or (len(matched_discriminative) >= 2 and (disc_coverage >= 0.4 or bm25 >= 3.5))
                or (
                    len(matched_discriminative) == 1
                    and len(discriminative_raw) == 1
                    and bm25 >= _MIN_BM25_RELEVANCE
                )
                or (len(matched_discriminative) == 1 and bm25 >= 3.6 and disc_coverage >= 0.5)
            )
            has_genuine_signal = bool(
                anchor_boost > 0.0
                or (passes_discriminative_gate and bm25 >= _MIN_BM25_RELEVANCE)
                or (
                    passes_discriminative_gate
                    and tri_sim >= _MIN_TRIGRAM_SIMILARITY
                    and (matched_discriminative or not discriminative_expanded)
                )
            )
            if not has_genuine_signal:
                continue

            if bm25 > 0.0 or anchor_boost > 0.0:
                bm25_candidates.append((bm25 + anchor_boost, cid, item, matched, anchor_boost))
            if tri_sim >= _MIN_TRIGRAM_SIMILARITY:
                trigram_candidates.append((tri_sim, cid, item))

        if not bm25_candidates and not trigram_candidates:
            return KnowledgeSearchResult(
                results=[],
                retrieval_grade="INCORRECT",
                top_relevance_score=0.0,
                abstention_recommended=True,
                candidate_count=0,
            )

        bm25_candidates.sort(key=lambda row: (-row[0], row[1]))
        trigram_candidates.sort(key=lambda row: (-row[0], row[1]))

        rrf_scores: dict[str, float] = {}
        raw_relevance: dict[str, float] = {}
        by_id: dict[str, dict[str, Any]] = {}

        for rank_idx, (combined_lex, cid, item, _matched, _boost) in enumerate(
            bm25_candidates, start=1
        ):
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (1.0 / (_RRF_K + rank_idx))
            raw_relevance[cid] = max(raw_relevance.get(cid, 0.0), combined_lex)
            by_id[cid] = item.chunk

        for rank_idx, (tri_sim, cid, item) in enumerate(trigram_candidates, start=1):
            rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (0.85 / (_RRF_K + rank_idx))
            raw_relevance[cid] = max(raw_relevance.get(cid, 0.0), tri_sim * 10.0)
            by_id[cid] = item.chunk

        # Combine RRF rank fusion with normalized raw lexical/anchor strength and a bounded same-locale
        # tie-breaker so localized chunks win for matching topics without outranking stronger topic hits.
        fused: list[tuple[float, float, str, dict[str, Any]]] = []
        for cid, rrf in rrf_scores.items():
            chk = by_id[cid]
            rel = raw_relevance.get(cid, 0.0)
            locale_bonus = (
                0.0045
                if (chk.get("language") == language and rel >= 4.0)
                else (0.0015 if chk.get("language") == language else 0.0)
            )
            final_score = rrf + (0.0025 * min(rel, 25.0)) + locale_bonus
            fused.append((final_score, rel, cid, chk))

        fused.sort(key=lambda row: (-row[0], row[2]))
        top_rel = fused[0][1]

        # Corrective RAG (CRAG) sufficiency grade
        if top_rel >= _STRONG_BM25_RELEVANCE:
            grade: RetrievalGrade = "CORRECT"
        elif top_rel >= _MIN_BM25_RELEVANCE:
            grade = "AMBIGUOUS"
        else:
            return KnowledgeSearchResult(
                results=[],
                retrieval_grade="INCORRECT",
                top_relevance_score=round(top_rel, 4),
                abstention_recommended=True,
                candidate_count=0,
            )

        out_chunks: list[dict[str, Any]] = []
        for final_score, rel, _cid, chk in fused[:bounded_top_k]:
            enriched = dict(chk)
            enriched["snapshot_version"] = self.snapshot_version
            enriched["approval_state"] = "PUBLISHED"
            enriched["retrieval_score"] = round(rel, 4)
            enriched["rrf_score"] = round(final_score, 6)
            out_chunks.append(enriched)

        return KnowledgeSearchResult(
            results=out_chunks,
            retrieval_grade=grade,
            top_relevance_score=round(top_rel, 4),
            abstention_recommended=False,
            candidate_count=len(fused),
        )

    def search_knowledge(
        self,
        *,
        query: str,
        language: str = "en",
        top_k: int = 3,
        as_of: date | None = None,
    ) -> list[dict[str, Any]]:
        """Return published, bi-temporally valid knowledge chunks ranked by Hybrid BM25+Trigram RRF (empty on no match)."""
        return self.search_knowledge_with_diagnostics(
            query=query,
            language=language,
            top_k=top_k,
            as_of=as_of,
        ).results

    def get_section(
        self,
        *,
        section_anchor: str,
        language: str | None = None,
        as_of: date | None = None,
    ) -> dict[str, Any]:
        target_date = as_of or juba_today()
        clean_anchor = section_anchor.strip()
        matches = [
            chk
            for chk in self._chunks
            if (chk["section_anchor"] == clean_anchor or chk["id"] == clean_anchor)
            and self.is_temporally_valid(chk, target_date)
        ]
        if matches:
            if language:
                for chk in matches:
                    if chk.get("language") == language:
                        return chk
            return matches[0]
        raise SSRAError(
            McpErrorCode.NOT_FOUND,
            f"Knowledge section '{section_anchor}' not found or superseded in published snapshot {self.snapshot_version}",
            status_code=404,
        )

    def get_document_section(self, *, chunk_id: str) -> dict[str, Any]:
        return self.get_section(section_anchor=chunk_id)

    def list_forms(self) -> list[dict[str, str]]:
        return [
            {
                "form_code": "ETAX-TIN-01",
                "title": "Online TIN Registration Application (Individual / Business / NGO)",
                "portal_url": "https://etax.nra.gov.ss/",
            },
            {
                "form_code": "ETAX-PAYE-M01",
                "title": "Monthly Personal Income Tax (PAYE) Return",
                "portal_url": "https://etax.nra.gov.ss/",
            },
            {
                "form_code": "ETAX-TCC-01",
                "title": "Tax Compliance Certificate (TCC) Electronic Application",
                "portal_url": "https://etax.nra.gov.ss/",
            },
            {
                "form_code": "ECUSTOMS-SAD-17A",
                "title": "eCustoms Single Administrative Document (SAD Form 17A) Declaration",
                "portal_url": "https://customs.eservices.gov.ss/",
            },
        ]

    def get_office_info(self, *, office_code: str = "JUBA_HQ") -> dict[str, Any]:
        """Return official SSRA office metadata and Africa/Juba operating hours by office_code."""
        offices = {
            "JUBA_HQ": {
                "office_code": "JUBA_HQ",
                "name": "SSRA Headquarters & Domestic Tax Office — Juba",
                "city": "Juba",
                "timezone": "Africa/Juba (UTC+02:00)",
                "hours": "Monday–Friday, 08:00–17:00 EAT",
                "portal_url": "https://etax.nra.gov.ss/",
            },
            "NIMULE_CUSTOMS": {
                "office_code": "NIMULE_CUSTOMS",
                "name": "SSRA Nimule Border Customs Station",
                "city": "Nimule",
                "timezone": "Africa/Juba (UTC+02:00)",
                "hours": "Daily border operations (Administrative desk Mon–Fri 08:00–17:00 EAT)",
                "portal_url": "https://customs.eservices.gov.ss/",
            },
            "WAU_BRANCH": {
                "office_code": "WAU_BRANCH",
                "name": "SSRA Western Bahr el Ghazal Regional Tax Office — Wau",
                "city": "Wau",
                "timezone": "Africa/Juba (UTC+02:00)",
                "hours": "Monday–Friday, 08:00–17:00 EAT",
                "portal_url": "https://etax.nra.gov.ss/",
            },
            "MALAKAL_BRANCH": {
                "office_code": "MALAKAL_BRANCH",
                "name": "SSRA Upper Nile Regional Tax Office — Malakal",
                "city": "Malakal",
                "timezone": "Africa/Juba (UTC+02:00)",
                "hours": "Monday–Friday, 08:00–17:00 EAT",
                "portal_url": "https://etax.nra.gov.ss/",
            },
        }
        office = offices.get(office_code.strip().upper())
        if office is None:
            raise SSRAError(
                McpErrorCode.NOT_FOUND,
                f"Office '{office_code}' not found in SSRA directory",
                status_code=404,
            )
        return office
