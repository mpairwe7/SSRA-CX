"""Measure section retrieval on everyday questions, with and without the tax topic ontology (ADR-041).

The question set `evals/datasets/heldout-rag-natural-dec2026.json` was written without sight of the
retriever. Its `dev` half was used to improve ontology labels; only the `test` half measures how
retrieval does on wording nobody tuned for. Do not read the `test` questions when adding labels.

`off-topic-everyday-words-dec2026.json` holds questions about other matters in the same everyday
words, such as "What is the penalty for murder?". None of them should be answered. The golden rows
use the wording that the retriever was first built on.

Usage: uv run python tools/eval_retrieval.py
"""

from __future__ import annotations

import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ssra_mcp_knowledge.adapters import KnowledgeCorpusAdapter
from ssra_mcp_knowledge.ontology import TaxOntology, load_tax_ontology
from ssra_runtime.retrieval import postprocess_retrieved_chunks_with_diagnostics

DATASETS = Path(__file__).resolve().parents[1] / "evals" / "datasets"
HELDOUT_JSON = DATASETS / "heldout-rag-natural-dec2026.json"
OFF_TOPIC_JSON = DATASETS / "off-topic-everyday-words-dec2026.json"
GOLDEN_JSONS = tuple(
    DATASETS / f"golden-qa-{name}.json" for name in ("diverse-dec2026", "phase1", "seed")
)


@dataclass(frozen=True)
class RetrievalScore:
    """Counts for one split: answerable questions, and questions the corpus cannot answer."""

    answerable: int
    first: int
    top3: int
    unanswerable: int
    abstained: int

    @property
    def recall_at_1(self) -> float:
        return self.first / self.answerable

    @property
    def recall_at_3(self) -> float:
        return self.top3 / self.answerable


def load_split(split: str) -> list[dict[str, Any]]:
    cases = json.loads(HELDOUT_JSON.read_text(encoding="utf-8"))["cases"]
    return [case for case in cases if case["split"] == split]


def load_off_topic(split: str) -> list[dict[str, Any]]:
    cases = json.loads(OFF_TOPIC_JSON.read_text(encoding="utf-8"))["cases"]
    return [
        {**case, "expected_anchors": [], "expected_abstained": True}
        for case in cases
        if case["split"] == split
    ]


def load_golden() -> list[dict[str, Any]]:
    """Golden questions that name the section their answer must cite."""
    items = [
        item
        for path in GOLDEN_JSONS
        for item in json.loads(path.read_text(encoding="utf-8"))["items"]
    ]
    return [
        {**item, "expected_anchors": [item["expected_citation_anchor"]]}
        for item in items
        if item.get("expected_citation_anchor")
    ]


def rank_of_expected_section(adapter: KnowledgeCorpusAdapter, case: dict[str, Any]) -> int | None:
    """Rank (from 1) of the first expected section shown to the answer step; 0 if absent, None if empty."""
    found = adapter.search_knowledge_with_diagnostics(
        query=case["query"], language=case["locale"], top_k=5
    )
    shown = postprocess_retrieved_chunks_with_diagnostics(
        found.results,
        query=case["query"],
        locale=case["locale"],
        snapshot_version=adapter.snapshot_version,
    ).chunks
    if not shown:
        return None
    anchors = [str(chunk["section_anchor"]) for chunk in shown]
    # Some golden questions give only the start of a section name, or a longer form of it.
    return next(
        (
            i
            for i, anchor in enumerate(anchors, start=1)
            if any(anchor.startswith(e) or e.startswith(anchor) for e in case["expected_anchors"])
        ),
        0,
    )


def score(cases: list[dict[str, Any]], ontology: TaxOntology) -> tuple[RetrievalScore, list[bool]]:
    """Return the split's counts and, per answerable question, whether the right section came first."""
    adapter = KnowledgeCorpusAdapter(ontology=ontology)
    ranks = [
        (case["expected_abstained"], rank_of_expected_section(adapter, case)) for case in cases
    ]
    answerable = [rank for abstain, rank in ranks if not abstain]
    unanswerable = [rank for abstain, rank in ranks if abstain]
    hits = [rank == 1 for rank in answerable]
    return (
        RetrievalScore(
            answerable=len(answerable),
            first=sum(hits),
            top3=sum(bool(rank) for rank in answerable),
            unanswerable=len(unanswerable),
            abstained=sum(rank is None for rank in unanswerable),
        ),
        hits,
    )


def paired_p_value(before: list[bool], after: list[bool]) -> float:
    """Exact two-sided McNemar test on questions where only one of the two runs was right."""
    gained = sum(a and not b for b, a in zip(before, after, strict=True))
    lost = sum(b and not a for b, a in zip(before, after, strict=True))
    n = gained + lost
    tail = sum(math.comb(n, k) for k in range(min(gained, lost) + 1)) / 2**n
    return min(1.0, 2 * tail)


def _print_rows(name: str, cases: list[dict[str, Any]]) -> None:
    empty = TaxOntology((), version="none", tax_words=frozenset())
    runs = {
        "without ontology": score(cases, empty),
        "with ontology": score(cases, load_tax_ontology()),
    }
    for label, (result, _) in runs.items():
        row = f"{name:15} {label:17}"
        if result.answerable:
            row += (
                f" right section first {result.first}/{result.answerable} ({result.recall_at_1:.1%}),"
                f" in top 3 {result.top3}/{result.answerable} ({result.recall_at_3:.1%}),"
            )
        if result.unanswerable:
            row += f" abstained {result.abstained}/{result.unanswerable}"
        print(row.rstrip(","))
    if runs["with ontology"][0].answerable:
        print(f"{name:15} paired p = {paired_p_value(*(hits for _, hits in runs.values())):.4f}")


def main() -> None:
    _print_rows("golden", load_golden())
    for split in ("dev", "test"):
        _print_rows(f"held-out {split}", load_split(split))
        _print_rows(f"off-topic {split}", load_off_topic(split))


if __name__ == "__main__":
    main()
