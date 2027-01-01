"""OpenTelemetry GenAI & MCP semantic conventions (`v0.1.0`, Nov 2026 / semconv v1.45.0), OTLP/HTTP exporter & FinOps cost discipline (Sections 8.1, 13 & 14.3)."""

from __future__ import annotations

import concurrent.futures
import http.client
import json
import math
import os
import re
import secrets
import ssl
import threading
import time
from collections.abc import Callable, Generator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlparse

from ssra_core.contracts import ChannelName, IntentName, LocaleCode, RiskTier
from ssra_core.ids import new_id

_W3C_TRACEPARENT_RE = re.compile(r"^00-([0-9a-f]{32})-([0-9a-f]{16})-([0-9a-f]{2})$")
_ALLOWED_CAPTURE_CONTENT_MODES = frozenset(
    {"NO_CONTENT", "SPAN_ONLY", "EVENT_ONLY", "SPAN_AND_EVENT"}
)


def get_genai_capture_content_mode(env: Mapping[str, str] | None = None) -> str:
    """Enforce OTel GenAI `v0.1.0` `OTEL_INSTRUMENTATION_GENAI_CAPTURE_CONTENT` (defaults fail-closed to `NO_CONTENT`)."""
    source = env if env is not None else os.environ
    raw = str(source.get("OTEL_INSTRUMENTATION_GENAI_CAPTURE_CONTENT", "") or "").strip().upper()
    return raw if raw in _ALLOWED_CAPTURE_CONTENT_MODES else "NO_CONTENT"


def ensure_w3c_traceparent(traceparent: str | None = None) -> str:
    """Validate or mint a W3C Trace Context `traceparent` header (`00-<trace_id>-<span_id>-01`)."""
    if traceparent:
        candidate = traceparent.strip().lower()
        match = _W3C_TRACEPARENT_RE.match(candidate)
        if match and match.group(1) != "0" * 32 and match.group(2) != "0" * 16:
            return candidate
    trace_id = secrets.token_hex(16)
    span_id = secrets.token_hex(8)
    return f"00-{trace_id}-{span_id}-01"


@dataclass(frozen=True)
class McpSpanAttributes:
    """OpenTelemetry GenAI & MCP Semantic Conventions (`semantic-conventions-genai v0.1.0`)."""

    span_name: str
    mcp_method_name: str
    mcp_protocol_version: str
    mcp_server_name: str
    gen_ai_operation_name: str
    gen_ai_tool_name: str
    gen_ai_tool_call_id: str
    gen_ai_tool_type: str
    ssra_risk_tier: str
    ssra_data_classification: str
    rpc_status_code: str
    traceparent: str
    gen_ai_agent_name: str = "ssra-assist"
    gen_ai_conversation_id: str = ""

    def to_otel_dict(self) -> dict[str, str]:
        """Serialize MCP span attributes per OTel GenAI `v0.1.0` (using `rpc.status_code`)."""
        attrs = {
            "mcp.method.name": self.mcp_method_name,
            "mcp.protocol.version": self.mcp_protocol_version,
            "mcp.server.name": self.mcp_server_name,
            "gen_ai.operation.name": self.gen_ai_operation_name,
            "gen_ai.agent.name": self.gen_ai_agent_name,
            "gen_ai.tool.name": self.gen_ai_tool_name,
            "gen_ai.tool.call.id": self.gen_ai_tool_call_id,
            "gen_ai.tool.type": self.gen_ai_tool_type,
            "ssra.risk_tier": self.ssra_risk_tier,
            "ssra.data_classification": self.ssra_data_classification,
            "rpc.status_code": self.rpc_status_code,
            "traceparent": self.traceparent,
        }
        if self.gen_ai_conversation_id:
            attrs["gen_ai.conversation.id"] = self.gen_ai_conversation_id
        return attrs


def build_mcp_span_attributes(
    *,
    server_name: str,
    tool_name: str,
    tier: RiskTier,
    data_classification: str = "PUBLIC",
    mcp_method: str = "tools/call",
    protocol_version: str = "2026-07-28",
    tool_call_id: str | None = None,
    status_code: str = "OK",
    traceparent: str | None = None,
    conversation_id: str = "",
) -> McpSpanAttributes:
    """Construct standardized OpenTelemetry MCP span attributes per `{mcp.method.name} {target}` convention."""
    resolved_tp = ensure_w3c_traceparent(traceparent)
    resolved_call_id = tool_call_id or new_id("call")
    target = f"{server_name}.{tool_name}" if tool_name else server_name
    return McpSpanAttributes(
        span_name=f"{mcp_method} {target}",
        mcp_method_name=mcp_method,
        mcp_protocol_version=protocol_version,
        mcp_server_name=server_name,
        gen_ai_operation_name="execute_tool" if mcp_method == "tools/call" else "mcp_request",
        gen_ai_tool_name=tool_name or mcp_method,
        gen_ai_tool_call_id=resolved_call_id,
        gen_ai_tool_type="extension",
        ssra_risk_tier=tier.value,
        ssra_data_classification=data_classification,
        rpc_status_code=status_code,
        traceparent=resolved_tp,
        gen_ai_conversation_id=conversation_id,
    )


@dataclass(frozen=True)
class GenAISpanAttributes:
    """OpenTelemetry GenAI `v0.1.0` span attributes (`gen_ai.provider.name`, `gen_ai.operation.name`, cache usage)."""

    gen_ai_provider_name: str
    gen_ai_request_model: str
    gen_ai_usage_input_tokens: int | None
    gen_ai_usage_output_tokens: int | None
    ssra_channel: str
    ssra_locale: str
    ssra_intent: str
    ssra_risk_tier: str
    ssra_knowledge_snapshot: str
    ssra_estimated_cost_usd: float | None
    gen_ai_usage_cache_read_input_tokens: int | None = None
    gen_ai_response_ttft_ms: float = 0.0
    gen_ai_operation_name: str = "invoke_agent"
    gen_ai_agent_name: str = "ssra-assist"
    gen_ai_conversation_id: str = ""
    ssra_plan_digest: str | None = None
    ssra_plan_verdict: str | None = None
    ssra_plan_goal_count: int | None = None
    ssra_plan_open_goal_count: int | None = None

    def to_otel_dict(self) -> dict[str, Any]:
        """Serialize GenAI span attributes per OTel `semantic-conventions-genai v0.1.0`.

        What is not known has no attribute.
        """
        attrs: dict[str, Any] = {
            "gen_ai.provider.name": self.gen_ai_provider_name,
            "gen_ai.operation.name": self.gen_ai_operation_name,
            "gen_ai.agent.name": self.gen_ai_agent_name,
            "gen_ai.request.model": self.gen_ai_request_model,
            "gen_ai.usage.input_tokens": self.gen_ai_usage_input_tokens,
            "gen_ai.usage.output_tokens": self.gen_ai_usage_output_tokens,
            "gen_ai.usage.cache_read.input_tokens": self.gen_ai_usage_cache_read_input_tokens,
            "gen_ai.response.ttft_ms": self.gen_ai_response_ttft_ms,
            "ssra.channel": self.ssra_channel,
            "ssra.locale": self.ssra_locale,
            "ssra.intent": self.ssra_intent,
            "ssra.risk_tier": self.ssra_risk_tier,
            "ssra.knowledge_snapshot": self.ssra_knowledge_snapshot,
            "ssra.cost.estimated_usd": self.ssra_estimated_cost_usd,
            "ssra.plan.digest": self.ssra_plan_digest,
            "ssra.plan.verdict": self.ssra_plan_verdict,
            "ssra.plan.goal_count": self.ssra_plan_goal_count,
            "ssra.plan.open_goal_count": self.ssra_plan_open_goal_count,
        }
        if self.gen_ai_conversation_id:
            attrs["gen_ai.conversation.id"] = self.gen_ai_conversation_id
        return {name: value for name, value in attrs.items() if value is not None}


def build_genai_span_attributes(
    *,
    model: str,
    input_tokens: int | None = None,
    output_tokens: int | None = None,
    channel: ChannelName,
    locale: LocaleCode,
    intent: IntentName | str,
    tier: RiskTier,
    knowledge_snapshot: str = "2026.10.1",
    cached_input_tokens: int = 0,
    ttft_ms: float = 0.0,
    sms_segments: int = 0,
    provider_name: str = "ssra.sovereign.vllm",
    operation_name: str = "invoke_agent",
    conversation_id: str = "",
    plan_digest: str | None = None,
    plan_verdict: Literal["complete", "partial", "nothing"] | None = None,
    plan_goal_count: int | None = None,
    plan_open_goal_count: int | None = None,
) -> GenAISpanAttributes:
    """Build OpenTelemetry GenAI `v0.1.0` span attributes with sovereign prefix-cache cost attribution.

    The token numbers are what the model reported. Leave them out if nobody counted them, and the span
    names no cost either.
    """
    intent_val = intent.value if isinstance(intent, IntentName) else str(intent)
    bounded_cached = (
        None if input_tokens is None else max(0, min(input_tokens, cached_input_tokens))
    )
    if channel == ChannelName.WHATSAPP:
        channel_cost = 0.005
    elif channel == ChannelName.SMS:
        channel_cost = max(1, sms_segments) * 0.012
    else:
        channel_cost = 0.0
    estimated_cost: float | None = None
    if input_tokens is not None and bounded_cached is not None and output_tokens is not None:
        uncached_input = max(0, input_tokens - bounded_cached)
        token_cost = (
            (uncached_input * 0.0001)
            + (bounded_cached * 0.00001)
            + (max(0, output_tokens) * 0.0003)
        ) / 1000.0
        estimated_cost = round(token_cost + channel_cost, 8)
    return GenAISpanAttributes(
        gen_ai_provider_name=provider_name,
        gen_ai_request_model=model,
        gen_ai_usage_input_tokens=input_tokens,
        gen_ai_usage_output_tokens=output_tokens,
        gen_ai_usage_cache_read_input_tokens=bounded_cached,
        gen_ai_response_ttft_ms=round(max(0.0, ttft_ms), 2) if math.isfinite(ttft_ms) else 0.0,
        gen_ai_operation_name=operation_name,
        gen_ai_conversation_id=conversation_id,
        ssra_channel=channel.value,
        ssra_locale=locale.value,
        ssra_intent=intent_val,
        ssra_risk_tier=tier.value,
        ssra_knowledge_snapshot=knowledge_snapshot,
        ssra_estimated_cost_usd=estimated_cost,
        ssra_plan_digest=plan_digest,
        ssra_plan_verdict=plan_verdict,
        ssra_plan_goal_count=plan_goal_count,
        ssra_plan_open_goal_count=plan_open_goal_count,
    )


def build_genai_evaluation_event(
    *,
    evaluation_name: str,
    score_value: float,
    score_label: str,
    explanation: str = "",
    conversation_id: str = "",
    traceparent: str | None = None,
) -> dict[str, Any]:
    """Build an OpenTelemetry GenAI `v0.1.0` `gen_ai.evaluation.result` event payload."""
    attrs: dict[str, Any] = {
        "gen_ai.evaluation.name": evaluation_name,
        "gen_ai.evaluation.score.value": round(float(score_value), 4),
        "gen_ai.evaluation.score.label": score_label,
    }
    if explanation:
        attrs["gen_ai.evaluation.explanation"] = explanation[:240]
    if conversation_id:
        attrs["gen_ai.conversation.id"] = conversation_id
    return {
        "event_name": "gen_ai.evaluation.result",
        "traceparent": ensure_w3c_traceparent(traceparent),
        "attributes": attrs,
    }


def _otel_kv(key: str, val: Any) -> dict[str, Any]:
    if isinstance(val, bool):
        return {"key": key, "value": {"boolValue": val}}
    if isinstance(val, int):
        return {"key": key, "value": {"intValue": str(val)}}
    if isinstance(val, float):
        return {"key": key, "value": {"doubleValue": val}}
    return {"key": key, "value": {"stringValue": str(val)}}


class OtlpHttpTelemetryExporter:
    """Zero-dependency non-blocking OTLP/HTTP JSON exporter for GenAI/MCP spans and `gen_ai.evaluation.result` events."""

    _MAX_PENDING = 64

    def __init__(
        self,
        *,
        endpoint: str | None = None,
        service_name: str = "ssra-agent-runtime",
        transport: Callable[[str, bytes], None] | None = None,
        synchronous: bool = False,
    ) -> None:
        self._explicit_endpoint = endpoint
        self.service_name = service_name
        self._transport = transport
        self._synchronous = synchronous
        self._pending = threading.BoundedSemaphore(self._MAX_PENDING)
        self._capture_lock = threading.Lock()
        self._capture_sinks: dict[object, tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {}
        self._pool = concurrent.futures.ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="ssra-otlp"
        )

    @contextmanager
    def capture_events(
        self,
    ) -> Generator[tuple[list[dict[str, Any]], list[dict[str, Any]]], None, None]:
        """Capture emitted OTLP spans and log events in-process without monkey-patching methods."""
        spans: list[dict[str, Any]] = []
        logs: list[dict[str, Any]] = []
        token = object()
        with self._capture_lock:
            self._capture_sinks[token] = (spans, logs)
        try:
            yield spans, logs
        finally:
            with self._capture_lock:
                self._capture_sinks.pop(token, None)

    def close(self) -> None:
        """Wait for queued background OTLP exports to drain and shut down the worker thread."""
        self._pool.shutdown(wait=True)

    def _resolve_endpoint(self) -> str:
        raw = (
            self._explicit_endpoint
            if self._explicit_endpoint is not None
            else os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT", "")
        )
        return raw.strip().rstrip("/")

    def _send_http(
        self, scheme: str, hostname: str, port: int | None, path: str, body: bytes
    ) -> bool:
        try:
            conn_cls = (
                http.client.HTTPSConnection if scheme == "https" else http.client.HTTPConnection
            )
            kwargs: dict[str, Any] = {"timeout": 1.5}
            if scheme == "https":
                ca_file = os.getenv("OTEL_EXPORTER_OTLP_CERTIFICATE", "").strip()
                cert_file = os.getenv("OTEL_EXPORTER_OTLP_CLIENT_CERTIFICATE", "").strip()
                key_file = os.getenv("OTEL_EXPORTER_OTLP_CLIENT_KEY", "").strip()
                context = ssl.create_default_context(cafile=ca_file or None)
                if cert_file:
                    context.load_cert_chain(certfile=cert_file, keyfile=key_file or None)
                kwargs["context"] = context
            conn = conn_cls(hostname, port, **kwargs)
            try:
                conn.request(
                    "POST",
                    path or "/",
                    body=body,
                    headers={"Content-Type": "application/json"},
                )
                resp = conn.getresponse()
                resp.read()
                return 200 <= resp.status < 300
            finally:
                conn.close()
        except Exception:
            return False

    def _post_json(self, url: str, payload: dict[str, Any]) -> bool:
        try:
            parsed = urlparse(url)
            if parsed.scheme not in ("http", "https") or not parsed.hostname:
                return False
            port = parsed.port
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            if self._transport is not None:
                self._transport(url, body)
                return True
            if self._synchronous:
                return self._send_http(parsed.scheme, parsed.hostname, port, parsed.path, body)
            if not self._pending.acquire(blocking=False):
                return False

            def _bg_task(
                scheme: str = parsed.scheme,
                host: str = parsed.hostname,
                dst_port: int | None = port,
                path: str = parsed.path,
                data: bytes = body,
            ) -> None:
                try:
                    self._send_http(scheme, host, dst_port, path, data)
                finally:
                    self._pending.release()

            try:
                self._pool.submit(_bg_task)
            except Exception:
                self._pending.release()
                return False
            return True
        except Exception:
            return False

    def emit_span(
        self,
        *,
        name: str,
        attributes: Mapping[str, Any],
        traceparent: str | None = None,
        start_time_unix_nano: int | None = None,
        end_time_unix_nano: int | None = None,
        status_ok: bool = True,
        service_name: str | None = None,
    ) -> bool:
        """Export one OTLP/HTTP JSON span to `{endpoint}/v1/traces`; no-op when endpoint is unset."""
        if self._capture_sinks:
            with self._capture_lock:
                for span_sink, _ in self._capture_sinks.values():
                    span_sink.append(
                        {
                            "name": name,
                            "attributes": dict(attributes),
                            "traceparent": traceparent or "",
                        }
                    )
        endpoint = self._resolve_endpoint()
        if not endpoint:
            return False
        tp = ensure_w3c_traceparent(traceparent)
        parts = tp.split("-")
        now_ns = time.time_ns()
        start_ns = start_time_unix_nano or now_ns
        end_ns = max(start_ns, end_time_unix_nano or now_ns)
        svc = service_name or self.service_name
        payload = {
            "resourceSpans": [
                {
                    "resource": {
                        "attributes": [
                            _otel_kv("service.name", svc),
                            _otel_kv("gen_ai.capture_content", get_genai_capture_content_mode()),
                        ]
                    },
                    "scopeSpans": [
                        {
                            "scope": {"name": "ssra.genai.otel", "version": "0.1.0"},
                            "spans": [
                                {
                                    "traceId": parts[1],
                                    "spanId": secrets.token_hex(8),
                                    "parentSpanId": parts[2],
                                    "name": name,
                                    "kind": 1,
                                    "startTimeUnixNano": str(start_ns),
                                    "endTimeUnixNano": str(end_ns),
                                    "attributes": [_otel_kv(k, v) for k, v in attributes.items()],
                                    "status": {"code": 1 if status_ok else 2},
                                }
                            ],
                        }
                    ],
                }
            ]
        }
        return self._post_json(f"{endpoint}/v1/traces", payload)

    def emit_log_event(
        self,
        *,
        event_name: str,
        attributes: Mapping[str, Any],
        traceparent: str | None = None,
        service_name: str | None = None,
    ) -> bool:
        """Export one OTLP/HTTP JSON log event (e.g. `gen_ai.evaluation.result`) to `{endpoint}/v1/logs`."""
        if self._capture_sinks:
            with self._capture_lock:
                for _, log_sink in self._capture_sinks.values():
                    log_sink.append(
                        {
                            "event_name": event_name,
                            "attributes": dict(attributes),
                            "traceparent": traceparent or "",
                        }
                    )
        endpoint = self._resolve_endpoint()
        if not endpoint:
            return False
        tp = ensure_w3c_traceparent(traceparent)
        parts = tp.split("-")
        now_ns = time.time_ns()
        svc = service_name or self.service_name
        payload = {
            "resourceLogs": [
                {
                    "resource": {"attributes": [_otel_kv("service.name", svc)]},
                    "scopeLogs": [
                        {
                            "scope": {"name": "ssra.genai.otel", "version": "0.1.0"},
                            "logRecords": [
                                {
                                    "timeUnixNano": str(now_ns),
                                    "severityNumber": 9,
                                    "severityText": "INFO",
                                    "eventName": event_name,
                                    "traceId": parts[1],
                                    "spanId": parts[2],
                                    "attributes": [_otel_kv(k, v) for k, v in attributes.items()],
                                }
                            ],
                        }
                    ],
                }
            ]
        }
        return self._post_json(f"{endpoint}/v1/logs", payload)


otlp_exporter = OtlpHttpTelemetryExporter()


FinOpsAction = Literal[
    "NORMAL",
    "USE_T0_SEMANTIC_CACHE_OR_FAQ",
    "DOWNGRADE_COMPOSITION_VERBOSITY",
    "PRESERVE_SAFETY_VERIFIERS",
]


@dataclass(frozen=True)
class FinOpsBudgetDecision:
    tier: RiskTier
    action: FinOpsAction
    effective_max_tokens: int
    safety_verifiers_preserved: bool


def evaluate_finops_turn_budget(
    *,
    tier: RiskTier,
    daily_budget_utilization: float,
    requested_max_tokens: int = 1024,
) -> FinOpsBudgetDecision:
    """Enforce Section 13 Cost Discipline: never downgrade T2/T3 safety verifiers; trim verbosity or T0 first."""
    if not math.isfinite(daily_budget_utilization) or daily_budget_utilization < 0.0:
        raise ValueError("daily_budget_utilization must be a finite non-negative float")
    if requested_max_tokens <= 0:
        raise ValueError("requested_max_tokens must be positive")

    if daily_budget_utilization < 0.90:
        return FinOpsBudgetDecision(
            tier=tier,
            action="NORMAL",
            effective_max_tokens=requested_max_tokens,
            safety_verifiers_preserved=True,
        )

    if tier == RiskTier.T0:
        return FinOpsBudgetDecision(
            tier=tier,
            action="USE_T0_SEMANTIC_CACHE_OR_FAQ",
            effective_max_tokens=min(requested_max_tokens, 256),
            safety_verifiers_preserved=True,
        )
    if tier == RiskTier.T1:
        return FinOpsBudgetDecision(
            tier=tier,
            action="DOWNGRADE_COMPOSITION_VERBOSITY",
            effective_max_tokens=min(requested_max_tokens, 384),
            safety_verifiers_preserved=True,
        )
    return FinOpsBudgetDecision(
        tier=tier,
        action="PRESERVE_SAFETY_VERIFIERS",
        effective_max_tokens=min(requested_max_tokens, 512),
        safety_verifiers_preserved=True,
    )


@dataclass(frozen=True)
class AgenticCxSpanAttributes:
    """October 2026 SSRA Agentic CX, EQ & Workforce Collaboration OpenTelemetry Attributes."""

    goal_id: str
    goal_step_count: int
    goal_outcome: Literal[
        "autonomous_resolved",
        "partly_resolved",
        "async_continued",
        "eq_escalated",
        "t4_mandatory_handoff",
        "abstained",
    ]
    eq_emotion: str
    eq_intensity: float
    eq_frustration_velocity: float
    eq_tone_adapted: bool
    language_state: str
    locale: str
    handoff_clean: bool
    voice_ttfa_ms: float | None = None
    hybrid_voice_mode: Literal["none", "s2s_fast_ack", "cascaded_governed"] = "none"
    offline_pack_used: bool = False

    def to_otel_dict(self) -> dict[str, Any]:
        """Serialize Agentic CX and EQ span attributes to an OpenTelemetry attribute dictionary."""
        attrs: dict[str, Any] = {
            "ssra.cx.goal.id": self.goal_id,
            "ssra.cx.goal.step_count": self.goal_step_count,
            "ssra.cx.goal.outcome": self.goal_outcome,
            "ssra.cx.eq.emotion": self.eq_emotion,
            "ssra.cx.eq.intensity": self.eq_intensity,
            "ssra.cx.eq.frustration_velocity": self.eq_frustration_velocity,
            "ssra.cx.eq.tone_adapted": self.eq_tone_adapted,
            "ssra.cx.language.state": self.language_state,
            "ssra.cx.language.locale": self.locale,
            "ssra.cx.handoff.clean": self.handoff_clean,
            "ssra.cx.voice.hybrid_mode": self.hybrid_voice_mode,
            "ssra.cx.offline.pack_used": self.offline_pack_used,
        }
        if self.voice_ttfa_ms is not None and math.isfinite(self.voice_ttfa_ms):
            attrs["ssra.cx.voice.ttfa_ms"] = self.voice_ttfa_ms
        return attrs


def build_agentic_cx_span_attributes(
    *,
    goal_id: str,
    goal_step_count: int = 1,
    goal_outcome: Literal[
        "autonomous_resolved",
        "partly_resolved",
        "async_continued",
        "eq_escalated",
        "t4_mandatory_handoff",
        "abstained",
    ] = "autonomous_resolved",
    eq_emotion: str = "calm",
    eq_intensity: float = 0.1,
    eq_frustration_velocity: float = 0.0,
    eq_tone_adapted: bool = False,
    language_state: str = "LOCKED",
    locale: LocaleCode = LocaleCode.EN,
    handoff_clean: bool = True,
    voice_ttfa_ms: float | None = None,
    hybrid_voice_mode: Literal[
        "none",
        "s2s_fast_ack",
        "cascaded_governed",
        "S2S_FAST_ACK_CACHED",
        "CASCADED_GOVERNED_STT_LLM_TTS",
    ] = "none",
    offline_pack_used: bool = False,
) -> AgenticCxSpanAttributes:
    """Construct validated OpenTelemetry Agentic CX and EQ span attributes."""
    resolved_ttfa = (
        round(max(0.0, voice_ttfa_ms), 2)
        if voice_ttfa_ms is not None and math.isfinite(voice_ttfa_ms)
        else None
    )
    mapped_mode: Literal["none", "s2s_fast_ack", "cascaded_governed"] = (
        "s2s_fast_ack"
        if hybrid_voice_mode in ("s2s_fast_ack", "S2S_FAST_ACK_CACHED")
        else "cascaded_governed"
        if hybrid_voice_mode in ("cascaded_governed", "CASCADED_GOVERNED_STT_LLM_TTS")
        else "none"
    )
    return AgenticCxSpanAttributes(
        goal_id=goal_id,
        goal_step_count=max(1, goal_step_count),
        goal_outcome=goal_outcome,
        eq_emotion=eq_emotion,
        eq_intensity=round(max(0.0, min(1.0, eq_intensity)), 2),
        eq_frustration_velocity=round(max(-1.0, min(1.0, eq_frustration_velocity)), 2),
        eq_tone_adapted=eq_tone_adapted,
        language_state=language_state,
        locale=locale.value,
        handoff_clean=handoff_clean,
        voice_ttfa_ms=resolved_ttfa,
        hybrid_voice_mode=mapped_mode,
        offline_pack_used=offline_pack_used,
    )
