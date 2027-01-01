"""Governed LLM egress policy shared by agentgateway and the runtime client (Sections 5, 6.4, 8; ADR-0032).

The text model is reached only through agentgateway's OpenAI-compatible `/v1/chat/completions`
route. This module holds the pure, network-free rules that both ends enforce:

- Risk tier comes from the policy gate (never the model) and travels in `X-SSRA-Risk-Tier`;
  `T4` turns never reach a model.
- Only plain `system` + `user` text messages, a single non-streaming choice, no tools,
  functions or response-format hooks, and a hard `max_tokens` cap.
- Multimodal / control special tokens are stripped (CVE-2026-44222) and the `model` field is
  forced to the operator-configured model, so a caller cannot select another checkpoint.
"""

from __future__ import annotations

import hashlib
import math
from typing import Any

from ssra_core import McpErrorCode, RiskTier, SSRAError

from ssra_llm.router import VllmServingGuard

RISK_TIER_HEADER = "X-SSRA-Risk-Tier"
# Names the conversation by a hash, so that the gateway can limit what one conversation uses.
CONVERSATION_HEADER = "X-SSRA-Conversation-Ref"
LLM_ALLOWED_TIERS: frozenset[RiskTier] = frozenset(
    {RiskTier.T0, RiskTier.T1, RiskTier.T2, RiskTier.T3}
)
DEFAULT_MAX_TOKENS_CAP = 1024
_ALLOWED_ROLES = ("system", "user")
_ALLOWED_KEYS = frozenset({"model", "messages", "max_tokens", "temperature", "stream"})
_MAX_MESSAGE_CHARS = 32_000


def conversation_ref(thread_id: str) -> str:
    return hashlib.sha256(thread_id.encode()).hexdigest()[:32]


def parse_risk_tier(raw: str | None) -> RiskTier:
    """Parse the policy-gate tier header, rejecting missing, unknown, or human-only (`T4`) tiers."""
    try:
        tier = RiskTier((raw or "").strip().upper())
    except ValueError as exc:
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            f"{RISK_TIER_HEADER} header must name a policy-gate risk tier",
            status_code=400,
        ) from exc
    if tier not in LLM_ALLOWED_TIERS:
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            f"Tier {tier.value} turns are human-only and never reach a model",
            status_code=403,
        )
    return tier


def build_grounded_chat_request(
    *,
    system_prompt: str,
    user_prompt: str,
    max_tokens: int,
    model: str | None = None,
) -> dict[str, Any]:
    """Build the minimal OpenAI-compatible body the runtime sends (deterministic, no thinking trace)."""
    guard = VllmServingGuard()
    body = guard.build_thinking_chat_request(
        model=model or "",
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        max_tokens=max_tokens,
        enable_thinking=False,
    )
    # `chat_template_kwargs` is applied by the gateway; the wire contract here stays minimal.
    body.pop("chat_template_kwargs", None)
    if not model:
        body.pop("model", None)
    body["stream"] = False
    return body


def sanitize_chat_egress_request(
    body: dict[str, Any],
    *,
    forced_model: str | None,
    max_tokens_cap: int = DEFAULT_MAX_TOKENS_CAP,
) -> dict[str, Any]:
    """Validate a chat request at agentgateway and return the exact body forwarded upstream."""
    if not forced_model:
        # The route forces the operator-pinned checkpoint; without a pin the upstream default
        # would pick the model, so the route counts as not configured.
        raise SSRAError(
            McpErrorCode.UPSTREAM_UNAVAILABLE,
            "LLM route has no pinned model (SSRA_LLM_MODEL)",
            status_code=503,
        )
    unexpected = set(body) - _ALLOWED_KEYS
    if unexpected:
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            f"Fields not allowed through the governed LLM route: {sorted(unexpected)}",
            status_code=400,
        )
    if body.get("stream") not in (None, False):
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "Streaming is not allowed through the governed LLM route",
            status_code=400,
        )
    raw_messages = body.get("messages")
    if not isinstance(raw_messages, list) or not raw_messages or len(raw_messages) > 2:
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "messages must be one optional system message followed by one user message",
            status_code=400,
        )
    messages: list[dict[str, str]] = []
    for idx, msg in enumerate(raw_messages):
        if not isinstance(msg, dict) or set(msg) - {"role", "content"}:
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                "Each message may carry only role and content",
                status_code=400,
            )
        role = msg.get("role")
        content = msg.get("content")
        expected_role = _ALLOWED_ROLES[idx] if len(raw_messages) == 2 else "user"
        if role != expected_role or not isinstance(content, str) or not content.strip():
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                "messages must be plain-text system then user turns",
                status_code=400,
            )
        if len(content) > _MAX_MESSAGE_CHARS:
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                "Message content exceeds the governed context budget",
                status_code=413,
            )
        clean = VllmServingGuard.strip_special_tokens(content)
        if not clean.strip():
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                "messages must contain text after special tokens are removed",
                status_code=400,
            )
        messages.append({"role": str(role), "content": clean})

    raw_max = body.get("max_tokens", max_tokens_cap)
    if isinstance(raw_max, bool) or not isinstance(raw_max, int) or raw_max <= 0:
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "max_tokens must be a positive integer",
            status_code=400,
        )
    raw_temp = body.get("temperature", 0.0)
    if isinstance(raw_temp, bool) or not isinstance(raw_temp, (int, float)):
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "temperature must be a number",
            status_code=400,
        )
    try:
        temperature = float(raw_temp)
    except OverflowError:
        temperature = math.inf
    if not math.isfinite(temperature):
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            "temperature must be a finite number",
            status_code=400,
        )

    forwarded: dict[str, Any] = {
        "messages": messages,
        "max_tokens": min(raw_max, max_tokens_cap),
        "temperature": min(max(temperature, 0.0), 1.0),
        "stream": False,
        # Qwen3.5 chat template: answer directly, no <think> trace on the governed route.
        "chat_template_kwargs": {"enable_thinking": False},
    }
    forwarded["model"] = forced_model
    return forwarded


def extract_completion_text(payload: dict[str, Any]) -> str:
    """Return the assistant answer text from an OpenAI-compatible completion, without any thinking trace."""
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise SSRAError(
            McpErrorCode.UPSTREAM_UNAVAILABLE,
            "LLM upstream returned no choices",
            status_code=502,
        )
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise SSRAError(
            McpErrorCode.UPSTREAM_UNAVAILABLE,
            "LLM upstream returned a malformed choice",
            status_code=502,
        )
    _thinking, answer = VllmServingGuard.extract_thinking_and_answer(message)
    return answer
