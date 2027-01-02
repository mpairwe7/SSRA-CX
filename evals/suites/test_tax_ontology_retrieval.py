"""Tax topic ontology: question linking, file validation, and the held-out retrieval gate (ADR-041)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from ssra_core import LocaleCode
from ssra_mcp_knowledge.adapters import KnowledgeCorpusAdapter
from ssra_mcp_knowledge.ontology import (
    GLOSSARY_YAML,
    ONTOLOGY_JSONLD,
    TaxOntology,
    load_tax_ontology,
)
from ssra_mcp_knowledge.server import create_knowledge_mcp_server
from ssra_runtime.main import SSRAConversationRuntime
from ssra_runtime.safety_replies import SafetyReply, safety_reply
from ssra_testing import make_conversation_event

ROOT = Path(__file__).resolve().parents[2]
CORPUS_JSON = ROOT / "knowledge" / "corpus" / "seed-documents.json"
MANIFEST_JSON = ROOT / "knowledge" / "snapshot-manifest-2026.10.1.json"
sys.path.insert(0, str(ROOT / "tools"))

import ingest_public_corpus  # noqa: E402  # pyright: ignore[reportMissingImports]
from eval_retrieval import load_off_topic, load_split, score  # noqa: E402  # pyright: ignore[reportMissingImports]


def _topics(question: str) -> set[str]:
    return {c.concept_id.removeprefix("ssra:") for c in load_tax_ontology().link(question).concepts}


@pytest.mark.parametrize(
    ("question", "topics"),
    [
        ("How do I register for a TIN with NRA or SSRA?", {"tin-registration"}),
        ("How do I get a Tax Compliance Certificate?", {"tax-compliance-certificate"}),
        # A certificate question that mentions its precondition is about the certificate.
        ("Do I need a TIN before I apply for a TCC?", {"tax-compliance-certificate"}),
        # The narrower topic replaces the wider one.
        ("Does my TIN expire?", {"tin-validity"}),
        (
            "When are the quarterly business profit tax instalments due?",
            {"depreciation-instalments"},
        ),
        # An official name outranks an everyday phrase that also fits.
        ("Is advance Business Profit Tax charged on imported goods?", {"business-profit-tax"}),
        # Paying someone is not PAYE.
        ("Is there tax when I am paying a consultant?", {"withholding-tax"}),
        ("ما هي ضريبة أرباح الأعمال؟", {"business-profit-tax"}),
        # Naming one topic in passing does not hide the one that is asked about.
        ("I already have a TIN, what is the excise on beer?", {"tin-registration", "excise-tax"}),
        # A name counts only as a name, not when its words lie apart.
        ("Is it true that I should pay taxes to a mobile money number?", {"cash-free-payment"}),
        ("How do I get a tax number?", {"tin-registration"}),
        # Everyday words that are also tax words need a tax word beside them.
        ("What are the marriage customs of the Nuer?", set()),
        ("How much are customs on a car?", {"customs-valuation"}),
        ("What is the weather in Juba today?", set()),
        ("What does SSRA do about tax?", set()),
    ],
)
def test_questions_link_to_the_topic_they_ask_about(question: str, topics: set[str]) -> None:
    assert _topics(question) == topics


def test_a_one_word_phrase_alone_does_not_make_a_question_about_tax() -> None:
    raw = json.loads(ONTOLOGY_JSONLD.read_text(encoding="utf-8"))
    linked_alone = {
        phrase
        for concept in raw["concepts"]
        if concept["evidencedBy"]
        for phrases in concept.get("hiddenLabel", {}).values()
        for phrase in phrases
        if len(phrase.split()) == 1 and _topics(f"where is the {phrase} please")
    }
    # Only words that mean an SSRA tax or customs matter by themselves.
    assert linked_alone == {
        "excise",
        "gamarik",
        "tariff",
        "withheld",
        "withhold",
        "جمارك",
        "جمرك",
        "جمركيه",
    }
    assert _topics("What is the penalty?") == set()
    assert _topics("What is the penalty for paying tax late?") == {"penalties-extensions"}


def test_off_topic_questions_rarely_get_a_tax_answer() -> None:
    """Measured 2026-12-31 through whole turns (ADR-042): 1 of 50 gets a plain answer, against 9.

    Three more get an answer that opens with "If your question is about tax or customs".
    """
    runtime = SSRAConversationRuntime()
    plain: list[str] = []
    conditional: list[str] = []
    for case in load_off_topic("test"):
        locale = LocaleCode(case["locale"])
        answer = runtime.run_turn(make_conversation_event(case["query"], locale=locale)).answer
        if not answer.abstained:
            opens_with_a_condition = answer.segments[0].text.startswith(
                safety_reply(SafetyReply.IF_ABOUT_TAX, locale)
            )
            (conditional if opens_with_a_condition else plain).append(case["query"])
    assert len(plain) <= 2, plain
    assert len(plain) + len(conditional) <= 6, conditional


def test_a_section_repeats_only_after_every_other_section_was_listed() -> None:
    found = KnowledgeCorpusAdapter().search_knowledge(
        query="كيف أحصل على الرقم الضريبي؟", language="ar", top_k=5
    )
    anchors = [chunk["section_anchor"] for chunk in found]
    distinct = list(dict.fromkeys(anchors))
    assert len(distinct) < len(anchors)
    assert anchors[: len(distinct)] == distinct


def test_every_section_has_a_topic_and_every_topic_section_exists() -> None:
    chunks = json.loads(CORPUS_JSON.read_text(encoding="utf-8"))["chunks"]
    corpus = {str(chunk["section_anchor"]) for chunk in chunks}
    evidenced = {a for c in load_tax_ontology().concepts for a in c.evidenced_by}
    assert evidenced == corpus


@pytest.mark.parametrize(
    "question",
    ["What is the sales tax rate?", "how much VAT do I charge", "stamp duty on a contract"],
)
def test_a_topic_without_an_approved_source_abstains(question: str) -> None:
    result = KnowledgeCorpusAdapter().search_knowledge_with_diagnostics(query=question)
    assert result.abstention_recommended
    assert result.unsourced_topic
    assert result.results == []


def test_an_unsourced_topic_does_not_silence_a_sourced_one() -> None:
    result = KnowledgeCorpusAdapter().search_knowledge_with_diagnostics(
        query="Does a B2B e-Invoice record the sales tax?"
    )
    assert (
        result.results[0]["section_anchor"] == "Slides-1-18-B2B-EInvoice-Generation-And-Validation"
    )


def _with_change(tmp_path: Path, **change: Any) -> Path:
    raw = json.loads(ONTOLOGY_JSONLD.read_text(encoding="utf-8"))
    raw["concepts"][0] |= change
    broken = tmp_path / "ontology.jsonld"
    broken.write_text(json.dumps(raw), encoding="utf-8")
    return broken


@pytest.mark.parametrize(
    "file", ("knowledge/ontology/tax-topics.jsonld", "knowledge/tax-facts/seed-2026.10.1.yaml")
)
def test_an_edited_knowledge_file_no_longer_matches_the_manifest(file: str, tmp_path: Path) -> None:
    adapter = KnowledgeCorpusAdapter()
    assert adapter.verify_manifest_integrity()
    manifest = json.loads(MANIFEST_JSON.read_text(encoding="utf-8"))
    assert file in manifest["files_sha256"]
    manifest["files_sha256"][file] = "0" * 64
    changed = tmp_path / "manifest.json"
    changed.write_text(json.dumps(manifest), encoding="utf-8")
    assert not adapter.verify_manifest_integrity(changed)


def test_only_the_published_files_get_the_checksum_of_the_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    published = json.loads(MANIFEST_JSON.read_text(encoding="utf-8"))["checksum_sha256"]
    assert KnowledgeCorpusAdapter().snapshot_checksum == published
    copy = tmp_path / "corpus.json"
    copy.write_text('{"snapshot_version": "2026.10.1", "chunks": []}', encoding="utf-8")
    assert KnowledgeCorpusAdapter(corpus_path=copy).snapshot_checksum == ""
    monkeypatch.setattr(
        KnowledgeCorpusAdapter, "verify_manifest_integrity", MagicMock(return_value=False)
    )
    assert KnowledgeCorpusAdapter().snapshot_checksum == ""


def test_a_fact_that_begins_later_changes_the_checksum_too(monkeypatch: pytest.MonkeyPatch) -> None:
    now = ingest_public_corpus.build_snapshot_manifest()["checksum_sha256"]
    facts = ingest_public_corpus.TAX_FACTS_YAML
    edited = MagicMock()
    edited.read_bytes.return_value = facts.read_bytes() + b"# a fact that begins in 2099"
    edited.relative_to.return_value = facts.relative_to(ROOT)
    monkeypatch.setattr(ingest_public_corpus, "TAX_FACTS_YAML", edited)
    assert ingest_public_corpus.build_snapshot_manifest()["checksum_sha256"] != now


def test_the_knowledge_server_does_not_start_on_unsigned_files_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        KnowledgeCorpusAdapter, "verify_manifest_integrity", MagicMock(return_value=False)
    )
    monkeypatch.setenv("SSRA_RUNTIME_MODE", "production")
    with pytest.raises(RuntimeError, match="differ from the published manifest"):
        create_knowledge_mcp_server()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"altLabel": {"en": ["PAYE is 45% of pay"]}}, "states a figure"),
        ({"hiddenLabel": {"en": ["fine SSP 5000 late"]}}, "states a figure"),
        ({"specificLabel": {"en": ["PAYE due day 15"]}}, "states a figure"),
        ({"altLabel": {"en": ["withholding tax"]}}, "names both"),
        ({"altLabel": {"en": ["pay tax"]}}, "fits any tax question"),
        ({"broader": "ssra:nothing"}, "unknown topic"),
        ({"broader": "ssra:tin-validity"}, "its own ancestor"),
        ({"glossaryTerm": "term_none"}, "unknown glossary term"),
    ],
)
def test_a_broken_ontology_file_is_refused(
    tmp_path: Path, change: dict[str, Any], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        load_tax_ontology(_with_change(tmp_path, **change), GLOSSARY_YAML)


def test_retrieval_on_untuned_everyday_questions_stays_above_the_gate() -> None:
    """Measured 2026-12-31 on the `test` half: 30 of 43 first, 33 of 43 in the top 3, 10 of 12 abstained."""
    cases = load_split("test")
    with_ontology, _ = score(cases, load_tax_ontology())
    without, _ = score(cases, TaxOntology((), version="none", tax_words=frozenset()))
    assert with_ontology.recall_at_1 >= 0.65
    assert with_ontology.recall_at_3 >= 0.72
    assert with_ontology.abstained >= 9
    assert with_ontology.first > without.first


def test_a_question_with_no_match_at_all_is_still_unclear_about_its_subject() -> None:
    adapter = KnowledgeCorpusAdapter()
    question = "Where can I buy bread?"
    assert adapter.search_knowledge_with_diagnostics(query=question).subject_unclear
    known = adapter.search_knowledge_with_diagnostics(query=question, subject_is_known=True)
    assert not known.subject_unclear


@pytest.mark.parametrize(
    ("locale", "question", "first"),
    [
        (LocaleCode.EN, "how do i get a tax number", "chk_etax_tin_01"),
        (LocaleCode.EN, "How do I register for a TIN?", "chk_etax_tin_01"),
        (LocaleCode.AR, "كيف أحصل على رقم ضريبي لمحلي الجديد؟", "chk_etax_tin_ar_01"),
        (
            LocaleCode.PGA,
            "Kif dukan jadid fi Bor bigdar yitali namba ta TIN online?",
            "chk_etax_tin_pga_01",
        ),
        # This section exists in English only.
        (LocaleCode.PGA, "Excise tax ta beer kam?", "chk_excise_2024_2025_01"),
    ],
)
def test_no_translation_for_other_readers_comes_first(
    locale: LocaleCode, question: str, first: str
) -> None:
    found = KnowledgeCorpusAdapter().search_knowledge(query=question, language=locale.value)
    assert found[0]["id"] == first
    event = make_conversation_event(question, locale=locale)
    answer = SSRAConversationRuntime().run_turn(event).answer
    assert [citation.id for citation in answer.citations][:1] == [first]
