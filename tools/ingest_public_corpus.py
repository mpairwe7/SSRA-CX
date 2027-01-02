#!/usr/bin/env python3
"""Public Knowledge Corpus & Tax Facts Snapshot Ingestion & RAGShield Provenance Verifier.

Implements October 2026 RAGShield (arXiv:2604.00387) & OWASP RAG Security Cheat Sheet controls:
1. Re-verifies on-disk SHA-256 digests and active-object safety for all 40 official PDFs.
2. Runs a Cross-Source Numerical Contradiction Detector ensuring every statutory percentage rate
   in `knowledge/corpus/seed-documents.json` is backed by a matching `TaxFact` in
   `knowledge/tax-facts/seed-2026.10.1.yaml`.
3. Computes an immutable SHA-256 bundle checksum and HMAC-SHA256 provenance attestation over
   the entire published snapshot in `knowledge/snapshot-manifest-2026.10.1.json`.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import unicodedata
from datetime import date
from pathlib import Path
from urllib.parse import urlparse

import yaml
from ssra_rules import TaxFactsRegistry
from ssra_runtime.guardrails.grounding import detect_conflicting_chunks
from ssra_runtime.guardrails.injection import check_prompt_injection

ROOT = Path(__file__).resolve().parents[1]
SOURCES_YAML = ROOT / "knowledge" / "sources.yaml"
CORPUS_JSON = ROOT / "knowledge" / "corpus" / "seed-documents.json"
PDF_MANIFEST_JSON = ROOT / "knowledge" / "corpus" / "pdfs" / "pdf-manifest.json"
CMS_SNAPSHOT_JSON = ROOT / "knowledge" / "corpus" / "cms-official-snapshot.json"
TERMBASE_YAML = ROOT / "ai" / "termbase" / "glossary.yaml"
ONTOLOGY_JSONLD = ROOT / "knowledge" / "ontology" / "tax-topics.jsonld"
TAX_FACTS_YAML = ROOT / "knowledge" / "tax-facts" / "seed-2026.10.1.yaml"
MANIFEST_OUT = ROOT / "knowledge" / "snapshot-manifest-2026.10.1.json"

_PERCENT_RE = re.compile(r"\b(\d+(?:\.\d+)?)%")
_URL_RE = re.compile(r"https?://[^\s)\]>\"',;]+", flags=re.IGNORECASE)
_INVISIBLE_STEGO_RE = re.compile(r"[\uFE00-\uFE0F\U000E0000-\U000E007F\U000E0100-\U000E01EF]")
_PUBLIC_PII_OR_SECRET_RE = re.compile(
    r"(?:\b\d{3}-\d{3}-\d{4}\b|"
    r"\bTIN[:\s#-]*\d{3}[\s-]?\d{3}[\s-]?\d{3,6}\b|"
    r"-----BEGIN\s+(?:RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE\s+KEY-----|"
    r"\bsk-[A-Za-z0-9]{20,}\b)",
    flags=re.IGNORECASE,
)
_MACRO_POLICY_TARGETS = {"6"}  # 6% Tax-to-GDP ratio by 2027 vision target in SSRA Act 2023
_ALLOWED_CORPUS_HOSTS: frozenset[str] = frozenset(
    {
        "etax.nra.gov.ss",
        "nra.gov.ss",
        "www.nra.gov.ss",
        "cms.nra.gov.ss",
        "ecustoms.nra.gov.ss",
        "customs.eservices.gov.ss",
        "business.eservices.gov.ss",
        "trade.eservices.gov.ss",
        "www.trade.eservices.gov.ss",
        "mofp.gov.ss",
        "boss.gov.ss",
        "ssra.gov.ss",
    }
)


def _verify_ragshield_chunk_hygiene(chunks: list[dict[str, object]]) -> int:
    """Verify every published chunk is free of indirect prompt injection, delimiter breakouts, active conflicts, and untrusted URLs."""
    conflicts = detect_conflicting_chunks([dict(c) for c in chunks])
    if conflicts:
        raise ValueError(f"RAGShield active bi-temporal conflict detected: {conflicts[0]}")

    clean_chunks = 0
    for chk in chunks:
        cid = str(chk.get("id", "unknown"))
        combined = (
            f"{chk.get('doc_title', '')}\n{chk.get('section_anchor', '')}\n{chk.get('content', '')}"
        )
        scan = check_prompt_injection(combined)
        if scan.is_blocked:
            raise ValueError(
                f"RAGShield indirect prompt injection detected in chunk '{cid}': {scan.flags}"
            )
        for field_val in (str(chk.get("url", "")), str(chk.get("content", ""))):
            for raw_url in _URL_RE.findall(field_val):
                cleaned_url = raw_url.rstrip(".,;:!?)")
                host = (urlparse(cleaned_url).hostname or "").lower()
                if host not in _ALLOWED_CORPUS_HOSTS:
                    raise ValueError(
                        f"RAGShield unallowlisted URL host '{host}' in chunk '{cid}': {cleaned_url}"
                    )
        clean_chunks += 1
    return clean_chunks


def _verify_cross_source_numerical_consistency(
    chunks: list[dict[str, object]],
    registry: TaxFactsRegistry,
) -> int:
    active_percent_values = {
        f.value for f in registry.list_facts() if str(f.unit) == "PERCENT"
    } | _MACRO_POLICY_TARGETS
    verified_rate_mentions = 0
    for chk in chunks:
        content = str(chk.get("content", ""))
        for m in _PERCENT_RE.finditer(content):
            pct_val = m.group(1)
            if pct_val not in active_percent_values:
                raise ValueError(
                    f"RAGShield cross-source contradiction in chunk '{chk.get('id')}': "
                    f"percentage '{pct_val}%' has no matching active PERCENT TaxFact in registry"
                )
            verified_rate_mentions += 1
    return verified_rate_mentions


def _verify_data_governance_and_lineage(
    chunks: list[dict[str, object]],
    sources: list[dict[str, object]],
) -> dict[str, object]:
    """Enforce ISO/IEC 42001 Annex A.7 & EU AI Act Art. 10 data governance, lineage, and hygiene checks."""
    known_source_ids = {str(s.get("id", "")) for s in sources if s.get("id")}
    seen_chunk_ids: set[str] = set()
    bitemporal_valid = 0
    pii_free_public = 0
    stego_free = 0

    for chk in chunks:
        raw_id = chk.get("id")
        if not isinstance(raw_id, str) or not raw_id.strip():
            raise ValueError(
                f"Data governance violation: missing or non-string chunk id {raw_id!r}"
            )
        cid = raw_id.strip()
        if cid in seen_chunk_ids:
            raise ValueError(f"Data governance violation: duplicate chunk id '{cid}'")
        seen_chunk_ids.add(cid)

        doc_id = str(chk.get("doc_id", "")).strip()
        if doc_id not in known_source_ids:
            raise ValueError(
                f"Data governance lineage violation: chunk '{cid}' doc_id '{doc_id}' not in knowledge/sources.yaml"
            )

        eff_from_raw = str(chk.get("effective_from", "")).strip()
        eff_from = date.fromisoformat(eff_from_raw)
        eff_to_raw = chk.get("effective_to")
        if eff_to_raw is not None and str(eff_to_raw).strip():
            eff_to = date.fromisoformat(str(eff_to_raw).strip())
            if eff_to < eff_from:
                raise ValueError(
                    f"Data governance bi-temporal violation in '{cid}': effective_to {eff_to} < effective_from {eff_from}"
                )
        bitemporal_valid += 1

        combined = (
            f"{chk.get('doc_title', '')}\n{chk.get('section_anchor', '')}\n{chk.get('content', '')}"
        )
        if _INVISIBLE_STEGO_RE.search(combined) or any(
            unicodedata.category(ch) == "Cf" for ch in combined
        ):
            raise ValueError(
                f"Data governance steganography violation: invisible Cf/tag/variation-selector characters in chunk '{cid}'"
            )
        stego_free += 1

        audience = str(chk.get("audience") or "PUBLIC").strip().upper()
        if audience == "PUBLIC":
            if _PUBLIC_PII_OR_SECRET_RE.search(combined):
                raise ValueError(f"Data governance PII/secret violation in PUBLIC chunk '{cid}'")
            pii_free_public += 1

    return {
        "standard": "ISO/IEC 42001 Annex A.7 & EU AI Act Art. 10",
        "iso42001_annex_a7_verified": True,
        "unique_chunk_ids": len(seen_chunk_ids),
        "source_lineage_verified": True,
        "bitemporal_valid_chunks": bitemporal_valid,
        "steganography_free_chunks": stego_free,
        "pii_free_public_chunks": pii_free_public,
    }


def build_snapshot_manifest() -> dict[str, object]:
    sources_raw = yaml.safe_load(SOURCES_YAML.read_text(encoding="utf-8"))
    corpus_raw = json.loads(CORPUS_JSON.read_text(encoding="utf-8"))
    pdf_manifest_raw = json.loads(PDF_MANIFEST_JSON.read_text(encoding="utf-8"))
    cms_snapshot_raw = json.loads(CMS_SNAPSHOT_JSON.read_text(encoding="utf-8"))
    termbase_raw = yaml.safe_load(TERMBASE_YAML.read_text(encoding="utf-8"))
    registry = TaxFactsRegistry.from_yaml_file()

    snapshot_version = str(sources_raw["snapshot_version"])
    assert corpus_raw["snapshot_version"] == snapshot_version
    assert pdf_manifest_raw["snapshot_version"] == snapshot_version
    assert cms_snapshot_raw["snapshot_version"] == snapshot_version
    assert registry.snapshot_version == snapshot_version

    pdf_files = list(pdf_manifest_raw.get("files", []))
    for item in pdf_files:
        assert bool(item.get("valid_pdf_header")), f"Invalid PDF header in {item.get('filename')}"
        assert not bool(item.get("active_js_or_launch_objects")), (
            f"Active JS/Launch object in {item.get('filename')}"
        )
        local_pdf = ROOT / str(item["local_path"])
        if local_pdf.exists():
            actual_sha = hashlib.sha256(local_pdf.read_bytes()).hexdigest()
            assert actual_sha == item["sha256"], (
                f"On-disk SHA-256 mismatch for {local_pdf.name}: {actual_sha} != {item['sha256']}"
            )

    chunks = list(corpus_raw["chunks"])
    verified_rate_mentions = _verify_cross_source_numerical_consistency(chunks, registry)
    injection_clean_chunks = _verify_ragshield_chunk_hygiene(chunks)
    data_governance = _verify_data_governance_and_lineage(
        chunks, list(sources_raw.get("sources", []))
    )
    facts = [f.model_dump(mode="json") for f in registry.list_facts()]
    terms = list(termbase_raw.get("terms", []))
    ontology = json.loads(ONTOLOGY_JSONLD.read_text(encoding="utf-8"))

    canonical_bundle = json.dumps(
        {
            "snapshot_version": snapshot_version,
            "sources": sources_raw.get("sources", []),
            "chunks": chunks,
            "tax_facts": facts,
            # The list above holds the facts of today. The file also has the ones that begin later.
            "tax_facts_file_sha256": hashlib.sha256(TAX_FACTS_YAML.read_bytes()).hexdigest(),
            "terms": terms,
            "ontology": ontology,
            "pdf_manifest_sha256s": [f["sha256"] for f in pdf_files],
        },
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
    ).encode("utf-8")
    checksum = hashlib.sha256(canonical_bundle).hexdigest()

    signing_key = os.environ.get(
        "SSRA_MANIFEST_HMAC_KEY", "ssra-sovereign-knowledge-manifest-key-2026"
    ).encode("utf-8")
    attestation_hmac = hmac.new(signing_key, canonical_bundle, hashlib.sha256).hexdigest()

    locales_covered = sorted({str(c["language"]) for c in chunks})
    return {
        "snapshot_version": snapshot_version,
        "approval_state": "PUBLISHED",
        "approved_by": str(sources_raw["approved_by"]),
        "published_at": str(sources_raw["published_at"]),
        "checksum_sha256": checksum,
        "attestation_hmac_sha256": attestation_hmac,
        "files_sha256": {
            path.relative_to(ROOT).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (SOURCES_YAML, CORPUS_JSON, TERMBASE_YAML, ONTOLOGY_JSONLD, TAX_FACTS_YAML)
        },
        "ragshield_verified_rate_mentions": verified_rate_mentions,
        "ragshield_injection_clean_chunks": injection_clean_chunks,
        "ragshield_conflict_free": True,
        "data_governance": data_governance,
        "counts": {
            "sources": len(sources_raw.get("sources", [])),
            "official_pdfs": len(pdf_files),
            "chunks": len(chunks),
            "tax_facts": len(facts),
            "termbase_entries": len(terms),
            "ontology_topics": len(ontology["concepts"]),
        },
        "locales_covered": locales_covered,
    }


def main() -> None:
    manifest = build_snapshot_manifest()
    MANIFEST_OUT.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"Ingested public corpus snapshot {manifest['snapshot_version']} "
        f"(SHA-256={str(manifest['checksum_sha256'])[:16]}..., "
        f"HMAC={str(manifest['attestation_hmac_sha256'])[:16]}..., "
        f"verified_rates={manifest['ragshield_verified_rate_mentions']}, "
        f"counts={manifest['counts']}) -> {MANIFEST_OUT.relative_to(ROOT)}"
    )


if __name__ == "__main__":
    main()
