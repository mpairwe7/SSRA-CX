"""Governed text-model client: every call goes through agentgateway's LLM route (Sections 5, 6.4; ADR-0032).

The runtime never talks to the model server directly. `SSRA_LLM_GATEWAY_URL` names the
agentgateway OpenAI-compatible base URL (for example `http://agentgateway:8088/v1`, or
`http://127.0.0.1:8090/v1` on the Hugging Face Space). When it is unset the client is disabled
and the runtime keeps its deterministic, retrieval-only answers (degradation level 4).

Safety properties:
- The URL must resolve to loopback, RFC 1918, or a single-label Compose service (sovereign egress).
- Risk tier from the policy gate travels in `X-SSRA-Risk-Tier`; `T4` never calls a model.
- A circuit breaker stops a slow or dead CPU model from stalling every turn.
- Errors never carry upstream text back to callers (heap addresses scrubbed, CVE-2026-54236).
"""

from __future__ import annotations

import concurrent.futures
import functools
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx
from ssra_core import (
    McpErrorCode,
    RiskTier,
    SSRAError,
    UpstreamCircuitBreaker,
    ensure_w3c_traceparent,
    get_active_traceparent,
)
from ssra_llm import (
    CONVERSATION_HEADER,
    RISK_TIER_HEADER,
    build_grounded_chat_request,
    conversation_ref,
    extract_completion_text,
    parse_risk_tier,
)
from ssra_security import is_allowed_sovereign_host

from ssra_runtime.tools.gateway_link import client_tls, service_authorization

# The web BFF aborts a turn after 15 s (apps/web/server.js, /api/turns), so the model call must end
# well before that, leaving time for retrieval, guards, and delivery of the extractive answer.
DEFAULT_TIMEOUT_SECONDS = 9.0
MAX_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_TOKENS = 256

# httpx timeouts are per operation (connect, write, each read), not a total deadline, so the whole
# request runs on a worker thread and the caller stops waiting at the wall-clock budget. The worker
# itself stops reading and closes the connection once the budget is spent (`_stream_post`), so an
# abandoned request frees its worker within one read timeout.
_REQUEST_POOL = concurrent.futures.ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="ssra-llm-request"
)


@dataclass(frozen=True)
class LlmCompletion:
    """A model answer with the metadata needed for audit and telemetry (no raw prompt kept)."""

    text: str
    latency_ms: int
    max_tokens: int


def _positive_float(raw: str | None, default: float) -> float:
    try:
        value = float(raw) if raw else default
    except ValueError:
        return default
    return value if value > 0 else default


def _positive_int(raw: str | None, default: int) -> int:
    try:
        value = int(raw) if raw else default
    except ValueError:
        return default
    return value if value > 0 else default


def gateway_headers(tier: RiskTier, *, traceparent: str | None = None) -> dict[str, str]:
    """Headers every governed gateway call carries: risk tier, trace context and the internal token."""
    return {
        RISK_TIER_HEADER: tier.value,
        "traceparent": ensure_w3c_traceparent(traceparent or get_active_traceparent()),
        **service_authorization(),
    }


def post_within_budget(
    endpoint: str,
    body: dict[str, Any],
    headers: dict[str, str],
    *,
    budget: float,
    pool: concurrent.futures.Executor = _REQUEST_POOL,
    transport: httpx.BaseTransport | None = None,
) -> httpx.Response:
    """POST JSON and give up once *budget* wall-clock seconds are spent, waiting for *pool* included."""
    future = pool.submit(_stream_post, endpoint, body, headers, budget, transport)
    try:
        return future.result(timeout=budget)
    except concurrent.futures.TimeoutError as exc:
        future.cancel()
        raise httpx.TimeoutException("gateway request exceeded its wall-clock budget") from exc


def _stream_post(
    endpoint: str,
    body: dict[str, Any],
    headers: dict[str, str],
    budget: float,
    transport: httpx.BaseTransport | None,
) -> httpx.Response:
    """Stream the body so the worker checks the deadline between chunks and closes the connection.

    A response that keeps trickling bytes cannot hold the worker.
    """
    deadline = time.monotonic() + budget
    tls = client_tls()
    with (
        httpx.Client(
            verify=tls.context if tls else True,
            timeout=httpx.Timeout(budget, connect=min(5.0, budget)),
            transport=transport,
            trust_env=False,
        ) as client,
        client.stream("POST", endpoint, json=body, headers=headers) as resp,
    ):
        chunks: list[bytes] = []
        for chunk in resp.iter_bytes():
            if time.monotonic() > deadline:
                raise httpx.TimeoutException("gateway response exceeded the wall-clock budget")
            chunks.append(chunk)
        return httpx.Response(resp.status_code, headers=resp.headers, content=b"".join(chunks))


class GovernedLlmClient:
    """Calls the sovereign text model through agentgateway with tier headers, timeouts, and a breaker."""

    def __init__(
        self,
        *,
        gateway_base_url: str,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        parsed = urlparse(gateway_base_url)
        if parsed.scheme not in {"http", "https"} or not is_allowed_sovereign_host(parsed.hostname):
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "SSRA_LLM_GATEWAY_URL must point at agentgateway on a sovereign (local/private) host",
                status_code=503,
            )
        self.endpoint = gateway_base_url.rstrip("/") + "/chat/completions"
        self.timeout_seconds = min(timeout_seconds, MAX_TIMEOUT_SECONDS)
        self.max_tokens = max_tokens
        self._transport = transport
        self.breaker = UpstreamCircuitBreaker(
            upstream_name="agentgateway-llm",
            failure_threshold=2,
            recovery_timeout_seconds=60,
            max_half_open_probes=1,
        )

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> GovernedLlmClient | None:
        """Build the client from environment, or return None when no gateway LLM route is configured."""
        active = env if env is not None else os.environ
        url = (active.get("SSRA_LLM_GATEWAY_URL") or "").strip()
        if not url:
            return None
        return cls(
            gateway_base_url=url,
            timeout_seconds=_positive_float(
                active.get("SSRA_LLM_TIMEOUT_SECONDS"), DEFAULT_TIMEOUT_SECONDS
            ),
            max_tokens=_positive_int(active.get("SSRA_LLM_MAX_TOKENS"), DEFAULT_MAX_TOKENS),
        )

    def complete(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        tier: RiskTier,
        traceparent: str | None = None,
        timeout_seconds: float | None = None,
        thread_id: str | None = None,
    ) -> LlmCompletion:
        """Return the model's answer text, or raise `SSRAError` so the caller can degrade safely.

        *thread_id* lets the gateway count what one conversation uses. It sends only a hash.
        *timeout_seconds* narrows the configured timeout to what is left of the turn's deadline.
        """
        parse_risk_tier(tier.value)  # T4 and unknown tiers never leave the runtime
        budget = self.timeout_seconds
        if timeout_seconds is not None:
            budget = min(budget, timeout_seconds)
        self.breaker.acquire_call_permission()
        body = build_grounded_chat_request(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            max_tokens=self.max_tokens,
        )
        headers = gateway_headers(tier, traceparent=traceparent)
        if thread_id is not None:
            headers[CONVERSATION_HEADER] = conversation_ref(thread_id)
        started = time.monotonic()
        try:
            resp = post_within_budget(
                self.endpoint, body, headers, budget=budget, transport=self._transport
            )
            if resp.status_code != 200:
                raise SSRAError(
                    McpErrorCode.UPSTREAM_UNAVAILABLE,
                    f"agentgateway LLM route returned HTTP {resp.status_code}",
                    status_code=503,
                )
            text = extract_completion_text(resp.json())
        except (httpx.HTTPError, OSError, ValueError) as exc:
            self.breaker.record_failure()
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                f"agentgateway LLM route unavailable ({type(exc).__name__})",
                status_code=503,
            ) from exc
        except SSRAError:
            self.breaker.record_failure()
            raise
        self.breaker.record_success()
        return LlmCompletion(
            text=text,
            latency_ms=int((time.monotonic() - started) * 1000),
            max_tokens=self.max_tokens,
        )


@functools.lru_cache(maxsize=1)
def get_default_llm_client() -> GovernedLlmClient | None:
    """Process-wide client built once from the environment (None when the LLM route is not configured)."""
    return GovernedLlmClient.from_env()
