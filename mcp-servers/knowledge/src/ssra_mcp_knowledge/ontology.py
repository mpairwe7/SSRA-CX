"""Tax topic ontology: links a question to SKOS concepts and the approved sections that evidence them (ADR-041).

The ontology holds topic names and links only. It never states a rate, a deadline or a legal rule:
those come from the cited section and the deterministic tax tools. `load_tax_ontology` rejects a
file that breaks this, names an unknown parent, or reuses one label for two topics.
"""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from ssra_core import tokenize_for_retrieval

_REPO_ROOT = Path(__file__).resolve().parents[4]
ONTOLOGY_JSONLD = _REPO_ROOT / "knowledge" / "ontology" / "tax-topics.jsonld"
GLOSSARY_YAML = _REPO_ROOT / "ai" / "termbase" / "glossary.yaml"

_MISSPELLED_WORD_CHARS = 5
_GLOSSARY_LOCALES = ("ar", "pga", "din", "nus", "bfa", "zne", "shk")
# Digits that belong to a name, such as "form 17A" or "B2B". Any other digit in a label is a figure.
_DIGITS_IN_A_NAME_RE = re.compile(r"\bform 17a\b|\bb2b\b", flags=re.IGNORECASE)
_ARABIC_PREFIX_RE = re.compile(r"^(?:وال|بال|كال|فال|لل|ال|و)(?=[\u0600-\u06ff]{3})")
_ENGLISH_SUFFIX_RE = re.compile(r"(?<=[a-z]{3})(?:ing|ed|es|s|e)$")
_DOUBLED_END_RE = re.compile(r"([b-df-hj-np-tv-z])\1$")
# Extra words a label may be spread over: "tax on my workers' monthly pay" still means "workers pay tax".
_MAX_LABEL_GAP = 3


# Words that appear in questions about every topic, so they cannot name one on their own.
_GENERIC_STEMS = frozenset(
    {"ssra", "nra", "etax", "tax", "pay", "government", "official", "south", "sudan"}
)


@dataclass(frozen=True)
class Concept:
    """One tax topic. An empty `evidenced_by` marks a known topic with no approved source.

    `names` are what the topic is officially called. `search_phrases` are everyday wordings that help
    find it (SKOS hidden labels, never shown). They may mean something else, as "penalty" does, so
    they count only in a question that is visibly about tax. `specific_phrases` need no such sign.
    `requires` lists topics that are only a precondition here: a certificate question that mentions a
    TIN is about the certificate.
    """

    concept_id: str
    pref_label: str
    broader: str | None
    requires: tuple[str, ...]
    evidenced_by: tuple[str, ...]
    names: frozenset[tuple[str, ...]]
    search_phrases: frozenset[tuple[str, ...]]
    specific_phrases: frozenset[tuple[str, ...]]


@dataclass(frozen=True)
class LinkedTopics:
    """Topics found in one question, most specific first."""

    concepts: tuple[Concept, ...] = ()

    @property
    def anchors(self) -> frozenset[str]:
        """Sections that evidence the linked topics."""
        return frozenset(anchor for c in self.concepts for anchor in c.evidenced_by)

    @property
    def only_unsourced(self) -> bool:
        """True when every linked topic is one the approved corpus does not cover."""
        return bool(self.concepts) and not self.anchors


def _states_a_figure(label: str) -> bool:
    return any(ch.isdigit() for ch in _DIGITS_IN_A_NAME_RE.sub("", label))


def _stem(word: str) -> str:
    """Fold the inflections that separate a question's word from a label's word."""
    if word in {"paye", "payee"}:  # neither is a form of "pay", nor of the other
        return word
    bare = _ARABIC_PREFIX_RE.sub("", word)
    stemmed = _ENGLISH_SUFFIX_RE.sub("", bare)
    return _DOUBLED_END_RE.sub(r"\1", stemmed) if len(stemmed) > 3 else stemmed


def _stems(text: str) -> tuple[str, ...]:
    return tuple(_stem(tok) for tok in tokenize_for_retrieval(text, drop_stopwords=True))


def _is_one_letter_off(word: str, other: str) -> bool:
    """Tell whether one added, missing or wrong letter turns *word* into *other*."""
    if word == other or abs(len(word) - len(other)) > 1:
        return word == other
    start = 0
    while start < min(len(word), len(other)) and word[start] == other[start]:
        start += 1
    end = 0
    while end < min(len(word), len(other)) - start and word[-1 - end] == other[-1 - end]:
        end += 1
    return max(len(word), len(other)) - start - end <= 1


def _glossary_labels(entry: dict[str, Any]) -> Iterator[str]:
    """Yield the reviewed local-language names of a glossary term, without the bracketed acronym."""
    for locale in _GLOSSARY_LOCALES:
        for name in str(entry.get(locale) or "").split("(", 1)[0].split("/"):
            if name.strip():
                yield name.strip()


def _labels(raw: dict[str, Any], key: str) -> Iterator[str]:
    for values in dict(raw.get(key, {})).values():
        yield from (str(value) for value in values)


def _parse_concept(raw: dict[str, Any], glossary: dict[str, dict[str, Any]]) -> Concept:
    concept_id = str(raw["id"])
    pref_label = str(raw["prefLabel"]["en"])
    names = [pref_label.split("(", 1)[0], *_labels(raw, "altLabel")]
    phrases = list(_labels(raw, "hiddenLabel"))
    specific = list(_labels(raw, "specificLabel"))
    if any(_states_a_figure(label) for label in (*names, *phrases, *specific)):
        raise ValueError(f"Ontology topic {concept_id} states a figure in a label")
    term_id = raw.get("glossaryTerm")
    if term_id is not None:
        if term_id not in glossary:
            raise ValueError(f"Ontology topic {concept_id} names unknown glossary term {term_id}")
        names.extend(_glossary_labels(glossary[term_id]))
    name_stems = frozenset(stems for name in names if (stems := _stems(name)))
    # "import duty" is still that in "importing a car, how much duty". With a generic word it is not:
    # "tax number" is no part of "pay tax to a mobile number".
    spreadable = frozenset(n for n in name_stems if len(n) > 1 and _GENERIC_STEMS.isdisjoint(n))
    broader = raw.get("broader")
    evidenced_by = tuple(str(anchor) for anchor in raw["evidencedBy"])
    if not evidenced_by:
        # Linking a topic without a source only leads to abstaining, so its phrases need no guard.
        phrases, specific = [], [*phrases, *specific]
    return Concept(
        concept_id=concept_id,
        pref_label=pref_label,
        broader=str(broader) if broader is not None else None,
        requires=tuple(str(topic) for topic in raw.get("requires", [])),
        evidenced_by=evidenced_by,
        names=name_stems,
        search_phrases=(frozenset(s for p in phrases if (s := _stems(p))) - name_stems)
        | spreadable,
        specific_phrases=frozenset(s for p in specific if (s := _stems(p))) - name_stems,
    )


class TaxOntology:
    """Validated topics with deterministic question linking."""

    def __init__(
        self,
        concepts: tuple[Concept, ...],
        *,
        version: str,
        tax_words: frozenset[str],
        tax_word_locales: frozenset[str] = frozenset(),
    ) -> None:
        self.version = version
        self._tax_words = tax_words
        self._tax_word_locales = tax_word_locales
        self.concepts = concepts
        one_word_names = {n[0] for c in concepts for n in c.names if len(n) == 1}
        self._spellings = [
            word for word in tax_words | one_word_names if len(word) >= _MISSPELLED_WORD_CHARS - 1
        ]
        self._by_id = {c.concept_id: c for c in concepts}
        if len(self._by_id) != len(concepts):
            raise ValueError("Ontology topic ids must be unique")
        owner: dict[tuple[str, ...], str] = {}
        for concept in concepts:
            if any(parent not in self._by_id for parent in _parents(concept)):
                raise ValueError(f"Ontology topic {concept.concept_id} names an unknown topic")
            if concept.concept_id in self._ancestors(concept):
                raise ValueError(f"Ontology topic {concept.concept_id} is its own ancestor")
            for label in concept.names | concept.search_phrases | concept.specific_phrases:
                if _GENERIC_STEMS.issuperset(label):
                    raise ValueError(
                        f"Label {' '.join(label)!r} of {concept.concept_id} fits any tax question"
                    )
                key = tuple(sorted(label))
                if owner.setdefault(key, concept.concept_id) != concept.concept_id:
                    raise ValueError(
                        f"Label {' '.join(label)!r} names both {owner[key]} and {concept.concept_id}"
                    )

    def _ancestors(self, concept: Concept) -> frozenset[str]:
        """Every topic this one narrows or requires, directly or through another topic."""
        found: set[str] = set()
        queue = list(_parents(concept))
        while queue:
            topic = queue.pop()
            if topic not in found:
                found.add(topic)
                queue.extend(_parents(self._by_id[topic]) if topic in self._by_id else ())
        return frozenset(found)

    def is_subject_unclear(self, question: str, *, language: str) -> bool:
        """True when nothing in *question* shows that it is about tax: no topic and no tax word.

        A tax word or a one-word topic name also counts with one wrong letter, as in "PAYEE". The rule
        covers the languages whose tax words the file lists. In any other one a missing word proves
        nothing.
        """
        if language not in self._tax_word_locales or self.link(question).concepts:
            return False
        stems = _stems(question)
        return self._tax_words.isdisjoint(stems) and not any(
            _is_one_letter_off(stem, word)
            for stem in stems
            if len(stem) >= _MISSPELLED_WORD_CHARS
            for word in self._spellings
        )

    def link(self, question: str) -> LinkedTopics:
        """Return the topics a question names, dropping vaguer matches that a better one explains.

        A match goes when a longer label covers the same words, or when a linked topic narrows or
        requires it. Beside an official name, a phrase counts only when it adds words to that name
        ("TIN" in "TIN expired") or shares none with any name ("I have a TIN, what is the excise").
        """
        words = _stems(question)
        named: dict[str, frozenset[int]] = {}
        phrased: dict[str, list[frozenset[int]]] = {}
        for concept in self.concepts:
            if spans := _matches(concept.names, words, exactly=True):
                named[concept.concept_id] = spans[0]
        is_about_tax = bool(named) or not self._tax_words.isdisjoint(words)
        for concept in self.concepts:
            phrases = concept.specific_phrases
            if is_about_tax:
                phrases |= concept.search_phrases
            if spans := _matches(phrases, words):
                phrased[concept.concept_id] = spans

        def counts_beside_a_name(span: frozenset[int]) -> bool:
            return any(span > name for name in named.values()) or all(
                span.isdisjoint(name) for name in named.values()
            )

        matches = dict(named) if named else {cid: spans[0] for cid, spans in phrased.items()}
        for cid, spans in phrased.items() if named else ():
            if span := next(filter(counts_beside_a_name, spans), None):
                matches[cid] = max(matches.get(cid, span), span, key=len)
        kept = {
            cid: span
            for cid, span in matches.items()
            if not any(span < other for other in matches.values())
        }
        replaced = {parent for cid in kept for parent in self._ancestors(self._by_id[cid])}
        linked = sorted(
            (cid for cid in kept if cid not in replaced),
            key=lambda cid: (cid not in named, -len(kept[cid]), min(kept[cid]), cid),
        )
        return LinkedTopics(tuple(self._by_id[cid] for cid in linked))


def _parents(concept: Concept) -> tuple[str, ...]:
    return (*((concept.broader,) if concept.broader is not None else ()), *concept.requires)


def _matches(
    labels: frozenset[tuple[str, ...]], words: tuple[str, ...], *, exactly: bool = False
) -> list[frozenset[int]]:
    """Word positions of every label found in the question, longest first."""
    find = _find_name if exactly else _find_label
    found = {span for label in labels if (span := find(label, words))}
    return sorted(found, key=lambda span: (-len(span), sorted(span)))


def _find_name(name: tuple[str, ...], words: tuple[str, ...]) -> frozenset[int]:
    """Positions of an official name, written as a name: "tax number", not "tax to a mobile number"."""
    for start in range(len(words) - len(name) + 1):
        if words[start : start + len(name)] == name:
            return frozenset(range(start, start + len(name)))
    return frozenset()


def _find_label(label: tuple[str, ...], words: tuple[str, ...]) -> frozenset[int]:
    """Positions of every label word, in any order, within a short stretch of the question."""
    window = len(label) + (_MAX_LABEL_GAP if len(label) > 1 else 0)
    for start in range(len(words)):
        if words[start] not in label:
            continue
        found: dict[str, int] = {}
        for pos in range(start, min(start + window, len(words))):
            if words[pos] in label:
                found.setdefault(words[pos], pos)
        if len(found) == len(set(label)):
            return frozenset(found.values())
    return frozenset()


@functools.lru_cache(maxsize=2)
def load_tax_ontology(
    path: Path = ONTOLOGY_JSONLD, glossary_path: Path = GLOSSARY_YAML
) -> TaxOntology:
    """Load and validate the ontology; a broken file raises instead of degrading retrieval silently."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    glossary_raw = yaml.safe_load(glossary_path.read_text(encoding="utf-8"))
    glossary = {str(term["id"]): term for term in glossary_raw["terms"]}
    return TaxOntology(
        tuple(_parse_concept(item, glossary) for item in raw["concepts"]),
        version=str(raw["version"]),
        tax_words=frozenset(stem for w in _labels(raw, "questionContext") for stem in _stems(w)),
        tax_word_locales=frozenset(raw.get("questionContext", {})),
    )
