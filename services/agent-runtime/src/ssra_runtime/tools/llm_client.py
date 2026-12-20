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
    RISK_TIER_HEADER,
    build_grounded_chat_request,
    extract_completion_text,
    parse_risk_tier,
)
from ssra_security import is_allowed_sovereign_host

# The web BFF aborts a turn after 15 s (apps/web/server.js, /api/turns), so the model call must end
# well before that, leaving time for retrieval, guards, and delivery of the extractive answer.
DEFAULT_TIMEOUT_SECONDS = 9.0
MAX_TIMEOUT_SECONDS = 10.0
DEFAULT_MAX_TOKENS = 256

# httpx timeouts are per operation (connect, write, each read), not a total deadline, so the whole
# request runs on a worker thread and the caller stops waiting at the wall-clock budget. The worker
# itself stops reading and closes the connection once the budget is spent (`_post`), so an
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
    ) -> LlmCompletion:
        """Return the model's answer text, or raise `SSRAError` so the caller can degrade safely.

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
        headers = {
            RISK_TIER_HEADER: tier.value,
            "traceparent": ensure_w3c_traceparent(traceparent or get_active_traceparent()),
        }
        gw_token = (os.environ.get("SSRA_GATEWAY_INTERNAL_TOKEN") or "").strip()
        if not gw_token:
            gw_token_file = (os.environ.get("SSRA_GATEWAY_INTERNAL_TOKEN_FILE") or "").strip()
            if gw_token_file:
                from ssra_security import read_secret_file

                gw_token = read_secret_file(gw_token_file)
        if gw_token:
            headers["Authorization"] = f"Bearer {gw_token}"
        started = time.monotonic()
        try:
            future = _REQUEST_POOL.submit(self._post, body, headers, budget)
            try:
                resp = future.result(timeout=budget)
            except concurrent.futures.TimeoutError as exc:
                future.cancel()
                raise httpx.TimeoutException(
                    "LLM request exceeded the turn's wall-clock budget"
                ) from exc
            if resp.status_code != 200:
                raise SSRAError(
                    McpErrorCode.UPSTREAM_UNAVAILABLE,
                    f"agentgateway LLM route returned HTTP {resp.status_code}",
                    status_code=503,
                )
            text = extract_completion_text(resp.json())
        except (httpx.HTTPError, ValueError) as exc:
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

    def _post(self, body: dict[str, Any], headers: dict[str, str], budget: float) -> httpx.Response:
        """Send the request and stop reading the body once the wall-clock budget is spent.

        The body is streamed so the worker checks the deadline between chunks and closes the
        connection itself; a response that keeps trickling bytes cannot hold the worker.
        """
        deadline = time.monotonic() + budget
        with (
            httpx.Client(
                timeout=httpx.Timeout(budget, connect=min(5.0, budget)),
                transport=self._transport,
                trust_env=False,
            ) as client,
            client.stream("POST", self.endpoint, json=body, headers=headers) as resp,
        ):
            chunks: list[bytes] = []
            for chunk in resp.iter_bytes():
                if time.monotonic() > deadline:
                    raise httpx.TimeoutException("LLM response exceeded the wall-clock budget")
                chunks.append(chunk)
            return httpx.Response(resp.status_code, headers=resp.headers, content=b"".join(chunks))


@functools.lru_cache(maxsize=1)
def get_default_llm_client() -> GovernedLlmClient | None:
    """Process-wide client built once from the environment (None when the LLM route is not configured)."""
    return GovernedLlmClient.from_env()
