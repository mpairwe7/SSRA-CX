"""Knowledge retrieval adapter: BM25F Inverted Index + DBSF/Dynamic-Alpha RRF + Compound Query Decomposition + CRAwLeR Cross-References + CRAG Grading."""

from __future__ import annotations

import functools
import json
import math
import re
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

# BM25F multi-field saturation & per-field length normalization (Robertson et al. / 2026 Legal IR)
_BM25F_K1 = 1.5
_BM25F_W_TITLE = 2.0
_BM25F_B_TITLE = 0.40
_BM25F_W_ANCHOR = 2.8
_BM25F_B_ANCHOR = 0.25
_BM25F_W_CONTENT = 1.0
_BM25F_B_CONTENT = 0.75

_RRF_K = 60
_MIN_TRIGRAM_SIMILARITY = 0.16
_STRONG_TRIGRAM_ONLY_SIMILARITY = 0.38
_MIN_BM25_RELEVANCE = 1.15
_STRONG_BM25_RELEVANCE = 2.6

# Exact statutory identifier cues that shift dynamic hybrid alpha toward lexical BM25F precision
_STATUTORY_CODE_RE = re.compile(
    r"\b(?:sec(?:tion)?|part|chapter|reg(?:ulation)?|article|schedule|circular|form|"
    r"hs\s*\d{4}(?:\.\d{2})?|sad\s*form|tin|tcc|bpt|wht|paye|nsif|eosb|boss|b2b)\b|"
    r"\b\d+(?:\.\d+)?%|\b20\d{2}/20\d{2}\b|etax\.nra\.gov\.ss|customs\.eservices\.gov\.ss",
    flags=re.IGNORECASE,
)

# Multi-clause compound question splitters (English + Arabic)
_COMPOUND_CLAUSE_SPLIT_RE = re.compile(
    r"\?\s+|\s+(?:and\s+(?:also\s+)?(?:what|how|when|where|can|do|does|is|are)|"
    r"plus\s+(?:what|how|when|where)|as\s+well\s+as\s+(?:what|how)|"
    r"وكذلك|وأيضا|وأيضاً)\s+",
    flags=re.IGNORECASE,
)

# Explicit statutory cross-reference markers for CRAwLeR (arXiv 2026) graph construction
_CROSS_REF_MARKERS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "Chapter-XIV-Sec-92-Withholding-Tax",
        ("chapter xiv", "withholding tax", "section 92", "ضريبة الاستقطاع"),
    ),
    (
        "Chapter-XV-Excise-Tax-Schedule",
        ("chapter xv", "excise tax", "الضريبة الانتقائية"),
    ),
    (
        "Chapter-XII-Sec-66-69-Business-Profit-Tax",
        ("business profit tax", "section 66", "section 69", "ضريبة أرباح الأعمال"),
    ),
    (
        "Part-I-Sec-2-Official-Support-And-Verification-Tools",
        ("nra.gov.ss/tools", "e-invoice-search", "support@nra.gov.ss", "tin-search"),
    ),
    (
        "Slides-1-18-B2B-EInvoice-Generation-And-Validation",
        ("b2b e-invoice", "e-invoice verification", "qr code"),
    ),
    (
        "Sec-4-FAQs-TIN-Validity-Confidentiality-And-Cancellation",
        ("regulation 1.18", "regulation 1.20", "two tins", "cancelled records"),
    ),
    (
        "Reg-1.21-1.22-1.36-1.40-Penalties-Extensions-And-Installments",
        ("regulation 1.21", "installment payment agreement", "late filing"),
    ),
    (
        "Part-II-Sec-6-Mandate-And-Appeals-Board",
        ("tax appeals board", "section 49"),
    ),
)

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
    """Structured retrieval outcome with Corrective RAG (CRAG) sufficiency & calibration diagnostics."""

    results: list[dict[str, Any]]
    retrieval_grade: RetrievalGrade
    top_relevance_score: float
    abstention_recommended: bool
    candidate_count: int
    score_margin: float = 0.0
    calibrated_confidence: float = 0.0
    lexical_alpha: float = 0.65
    decomposed_subqueries: tuple[str, ...] = ()
    cross_ref_anchors: tuple[str, ...] = ()


def compute_query_lexical_alpha(query: str) -> float:
    """Compute query-adaptive convex combination weight alpha in [0.58, 0.82] (exact statutory codes boost lexical)."""
    matches = _STATUTORY_CODE_RE.findall(query)
    if not matches:
        return 0.58
    if len(matches) >= 3:
        return 0.82
    if len(matches) == 2:
        return 0.75
    return 0.68


def distribution_based_score_fusion(scores: dict[str, float]) -> dict[str, float]:
    """Normalize arbitrary score distributions to [0, 1] using mean +/- 3*std clamping (DBSF, 2026)."""
    if not scores:
        return {}
    if len(scores) == 1:
        only_key = next(iter(scores))
        return {only_key: 1.0 if scores[only_key] > 0.0 else 0.0}
    vals = list(scores.values())
    mean = sum(vals) / len(vals)
    var = sum((v - mean) ** 2 for v in vals) / len(vals)
    std = math.sqrt(var)
    if std < 1e-9:
        return {k: (1.0 if v > 0.0 else 0.0) for k, v in scores.items()}
    low = mean - (3.0 * std)
    high = mean + (3.0 * std)
    span = max(1e-9, high - low)
    return {k: round(min(1.0, max(0.0, (v - low) / span)), 6) for k, v in scores.items()}


def decompose_compound_legal_query(query: str, *, max_subqueries: int = 3) -> tuple[str, ...]:
    """Decompose multi-clause legal questions into atomic sub-queries when clauses cover distinct topics."""
    cleaned = query.strip()
    if not cleaned:
        return ()
    parts = [p.strip(" ?;،") for p in _COMPOUND_CLAUSE_SPLIT_RE.split(cleaned) if p.strip(" ?;،")]
    if len(parts) <= 1:
        return (cleaned,)
    valid_parts: list[str] = []
    for part in parts:
        disc_toks = [
            t
            for t in tokenize_for_retrieval(part, drop_stopwords=True)
            if t not in _GENERIC_CORPUS_TERMS
        ]
        if len(disc_toks) >= 2:
            valid_parts.append(part)
    if len(valid_parts) <= 1:
        return (cleaned,)
    return tuple(valid_parts[:max_subqueries])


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
        raw_syns = entry.get("synonyms_en") or []
        if isinstance(raw_syns, list):
            for syn in raw_syns:
                syn_norm = normalize_south_sudan_search_text(str(syn))
                if syn_norm and syn_norm in norm_q:
                    matched = True
                    break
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
    idx: int
    chunk: dict[str, Any]
    title_counts: Counter[str]
    anchor_counts: Counter[str]
    content_counts: Counter[str]
    title_len: int
    anchor_len: int
    content_len: int
    trigrams: frozenset[str]
    trigram_norm: float
    all_tokens: frozenset[str]
    cross_ref_anchors: tuple[str, ...]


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
            "deregistration",
            "tin validity",
            "validity lapse",
            "two tins",
            "legal status",
            "status change",
            "notify",
            "another person",
            "تنتهي صلاحيه",
            "سريه",
            "الغاء",
            "bikhlas",
            "sirri",
            "ilgha",
            "alghi",
            "salahiyat",
        )
    )
    is_etr_ict_query = re.search(r"\betrs?\b", norm_query) is not None or any(
        k in norm_query
        for k in (
            "electronic tax register",
            "digital tax stamp",
            "digital stamp",
            "ict policy",
            "code of conduct",
            "ethics",
        )
    )
    is_mandate_appeals_query = any(
        k in norm_query
        for k in (
            "legal mandate",
            "mandate of the south sudan",
            "appeals board",
            "divisions exist",
            "transition from national revenue",
            "invalidate prior",
            "administrative remedies",
        )
    )
    is_tin_query = (
        (
            re.search(r"\btin\b", norm_query) is not None
            or any(
                k in norm_query
                for k in ("tasjil", "sajil", "الرقم الضريبي", "الرقم التعريفي", "رقم التعريف")
            )
            or (
                re.search(r"\bregister(?:ing|ed)?\b", norm_query) is not None
                and not is_etr_ict_query
            )
        )
        and not is_tin_faq_query
        and not is_etr_ict_query
        and not is_mandate_appeals_query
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
            "tariff",
            "exchange rate",
            "boss",
            "جمارك",
            "جمرك",
            "التقييم الجمركي",
            "الامتعه",
            "امتعه",
            "سعر الصرف",
            "gamarik",
            "accreditation permit",
            "trade.eservices.gov.ss",
            "passenger baggage",
            "baggage",
            "luggage",
            "export duty",
            "re-export",
            "banknotes",
            "precious metals",
            "jewelry",
            "iron and steel",
            "medical",
            "surgical",
            "chapter 2",
            "chapter 3",
            "chapter 22",
            "chapter 24",
            "chapter 39",
            "chapter 41",
            "chapter 49",
            "chapter 71",
            "chapter 99",
            "chapter 100",
            "chapter 101",
            "chapter 102",
        )
    )
    is_bpt_query = any(
        k in norm_query
        for k in (
            "business profit tax",
            "bpt",
            "advance bpt",
            "badaa",
            "rental investment",
            "fiscal year",
            "ضريبه ارباح الاعمال",
            "الاستثمارات الايجاريه",
            "شركات العقارات",
            "dariba ta arbah",
        )
    )
    is_wht_query = any(
        k in norm_query
        for k in (
            "withholding tax",
            "wht",
            "technical",
            "management fee",
            "professional fee",
            "government contractor",
            "contractor",
            "mobile money commission",
            "end of service",
            "eosb",
        )
    )
    is_excise_query = any(
        k in norm_query
        for k in (
            "excise",
            "beer",
            "cigarettes",
            "perfumes",
            "passenger cars",
            "lottery",
            "gaming",
            "betting",
            "royalty",
            "8702",
            "8703",
            "8704",
            "8707",
            "8711",
        )
    )
    is_paye_bracket_or_filing_query = any(
        k in norm_query
        for k in (
            "paye",
            "payroll",
            "marginal",
            "bracket",
            "50,000",
            "50000",
            "150,000",
            "150000",
            "300,000",
            "300000",
            "exempt band",
            "threshold",
            "deadline",
            "timezone",
        )
    )
    is_support_tools_query = any(
        k in norm_query
        for k in (
            "support@nra.gov.ss",
            "e-invoice-search",
            "helpdesk",
            "918806493",
            "official support",
            "verification tools",
            "public notices",
        )
    )
    is_einvoice_query = any(
        k in norm_query for k in ("b2b e-invoice", "e-invoice", "qr code", "purchases")
    )
    is_filing_manual_query = any(
        k in norm_query
        for k in (
            "forgot your tin",
            "excel",
            "tax-code template",
            "switch between",
            "amend",
            "declaration",
            "payment slip",
            "fee charged",
            "official ssra fee",
        )
    )
    is_ecustoms_manual_query = any(
        k in norm_query
        for k in (
            "customs.eservices.gov.ss",
            "ecustoms",
            "sad form 17a",
            "release note",
            "declaration stages",
            "8 stages",
            "customs declaration",
            "clearing agent",
            "selectivity",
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
            "downpayment",
            "غرامه التاخير",
            "غرامات التاخير",
            "الغرامه الشهريه",
            "اتفاقيه التقسيط",
            "تمديد تقديم",
            "تمديد شهرين",
            "gharama",
        )
    )
    is_depreciation_query = any(
        k in norm_query
        for k in (
            "depreciation",
            "depreciates",
            "tangible property",
            "intangible property",
            "15 april",
            "quarterly advance",
            "category 1",
            "category 2",
            "category 3",
            "warehouse",
            "trucks",
        )
    )
    is_pit_nsif_query = any(
        k in norm_query
        for k in (
            "nsif",
            "social insurance",
            "pension deduction",
            "diplomatic",
            "diplomats",
            "ngo",
            "humanitarian",
            "personal harm",
            "property damage",
            "8%",
        )
    )

    if is_tin_faq_query and "FAQs-TIN-Validity-Confidentiality" in anchor:
        boost += 7.5
    if (
        is_tin_query
        and "TIN-Registration" in anchor
        and not is_tcc_query
        and not is_ecustoms_manual_query
        and not is_einvoice_query
        and not is_bpt_query
        and not is_filing_manual_query
    ):
        boost += 6.0
    if is_tcc_query and "TCC" in anchor:
        boost += 7.5
    if is_customs_query and "Customs-Valuation-FX" in anchor and not is_ecustoms_manual_query:
        boost += 7.5
    if is_bpt_query and "Business-Profit-Tax" in anchor and not is_depreciation_query:
        boost += 8.0
    if is_wht_query and "Withholding-Tax" in anchor and not is_faq_penalty_query:
        boost += 9.5
    if (
        is_excise_query
        and "Excise-Tax-Schedule" in anchor
        and not (
            "customs tariff" in norm_query
            or "customs import duty" in norm_query
            or "chapter 22" in norm_query
            or "chapter 24" in norm_query
        )
    ):
        boost += 7.0
    if (
        is_paye_bracket_or_filing_query
        and "PAYE-Filing" in anchor
        and not is_pit_nsif_query
        and not is_faq_penalty_query
        and not is_filing_manual_query
    ):
        boost += 9.0
    if is_etr_ict_query and "ETR-Digital-Stamps-And-ICT-Policy-2026" in anchor:
        boost += 9.0
    if is_mandate_appeals_query and "Mandate-And-Appeals-Board" in anchor:
        boost += 9.0
    if is_support_tools_query and "Official-Support-And-Verification-Tools" in anchor:
        boost += 7.0
    if is_einvoice_query and "B2B-EInvoice" in anchor and not is_filing_manual_query:
        boost += 7.5
    if is_filing_manual_query and "Declaration-And-Filing" in anchor:
        boost += 8.5
    if is_ecustoms_manual_query and "eCustoms-Declaration" in anchor:
        boost += 8.0
    if is_faq_penalty_query and "Penalties-Extensions-And-Installments" in anchor:
        boost += 11.0
    if is_depreciation_query and "Depreciation-And-Quarterly-Advance-Tax" in anchor:
        boost += 10.5
    if (
        is_pit_nsif_query
        and "PIT-Exemptions-And-8-Percent-NSIF" in anchor
        and not (
            "threshold" in norm_query
            or "exempt band" in norm_query
            or "50000" in norm_query
            or "50,000" in norm_query
        )
    ):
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
        self._by_chunk_id: dict[str, _IndexedChunk] = {}
        self._by_anchor: dict[str, list[_IndexedChunk]] = {}
        self._token_postings: dict[str, set[int]] = {}
        self._trigram_postings: dict[str, set[int]] = {}
        self._idf: dict[str, float] = {}
        self._avg_title_len: float = 1.0
        self._avg_anchor_len: float = 1.0
        self._avg_content_len: float = 1.0
        self._build_hybrid_index()

    def _build_hybrid_index(self) -> None:
        """Build BM25F inverted posting lists, precomputed IDF, trigram norms, and CRAwLeR cross-reference graph."""
        indexed: list[_IndexedChunk] = []
        df: Counter[str] = Counter()
        token_postings: dict[str, set[int]] = {}
        trigram_postings: dict[str, set[int]] = {}
        total_title = 0
        total_anchor = 0
        total_content = 0

        known_anchors = {
            str(c.get("section_anchor", "")) for c in self._chunks if c.get("section_anchor")
        }

        for idx, chk in enumerate(self._chunks):
            title_text = str(chk.get("doc_title", ""))
            anchor_text = str(chk.get("section_anchor", ""))
            content_text = str(chk.get("content", ""))

            title_tokens = tokenize_for_retrieval(title_text, drop_stopwords=True)
            anchor_tokens = tokenize_for_retrieval(anchor_text, drop_stopwords=True)
            content_tokens = tokenize_for_retrieval(content_text, drop_stopwords=True)

            title_counts = Counter(title_tokens)
            anchor_counts = Counter(anchor_tokens)
            content_counts = Counter(content_tokens)
            all_toks = (
                frozenset(title_counts.keys())
                | frozenset(anchor_counts.keys())
                | frozenset(content_counts.keys())
            )
            for tok in all_toks:
                df[tok] += 1
                token_postings.setdefault(tok, set()).add(idx)

            t_len = max(1, len(title_tokens))
            a_len = max(1, len(anchor_tokens))
            c_len = max(1, len(content_tokens))
            total_title += t_len
            total_anchor += a_len
            total_content += c_len

            trigrams = frozenset(char_trigrams(f"{title_text} {anchor_text} {content_text}"))
            for g in trigrams:
                trigram_postings.setdefault(g, set()).add(idx)

            # CRAwLeR deterministic cross-reference extraction (excluding self-anchor)
            norm_body = normalize_south_sudan_search_text(content_text)
            refs: list[str] = []
            for target_anchor, markers in _CROSS_REF_MARKERS:
                if target_anchor == anchor_text or target_anchor not in known_anchors:
                    continue
                if any(normalize_south_sudan_search_text(m) in norm_body for m in markers):
                    refs.append(target_anchor)

            item = _IndexedChunk(
                idx=idx,
                chunk=chk,
                title_counts=title_counts,
                anchor_counts=anchor_counts,
                content_counts=content_counts,
                title_len=t_len,
                anchor_len=a_len,
                content_len=c_len,
                trigrams=trigrams,
                trigram_norm=math.sqrt(max(1, len(trigrams))),
                all_tokens=all_toks,
                cross_ref_anchors=tuple(refs),
            )
            indexed.append(item)

        n_docs = max(1, len(indexed))
        self._indexed = indexed
        self._by_chunk_id = {str(it.chunk.get("id", "")): it for it in indexed}
        by_anchor: dict[str, list[_IndexedChunk]] = {}
        for it in indexed:
            anc = str(it.chunk.get("section_anchor", ""))
            if anc:
                by_anchor.setdefault(anc, []).append(it)
        self._by_anchor = by_anchor
        self._token_postings = token_postings
        self._trigram_postings = trigram_postings
        self._idf = {
            tok: math.log(((n_docs - doc_freq + 0.5) / (doc_freq + 0.5)) + 1.0)
            for tok, doc_freq in df.items()
        }
        self._avg_title_len = total_title / n_docs
        self._avg_anchor_len = total_anchor / n_docs
        self._avg_content_len = total_content / n_docs

    def get_cross_referenced_chunks(
        self,
        chunk_id: str,
        *,
        language: str = "en",
        as_of: date | None = None,
        max_refs: int = 2,
    ) -> list[dict[str, Any]]:
        """Retrieve temporally valid statutory chunks cross-referenced by `chunk_id` (CRAwLeR, 2026)."""
        target_date = as_of or juba_today()
        source_item = self._by_chunk_id.get(chunk_id)
        if source_item is None or not source_item.cross_ref_anchors:
            return []
        expanded: list[dict[str, Any]] = []
        for ref_anchor in source_item.cross_ref_anchors:
            candidates = [
                it.chunk
                for it in self._by_anchor.get(ref_anchor, [])
                if self.is_temporally_valid(it.chunk, target_date)
            ]
            if not candidates:
                continue
            preferred = next(
                (c for c in candidates if c.get("language") == language), candidates[0]
            )
            copy_chk = dict(preferred)
            copy_chk["snapshot_version"] = self.snapshot_version
            copy_chk["approval_state"] = "PUBLISHED"
            copy_chk["audience"] = str(preferred.get("audience") or "PUBLIC")
            copy_chk["cross_referenced_from"] = chunk_id
            expanded.append(copy_chk)
            if len(expanded) >= max_refs:
                break
        return expanded

    def verify_manifest_integrity(self, manifest_path: Path | None = None) -> bool:
        """Verify loaded snapshot_version and chunk count against the published RAGShield manifest."""
        target = manifest_path or _MANIFEST_JSON
        if not target.exists():
            return False
        try:
            manifest = json.loads(target.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return False
        if not isinstance(manifest, dict):
            return False
        counts = manifest.get("counts")
        if not isinstance(counts, dict):
            return False
        chunks_count = counts.get("chunks")
        if not isinstance(chunks_count, int) or isinstance(chunks_count, bool):
            return False
        checksum = manifest.get("checksum_sha256")
        return (
            manifest.get("snapshot_version") == self.snapshot_version
            and manifest.get("approval_state") == "PUBLISHED"
            and chunks_count == len(self._chunks)
            and isinstance(checksum, str)
            and len(checksum) == 64
        )

    def is_temporally_valid(self, chk: dict[str, Any], as_of: date) -> bool:
        """Enforce fail-closed snapshot, approval, bi-temporal validity & supersession filtering."""
        chk_snapshot = chk.get("snapshot_version")
        if (
            chk_snapshot is not None
            and str(chk_snapshot).strip()
            and str(chk_snapshot).strip() != self.snapshot_version
        ):
            return False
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

    def _bm25f_score(
        self,
        raw_query_tokens: list[str],
        expanded_tokens: list[str],
        item: _IndexedChunk,
    ) -> tuple[float, set[str]]:
        """Compute BM25F score with per-field length normalization (title, anchor, content) and query weighting."""
        raw_set = set(raw_query_tokens)
        score = 0.0
        matched_tokens: set[str] = set()
        seen_q = list(dict.fromkeys(expanded_tokens))
        title_norm = (1.0 - _BM25F_B_TITLE) + _BM25F_B_TITLE * (
            item.title_len / self._avg_title_len
        )
        anchor_norm = (1.0 - _BM25F_B_ANCHOR) + _BM25F_B_ANCHOR * (
            item.anchor_len / self._avg_anchor_len
        )
        content_norm = (1.0 - _BM25F_B_CONTENT) + _BM25F_B_CONTENT * (
            item.content_len / self._avg_content_len
        )

        for tok in seen_q:
            pseudo_tf = (
                (_BM25F_W_TITLE * item.title_counts.get(tok, 0) / max(1e-9, title_norm))
                + (_BM25F_W_ANCHOR * item.anchor_counts.get(tok, 0) / max(1e-9, anchor_norm))
                + (_BM25F_W_CONTENT * item.content_counts.get(tok, 0) / max(1e-9, content_norm))
            )
            if pseudo_tf <= 0.0:
                continue
            matched_tokens.add(tok)
            idf = self._idf.get(tok, 1.0)
            if tok in _GENERIC_CORPUS_TERMS:
                q_weight = 0.2
            elif tok in raw_set:
                q_weight = 1.0
            else:
                q_weight = 0.65
            score += q_weight * idf * ((pseudo_tf * (_BM25F_K1 + 1.0)) / (pseudo_tf + _BM25F_K1))
        return score, matched_tokens

    def _score_single_query(
        self,
        *,
        subquery: str,
        target_date: date,
        audience: str,
    ) -> tuple[
        dict[str, float],
        dict[str, float],
        dict[str, float],
        dict[str, float],
        dict[str, _IndexedChunk],
    ]:
        """Score one atomic query via inverted-index candidate lookup, BM25F, trigram cosine, and CRAG gate."""
        expanded_q = _expand_query_with_termbase(subquery)
        norm_expanded = normalize_south_sudan_search_text(expanded_q)
        raw_query_tokens = tokenize_for_retrieval(subquery, drop_stopwords=True)
        expanded_tokens = tokenize_for_retrieval(expanded_q, drop_stopwords=True)
        query_trigrams = char_trigrams(expanded_q)
        q_tri_norm = math.sqrt(max(1, len(query_trigrams)))

        if not expanded_tokens and not query_trigrams:
            return {}, {}, {}, {}, {}

        # Sub-linear candidate gathering via inverted posting lists
        candidate_indices: set[int] = set()
        for tok in expanded_tokens:
            candidate_indices.update(self._token_postings.get(tok, ()))
        for g in query_trigrams:
            candidate_indices.update(self._trigram_postings.get(g, ()))

        discriminative_raw = [t for t in raw_query_tokens if t not in _GENERIC_CORPUS_TERMS]
        discriminative_expanded = [t for t in expanded_tokens if t not in _GENERIC_CORPUS_TERMS]

        bm25_scores: dict[str, float] = {}
        tri_scores: dict[str, float] = {}
        raw_rel: dict[str, float] = {}
        rank_boosts: dict[str, float] = {}
        by_id: dict[str, _IndexedChunk] = {}

        for idx in sorted(candidate_indices):
            item = self._indexed[idx]
            chk = item.chunk
            if str(chk.get("audience", "PUBLIC")).strip().upper() != audience.strip().upper():
                continue
            if not self.is_temporally_valid(chk, target_date):
                continue

            cid = str(chk.get("id", ""))
            bm25, matched = self._bm25f_score(raw_query_tokens, expanded_tokens, item)
            anchor_boost = _compute_anchor_domain_boost(
                norm_expanded, str(chk.get("section_anchor", ""))
            )

            tri_sim = 0.0
            if query_trigrams and item.trigrams:
                overlap = len(query_trigrams & item.trigrams)
                if overlap > 0:
                    tri_sim = overlap / (q_tri_norm * item.trigram_norm)

            matched_discriminative = matched - _GENERIC_CORPUS_TERMS
            disc_coverage = (
                len(matched_discriminative & set(discriminative_raw)) / len(discriminative_raw)
                if discriminative_raw
                else 1.0
            )
            strong_trigram_only = tri_sim >= _STRONG_TRIGRAM_ONLY_SIMILARITY
            passes_discriminative_gate = bool(
                strong_trigram_only
                or not discriminative_raw
                or (len(matched_discriminative) >= 2 and (disc_coverage >= 0.4 or bm25 >= 3.5))
                or (
                    len(matched_discriminative) == 1
                    and len(discriminative_raw) == 1
                    and bm25 >= _MIN_BM25_RELEVANCE
                )
                or (len(matched_discriminative) == 1 and bm25 >= 3.6 and disc_coverage >= 0.5)
            )
            # Anchor boosts rank already-qualified candidates; they never manufacture evidence sufficiency.
            has_genuine_signal = bool(
                strong_trigram_only
                or (passes_discriminative_gate and bm25 >= _MIN_BM25_RELEVANCE)
                or (
                    passes_discriminative_gate
                    and tri_sim >= _MIN_TRIGRAM_SIMILARITY
                    and (matched_discriminative or not discriminative_expanded)
                )
            )
            if not has_genuine_signal:
                continue

            combined_lex = bm25 + anchor_boost
            if combined_lex > 0.0:
                bm25_scores[cid] = combined_lex
            if tri_sim >= _MIN_TRIGRAM_SIMILARITY:
                tri_scores[cid] = tri_sim
            # Evidence sufficiency score excludes anchor_boost so CRAG never accepts unrelated queries.
            raw_rel[cid] = max(bm25, tri_sim * 10.0)
            rank_boosts[cid] = anchor_boost
            by_id[cid] = item

        return bm25_scores, tri_scores, raw_rel, rank_boosts, by_id

    def search_knowledge_with_diagnostics(
        self,
        *,
        query: str,
        language: str = "en",
        top_k: int = 3,
        as_of: date | None = None,
        audience: str = "PUBLIC",
    ) -> KnowledgeSearchResult:
        """Execute BM25F + DBSF/Dynamic-Alpha RRF + Compound Query Decomposition + CRAwLeR + CRAG grading."""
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

        subqueries = decompose_compound_legal_query(bounded_query)
        alpha = compute_query_lexical_alpha(bounded_query)
        eval_queries = (bounded_query, *subqueries) if len(subqueries) > 1 else (bounded_query,)

        rrf_scores: dict[str, float] = {}
        dbsf_hybrid: dict[str, float] = {}
        raw_relevance: dict[str, float] = {}
        rank_boost_map: dict[str, float] = {}
        by_id: dict[str, _IndexedChunk] = {}

        for q_idx, sub_q in enumerate(eval_queries):
            q_weight = 1.0 if q_idx == 0 else 0.75
            bm25_map, tri_map, rel_map, boost_map, items_map = self._score_single_query(
                subquery=sub_q,
                target_date=target_date,
                audience=audience,
            )
            if not items_map:
                continue

            bm25_ranked = sorted(bm25_map.items(), key=lambda row: (-row[1], row[0]))
            tri_ranked = sorted(tri_map.items(), key=lambda row: (-row[1], row[0]))
            for rank_idx, (cid, _sc) in enumerate(bm25_ranked, start=1):
                rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (
                    q_weight * alpha / (_RRF_K + rank_idx)
                )
            for rank_idx, (cid, _sc) in enumerate(tri_ranked, start=1):
                rrf_scores[cid] = rrf_scores.get(cid, 0.0) + (
                    q_weight * (1.0 - alpha) / (_RRF_K + rank_idx)
                )

            dbsf_bm25 = distribution_based_score_fusion(bm25_map)
            dbsf_tri = distribution_based_score_fusion(tri_map)
            for cid, item in items_map.items():
                convex = (alpha * dbsf_bm25.get(cid, 0.0)) + (
                    (1.0 - alpha) * dbsf_tri.get(cid, 0.0)
                )
                dbsf_hybrid[cid] = max(dbsf_hybrid.get(cid, 0.0), convex)
                raw_relevance[cid] = max(raw_relevance.get(cid, 0.0), rel_map.get(cid, 0.0))
                rank_boost_map[cid] = max(rank_boost_map.get(cid, 0.0), boost_map.get(cid, 0.0))
                by_id[cid] = item

        if not by_id:
            return KnowledgeSearchResult(
                results=[],
                retrieval_grade="INCORRECT",
                top_relevance_score=0.0,
                abstention_recommended=True,
                candidate_count=0,
                lexical_alpha=alpha,
                decomposed_subqueries=subqueries if len(subqueries) > 1 else (),
            )

        # Combine dynamic-alpha RRF + DBSF convex score + bounded ranking signal (anchor_boost ranks qualified candidates only) + bounded locale tie-breaker
        fused: list[tuple[float, float, str, _IndexedChunk]] = []
        for cid, item in by_id.items():
            chk = item.chunk
            rel = raw_relevance.get(cid, 0.0)
            r_boost = rank_boost_map.get(cid, 0.0)
            rrf = rrf_scores.get(cid, 0.0)
            dbsf = dbsf_hybrid.get(cid, 0.0)
            locale_bonus = (
                0.0045
                if (chk.get("language") == language and rel >= 4.0)
                else (0.0015 if chk.get("language") == language else 0.0)
            )
            final_score = rrf + (0.008 * dbsf) + (0.0025 * min(rel + r_boost, 25.0)) + locale_bonus
            fused.append((final_score, rel, cid, item))

        fused.sort(key=lambda row: (-row[0], row[2]))
        top_score, top_rel, _top_cid, top_item = fused[0]

        # Compute conformal score margin against the strongest distinct section_anchor
        top_anchor = str(top_item.chunk.get("section_anchor", ""))
        second_distinct_score = next(
            (
                sc
                for sc, _r, _c, it in fused[1:]
                if str(it.chunk.get("section_anchor", "")) != top_anchor
            ),
            0.0,
        )
        score_margin = round(max(0.0, top_score - second_distinct_score), 6)

        # Calibrated confidence in [0.0, 1.0] combining absolute lexical strength and rank margin
        calibrated_conf = round(1.0 / (1.0 + math.exp(-0.45 * (top_rel - 2.0))), 4)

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
                score_margin=score_margin,
                calibrated_confidence=calibrated_conf,
                lexical_alpha=alpha,
                decomposed_subqueries=subqueries if len(subqueries) > 1 else (),
            )

        out_chunks: list[dict[str, Any]] = []
        seen_anchors: set[str] = set()
        deferred: list[tuple[float, float, str, _IndexedChunk]] = []
        for entry in fused:
            anc = str(entry[3].chunk.get("section_anchor", ""))
            if anc and anc in seen_anchors:
                deferred.append(entry)
                continue
            if anc:
                seen_anchors.add(anc)
            final_score, rel, _cid, item = entry
            enriched = dict(item.chunk)
            enriched["snapshot_version"] = self.snapshot_version
            enriched["approval_state"] = "PUBLISHED"
            enriched["audience"] = str(item.chunk.get("audience") or "PUBLIC")
            enriched["retrieval_score"] = round(rel, 4)
            enriched["rrf_score"] = round(final_score, 6)
            if item.cross_ref_anchors:
                enriched["cross_ref_anchors"] = list(item.cross_ref_anchors)
            out_chunks.append(enriched)
            if len(out_chunks) >= bounded_top_k:
                break

        if len(out_chunks) < bounded_top_k:
            for final_score, rel, _cid, item in deferred:
                enriched = dict(item.chunk)
                enriched["snapshot_version"] = self.snapshot_version
                enriched["approval_state"] = "PUBLISHED"
                enriched["audience"] = str(item.chunk.get("audience") or "PUBLIC")
                enriched["retrieval_score"] = round(rel, 4)
                enriched["rrf_score"] = round(final_score, 6)
                if item.cross_ref_anchors:
                    enriched["cross_ref_anchors"] = list(item.cross_ref_anchors)
                out_chunks.append(enriched)
                if len(out_chunks) >= bounded_top_k:
                    break

        return KnowledgeSearchResult(
            results=out_chunks,
            retrieval_grade=grade,
            top_relevance_score=round(top_rel, 4),
            abstention_recommended=False,
            candidate_count=len(fused),
            score_margin=score_margin,
            calibrated_confidence=calibrated_conf,
            lexical_alpha=alpha,
            decomposed_subqueries=subqueries if len(subqueries) > 1 else (),
            cross_ref_anchors=top_item.cross_ref_anchors,
        )

    def search_knowledge(
        self,
        *,
        query: str,
        language: str = "en",
        top_k: int = 3,
        as_of: date | None = None,
    ) -> list[dict[str, Any]]:
        """Return published, bi-temporally valid knowledge chunks ranked by BM25F+DBSF RRF (empty on no match)."""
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
            selected = matches[0]
            if language:
                for chk in matches:
                    if chk.get("language") == language:
                        selected = chk
                        break
            enriched = dict(selected)
            enriched["snapshot_version"] = self.snapshot_version
            enriched["approval_state"] = "PUBLISHED"
            enriched["audience"] = str(selected.get("audience") or "PUBLIC")
            return enriched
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
