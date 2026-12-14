"""Model-phrased knowledge answers through agentgateway, with pre-acceptance grounding checks (ADR-0032).

The Sunflower text model may only *rephrase* the single cited knowledge chunk for the user's
question and language. Its reply is accepted only when every check below passes; otherwise the
runtime keeps the extractive, cited answer it has always produced:

1. The LLM route is configured, the degradation ladder allows generation, the tier is T0-T3, the
   locale is one the model is declared for, and this is not a guard-requested regeneration.
2. The reply is non-empty plain text (no markup, code fences, or JSON) and not `ABSTAIN`.
3. Every number in the reply occurs in the cited evidence (numeric provenance, Invariant 5).
4. Every web address in the reply occurs in the evidence or is an official SSRA portal.
5. Political-neutrality / no-promises and PII guards pass.

The citation stays the retrieved chunk, so the Stage 11 output guard re-validates grounding,
numeric provenance, PII, and neutrality on the final Answer as before.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any

from ssra_core import ChannelCapabilities, LocaleCode, RiskTier, SSRAError
from ssra_llm import PromptRegistry, load_routing_config

from ssra_runtime.guardrails.neutrality import validate_neutrality_and_promises
from ssra_runtime.guardrails.numeric_provenance import numbers_absent_from_evidence
from ssra_runtime.guardrails.pii import verify_no_cross_subject_or_unmasked_pii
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
PROMPT_ID = "compose_knowledge_v1"
MODEL_ROUTE_LLM = "agentgateway:llm_primary"
MODEL_ROUTE_RETRIEVAL_ONLY = "none:retrieval-only-cards"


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


def _url_allowed(url: str, evidence: str) -> bool:
    clean = url.rstrip(".,;:")
    if clean in evidence:
        return True
    host = re.sub(r"^https?://", "", clean, flags=re.IGNORECASE).split("/", 1)[0].lower()
    return host in _OFFICIAL_URL_HOSTS


def check_model_reply(reply: str, *, evidence: str) -> str | None:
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
    if not validate_neutrality_and_promises(text).passed:
        return "NEUTRALITY"
    if not verify_no_cross_subject_or_unmasked_pii(text).passed:
        return "PII"
    return None


def compose_with_llm(
    *,
    question: str,
    chunk: dict[str, Any],
    locale: LocaleCode,
    capabilities: ChannelCapabilities,
    tier: RiskTier,
    llm_enabled_by_ladder: bool,
    is_regeneration: bool,
    client: GovernedLlmClient | None = None,
) -> LlmComposeOutcome:
    """Try to phrase a grounded answer from *chunk* with the text model; never raises."""
    active = client if client is not None else get_default_llm_client()
    base: dict[str, Any] = {"prompt_id": PROMPT_ID, "model_route": MODEL_ROUTE_RETRIEVAL_ONLY}
    skip_reason: str | None = None
    if active is None:
        skip_reason = "LLM_ROUTE_NOT_CONFIGURED"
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
    if skip_reason is not None or active is None:
        return LlmComposeOutcome(text=None, trace={**base, "outcome": skip_reason})

    evidence_text = str(chunk.get("content", ""))
    registry = PromptRegistry.load_default()
    envelope = registry.build_layered_prompt(
        prompt_id=PROMPT_ID,
        locale=locale,
        capabilities=capabilities,
        user_input_redacted=question,
        retrieved_evidence=[
            {
                "doc_title": chunk.get("doc_title"),
                "section_anchor": chunk.get("section_anchor"),
                "effective_from": chunk.get("effective_from"),
                "content": evidence_text,
            }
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
        )
    except SSRAError as exc:
        logger.warning("llm_compose_unavailable code=%s", exc.code.value)
        return LlmComposeOutcome(text=None, trace={**trace, "outcome": "UPSTREAM_UNAVAILABLE"})

    trace["latency_ms"] = completion.latency_ms
    rejection = check_model_reply(completion.text, evidence=evidence_text)
    if rejection is not None:
        logger.info("llm_compose_rejected reason=%s", rejection)
        return LlmComposeOutcome(text=None, trace={**trace, "outcome": f"REJECTED:{rejection}"})
    logger.info("llm_compose_accepted latency_ms=%d", completion.latency_ms)
    return LlmComposeOutcome(
        text=completion.text.strip(),
        trace={**trace, "outcome": "ACCEPTED", "model_route": MODEL_ROUTE_LLM},
    )
