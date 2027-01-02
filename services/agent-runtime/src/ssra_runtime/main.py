"""FastAPI application for services/agent-runtime (LangGraph + AG-UI SSE endpoint)."""

from __future__ import annotations

import asyncio
import base64
import hmac
import logging
import os
import re
import secrets
import threading
import time
from collections.abc import Awaitable, Callable, Mapping
from contextlib import closing
from datetime import date
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import ConfigDict, Field, model_validator
from ssra_core import (
    MAX_SPOKEN_SENTENCES,
    METRICS_CONTENT_TYPE,
    AuthLevel,
    ChannelName,
    LocaleCode,
    McpErrorCode,
    RequestModel,
    SSRAError,
    bind_w3c_trace_context,
    ensure_w3c_traceparent,
    get_default_feature_flag_engine,
    install_logging,
    metrics,
    record_chat_turn,
    record_http_security_event,
    record_qdrant_lifecycle_observation,
    record_voice_asr,
    record_voice_tts,
    route_label_from_scope,
)
from ssra_core.deployment import is_reference_mode
from ssra_security import (
    ValkeySecurityReplayStore,
    assert_sovereign_and_production_readiness,
    evaluate_sovereign_and_production_readiness,
    is_signed_speech,
    metrics_scrape_token,
    sign_speech,
)
from ssra_testing import make_conversation_event
from ssra_voice import (
    APPROVED_VOICE_WER_EVIDENCE,
    TTS_CHAIN_DEADLINE_BUDGET_SECONDS,
    LocalOrpheusTtsClient,
    LocalSpeechT5TtsClient,
    LocalWhisperAsrClient,
    TtsPhraseCache,
    TtsSynthesizer,
    VoiceAccess,
    VoiceCallSession,
    VoiceEngines,
    VoiceWerEvidence,
    describe_speech_engine,
    get_local_asr_transcriber,
    get_local_tier2_tts_synthesizer,
    get_local_tts_synthesizer,
    is_fixed_speech,
    speech_engine_availability,
    synthesize_with_cloudflare_fallback,
    text_to_speak,
    transcribe_with_cloudflare_fallback,
    voice_access,
)
from ssra_voice.access import VoicePurpose

from ssra_runtime.address_note import is_address_note
from ssra_runtime.caller_identity import CallerIdentity, CallerIdentityPolicy
from ssra_runtime.field_officer import (
    FieldOfficerAssistRequest,
    FieldOfficerAssistResponse,
)
from ssra_runtime.graphs import (
    SSRAConversationRuntime,
    SubjectAccessError,
    compute_turn_faithfulness,
    validate_safe_thread_id,
)
from ssra_runtime.memory import HydratedCognitiveContext
from ssra_runtime.replay import ReconstructedTurnRecord
from ssra_runtime.safety_replies import SafetyReply, safety_reply
from ssra_runtime.schemas import RuntimeTurnResponse
from ssra_runtime.streaming import stream_agui_events

_VALID_HOST_RE = re.compile(r"^[A-Za-z0-9.\[\]:-]+$")
_MAX_RUNTIME_BODY_BYTES = 1_048_576
_RUNTIME_SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
}


# The channel gateway accepts messages up to this length, so no channel can send a longer one.
MAX_TURN_MESSAGE_CHARS = 4096


class AguiStreamRequest(RequestModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(max_length=MAX_TURN_MESSAGE_CHARS)
    thread_id: str | None = None
    locale: LocaleCode = LocaleCode.EN
    channel: ChannelName = ChannelName.WEB
    # The person said this question and did not type it. A stop of voice by staff holds for it too.
    is_spoken: bool = False
    auth_level: AuthLevel = AuthLevel.ANONYMOUS
    subject_ref: str | None = None
    confirmation_token: str | None = None
    idempotency_key: str | None = None
    low_data_mode: bool = False
    metadata: dict[str, str] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _validate_auth_subject_consistency(self) -> AguiStreamRequest:
        """Synchronize `subject_ref` and `auth_level` and bound `metadata` at the request adapter boundary (ASI03)."""
        if self.auth_level == AuthLevel.ANONYMOUS and self.subject_ref is not None:
            raise ValueError("Anonymous requests cannot specify a non-null subject_ref (ASI03)")
        if len(self.metadata) > 16 or any(
            len(k) > 64 or len(v) > 128 for k, v in self.metadata.items()
        ):
            raise ValueError("Request metadata exceeds entry count (16) or key/value length bounds")
        return self


class ForgetConversationsRequest(RequestModel):
    model_config = ConfigDict(extra="forbid")

    thread_ids: list[str] = Field(min_length=1, max_length=50)


class ForgetConversationsResponse(RequestModel):
    status: Literal["forgotten"]


class MemoryConsentRequest(RequestModel):
    model_config = ConfigDict(extra="forbid")

    consented: bool
    preferred_locale: LocaleCode = LocaleCode.EN
    preferred_channel: ChannelName = ChannelName.WEB
    low_data_mode: bool = False
    high_contrast_a11y: bool = False
    voice_first_a11y: bool = False


class BatchAguiTurnRequest(RequestModel):
    model_config = ConfigDict(extra="forbid")

    items: list[AguiStreamRequest] = Field(min_length=1, max_length=100)


class VoiceTtsRequest(RequestModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=MAX_TURN_MESSAGE_CHARS)
    locale: LocaleCode = LocaleCode.EN
    # `speech_proof` of the answer that has this text. Only our own fixed texts do without one.
    proof: str | None = Field(default=None, max_length=128)
    voice: str | None = None


class VoiceAsrRequest(RequestModel):
    model_config = ConfigDict(extra="forbid")

    audio_base64: str = Field(min_length=8, max_length=2_800_000)
    locale: LocaleCode = LocaleCode.EN
    duration_seconds: float = Field(default=5.0, gt=0.0, le=120.0)
    # The speaker's yes: this recording may go to a recogniser outside SSRA.
    outside_agreed: bool = False


class VoiceReceptionistTurnRequest(RequestModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(min_length=3, max_length=64, pattern=r"^[A-Za-z0-9_:-]+$")
    session_token: str | None = Field(default=None, max_length=128)
    transcript: str = Field(default="", max_length=1000)
    dtmf_digit: str | None = Field(default=None, max_length=2)
    # Without one, the call goes on in its language. A new call is in English then.
    locale: LocaleCode | None = None
    voice_id: str | None = None
    disclosure_finished: bool = False
    assistant_speaking: bool = False
    elapsed_since_tts_end_ms: float | None = None
    synthesize_tts: bool = False


REFERENCE_WER_EVIDENCE: dict[LocaleCode, VoiceWerEvidence] = {
    loc: VoiceWerEvidence(
        locale=loc,
        word_error_rate=0.05,
        test_set="reference-call-receptionist-fixture",
        measured_on=date(2026, 10, 24),
        utterance_count=200,
    )
    for loc in LocaleCode
}
_MAX_VOICE_CALL_SESSIONS = 512
# How long a call in which nobody has spoken or pressed a key keeps its place, from its opening.
_VOICE_SILENT_SESSION_TTL_SECONDS = 120.0
# In a full store, a call in which somebody spoke gives up its place after this time without a turn.
_VOICE_QUIET_CALL_SECONDS = 300.0
# The keys of a local engine's health that the public status shows.
_PUBLIC_VOICE_HEALTH_KEYS = ("configured", "ready", "circuit_state")
_voice_logger = logging.getLogger("ssra_runtime.voice")


def _public_voice_health(engine: object | None) -> dict[str, Any]:
    """Return whether one local speech engine is configured and, when it can tell, ready."""
    if not isinstance(
        engine, (LocalWhisperAsrClient, LocalOrpheusTtsClient, LocalSpeechT5TtsClient)
    ):
        return {"configured": engine is not None}
    health = engine.health_status()
    return {key: health[key] for key in _PUBLIC_VOICE_HEALTH_KEYS}


def _valkey_status() -> str:
    try:
        store = ValkeySecurityReplayStore.from_env()
    except SSRAError:
        return "unreachable"
    if store is None:
        return "in_memory_fallback"
    with closing(store):
        return "healthy" if store.is_answering() else "unreachable"


def _collect_runtime_stack_status(active_runtime: SSRAConversationRuntime) -> dict[str, object]:
    """Collect sovereign GPU, local HF cache models, Qdrant vector store, and Valkey/Redis health."""
    hf_home = Path(os.environ.get("HF_HOME", "/home/developer/huggingface_cache"))
    hub_dir = hf_home / "hub"
    cached_entries = sorted(p.name for p in hub_dir.iterdir()) if hub_dir.exists() else []
    sunflower_models = [name for name in cached_entries if "Sunflower" in name]
    gpu_devs = sorted(p.name for p in Path("/dev").glob("nvidia[0-9]*"))
    qdrant_url = os.environ.get("SSRA_QDRANT_URL", "").strip().rstrip("/")
    qdrant_points = active_runtime.preference_store.qdrant_episodic_points_count(force_probe=True)
    qdrant_status = (
        "healthy"
        if (qdrant_url and qdrant_points is not None)
        else ("unreachable" if qdrant_url else "in_memory_fallback")
    )
    if qdrant_url:
        record_qdrant_lifecycle_observation(
            index_fresh=(qdrant_status == "healthy"),
            index_drift=(qdrant_status == "unreachable"),
            observed_at_epoch_seconds=time.time(),
        )
    return {
        "service": "ssra-agent-runtime",
        "hf_offline_mode": os.environ.get("HF_HUB_OFFLINE") == "1",
        "hf_cached_entries_count": len(cached_entries),
        "sunflower_models": sunflower_models,
        "gpu_devices": gpu_devs,
        "qdrant_status": qdrant_status,
        "qdrant_episodic_points": qdrant_points or 0,
        "valkey_status": _valkey_status(),
        "sovereign_readiness_errors": evaluate_sovereign_and_production_readiness(
            service="agent-runtime"
        ),
    }


async def _read_bounded_runtime_body(request: Request, max_bytes: int) -> bytes | None:
    """Check Content-Length and stream request chunks while enforcing max_bytes before buffering."""
    content_len_str = request.headers.get("content-length")
    if content_len_str and content_len_str.isdigit() and int(content_len_str) > max_bytes:
        return None
    if request.method not in ("POST", "PUT", "PATCH"):
        return b""
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            return None
        chunks.append(chunk)
    raw = b"".join(chunks)
    request._body = raw  # pyright: ignore[reportPrivateUsage]
    return raw


def create_runtime_app(
    runtime: SSRAConversationRuntime | None = None,
    *,
    local_tts_synthesizer: TtsSynthesizer | None = None,
    local_tier2_tts_synthesizer: TtsSynthesizer | None = None,
    local_asr_transcriber: LocalWhisperAsrClient | None = None,
    tts_phrase_cache: TtsPhraseCache | None = None,
    wer_evidence: Mapping[LocaleCode, VoiceWerEvidence] | None = None,
    max_voice_call_sessions: int = _MAX_VOICE_CALL_SESSIONS,
    voice_call_session_ttl_seconds: float | None = None,
    voice_call_silent_session_ttl_seconds: float | None = None,
) -> FastAPI:
    """Create the FastAPI application for services/agent-runtime with security middleware and SSE streaming."""
    assert_sovereign_and_production_readiness(
        service="agent-runtime",
        persisted_flag_overrides={
            r.name: r.enabled for r in get_default_feature_flag_engine().list_rules()
        },
    )
    app = FastAPI(
        title="SSRA Assist Agent Runtime",
        version="0.1.0",
    )
    app.openapi_version = "3.1.0"
    install_logging("ssra-agent-runtime")
    active_runtime = runtime or SSRAConversationRuntime()
    caller_policy = CallerIdentityPolicy.from_env()
    active_tts_cache = tts_phrase_cache if tts_phrase_cache is not None else TtsPhraseCache()
    voice_replay_store = ValkeySecurityReplayStore.from_env()
    voice_call_sessions: dict[str, VoiceCallSession] = {}
    voice_call_session_tokens: dict[str, str] = {}
    voice_call_opening_prompts: dict[str, list[str]] = {}
    voice_call_last_activity_ts: dict[str, float] = {}
    voice_call_session_locks: dict[str, threading.RLock] = {}
    # Calls with at least one caller turn (a transcript or a key press).
    voice_call_spoken_ids: set[str] = set()
    voice_call_lock = threading.RLock()
    if voice_call_session_ttl_seconds is not None:
        voice_session_idle_ttl = max(0.01, float(voice_call_session_ttl_seconds))
    else:
        try:
            voice_session_idle_ttl = max(
                1.0,
                float(os.environ.get("SSRA_VOICE_SESSION_IDLE_TTL_SECONDS", "1800") or "1800"),
            )
        except ValueError:
            voice_session_idle_ttl = 1800.0
    if voice_call_silent_session_ttl_seconds is not None:
        voice_silent_ttl = max(0.01, float(voice_call_silent_session_ttl_seconds))
    else:
        try:
            voice_silent_ttl = max(
                1.0,
                float(
                    os.environ.get("SSRA_VOICE_SILENT_SESSION_TTL_SECONDS", "")
                    or _VOICE_SILENT_SESSION_TTL_SECONDS
                ),
            )
        except ValueError:
            voice_silent_ttl = _VOICE_SILENT_SESSION_TTL_SECONDS
    # A call without a caller turn never outlives one that has had a turn.
    voice_silent_ttl = min(voice_silent_ttl, voice_session_idle_ttl)

    def _remove_voice_session(sid: str) -> None:
        """Remove every entry of one call. The caller holds `voice_call_lock`."""
        voice_call_sessions.pop(sid, None)
        voice_call_session_tokens.pop(sid, None)
        voice_call_opening_prompts.pop(sid, None)
        voice_call_last_activity_ts.pop(sid, None)
        voice_call_session_locks.pop(sid, None)
        voice_call_spoken_ids.discard(sid)

    def _drop_voice_session(sid: str, reason: Literal["silent", "store_full"]) -> None:
        """Remove a call that has not ended and record why, without its identifier."""
        _remove_voice_session(sid)
        metrics.inc("voice_sessions_dropped_total", labels={"reason": reason})
        _voice_logger.info(
            "voice session dropped reason=%s open_sessions=%d", reason, len(voice_call_sessions)
        )

    @app.middleware("http")
    async def runtime_security_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Enforce RFC 9112 Host validation, streaming payload bounds, traceparent, metrics, and security headers."""
        started_req = time.perf_counter()
        raw_path = str(request.scope.get("path", "/"))
        with bind_w3c_trace_context(
            request.headers.get("traceparent"),
            request_id=request.headers.get("x-request-id"),
        ) as (tp, _trace_id, _span_id):
            if not is_reference_mode():
                metrics.inc(
                    "http_requests_total",
                    labels={"method": request.method, "path": "__unmatched__", "status": "503"},
                )
                metrics.inc(
                    "http_errors_total",
                    labels={"method": request.method, "path": "__unmatched__", "status": "503"},
                )
                err = SSRAError(
                    McpErrorCode.UPSTREAM_UNAVAILABLE,
                    "Agent runtime is unavailable until durable checkpoints and approved integrations are configured; set SSRA_RUNTIME_MODE=reference only for local fixtures.",
                    status_code=503,
                )
                return JSONResponse(
                    status_code=503,
                    content=err.to_problem_details(instance=raw_path, trace_id=tp).model_dump(
                        mode="json"
                    ),
                    media_type="application/problem+json",
                    headers={"traceparent": tp, **_RUNTIME_SECURITY_HEADERS},
                )
            host_header = request.headers.get("host", "localhost")
            if not host_header or not _VALID_HOST_RE.match(host_header):
                metrics.inc(
                    "http_requests_total",
                    labels={"method": request.method, "path": "__unmatched__", "status": "400"},
                )
                err = SSRAError(
                    McpErrorCode.VALIDATION_FAILED,
                    "Malformed HTTP Host header rejected per RFC 9112 §3.2 (CVE-2026-48710)",
                    status_code=400,
                )
                return JSONResponse(
                    status_code=400,
                    content=err.to_problem_details(instance=raw_path, trace_id=tp).model_dump(
                        mode="json"
                    ),
                    media_type="application/problem+json",
                    headers={"traceparent": tp, **_RUNTIME_SECURITY_HEADERS},
                )
            max_body_bytes = 3_145_728 if raw_path == "/v1/voice/asr" else _MAX_RUNTIME_BODY_BYTES
            if await _read_bounded_runtime_body(request, max_body_bytes) is None:
                metrics.inc(
                    "http_requests_total",
                    labels={"method": request.method, "path": "__unmatched__", "status": "413"},
                )
                record_http_security_event(
                    method=request.method,
                    status_code=413,
                    route="__unmatched__",
                    reason="PAYLOAD_TOO_LARGE",
                )
                err = SSRAError(
                    McpErrorCode.VALIDATION_FAILED,
                    f"Request body exceeds maximum allowed size of {max_body_bytes} bytes",
                    status_code=413,
                )
                return JSONResponse(
                    status_code=413,
                    content=err.to_problem_details(instance=raw_path, trace_id=tp).model_dump(
                        mode="json"
                    ),
                    media_type="application/problem+json",
                    headers={"traceparent": tp, **_RUNTIME_SECURITY_HEADERS},
                )
            try:
                response = await call_next(request)
            except Exception:
                route_tmpl = route_label_from_scope(request.scope)
                metrics.inc(
                    "http_requests_total",
                    labels={"method": request.method, "path": route_tmpl, "status": "500"},
                )
                metrics.inc(
                    "http_errors_total",
                    labels={"method": request.method, "path": route_tmpl, "status": "500"},
                )
                raise
            elapsed_ms = (time.perf_counter() - started_req) * 1000.0
            route_tmpl = route_label_from_scope(request.scope)
            status_str = str(response.status_code)
            metrics.inc(
                "http_requests_total",
                labels={"method": request.method, "path": route_tmpl, "status": status_str},
            )
            metrics.observe(
                "http_request_duration_ms",
                elapsed_ms,
                labels={"method": request.method, "path": route_tmpl},
            )
            if response.status_code >= 400:
                metrics.inc(
                    "http_errors_total",
                    labels={"method": request.method, "path": route_tmpl, "status": status_str},
                )
                record_http_security_event(
                    method=request.method,
                    status_code=response.status_code,
                    route=route_tmpl if route_tmpl != "__unmatched__" else raw_path,
                )
            response.headers["X-SSRA-Runtime-Mode"] = "reference"
            response.headers["traceparent"] = tp
            for hk, hv in _RUNTIME_SECURITY_HEADERS.items():
                response.headers.setdefault(hk, hv)
            return response

    @app.exception_handler(SSRAError)
    async def ssra_error_handler(request: Request, exc: SSRAError) -> JSONResponse:
        """Format SSRAError exceptions as RFC 9457 Problem Details JSON responses."""
        raw_path = str(request.scope.get("path", "/"))
        tp = ensure_w3c_traceparent(request.headers.get("traceparent"))
        problem = exc.to_problem_details(instance=raw_path, trace_id=tp)
        return JSONResponse(
            status_code=exc.status_code,
            content=problem.model_dump(mode="json"),
            media_type="application/problem+json",
            headers={"traceparent": tp, **_RUNTIME_SECURITY_HEADERS},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """Format request validation errors as RFC 9457 Problem Details: 413 for a long message, else 422."""
        raw_path = str(request.scope.get("path", "/"))
        tp = ensure_w3c_traceparent(request.headers.get("traceparent"))
        errors = exc.errors()
        message_too_long = any(
            e["type"] == "string_too_long" and e["loc"][-1] == "message" for e in errors
        )
        err = SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            f"Message is longer than {MAX_TURN_MESSAGE_CHARS} characters"
            if message_too_long
            else f"Runtime request validation failed ({len(errors)} error(s))",
            status_code=413 if message_too_long else 422,
        )
        return JSONResponse(
            status_code=err.status_code,
            content=err.to_problem_details(instance=raw_path, trace_id=tp).model_dump(mode="json"),
            media_type="application/problem+json",
            headers={"traceparent": tp, **_RUNTIME_SECURITY_HEADERS},
        )

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        """Return runtime service health status."""
        return {"status": "ok", "service": "ssra-agent-runtime"}

    @app.get("/metrics", include_in_schema=False)
    async def runtime_prometheus_metrics(
        request: Request,
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> Response:
        """Return Prometheus text exposition for agent-runtime gated by `METRICS_TOKEN`."""
        expected_token = metrics_scrape_token()
        raw_auth = (authorization or "").strip()
        provided_token = raw_auth[7:].strip() if raw_auth.lower().startswith("bearer ") else ""
        if (
            not expected_token
            or not provided_token
            or not hmac.compare_digest(
                provided_token.encode("utf-8"), expected_token.encode("utf-8")
            )
        ):
            record_http_security_event(
                method="GET",
                status_code=401,
                route="/metrics",
                reason="INVALID_METRICS_TOKEN",
            )
            tp = ensure_w3c_traceparent(request.headers.get("traceparent"))
            err = SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "Valid Bearer METRICS_TOKEN required to scrape /metrics.",
                status_code=401,
            )
            return JSONResponse(
                status_code=401,
                content=err.to_problem_details(instance="/metrics", trace_id=tp).model_dump(
                    mode="json"
                ),
                media_type="application/problem+json",
                headers={"traceparent": tp, **_RUNTIME_SECURITY_HEADERS},
            )
        return Response(
            content=metrics.to_prometheus(),
            status_code=200,
            media_type=METRICS_CONTENT_TYPE,
            headers=_RUNTIME_SECURITY_HEADERS,
        )

    def _record_runtime_turn_metrics(
        turn_resp: RuntimeTurnResponse,
        *,
        elapsed_ms: float,
        channel: str,
        requested_locale: LocaleCode | None = None,
    ) -> None:
        is_calc = any(a.tool.startswith(("calculate_", "estimate_")) for a in turn_resp.artifacts)
        reported_search_mode = ""
        for art in turn_resp.artifacts:
            if art.server == "knowledge":
                diag = art.structured_content.get("diagnostics")
                if isinstance(diag, dict):
                    reported_search_mode = str(diag.get("retrieval_mode") or "").lower()
                if not reported_search_mode:
                    reported_search_mode = str(
                        art.structured_content.get("retrieval_mode") or "keyword"
                    ).lower()
                break

        if turn_resp.answer.abstained:
            retrieval_mode = "abstained"
        elif turn_resp.handoff_ticket is not None:
            retrieval_mode = "escalated"
        elif is_calc:
            retrieval_mode = "calculator"
        elif "hybrid" in reported_search_mode:
            retrieval_mode = "hybrid"
        else:
            retrieval_mode = "keyword"

        faithfulness = compute_turn_faithfulness(turn_resp).prometheus_score

        locale_source = (
            "client_explicit"
            if requested_locale is None or turn_resp.locale == requested_locale
            else "detected"
        )
        record_chat_turn(
            {
                "retrieval_mode": retrieval_mode,
                "escalation_required": turn_resp.handoff_ticket is not None,
                "handoff": turn_resp.handoff_ticket,
                "faithfulness_score": faithfulness,
                "locale": turn_resp.locale.value,
                "locale_source": locale_source,
            },
            elapsed_ms=elapsed_ms,
            channel=channel,
        )

    @app.get("/v1/runtime/stack-status")
    def runtime_stack_status() -> dict[str, object]:
        """Return sovereign GPU, local HF cache models, Qdrant vector store, and Valkey/Redis health."""
        return _collect_runtime_stack_status(active_runtime)

    def _require_subject(
        subject_ref: str, *, authorization: str | None, header_subject: str | None
    ) -> str:
        """Return the taxpayer of a memory route if the request acts for them (OWASP API1:2023)."""
        try:
            return caller_policy.require_subject(
                subject_ref, authorization=authorization, header_subject=header_subject
            )
        except SSRAError as exc:
            active_runtime.record_refused_access(exc, resource="route://v1/memory")
            raise

    @app.post("/v1/memory/{subject_ref}/consent", response_model=HydratedCognitiveContext)
    def configure_memory_consent(
        subject_ref: str,
        body: MemoryConsentRequest,
        authorization: str | None = Header(default=None),
        x_ssra_subject_ref: str | None = Header(default=None, alias="X-SSRA-Subject-Ref"),
    ) -> HydratedCognitiveContext:
        """Configure Tier 2/4 memory continuity consent and Tier 3 accessibility/channel preferences."""
        safe_sub = _require_subject(
            subject_ref, authorization=authorization, header_subject=x_ssra_subject_ref
        )
        active_runtime.preference_store.upsert_preferences(
            subject_ref=safe_sub,
            preferred_locale=body.preferred_locale,
            preferred_channel=body.preferred_channel,
            low_data_mode=body.low_data_mode,
            high_contrast_a11y=body.high_contrast_a11y,
            voice_first_a11y=body.voice_first_a11y,
        )
        active_runtime.preference_store.set_memory_continuity_consent(
            safe_sub,
            consented=body.consented,
        )
        return active_runtime.preference_store.hydrate_subject_context(safe_sub)

    @app.get("/v1/memory/{subject_ref}", response_model=HydratedCognitiveContext)
    def get_hydrated_memory(
        subject_ref: str,
        authorization: str | None = Header(default=None),
        x_ssra_subject_ref: str | None = Header(default=None, alias="X-SSRA-Subject-Ref"),
    ) -> HydratedCognitiveContext:
        """Hydrate Tiers 2, 3, and 4 cognitive memory snapshot for a validated `subject_ref`."""
        safe_sub = _require_subject(
            subject_ref, authorization=authorization, header_subject=x_ssra_subject_ref
        )
        return active_runtime.preference_store.hydrate_subject_context(safe_sub)

    @app.delete("/v1/memory/{subject_ref}")
    def erase_subject_memory(
        subject_ref: str,
        authorization: str | None = Header(default=None),
        x_ssra_subject_ref: str | None = Header(default=None, alias="X-SSRA-Subject-Ref"),
    ) -> dict[str, object]:
        """Execute immediate Right-to-Erasure across Tiers 2, 3, 4 and Qdrant vector store."""
        safe_sub = _require_subject(
            subject_ref, authorization=authorization, header_subject=x_ssra_subject_ref
        )
        erased = active_runtime.preference_store.delete_subject_preferences(safe_sub)
        remaining = active_runtime.preference_store.qdrant_episodic_points_count(safe_sub)
        if remaining is None or (os.environ.get("SSRA_QDRANT_URL") and not erased):
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                "Qdrant vector store erasure failed; Right-to-Erasure incomplete",
                status_code=503,
            )
        aud = active_runtime.audit_ledger.append(
            actor="ssra-agent-runtime",
            on_behalf_of=safe_sub,
            action="memory.subject.right_to_erasure",
            resource=f"memory://{safe_sub}",
            payload={"erased": erased},
        )
        return {
            "subject_ref": safe_sub,
            "erased": erased,
            "qdrant_remaining_points": remaining,
            "audit_event_hash": aud.hash,
        }

    def _identify_caller(
        item: AguiStreamRequest, *, authorization: str | None, header_subject: str | None
    ) -> CallerIdentity:
        """Return who a turn acts for. A refusal leaves an audit event with its code."""
        try:
            return caller_policy.identify(
                authorization=authorization,
                thread_id=item.thread_id,
                auth_level=item.auth_level,
                subject_ref=item.subject_ref,
                header_subject=header_subject,
            )
        except SSRAError as exc:
            active_runtime.record_refused_turn(
                exc,
                thread_id=item.thread_id,
                stage="subject_check" if caller_policy.trusts_request else "identity_check",
                channel=item.channel,
                is_spoken=item.is_spoken,
                auth_level=item.auth_level,
            )
            raise

    def _answer(item: AguiStreamRequest, caller: CallerIdentity) -> RuntimeTurnResponse:
        """Run one turn. Every route that answers a question does it here.

        The answer gets the proof with which it can be read aloud.
        """
        started = time.perf_counter()
        turn = active_runtime.run_turn(
            make_conversation_event(
                item.message,
                locale=item.locale,
                channel=item.channel,
                thread_id=item.thread_id,
                rich_ui=not item.low_data_mode,
                metadata=item.metadata,
            ),
            is_spoken=item.is_spoken,
            auth_level=caller.auth_level,
            subject_ref=caller.subject_ref,
            step_up_verified_at=caller.step_up_verified_at,
            identity_token=caller.identity_token,
            confirmation_token=item.confirmation_token,
            idempotency_key=item.idempotency_key,
        )
        _record_runtime_turn_metrics(
            turn,
            elapsed_ms=(time.perf_counter() - started) * 1000.0,
            channel=item.channel.value.lower(),
            requested_locale=item.locale,
        )
        answered = " ".join(segment.text for segment in turn.answer.segments)
        if not answered.strip():
            return turn
        return turn.model_copy(update={"speech_proof": sign_speech(answered, turn.locale)})

    @app.post("/v1/turns", response_model=RuntimeTurnResponse)
    def execute_turn(
        body: AguiStreamRequest,
        authorization: str | None = Header(default=None),
        x_ssra_subject_ref: str | None = Header(default=None, alias="X-SSRA-Subject-Ref"),
    ) -> RuntimeTurnResponse:
        """Execute a synchronous 11-node LangGraph conversation turn on the worker threadpool."""
        caller = _identify_caller(
            body, authorization=authorization, header_subject=x_ssra_subject_ref
        )
        return _answer(body, caller)

    @app.post("/v1/turns/batch", response_model=list[RuntimeTurnResponse])
    def execute_turn_batch(
        body: BatchAguiTurnRequest,
        authorization: str | None = Header(default=None),
        x_ssra_subject_ref: str | None = Header(default=None, alias="X-SSRA-Subject-Ref"),
    ) -> list[RuntimeTurnResponse]:
        """Execute a batch of up to 100 synchronous 11-node conversation turns for high-volume stress/load evaluation."""
        callers = [
            _identify_caller(item, authorization=authorization, header_subject=x_ssra_subject_ref)
            for item in body.items
        ]
        return [_answer(item, caller) for item, caller in zip(body.items, callers, strict=True)]

    @app.post("/v1/conversations/forget", response_model=ForgetConversationsResponse)
    def forget_conversations(body: ForgetConversationsRequest) -> ForgetConversationsResponse:
        """Delete the stored state of anonymous conversations that a person deleted in the chat.

        Answers 403, and deletes nothing, when one of them was ever tied to a taxpayer.
        """
        active_runtime.forget_threads(body.thread_ids)
        return ForgetConversationsResponse(status="forgotten")

    @app.get("/v1/turns/{thread_id}/replay", response_model=list[ReconstructedTurnRecord])
    def replay_thread(
        thread_id: str,
        authorization: str | None = Header(default=None),
        x_ssra_subject_ref: str | None = Header(default=None, alias="X-SSRA-Subject-Ref"),
    ) -> list[ReconstructedTurnRecord]:
        """Reconstruct turn-by-turn forensic replay records for a validated conversation thread."""
        safe_tid = validate_safe_thread_id(thread_id)
        records = active_runtime.reconstruct_conversation(safe_tid)
        bound_subjects = active_runtime.get_thread_bound_subjects(safe_tid) | {
            r.subject_ref for r in records if r.subject_ref
        }
        try:
            caller_sub = caller_policy.reader_of_thread(
                authorization=authorization,
                thread_id=safe_tid,
                header_subject=x_ssra_subject_ref,
            )
            if not bound_subjects <= {caller_sub}:
                raise SubjectAccessError(
                    "SUBJECT_MISMATCH", "This conversation is not open to this caller"
                )
        except SSRAError as exc:
            active_runtime.record_refused_access(exc, resource=f"thread://{safe_tid}")
            raise
        return records

    @app.post("/v1/field-officer/assist", response_model=FieldOfficerAssistResponse)
    def field_officer_assist(body: FieldOfficerAssistRequest) -> FieldOfficerAssistResponse:
        """Fail closed until an approved staff identity adapter validates a server-side session."""
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            "Field-Officer Assist is unavailable until an approved server-verified session and role policy are configured (OQ-014).",
            status_code=403,
        )

    @app.post("/v1/agui/stream")
    async def agui_stream(
        body: AguiStreamRequest,
        last_event_id: str | None = Header(default=None, alias="Last-Event-ID"),
        authorization: str | None = Header(default=None),
        x_ssra_subject_ref: str | None = Header(default=None, alias="X-SSRA-Subject-Ref"),
    ) -> StreamingResponse:
        """Stream AG-UI protocol events over Server-Sent Events with Last-Event-ID resumption."""
        caller = _identify_caller(
            body, authorization=authorization, header_subject=x_ssra_subject_ref
        )
        turn = await asyncio.to_thread(_answer, body, caller)
        return StreamingResponse(
            stream_agui_events(turn, last_event_id=last_event_id),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache, no-transform",
                "X-Accel-Buffering": "no",
            },
        )

    def _is_voice_stopped() -> bool:
        stops = active_runtime.gateway.stop_switches.current()
        return stops.stops_channel(ChannelName.VOICE.value)

    def _voice_access(
        locale: LocaleCode,
        purpose: VoicePurpose,
        *,
        is_stopped: bool,
        outside_agreed: bool = False,
    ) -> VoiceAccess:
        """Ask the one check about a language, with what this deployment has now."""
        own = local_asr_transcriber
        evidence = wer_evidence
        if evidence is None:
            evidence = (
                REFERENCE_WER_EVIDENCE if is_reference_mode() else APPROVED_VOICE_WER_EVIDENCE
            )
        return voice_access(
            locale,
            purpose,
            is_stopped=is_stopped,
            evidence=evidence,
            engines=VoiceEngines(
                has_own=own is not None,
                own_languages=None if own is None or is_stopped else own.languages(),
                has_outside=speech_engine_availability(local_asr=False, local_tts=False)["stt"][
                    "cloud_fallback"
                ],
            ),
            outside_agreed=outside_agreed,
        )

    @app.get("/v1/voice/status")
    def voice_status() -> dict[str, Any]:
        """Return whether speech works: what the page and the post-deployment checks read, no more.

        `voice` says for each language whether a recording would be recognised now, for a speaker who
        has not agreed to an outside service.
        """
        has_local_tts = local_tts_synthesizer is not None or local_tier2_tts_synthesizer is not None
        is_stopped = _is_voice_stopped()
        own = local_asr_transcriber
        engines = speech_engine_availability(
            local_asr=own is not None and own.languages() is not None,
            local_tts=has_local_tts,
        )
        if is_stopped:
            for engine in engines.values():
                engine["available"] = False
        local_health = {
            "stt": _public_voice_health(local_asr_transcriber),
            "tts": _public_voice_health(local_tts_synthesizer),
            "tts_tier2": _public_voice_health(local_tier2_tts_synthesizer),
        }
        voice: list[dict[str, Any]] = []
        for locale in LocaleCode:
            access = _voice_access(locale, "listen", is_stopped=is_stopped)
            voice.append(
                {
                    "locale": locale.value,
                    "listens": access.allowed,
                    "place": access.place,
                    "reason": access.reason,
                }
            )
        return {
            # Issue #211: clients hide a speech control whose `available` is false.
            "speech_engines": engines,
            "local_health": local_health,
            "voice": voice,
        }

    def _refuse_if_voice_is_stopped() -> None:
        # Reading aloud depends on the staff stop alone, so its answer tells whether there is one.
        access = _voice_access(LocaleCode.EN, "speak", is_stopped=_is_voice_stopped())
        if not access.allowed:
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE, "The voice channel is stopped", status_code=503
            )

    voice_guard = [Depends(_refuse_if_voice_is_stopped)]

    @app.post("/v1/voice/tts", dependencies=voice_guard)
    def voice_tts(body: VoiceTtsRequest) -> dict[str, Any]:
        """Read an answer of this service or one of its fixed texts aloud, and nothing else.

        The sound comes from the fixed-phrase cache, a local engine or Cloudflare Workers AI.
        """
        if not is_fixed_speech(body.text) and not is_signed_speech(
            body.text, body.locale, body.proof
        ):
            record_voice_tts(backend="none", status="refused", elapsed_ms=0.0)
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "Only an answer of this service can be read aloud, with its speech_proof",
                status_code=403,
            )
        res = synthesize_with_cloudflare_fallback(
            body.text,
            locale=body.locale,
            voice=body.voice,
            local_synthesizer=local_tts_synthesizer,
            local_tier2_synthesizer=local_tier2_tts_synthesizer,
            phrase_cache=active_tts_cache,
        )
        tts_status = "ok" if not res.error and res.audio else "degraded"
        record_voice_tts(backend=res.backend, status=tts_status, elapsed_ms=res.latency_ms)
        return {
            "status": tts_status,
            "backend": res.backend,
            "voice": res.voice,
            "locale": body.locale.value,
            "cleaned_text": text_to_speak(body.text, body.locale),
            "audio_base64": base64.b64encode(res.audio).decode("ascii") if res.audio else "",
            "audio_bytes_len": len(res.audio),
            "latency_ms": res.latency_ms,
            "error": res.error,
            "engine": describe_speech_engine(res.backend, "tts"),
        }

    @app.post("/v1/voice/asr", dependencies=voice_guard)
    def voice_asr(body: VoiceAsrRequest) -> dict[str, Any]:
        """Transcribe speech with SSRA's recogniser, or outside SSRA if the speaker has agreed to it.

        A language that voice may not use gets `refused` with the reason. `busy` means that the
        recogniser works on another recording: the same one may be sent again.
        """
        try:
            raw_audio = base64.b64decode(body.audio_base64, validate=True)
        except Exception as exc:
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                "Invalid base64 audio payload",
                status_code=400,
            ) from exc
        asr_started = time.perf_counter()
        access = _voice_access(
            body.locale,
            "listen",
            is_stopped=_is_voice_stopped(),
            outside_agreed=body.outside_agreed,
        )
        if access.allowed:
            result = transcribe_with_cloudflare_fallback(
                raw_audio,
                locale=body.locale,
                duration_seconds=body.duration_seconds,
                local_transcriber=local_asr_transcriber if access.place == "ssra" else None,
                outside_allowed=body.outside_agreed,
                replay_store=voice_replay_store,
            )
        else:
            result: dict[str, Any] = {
                "status": "refused",
                "reason": access.reason,
                "text": "",
                "backend": "unavailable",
                "locale": body.locale.value,
            }
        asr_elapsed_ms = (time.perf_counter() - asr_started) * 1000.0
        asr_outcome = (
            "silence" if result.get("silence_detected") else str(result.get("status") or "error")
        )
        record_voice_asr(
            backend=str(result.get("backend") or "unknown"),
            outcome=asr_outcome,
            elapsed_ms=asr_elapsed_ms,
        )
        result["engine"] = describe_speech_engine(str(result.get("backend") or ""), "stt")
        return result

    @app.post("/v1/voice/receptionist/turn", dependencies=voice_guard)
    def voice_receptionist_turn(
        body: VoiceReceptionistTurnRequest,
        x_voice_session_token: str | None = Header(default=None, alias="X-Voice-Session-Token"),
    ) -> dict[str, Any]:
        """Execute a Call Receptionist turn (`VoiceCallSession` + 11-node runtime + Cloudflare TTS fallback).

        The language of every turn is checked, and the fixed replies follow it.
        """
        turn_started = time.monotonic()
        is_stopped = _is_voice_stopped()
        caller_spoke = bool(body.transcript.strip() or (body.dtmf_digit or "").strip())
        with voice_call_lock:
            now_ts = time.monotonic()
            # Evict ended and expired calls under the lock, before the lookup and the capacity check.
            for sid, existing in list(voice_call_sessions.items()):
                quiet_for = now_ts - voice_call_last_activity_ts.get(sid, now_ts)
                if existing.phase == "ended":
                    _remove_voice_session(sid)
                elif sid in voice_call_spoken_ids:
                    if quiet_for > voice_session_idle_ttl:
                        _remove_voice_session(sid)
                elif quiet_for > voice_silent_ttl:
                    _drop_voice_session(sid, "silent")
            sess = voice_call_sessions.get(body.session_id)
            if sess is not None:
                expected_tok = voice_call_session_tokens.get(body.session_id, "")
                provided_tok = (body.session_token or x_voice_session_token or "").strip()
                if not provided_tok or not hmac.compare_digest(
                    expected_tok.encode(), provided_tok.encode()
                ):
                    raise SSRAError(
                        McpErrorCode.NOT_AUTHORIZED,
                        "Invalid or missing voice session_token",
                        status_code=403,
                    )
                session_token = expected_tok
                opening_prompts = voice_call_opening_prompts.get(body.session_id, [])
                # Only a caller turn starts the longer limit: a silent call counts from its opening.
                if caller_spoke or body.session_id in voice_call_spoken_ids:
                    voice_call_last_activity_ts[body.session_id] = now_ts
                sess_lock = voice_call_session_locks.setdefault(body.session_id, threading.RLock())
            else:
                if len(voice_call_sessions) >= max_voice_call_sessions:
                    # The store keeps the order in which calls were opened.
                    droppable = next(
                        (sid for sid in voice_call_sessions if sid not in voice_call_spoken_ids),
                        None,
                    )
                    if droppable is None:
                        quietest, last_turn_at = min(
                            voice_call_last_activity_ts.items(),
                            key=lambda item: item[1],
                            default=("", now_ts),
                        )
                        if now_ts - last_turn_at > _VOICE_QUIET_CALL_SECONDS:
                            droppable = quietest
                    if droppable is None:
                        raise SSRAError(
                            McpErrorCode.RATE_LIMITED,
                            "Maximum concurrent voice call sessions reached",
                            status_code=429,
                        )
                    _drop_voice_session(droppable, "store_full")
                opened_in = body.locale or LocaleCode.EN
                sess = VoiceCallSession(
                    session_id=body.session_id,
                    locale=opened_in,
                    voice_id=body.voice_id,
                    access=_voice_access(opened_in, "call", is_stopped=is_stopped),
                )
                opening_prompts = [p.text for p in sess.start_call()]
                session_token = secrets.token_urlsafe(24)
                sess_lock = threading.RLock()
                voice_call_sessions[body.session_id] = sess
                voice_call_session_tokens[body.session_id] = session_token
                voice_call_opening_prompts[body.session_id] = opening_prompts
                voice_call_last_activity_ts[body.session_id] = now_ts
                voice_call_session_locks[body.session_id] = sess_lock
            if caller_spoke:
                voice_call_spoken_ids.add(body.session_id)

        rt_turn: RuntimeTurnResponse | None = None
        intent_name: str | None = None
        with sess_lock:
            locale = body.locale or sess.locale
            sess.begin_turn(locale, _voice_access(locale, "call", is_stopped=is_stopped))
            if body.disclosure_finished and sess.disclosure_playing:
                sess.mark_disclosure_finished()

            outcome = sess.process_caller_turn(
                transcript=body.transcript,
                dtmf_digit=body.dtmf_digit,
                assistant_speaking=body.assistant_speaking,
                elapsed_since_tts_end_ms=body.elapsed_since_tts_end_ms,
            )
            spoken_reply = outcome.spoken_response_text or ""
            if (
                not spoken_reply
                and outcome.decision is not None
                and outcome.decision.action == "STREAM_ASR"
                and body.transcript.strip()
            ):
                ev = make_conversation_event(
                    body.transcript.strip(),
                    locale=locale,
                    channel=ChannelName.VOICE,
                    thread_id=f"thr_call_{body.session_id}",
                    rich_ui=False,
                )
                rt_turn = active_runtime.run_turn(ev, is_spoken=True)
                intent_name = rt_turn.intent.intent.value if rt_turn.intent else None
                raw_answer = " ".join(s.text for s in rt_turn.answer.segments).strip()
                spoken_reply = sess.prepare_spoken_answer(
                    raw_answer,
                    offer_officer=rt_turn.handoff_ticket is not None,
                    # The note about a web address is one sentence, and it takes no other one away.
                    max_sentences=MAX_SPOKEN_SENTENCES
                    + sum(map(is_address_note, rt_turn.answer.segments)),
                )
            elif (
                not spoken_reply
                and outcome.decision is not None
                and outcome.decision.action == "WARM_TRANSFER_TO_OFFICER"
            ):
                spoken_reply = safety_reply(SafetyReply.OFFICER_NOTICE, sess.locale)
                sess.record_assistant_reply(spoken_reply)
            voice_id_snapshot = sess.voice_id
            disclosure_playing_snapshot = sess.disclosure_playing
            recording_consent_snapshot = sess.recording_consent_granted
            needs_callback_snapshot = sess.needs_callback
            last_spoken_snapshot = sess.last_assistant_spoken_text
            call_state_snapshot = sess.build_call_state_frame()

        tts_payload: dict[str, Any] | None = None
        speech_disclosures: list[str] = []
        tts_available = speech_engine_availability(
            local_asr=local_asr_transcriber is not None,
            local_tts=(
                local_tts_synthesizer is not None or local_tier2_tts_synthesizer is not None
            ),
        )["tts"]["available"]
        if body.synthesize_tts and spoken_reply and not tts_available:
            # Issue #211: no local voice and no approved cloud fallback. Say so instead of
            # attempting a synthesis that can only time out.
            tts_payload = {
                "status": "unavailable",
                "backend": "none",
                "voice": voice_id_snapshot,
                "audio_bytes_len": 0,
                "audio_base64": "",
                "latency_ms": 0.0,
                "error": "No local speech synthesiser and no approved cloud fallback",
                "engine": describe_speech_engine("none", "tts"),
            }
        elif body.synthesize_tts and spoken_reply:
            remaining_turn_budget = TTS_CHAIN_DEADLINE_BUDGET_SECONDS - (
                time.monotonic() - turn_started
            )
            tts_res = synthesize_with_cloudflare_fallback(
                spoken_reply,
                locale=locale,
                voice=voice_id_snapshot,
                local_synthesizer=local_tts_synthesizer,
                local_tier2_synthesizer=local_tier2_tts_synthesizer,
                phrase_cache=active_tts_cache,
                chain_budget_seconds=remaining_turn_budget,
            )
            record_voice_tts(
                backend=tts_res.backend,
                status="ok" if not tts_res.error and tts_res.audio else "degraded",
                elapsed_ms=tts_res.latency_ms,
            )
            tts_payload = {
                "backend": tts_res.backend,
                "voice": tts_res.voice,
                "audio_bytes_len": len(tts_res.audio),
                "audio_base64": base64.b64encode(tts_res.audio).decode("ascii")
                if tts_res.audio
                else "",
                "latency_ms": tts_res.latency_ms,
                "error": tts_res.error,
                "engine": describe_speech_engine(tts_res.backend, "tts"),
            }
            if tts_payload["engine"]["disclosure"]:
                speech_disclosures.append(tts_payload["engine"]["disclosure"])

        if rt_turn is not None:
            _record_runtime_turn_metrics(
                rt_turn,
                elapsed_ms=(time.monotonic() - turn_started) * 1000.0,
                channel="voice",
                requested_locale=locale,
            )

        return {
            "session_id": sess.session_id,
            "session_token": session_token,
            "opening_prompts": opening_prompts,
            "disclosure_playing": disclosure_playing_snapshot,
            "phase": outcome.phase,
            "turn_index": outcome.turn_index,
            "recording_consent_granted": recording_consent_snapshot,
            "ignored_as_echo": outcome.ignored_as_echo,
            "ignored_as_backchannel": outcome.ignored_as_backchannel,
            "control_action_applied": outcome.control_action_applied,
            "speech_rate_slow": outcome.speech_rate_slow,
            "pending_offer": outcome.pending_offer,
            "needs_callback": needs_callback_snapshot,
            "decision_action": outcome.decision.action if outcome.decision else None,
            "intent": intent_name,
            "spoken_response_text": spoken_reply,
            "heard_assistant_context": last_spoken_snapshot,
            "call_state": call_state_snapshot,
            "tts": tts_payload,
            "tts_available": tts_available,
            "speech_disclosures": speech_disclosures,
            "turn_latency_ms": round((time.monotonic() - turn_started) * 1000.0, 1),
        }

    return app


# ADR-0033 / ADR-0039: tier-1 ASR is local Sunbird faster-whisper when SSRA_LOCAL_ASR_URL is set,
# tier-1 TTS is local Orpheus-3B Q4_K_M GGUF + SNAC ONNX when SSRA_LOCAL_TTS_URL is set, and tier-2
# local fallback TTS is SpeechT5 ONNX when SSRA_LOCAL_TTS_TIER2_URL is set.
app = create_runtime_app(
    local_asr_transcriber=get_local_asr_transcriber(),
    local_tts_synthesizer=get_local_tts_synthesizer(),
    local_tier2_tts_synthesizer=get_local_tier2_tts_synthesizer(),
)
