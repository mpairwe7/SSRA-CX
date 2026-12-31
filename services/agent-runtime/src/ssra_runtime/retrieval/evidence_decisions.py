"""Optional typed-decision check on retrieved sections, called through agentgateway (ADR-041).

A decision model (Jev, or a self-hosted server with the same System One interface) answers three
yes/no questions about each retrieved section: is it relevant, does it answer the question, does it
carry instructions. The answers may only remove a section or move an answering one forward. They
never add a section, supply a number, or set a risk tier. When the check is off, slow, broken or
misconfigured, the deterministic retrieval result stands.

`SSRA_DECISION_MODE`: `off` (default), `shadow` (log what would change, outside the turn), `enforce`.
Only anonymous questions in `SSRA_DECISION_LOCALES` (default `en`) are sent, because the vendor
documents no language coverage. A question with a long number is never sent: it may be an account, a
phone or an identity number. Names are masked only where the question introduces them (ADR-043).
"""

from __future__ import annotations

import concurrent.futures
import contextvars
import functools
import json
import logging
import os
import re
import threading
import time
import unicodedata
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from ssra_core import McpErrorCode, RiskTier, SSRAError, UpstreamCircuitBreaker
from ssra_security import is_allowed_sovereign_host

from ssra_runtime.tools.llm_client import gateway_headers, post_within_budget

logger = logging.getLogger("ssra_runtime.evidence_decisions")

DECISION_ROUTE = "/evidence-decisions"
MAX_PASSAGES = 5
MAX_QUESTION_CHARS = 500
MAX_PASSAGE_CHARS = 6000
DEFAULT_TIMEOUT_SECONDS = 2.5
MAX_TIMEOUT_SECONDS = 4.0
# The vendor's documented starting points for a yes/no probability. Anything between is undecided
# and changes nothing.
DECIDED_YES = 0.7
DECIDED_NO = 0.3

# Six or more digits, however they are spaced or punctuated.
_LONG_NUMBER_RE = re.compile(r"\d(?:[\W_]{0,3}\d){5,}")

# Kept apart from the text model's workers, so a slow decision server cannot delay an answer.
_REQUEST_POOL = concurrent.futures.ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="ssra-decision-request"
)
_SHADOW_WORKERS = 2
_SHADOW_POOL = concurrent.futures.ThreadPoolExecutor(
    max_workers=_SHADOW_WORKERS, thread_name_prefix="ssra-decision-shadow"
)
# A comparison that finds every slot taken is skipped, not queued.
_SHADOW_SLOTS = threading.BoundedSemaphore(_SHADOW_WORKERS)

DecisionMode = Literal["off", "shadow", "enforce"]


class EvidencePassage(BaseModel):
    """One retrieved section offered for a decision."""

    model_config = ConfigDict(extra="forbid")

    passage_id: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=MAX_PASSAGE_CHARS)


class EvidenceDecisionRequest(BaseModel):
    """What the runtime may send to the gateway: one anonymous question and the retrieved sections."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=MAX_QUESTION_CHARS)
    passages: list[EvidencePassage] = Field(min_length=1, max_length=MAX_PASSAGES)


class EvidenceDecision(BaseModel):
    """Probabilities that the answer is yes, for one section."""

    model_config = ConfigDict(extra="forbid")

    passage_id: str
    relevant: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    answers_question: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)
    contains_instructions: float = Field(ge=0.0, le=1.0, allow_inf_nan=False)


class EvidenceDecisionResponse(BaseModel):
    """Decisions with the exact model version that made them."""

    model_config = ConfigDict(extra="forbid")

    model: str
    decisions: list[EvidenceDecision]


@dataclass(frozen=True)
class EvidenceVerdict:
    """What the decisions change: ids to remove, ids to move forward, and an audit-safe trace."""

    irrelevant: frozenset[str] = frozenset()
    injected: frozenset[str] = frozenset()
    answering: frozenset[str] = frozenset()
    trace: dict[str, Any] = field(default_factory=dict[str, Any])

    @property
    def removed(self) -> frozenset[str]:
        return self.irrelevant | self.injected


EvidenceGate = Callable[[str, list[dict[str, Any]]], EvidenceVerdict]


def may_identify_someone(question: str) -> bool:
    """Tell whether *question* holds a number long enough to be an account, phone or identity number."""
    return _LONG_NUMBER_RE.search(unicodedata.normalize("NFKC", question)) is not None


def decision_mode() -> DecisionMode:
    """Configured mode; an unknown value is treated as `off`."""
    raw = os.environ.get("SSRA_DECISION_MODE", "off").strip().lower()
    return raw if raw == "shadow" or raw == "enforce" else "off"


class EvidenceDecisionClient:
    """Calls agentgateway's evidence-decision route with a wall-clock budget and a breaker."""

    def __init__(
        self,
        *,
        gateway_base_url: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        parsed = urlparse(gateway_base_url)
        if parsed.scheme not in {"http", "https"} or not is_allowed_sovereign_host(parsed.hostname):
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "SSRA_DECISION_GATEWAY_URL must point at agentgateway on a local or private host",
                status_code=503,
            )
        self.endpoint = gateway_base_url.rstrip("/") + DECISION_ROUTE
        self.timeout_seconds = min(timeout_seconds, MAX_TIMEOUT_SECONDS)
        self._transport = transport
        self.breaker = UpstreamCircuitBreaker(
            upstream_name="agentgateway-evidence-decisions",
            failure_threshold=3,
            recovery_timeout_seconds=60,
            max_half_open_probes=1,
        )

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> EvidenceDecisionClient | None:
        """Build the client, or return None when no gateway route is configured."""
        active = env if env is not None else os.environ
        url = (active.get("SSRA_DECISION_GATEWAY_URL") or "").strip()
        if not url:
            return None
        try:
            timeout = float(active.get("SSRA_DECISION_TIMEOUT_SECONDS") or DEFAULT_TIMEOUT_SECONDS)
        except ValueError:
            timeout = DEFAULT_TIMEOUT_SECONDS
        return cls(
            gateway_base_url=url,
            timeout_seconds=timeout if timeout > 0 else DEFAULT_TIMEOUT_SECONDS,
        )

    def decide(self, request: EvidenceDecisionRequest) -> EvidenceDecisionResponse:
        """Return one decision per section, or raise `SSRAError` so the caller keeps its own ranking."""
        self.breaker.acquire_call_permission()
        try:
            resp = post_within_budget(
                self.endpoint,
                request.model_dump(mode="json"),
                gateway_headers(RiskTier.T0),
                budget=self.timeout_seconds,
                pool=_REQUEST_POOL,
                transport=self._transport,
            )
            if resp.status_code != 200:
                raise ValueError(f"HTTP {resp.status_code}")
            parsed = EvidenceDecisionResponse.model_validate_json(resp.content)
            asked = sorted(p.passage_id for p in request.passages)
            if sorted(d.passage_id for d in parsed.decisions) != asked:
                raise ValueError("decisions do not match the sections sent")
        except Exception as exc:
            # Whatever failed, the breaker must hear of it, or its probe slot stays taken for good.
            self.breaker.record_failure()
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                f"evidence decision route unavailable ({type(exc).__name__})",
                status_code=503,
            ) from exc
        self.breaker.record_success()
        return parsed


@functools.lru_cache(maxsize=1)
def get_default_decision_client() -> EvidenceDecisionClient | None:
    """Process-wide client built once from the environment (None when not configured)."""
    return EvidenceDecisionClient.from_env()


def evidence_gate(*, locale: str, is_anonymous: bool) -> EvidenceGate | None:
    """Return the gate for this turn, or None when the turn must not leave the runtime."""
    mode = decision_mode()
    locales = {x.strip() for x in os.environ.get("SSRA_DECISION_LOCALES", "en").split(",")}
    if mode == "off" or not is_anonymous or locale not in locales:
        return None
    try:
        client = get_default_decision_client()
    except (SSRAError, httpx.InvalidURL, ValueError) as exc:
        logger.warning("evidence_decision_misconfigured error=%s", type(exc).__name__)
        return None
    if client is None:
        return None
    return functools.partial(_enforce if mode == "enforce" else _observe, client)


def _enforce(
    client: EvidenceDecisionClient, question: str, chunks: list[dict[str, Any]]
) -> EvidenceVerdict:
    if may_identify_someone(question):
        return EvidenceVerdict(trace={"mode": "enforce", "status": "withheld"})
    verdict = _judge(client, question, chunks)
    return replace(verdict, trace={"mode": "enforce", **verdict.trace})


def _observe(
    client: EvidenceDecisionClient, question: str, chunks: list[dict[str, Any]]
) -> EvidenceVerdict:
    """Log what the decisions would change. The turn neither waits for this nor sees the result."""
    if may_identify_someone(question):
        return EvidenceVerdict(trace={"mode": "shadow", "status": "withheld"})
    if not _SHADOW_SLOTS.acquire(blocking=False):
        return EvidenceVerdict(trace={"mode": "shadow", "status": "skipped"})

    def compare() -> None:
        try:
            trace = _judge(client, question, chunks).trace
            logger.info("evidence_decision_shadow %s", json.dumps(trace, sort_keys=True))
        finally:
            _SHADOW_SLOTS.release()

    _SHADOW_POOL.submit(contextvars.copy_context().run, compare)
    return EvidenceVerdict(trace={"mode": "shadow", "status": "logged"})


def _judge(
    client: EvidenceDecisionClient, question: str, chunks: list[dict[str, Any]]
) -> EvidenceVerdict:
    started = time.monotonic()
    try:
        request = EvidenceDecisionRequest(
            question=question[:MAX_QUESTION_CHARS],
            passages=[
                EvidencePassage(
                    passage_id=str(chk["id"]), text=str(chk["content"])[:MAX_PASSAGE_CHARS]
                )
                for chk in chunks[:MAX_PASSAGES]
            ],
        )
        response = client.decide(request)
    except (SSRAError, ValidationError, KeyError) as exc:
        logger.warning("evidence_decision_unavailable error=%s", type(exc).__name__)
        return EvidenceVerdict(trace={"status": "unavailable"})
    decisions = response.decisions
    injected = frozenset(d.passage_id for d in decisions if d.contains_instructions >= DECIDED_YES)
    irrelevant = frozenset(d.passage_id for d in decisions if d.relevant <= DECIDED_NO) - injected
    answering = frozenset(d.passage_id for d in decisions if d.answers_question >= DECIDED_YES)
    trace = {
        "status": "ok",
        "model": response.model,
        "latency_ms": int((time.monotonic() - started) * 1000),
        "irrelevant_ids": sorted(irrelevant),
        "injected_ids": sorted(injected),
        "answering_ids": sorted(answering),
    }
    return EvidenceVerdict(irrelevant, injected, answering, trace)
