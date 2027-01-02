"""Model-phrased knowledge answers through agentgateway, with pre-acceptance grounding checks (ADR-0032).

The Sunflower text model may only *rephrase* the single cited knowledge chunk for the user's
question and language. Its reply is accepted only when every check below passes; otherwise the
runtime keeps the extractive, cited answer it has always produced:

0. Phrasing is switched on: `SSRA_LLM_COMPOSE_MODE=rephrase`. The default, `off`, keeps the
   extractive answer, because the checks below are lexical and cannot prove that a rephrase is
   entailed by the source (for example, a reply can name the wrong ministry using only words
   that occur in the chunk).
1. The LLM route is configured, the degradation ladder allows generation, the tier is T0-T3, the
   locale is one the model is declared for, and this is not a guard-requested regeneration.
2. The reply is non-empty plain text (no markup, code fences, or JSON) and not `ABSTAIN`.
3. Every number in the reply occurs in the cited evidence (numeric provenance, Invariant 5).
4. Every web address in the reply is a complete address found in the evidence, or is on an
   official SSRA portal host (`etax.nra.gov.ss`, `customs.eservices.gov.ss`). An address without
   a scheme (`www.example.org/page`) follows the same rule; a bare host also passes when the
   evidence has an address on that host.
5. Claim support, for English and Arabic replies:
   a. The reply adds no negation word that the evidence lacks. The words are compared exactly, so
      "must not" is rejected when the evidence only says "never".
   b. The reply does not open with a yes/no word unless the evidence opens in the same way.
   c. The reply has content words, and at least `_MIN_CONTENT_COVERAGE` of them
      (`_MIN_ARABIC_CONTENT_COVERAGE` in Arabic) occur in the evidence. An English reply names no
      temporal unit that the evidence lacks.
   d. The reply drops no negation: see `_drops_negation`.
   Replies in other locales cannot be checked this way, so they are kept only for locales the
   operator lists in `SSRA_LLM_UNVERIFIED_LOCALES` (empty by default: the extractive answer is
   shown).
6. Political-neutrality / no-promises and PII guards pass.
7. The model call ends before the turn deadline (the web BFF aborts turns after 15 s).

The citation stays the retrieved chunk, so the Stage 11 output guard re-validates grounding,
numeric provenance, PII, and neutrality on the final Answer as before.
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise
from typing import Any
from urllib.parse import urlsplit

from ssra_core import (
    ChannelCapabilities,
    LocaleCode,
    RiskTier,
    SSRAError,
    normalize_arabic_text,
    tokenize_for_retrieval,
)
from ssra_llm import PromptRegistry, load_routing_config
from ssra_security import redact_for_logs_and_models

from ssra_runtime.guardrails.neutrality import validate_neutrality_and_promises
from ssra_runtime.guardrails.numeric_provenance import numbers_absent_from_evidence
from ssra_runtime.guardrails.pii import verify_no_cross_subject_or_unmasked_pii
from ssra_runtime.retrieval.rerank import order_chunks_for_llm_context
from ssra_runtime.tools.llm_client import GovernedLlmClient, get_default_llm_client

logger = logging.getLogger("ssra_runtime.llm_compose")

_LOCALE_NAMES: dict[LocaleCode, str] = {
    LocaleCode.EN: "English",
    LocaleCode.DIN: "Dinka (Thuɔŋjäŋ)",
    LocaleCode.BFA: "Bari",
    LocaleCode.PGA: "Juba Arabic",
    LocaleCode.AR: "Arabic",
    LocaleCode.NUS: "Nuer",
    LocaleCode.ZNE: "Zande",
    LocaleCode.SHK: "Shilluk",
}
_OFFICIAL_URL_HOSTS = ("etax.nra.gov.ss", "customs.eservices.gov.ss")
_URL_RE = re.compile(r"https?://[^\s)\]>\"']+", flags=re.IGNORECASE)
# A domain without a scheme. The last label is Latin letters. A capitalised last label is a new
# sentence after a missing space ("2009.The"), unless it is a common top-level domain. The limits
# keep the search quick on a hostile reply. Of a longer address, the last labels still match.
_BARE_DOMAIN_RE = re.compile(
    r"(?<![\w-])(?:[\w-]{1,63}\.){1,8}"
    r"(?:(?i:com|net|org|info|biz|gov|ss|online|site|app|xyz)|(?![A-Z][a-z]+\b)[A-Za-z]{2,})"
    r"(?![\w-])(?::\d+)?(?:[/?#][^\s)\]>\"']*)?"
)
_MARKUP_RE = re.compile(r"[<>{}]|```|^\s*#", flags=re.MULTILINE)
_URL_TRAILING = ".,;:!?"
_WORD_RE = re.compile(r"[a-z]+(?:'[a-z]+)?")
_NEGATIONS = frozenset(
    {
        "not", "no", "never", "without", "cannot", "can't", "don't", "doesn't", "didn't",
        "isn't", "aren't", "wasn't", "weren't", "won't", "shouldn't", "mustn't", "needn't",
        "nor", "neither", "none", "nothing", "nobody", "unless", "except",
        "prohibited", "forbidden", "banned", "invalid", "discontinued",
    }
)  # fmt: skip
_STOPWORDS = frozenset(
    {
        "about", "also", "been", "being", "can", "could", "does", "each", "from", "have",
        "here", "into", "more", "most", "must", "need", "only", "should", "some", "such",
        "than", "that", "their", "them", "then", "there", "these", "they", "this", "those",
        "through", "using", "very", "what", "when", "where", "which", "while", "will", "with",
        "would", "your", "yours", "you", "please", "first", "next", "after", "before",
    }
)  # fmt: skip
_TEMPORAL_UNIT_CANONICAL: dict[str, str] = {
    "daily": "freq_day",
    "weekly": "freq_week",
    "monthly": "freq_month",
    "quarterly": "freq_quarter",
    "annual": "freq_year",
    "annually": "freq_year",
    "yearly": "freq_year",
    "day": "unit_day",
    "days": "unit_day",
    "week": "unit_week",
    "weeks": "unit_week",
    "month": "unit_month",
    "months": "unit_month",
    "quarter": "unit_quarter",
    "quarters": "unit_quarter",
    "year": "unit_year",
    "years": "unit_year",
}
_ARABIC_NEGATIONS = frozenset(
    {
        "لا", "ليس", "ليست", "غير", "بدون", "لن", "لم", "ممنوع", "يمنع", "محظور",
        "دون", "عدم", "ممنوعه", "محظوره", "تمنع", "يحظر", "تحظر",
    }
)  # fmt: skip
_ANSWER_WORDS = frozenset(
    {
        "yes", "yeah", "yep", "yup", "no", "nope", "nah", "sure", "certainly", "absolutely",
        "definitely", "indeed", "correct", "true", "false", "ok", "okay",
        "نعم", "اجل", "بلي", "ايوه", "ايوا", "طبعا", "اكيد", "بالتاكيد", "صحيح", "كلا", "لا",
    }
)  # fmt: skip
_ARABIC_NO = "لا"
# The first word, and whether punctuation follows it ("No, ..." as opposed to "No visitor ...").
_OPENING_RE = re.compile(r"[\W\d_]*([^\W\d_]+)\s*([^\w\s]?)")
# Three-letter words that carry no claim, for the sentence comparison in `_drops_negation`.
_SHORT_FUNCTION_WORDS = frozenset(
    {
        "the", "and", "for", "are", "was", "has", "had", "its", "our", "his", "her", "who",
        "how", "but", "may", "per", "any", "all",
    }
)  # fmt: skip
_NUMBER_ABBREVIATION_RE = re.compile(r"\bno\.\s*(?=\d)", flags=re.IGNORECASE)
_EVIDENCE_SENTENCE_RE = re.compile(r"[.!?؟](?=\s+(?![a-z\d\s]))|(?<!:)\n\s*\n")
_REPLY_SENTENCE_RE = re.compile(r"[.!?؟](?=\s)|[;؛\n]")
_ARABIC_ARTICLE_RE = re.compile(r"^(?:[وفبك]?ال|و?لل)(?=\w{3})")
_MIN_CONTENT_COVERAGE = 0.8
_MIN_ARABIC_CONTENT_COVERAGE = 0.7
_STEM_CHARS = 5
_ARABIC_STEM_CHARS = 4
_MIN_NEGATED_OVERLAP = 0.5
# Leave the web BFF time to run guards and return the extractive answer after the model gives up.
_DEADLINE_RESERVE_SECONDS = 2.0
_MIN_MODEL_SECONDS = 1.0
PROMPT_ID = "compose_knowledge_v1"
MODEL_ROUTE_LLM = "agentgateway:llm_primary"
MODEL_ROUTE_RETRIEVAL_ONLY = "none:retrieval-only-cards"
# Adaptive half-open CPU backpressure state: when a CPU LLM call times out/fails, fast-return
# grounded extractive answers during the configured cooldown instead of queuing 9s timeouts.
_CPU_COOLDOWN_STATE: dict[str, float] = {"until": 0.0}


def _cpu_timeout_cooldown_seconds() -> float:
    raw = os.environ.get("SSRA_LLM_TIMEOUT_COOLDOWN_SECONDS", "").strip()
    if not raw:
        return 0.0
    try:
        return max(0.0, min(float(raw), 120.0))
    except ValueError:
        return 0.0


def reset_llm_cpu_cooldown() -> None:
    """Clear the adaptive CPU LLM cooldown window (used in tests and recovery drills)."""
    _CPU_COOLDOWN_STATE["until"] = 0.0


@dataclass(frozen=True)
class LlmComposeOutcome:
    """Result of one attempt: accepted text (or None) plus an audit-safe trace (no prompt or reply text)."""

    text: str | None
    trace: dict[str, Any]


def _model_locales() -> frozenset[str]:
    models = load_routing_config().get("hf_cache", {}).get("models", {})
    primary = models.get("llm_primary", {}) if isinstance(models, dict) else {}
    raw = primary.get("locales", ["en"]) if isinstance(primary, dict) else ["en"]
    return frozenset(str(x) for x in raw)


def _normalize_url(url: str) -> str:
    clean = url.rstrip(_URL_TRAILING)
    match = re.match(r"^(https?)://([^/?#]+)(.*)$", clean, flags=re.IGNORECASE)
    if match is None:
        return clean
    scheme, host, rest = match.groups()
    return f"{scheme.lower()}://{host.lower()}{rest.rstrip('/')}"


def _url_host(url: str) -> str:
    """Return the host, with a user name or a port if the address has one, so neither can pass for it."""
    has_scheme = re.match("https?://", url, flags=re.IGNORECASE)
    try:
        return urlsplit(url if has_scheme else f"//{url}").netloc.lower()
    except ValueError:
        return ""


def _url_allowed(url: str, evidence: str) -> bool:
    """Accept a complete address found in the evidence, or any address on an official portal host."""
    normalized = _normalize_url(url)
    if normalized in {_normalize_url(u) for u in _URL_RE.findall(evidence)}:
        return True
    return _url_host(normalized) in _OFFICIAL_URL_HOSTS


def _bare_domains(text: str) -> list[str]:
    found: list[str] = _BARE_DOMAIN_RE.findall(_URL_RE.sub(" ", text))
    return [_normalize_url(f"https://{d}").removeprefix("https://") for d in found]


def _bare_domain_allowed(domain: str, evidence: str) -> bool:
    """Accept an official host, a host found in the evidence, or a complete evidence address."""
    known = set(_bare_domains(evidence))
    known |= {
        re.sub(r"^https?://", "", _normalize_url(u), flags=re.IGNORECASE)
        for u in _URL_RE.findall(evidence)
    }
    known |= {_url_host(address) for address in known}
    return domain in known or _url_host(domain) in _OFFICIAL_URL_HOSTS


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(_URL_RE.sub(" ", text).lower().replace("’", "'"))


def _opening(text: str) -> tuple[str, bool]:
    match = _OPENING_RE.match(normalize_arabic_text(text).lower())
    return (match.group(1), bool(match.group(2))) if match else ("", False)


def _opens_with_unsupported_answer(reply: str, evidence: str) -> bool:
    """Whether the reply opens with a yes/no word and the evidence does not open in the same way."""
    opening = _opening(reply)
    return opening[0] in _ANSWER_WORDS and opening != _opening(evidence)


def _after_answer_word(sentence: str) -> str | None:
    """Return what follows an opening "No," or "Yes,", or None when *sentence* has no such opening."""
    normalized = normalize_arabic_text(sentence).lower()
    match = _OPENING_RE.match(normalized)
    if match is None or not match[2] or match[1] not in _ANSWER_WORDS:
        return None
    return normalized[match.end() :]


def _without_answer_words(text: str) -> str:
    """Remove each opening "No," or "Yes,": it answers a question and negates no sentence."""
    sentences: list[str] = []
    for sentence in _EVIDENCE_SENTENCE_RE.split(text):
        body = _after_answer_word(sentence)
        sentences.append(sentence if body is None else body)
    # A blank line, because `_EVIDENCE_SENTENCE_RE` splits there again.
    return "\n\n".join(sentences)


def _evidence_sentences(text: str, is_negated: Callable[[str], bool]) -> list[str]:
    """Split evidence into sentences and list items; a negated list heading keeps its items."""
    out: list[str] = []
    for sentence in _EVIDENCE_SENTENCE_RE.split(text):
        items = re.split("[;؛]", sentence)
        for index, item in enumerate(items):
            heading, colon, _ = item.rpartition(":")
            if colon and is_negated(heading):
                out.append(" ".join(items[index:]))
                break
            out.append(item)
    return out


def _drops_negation(
    reply: str,
    evidence: str,
    *,
    is_negated: Callable[[str], bool],
    stems: Callable[[str], set[str]],
) -> bool:
    """Whether a reply sentence without a negation restates an evidence sentence that has one.

    A reply sentence without a negation is rejected when one of its content words occurs in the
    evidence only in negated sentences, or when a negated sentence has at least
    `_MIN_NEGATED_OVERLAP` of its content words. The second rule does not apply when one evidence
    sentence without a negation has all of its content words.

    A reply sentence that opens with "No," is compared without that word, and so is the evidence.
    """
    reply = _NUMBER_ABBREVIATION_RE.sub(" ", reply)
    evidence = _NUMBER_ABBREVIATION_RE.sub(" ", _URL_RE.sub(" ", evidence))

    def split_by_negation(text: str) -> tuple[list[set[str]], list[set[str]], set[str]]:
        negated: list[set[str]] = []
        plain: list[set[str]] = []
        for sentence in _evidence_sentences(text, is_negated):
            (negated if is_negated(sentence) else plain).append(stems(sentence))
        return negated, plain, set[str]().union(*negated) - set[str]().union(*plain)

    whole = split_by_negation(evidence)
    without_answers = split_by_negation(_without_answer_words(evidence))
    for sentence in _REPLY_SENTENCE_RE.split(reply):
        body = _after_answer_word(sentence)
        claim = sentence if body is None else body
        negated, plain, only_negated = whole if body is None else without_answers
        content = stems(claim)
        if not content or is_negated(claim):
            continue
        if content & only_negated:
            return True
        if any(content <= other for other in plain):
            continue
        if any(len(content & other) >= _MIN_NEGATED_OVERLAP * len(content) for other in negated):
            return True
    return False


def _english_is_negated(text: str) -> bool:
    return not _NEGATIONS.isdisjoint(_words(text))


def _english_stems(text: str) -> set[str]:
    ignored = _STOPWORDS | _SHORT_FUNCTION_WORDS | _NEGATIONS
    return {w[:_STEM_CHARS] for w in _words(text) if len(w) >= 3 and w not in ignored}


def _arabic_tokens(text: str) -> list[str]:
    """All tokens in order, with a joined conjunction removed from a negation ("ولا" -> "لا")."""
    tokens = tokenize_for_retrieval(text, drop_stopwords=False)
    return [t[1:] if t[0] in "وف" and t[1:] in _ARABIC_NEGATIONS else t for t in tokens]


def _arabic_is_negated(text: str) -> bool:
    return not _ARABIC_NEGATIONS.isdisjoint(_arabic_tokens(text))


def _arabic_stems(text: str) -> set[str]:
    return {
        _ARABIC_ARTICLE_RE.sub("", t)[:_ARABIC_STEM_CHARS]
        for t in tokenize_for_retrieval(text, drop_stopwords=True)
        if len(t) >= 3 and _ARABIC_NEGATIONS.isdisjoint((t, t[1:]))
    }


def _arabic_opens_with_unsupported_answer(reply: str, evidence: str) -> bool:
    """The opening rule for Arabic, where "لا" is both the answer "no" and a negation particle.

    With punctuation after it, an opening "لا" is the answer. Without, it is a particle only when the
    evidence has it before the same word.
    """
    word, punctuated = _opening(reply)
    if word != _ARABIC_NO or punctuated:
        return _opens_with_unsupported_answer(reply, evidence)
    evidence_tokens = _arabic_tokens(_without_answer_words(evidence))
    phrase = tuple(_arabic_tokens(reply)[:2])
    return phrase not in set(pairwise(evidence_tokens))


def claim_support_issue(reply: str, *, evidence: str) -> str | None:
    """Lexical claim-support check for an English reply against its cited evidence.

    Rejects cheap rephrase failure modes: introduced or dropped negations, an opening yes/no that
    the source does not give, a reply without content words, wording not supported by the cited
    statutory chunk, and swapped temporal units (e.g. 'monthly' -> 'daily').
    """
    reply_words = _words(reply)
    evidence_words = set(_words(evidence))
    if any(w in _NEGATIONS and w not in evidence_words for w in reply_words):
        return "UNSUPPORTED_NEGATION"
    if _opens_with_unsupported_answer(reply, evidence):
        return "UNSUPPORTED_ANSWER_WORD"
    claimed = _NEGATIONS.intersection(_words(_without_answer_words(reply)))
    if not claimed.issubset(_words(_without_answer_words(evidence))):
        return "UNSUPPORTED_NEGATION"
    if not _english_stems(reply):
        return "NO_CONTENT_WORDS"
    ignored = _STOPWORDS | _SHORT_FUNCTION_WORDS
    # A reply of short words only ("Fee: 5000 SSP.") is measured on those.
    content = [w for w in reply_words if len(w) >= 4 and w not in _STOPWORDS] or [
        w for w in reply_words if len(w) == 3 and w not in ignored
    ]
    # Match inflections ("file"/"filed", "returns"/"return") on a shared 4-5 letter prefix.
    stems = {e[:n] for e in evidence_words for n in (_STEM_CHARS - 1, _STEM_CHARS)}
    supported = sum(
        1 for w in content if w in evidence_words or w[: min(_STEM_CHARS, len(w))] in stems
    )
    if supported / len(content) < _MIN_CONTENT_COVERAGE:
        return "UNSUPPORTED_CLAIM"
    reply_units = {
        _TEMPORAL_UNIT_CANONICAL[w] for w in reply_words if w in _TEMPORAL_UNIT_CANONICAL
    }
    evidence_units = {
        _TEMPORAL_UNIT_CANONICAL[w] for w in evidence_words if w in _TEMPORAL_UNIT_CANONICAL
    }
    if reply_units - evidence_units:
        return "UNSUPPORTED_TEMPORAL_UNIT"
    if _drops_negation(reply, evidence, is_negated=_english_is_negated, stems=_english_stems):
        return "DROPPED_NEGATION"
    return None


def arabic_claim_support_issue(reply: str, *, evidence: str) -> str | None:
    """Orthography-normalized Arabic claim-support, yes/no & negation check against Arabic evidence."""
    reply_ar = normalize_arabic_text(reply)
    ev_ar = normalize_arabic_text(evidence)
    if not any("\u0600" <= ch <= "\u06ff" for ch in ev_ar):
        return "CLAIM_SUPPORT_UNVERIFIABLE_LOCALE"
    raw_reply_toks = set(_arabic_tokens(reply_ar))
    raw_ev_toks = set(_arabic_tokens(ev_ar))
    if any(neg in raw_reply_toks and neg not in raw_ev_toks for neg in _ARABIC_NEGATIONS):
        return "UNSUPPORTED_NEGATION"
    if _arabic_opens_with_unsupported_answer(reply_ar, ev_ar):
        return "UNSUPPORTED_ANSWER_WORD"
    claimed = _ARABIC_NEGATIONS.intersection(_arabic_tokens(_without_answer_words(reply_ar)))
    if not claimed.issubset(_arabic_tokens(_without_answer_words(ev_ar))):
        return "UNSUPPORTED_NEGATION"
    if not _arabic_stems(reply_ar):
        return "NO_CONTENT_WORDS"
    content = [t for t in tokenize_for_retrieval(reply_ar, drop_stopwords=True) if len(t) >= 3]
    ev_content = set(tokenize_for_retrieval(ev_ar, drop_stopwords=True))
    ev_prefixes = {t[:4] for t in ev_content if len(t) >= 4}
    supported = sum(1 for t in content if t in ev_content or (len(t) >= 4 and t[:4] in ev_prefixes))
    if supported / len(content) < _MIN_ARABIC_CONTENT_COVERAGE:
        return "UNSUPPORTED_CLAIM"
    if _drops_negation(reply_ar, ev_ar, is_negated=_arabic_is_negated, stems=_arabic_stems):
        return "DROPPED_NEGATION"
    return None


def compose_mode() -> str:
    """`rephrase` lets the model phrase knowledge answers; anything else (default `off`) keeps them extractive."""
    return os.environ.get("SSRA_LLM_COMPOSE_MODE", "off").strip().lower()


def _unverified_locales() -> frozenset[str]:
    raw = os.environ.get("SSRA_LLM_UNVERIFIED_LOCALES", "")
    return frozenset(x.strip() for x in raw.split(",") if x.strip())


def check_model_reply(
    reply: str, *, evidence: str, locale: LocaleCode = LocaleCode.EN
) -> str | None:
    """Return a rejection reason for a model reply, or None when it may be shown to the user."""
    text = reply.strip()
    if not text:
        return "EMPTY"
    if text.upper().strip(" .") == "ABSTAIN":
        return "MODEL_ABSTAINED"
    if _MARKUP_RE.search(text):
        return "MARKUP"
    untraced = numbers_absent_from_evidence(text, evidence=[evidence])
    if untraced:
        return "UNTRACED_NUMBER"
    if any(not _url_allowed(u, evidence) for u in _URL_RE.findall(text)):
        return "UNTRACED_URL"
    if any(not _bare_domain_allowed(d, evidence) for d in _bare_domains(text)):
        return "UNTRACED_URL"
    # Addresses are checked above; their labels are not words of the claim.
    prose = _BARE_DOMAIN_RE.sub(" ", _URL_RE.sub(" ", text))
    if locale == LocaleCode.EN:
        unsupported = claim_support_issue(prose, evidence=evidence)
        if unsupported is not None:
            return unsupported
    elif locale == LocaleCode.AR:
        unsupported_ar = arabic_claim_support_issue(prose, evidence=evidence)
        if unsupported_ar is not None and locale.value not in _unverified_locales():
            return unsupported_ar
    elif locale.value not in _unverified_locales():
        return "CLAIM_SUPPORT_UNVERIFIABLE_LOCALE"
    if not validate_neutrality_and_promises(text).passed:
        return "NEUTRALITY"
    if not verify_no_cross_subject_or_unmasked_pii(text).passed:
        return "PII"
    return None


def compose_with_llm(
    *,
    question: str,
    chunk: dict[str, Any],
    extra_chunks: list[dict[str, Any]] | None = None,
    locale: LocaleCode,
    capabilities: ChannelCapabilities,
    tier: RiskTier,
    llm_enabled_by_ladder: bool,
    is_regeneration: bool,
    shares_the_turn: bool = False,
    deadline_monotonic: float | None = None,
    thread_id: str | None = None,
    client: GovernedLlmClient | None = None,
) -> LlmComposeOutcome:
    """Try to phrase a grounded answer from *chunk* (and optional U-ordered *extra_chunks*) with the text model; never raises."""
    base: dict[str, Any] = {"prompt_id": PROMPT_ID, "model_route": MODEL_ROUTE_RETRIEVAL_ONLY}
    skip_reason: str | None = None
    remaining: float | None = None
    if deadline_monotonic is not None:
        remaining = deadline_monotonic - time.monotonic() - _DEADLINE_RESERVE_SECONDS
    if compose_mode() != "rephrase":
        skip_reason = "COMPOSE_DISABLED"
    elif not llm_enabled_by_ladder:
        skip_reason = "DEGRADATION_LADDER"
    elif is_regeneration:
        skip_reason = "GUARD_REGENERATION"
    elif shares_the_turn:
        skip_reason = "SEVERAL_PARTS"
    elif tier == RiskTier.T4:
        skip_reason = "TIER_T4_HUMAN_ONLY"
    elif locale.value not in _model_locales():
        skip_reason = "LOCALE_NOT_DECLARED_FOR_MODEL"
    elif not question.strip():
        skip_reason = "EMPTY_QUESTION"
    elif remaining is not None and remaining < _MIN_MODEL_SECONDS:
        skip_reason = "TURN_DEADLINE"
    elif (
        client is None
        and _cpu_timeout_cooldown_seconds() > 0.0
        and time.monotonic() < _CPU_COOLDOWN_STATE["until"]
    ):
        skip_reason = "CPU_BACKPRESSURE_COOLDOWN"
    if skip_reason is not None:
        return LlmComposeOutcome(text=None, trace={**base, "outcome": skip_reason})
    try:
        active = client if client is not None else get_default_llm_client()
    except SSRAError as exc:
        # An unsafe or invalid SSRA_LLM_GATEWAY_URL stays rejected; the turn keeps its extractive answer.
        logger.warning("llm_compose_misconfigured code=%s", exc.code.value)
        return LlmComposeOutcome(text=None, trace={**base, "outcome": "LLM_ROUTE_MISCONFIGURED"})
    if active is None:
        return LlmComposeOutcome(text=None, trace={**base, "outcome": "LLM_ROUTE_NOT_CONFIGURED"})

    ordered_chunks = order_chunks_for_llm_context([chunk, *(extra_chunks or [])])
    evidence_text = "\n\n".join(str(c.get("content", "")) for c in ordered_chunks)
    registry = PromptRegistry.load_default()
    envelope = registry.build_layered_prompt(
        prompt_id=PROMPT_ID,
        locale=locale,
        capabilities=capabilities,
        user_input_redacted=redact_for_logs_and_models(question),
        retrieved_evidence=[
            {
                "doc_title": c.get("doc_title"),
                "section_anchor": c.get("section_anchor"),
                "effective_from": c.get("effective_from"),
                "content": str(c.get("content", "")),
            }
            for c in ordered_chunks
        ],
        tool_artifacts=[],
    )
    language = _LOCALE_NAMES.get(locale, "English")
    system_prompt = f"{envelope.system_instructions}\n\nReply language: {language}."
    trace: dict[str, Any] = {
        **base,
        "prompt_version": f"{registry.version}/{envelope.prompt_version}",
    }
    try:
        completion = active.complete(
            system_prompt=system_prompt,
            user_prompt=envelope.spotlighted_data_block,
            tier=tier,
            timeout_seconds=remaining,
            thread_id=thread_id,
        )
    except SSRAError as exc:
        cooldown_s = _cpu_timeout_cooldown_seconds()
        if client is None and cooldown_s > 0.0:
            _CPU_COOLDOWN_STATE["until"] = time.monotonic() + cooldown_s
        logger.warning(
            "llm_compose_unavailable code=%s cooldown_s=%.1f", exc.code.value, cooldown_s
        )
        return LlmComposeOutcome(text=None, trace={**trace, "outcome": "UPSTREAM_UNAVAILABLE"})

    if client is None:
        _CPU_COOLDOWN_STATE["until"] = 0.0

    trace["latency_ms"] = completion.latency_ms
    rejection = check_model_reply(completion.text, evidence=evidence_text, locale=locale)
    if rejection is not None:
        logger.info("llm_compose_rejected reason=%s", rejection)
        return LlmComposeOutcome(text=None, trace={**trace, "outcome": f"REJECTED:{rejection}"})
    logger.info("llm_compose_accepted latency_ms=%d", completion.latency_ms)
    return LlmComposeOutcome(
        text=completion.text.strip(),
        trace={**trace, "outcome": "ACCEPTED", "model_route": MODEL_ROUTE_LLM},
    )
