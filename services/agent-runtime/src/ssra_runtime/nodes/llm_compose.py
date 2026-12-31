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
   official SSRA portal host (`etax.nra.gov.ss`, `customs.eservices.gov.ss`).
5. Claim support: an English reply adds no negation the evidence lacks and at least
   `_MIN_CONTENT_COVERAGE` of its content words occur in the evidence. Replies in other locales
   cannot be checked this way, so they are kept only for locales the operator lists in
   `SSRA_LLM_UNVERIFIED_LOCALES` (empty by default: the extractive answer is shown).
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
from dataclasses import dataclass
from typing import Any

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
_MARKUP_RE = re.compile(r"[<>{}]|```|^\s*#", flags=re.MULTILINE)
_URL_TRAILING = ".,;:!?"
_WORD_RE = re.compile(r"[a-z]+(?:'[a-z]+)?")
_NEGATIONS = frozenset(
    {
        "not", "no", "never", "without", "cannot", "can't", "don't", "doesn't", "didn't",
        "isn't", "aren't", "wasn't", "weren't", "won't", "shouldn't", "mustn't", "needn't",
        "nor", "neither", "none", "nothing", "nobody", "unless", "except",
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
    {"لا", "ليس", "ليست", "غير", "بدون", "لن", "لم", "ممنوع", "يمنع", "محظور"}
)
_MIN_CONTENT_COVERAGE = 0.8
_MIN_ARABIC_CONTENT_COVERAGE = 0.7
_STEM_CHARS = 5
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
    return re.sub(r"^https?://", "", url, flags=re.IGNORECASE).split("/", 1)[0].lower()


def _url_allowed(url: str, evidence: str) -> bool:
    """Accept a complete address found in the evidence, or any address on an official portal host."""
    normalized = _normalize_url(url)
    if normalized in {_normalize_url(u) for u in _URL_RE.findall(evidence)}:
        return True
    return _url_host(normalized) in _OFFICIAL_URL_HOSTS


def _words(text: str) -> list[str]:
    return _WORD_RE.findall(_URL_RE.sub(" ", text).lower().replace("’", "'"))


def claim_support_issue(reply: str, *, evidence: str) -> str | None:
    """Lexical claim-support check for an English reply against its cited evidence.

    Rejects cheap rephrase failure modes: introduced negations, wording not supported by the
    cited statutory chunk, and swapped temporal units (e.g. 'monthly' -> 'daily').
    """
    reply_words = _words(reply)
    evidence_words = set(_words(evidence))
    if any(w in _NEGATIONS and w not in evidence_words for w in reply_words):
        return "UNSUPPORTED_NEGATION"
    content = [w for w in reply_words if len(w) >= 4 and w not in _STOPWORDS]
    if not content:
        return None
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
    return None


def arabic_claim_support_issue(reply: str, *, evidence: str) -> str | None:
    """Orthography-normalized Arabic claim-support & negation check against Arabic evidence."""
    reply_ar = normalize_arabic_text(reply)
    ev_ar = normalize_arabic_text(evidence)
    if not any("\u0600" <= ch <= "\u06ff" for ch in ev_ar):
        return "CLAIM_SUPPORT_UNVERIFIABLE_LOCALE"
    raw_reply_toks = set(tokenize_for_retrieval(reply_ar, drop_stopwords=False))
    raw_ev_toks = set(tokenize_for_retrieval(ev_ar, drop_stopwords=False))
    if any(neg in raw_reply_toks and neg not in raw_ev_toks for neg in _ARABIC_NEGATIONS):
        return "UNSUPPORTED_NEGATION"
    content = [t for t in tokenize_for_retrieval(reply_ar, drop_stopwords=True) if len(t) >= 3]
    if not content:
        return None
    ev_content = set(tokenize_for_retrieval(ev_ar, drop_stopwords=True))
    ev_prefixes = {t[:4] for t in ev_content if len(t) >= 4}
    supported = sum(1 for t in content if t in ev_content or (len(t) >= 4 and t[:4] in ev_prefixes))
    if supported / len(content) < _MIN_ARABIC_CONTENT_COVERAGE:
        return "UNSUPPORTED_CLAIM"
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
    if locale == LocaleCode.EN:
        unsupported = claim_support_issue(text, evidence=evidence)
        if unsupported is not None:
            return unsupported
    elif locale == LocaleCode.AR:
        unsupported_ar = arabic_claim_support_issue(text, evidence=evidence)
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
    deadline_monotonic: float | None = None,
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
