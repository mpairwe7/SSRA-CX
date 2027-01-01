"""WhatsApp, SMS (GSM-7 vs UCS-2 segmentation), and USSD Channel Gateway (Section 5, 11)."""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import ConfigDict, Field, ValidationError
from ssra_core import (
    ChannelName,
    ConversationEvent,
    LocaleCode,
    McpErrorCode,
    RequestModel,
    SSRAError,
    compute_sms_segments,
    ensure_w3c_traceparent,
    install_logging,
)
from ssra_core.deployment import is_reference_mode
from ssra_security import resolve_runtime_secret
from ssra_testing import make_conversation_event

from ssra_channel_gateway.ussd import render_ussd_screen

_VALID_HOST_RE = re.compile(r"^[A-Za-z0-9.\[\]:-]+$")
_MAX_CHANNEL_BODY_BYTES = 1_048_576
_CHANNEL_SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
}

MAX_SEEN_MESSAGE_IDS = 4096
MAX_TRACKED_SENDERS = 4096
MAX_WEBHOOK_TIMESTAMP_SKEW_SECONDS = 300
# Reference mode without a configured secret. To send signed webhooks from another process, configure
# SSRA_CHANNEL_WEBHOOK_SECRET at both ends.
_PROCESS_WEBHOOK_KEY = secrets.token_urlsafe(48)
_OPT_OUT_COMMANDS = frozenset({"STOP", "STOP ALL", "STOPALL", "UNSUBSCRIBE"})


def _is_opt_out(text: str) -> bool:
    """Match a message that is only an opt-out command, whatever its case and punctuation."""
    return " ".join(re.findall(r"\w+", text.upper())) in _OPT_OUT_COMMANDS


class _SenderRateLimiter:
    """Allow `limit` messages per sender in any `window_seconds`, for a bounded number of senders."""

    def __init__(self, limit: int, window_seconds: float) -> None:
        self._limit = limit
        self._window_seconds = window_seconds
        # Ordered by each sender's latest accepted message, oldest first.
        self._accepted: dict[str, list[float]] = {}

    def allow(self, sender_ref: str) -> bool:
        now = time.monotonic()
        cutoff = now - self._window_seconds
        while self._accepted:
            oldest_sender = next(iter(self._accepted))
            if self._accepted[oldest_sender][-1] > cutoff:
                break
            del self._accepted[oldest_sender]
        recent = [at for at in self._accepted.get(sender_ref, []) if at > cutoff]
        if len(recent) >= self._limit:
            return False
        if sender_ref not in self._accepted and len(self._accepted) >= MAX_TRACKED_SENDERS:
            # Forget a sender who is not blocked. When all are, refuse this one: a flood of new
            # senders must not reset a block.
            unblocked = next(
                (
                    ref
                    for ref, times in self._accepted.items()
                    if len(times) < self._limit or times[0] <= cutoff
                ),
                None,
            )
            if unblocked is None:
                return False
            del self._accepted[unblocked]
        self._accepted.pop(sender_ref, None)
        self._accepted[sender_ref] = [*recent, now]
        return True


def _signature(payload: bytes, secret: str, timestamp: str) -> str:
    signed = f"{timestamp}.".encode("ascii") + payload
    return hmac.new(secret.encode("utf-8"), signed, hashlib.sha256).hexdigest()


def signed_webhook_headers(payload: bytes, secret: str, *, sent_at: int) -> dict[str, str]:
    """Return the headers with which a sender proves who wrote `payload`, and when."""
    timestamp = str(sent_at)
    return {
        "X-Hub-Timestamp": timestamp,
        "X-Hub-Signature-256": "sha256=" + _signature(payload, secret, timestamp),
    }


def verify_webhook_hmac(
    payload: bytes,
    signature_header: str | None,
    secret: str,
    *,
    timestamp_header: str | None,
    max_skew_seconds: int = MAX_WEBHOOK_TIMESTAMP_SKEW_SECONDS,
    now_epoch: float | None = None,
) -> bool:
    """Check who sent `payload` (HMAC-SHA256, in constant time) and that it was sent just now.

    The signature covers the time. Without a time, a message could be sent again at any later moment.
    """
    if not signature_header or not signature_header.startswith("sha256="):
        return False
    raw_ts = (timestamp_header or "").strip()
    if not raw_ts.isascii() or not raw_ts.isdigit() or len(raw_ts) > 12:
        return False
    current = time.time() if now_epoch is None else now_epoch
    if abs(current - int(raw_ts)) > max_skew_seconds:
        return False
    expected = _signature(payload, secret, raw_ts)
    provided = signature_header.removeprefix("sha256=").strip()
    return hmac.compare_digest(expected.encode("ascii"), provided.encode("utf-8"))


async def _read_bounded_channel_body(request: Request, max_bytes: int) -> bytes | None:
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


class InboundChannelWebhook(RequestModel):
    model_config = ConfigDict(extra="forbid")

    message_id: str = Field(min_length=1, max_length=128)
    channel: ChannelName
    sender_ref: str = Field(min_length=1, max_length=128)
    text: str = Field(max_length=4096)
    locale: LocaleCode = LocaleCode.EN


class UssdSessionRequest(RequestModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str = Field(min_length=1, max_length=128)
    ussd_input: str = Field(default="", max_length=256)
    elapsed_seconds: int = Field(default=0, ge=0)
    locale: str = "en"


def create_channel_gateway_app(
    webhook_secret: str | None = None,
    *,
    max_requests_per_sender: int = 25,
    rate_limit_window_seconds: float = 60.0,
    require_signature: bool = False,
) -> FastAPI:
    """Create the FastAPI application for WhatsApp, SMS, and USSD channel webhooks."""
    try:
        active_secret = resolve_runtime_secret(
            explicit_secret=webhook_secret,
            env_var="SSRA_CHANNEL_WEBHOOK_SECRET",
            file_env_var="SSRA_CHANNEL_WEBHOOK_SECRET_FILE",
            dev_fallback=_PROCESS_WEBHOOK_KEY,
            force_required=require_signature,
        )
    except RuntimeError as exc:
        raise ValueError(
            "require_signature=True or non-dev environment requires an explicit non-default webhook_secret"
        ) from exc
    enforce_sig_by_default = require_signature
    install_logging("ssra-channel-gateway")
    app = FastAPI(title="SSRA Assist Channel Gateway", version="0.1.0")
    seen_message_ids: dict[str, None] = {}
    sender_limiter = _SenderRateLimiter(max_requests_per_sender, rate_limit_window_seconds)
    opted_out_senders: dict[str, None] = {}

    @app.middleware("http")
    async def channel_security_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Enforce reference-mode fail-closed guard, RFC 9112 Host validation, bounded bodies, traceparent, and security headers."""
        raw_path = str(request.scope.get("path", "/"))
        tp = ensure_w3c_traceparent(request.headers.get("traceparent"))
        if not is_reference_mode():
            err = SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                "Channel gateway is unavailable until durable webhook storage, secret management, and carrier connectors are configured; set SSRA_RUNTIME_MODE=reference only for local fixtures.",
                status_code=503,
            )
            return JSONResponse(
                status_code=503,
                content=err.to_problem_details(instance=raw_path, trace_id=tp).model_dump(
                    mode="json"
                ),
                media_type="application/problem+json",
                headers={"traceparent": tp, **_CHANNEL_SECURITY_HEADERS},
            )
        host_header = request.headers.get("host", "localhost")
        if not host_header or not _VALID_HOST_RE.match(host_header):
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
                headers={"traceparent": tp, **_CHANNEL_SECURITY_HEADERS},
            )
        if await _read_bounded_channel_body(request, _MAX_CHANNEL_BODY_BYTES) is None:
            err = SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                f"Request body exceeds maximum allowed size of {_MAX_CHANNEL_BODY_BYTES} bytes",
                status_code=413,
            )
            return JSONResponse(
                status_code=413,
                content=err.to_problem_details(instance=raw_path, trace_id=tp).model_dump(
                    mode="json"
                ),
                media_type="application/problem+json",
                headers={"traceparent": tp, **_CHANNEL_SECURITY_HEADERS},
            )
        response = await call_next(request)
        response.headers["X-SSRA-Runtime-Mode"] = "reference"
        response.headers["traceparent"] = tp
        for hk, hv in _CHANNEL_SECURITY_HEADERS.items():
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
            headers={"traceparent": tp, **_CHANNEL_SECURITY_HEADERS},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """Format RequestValidationError exceptions as RFC 9457 Problem Details 422 responses."""
        raw_path = str(request.scope.get("path", "/"))
        tp = ensure_w3c_traceparent(request.headers.get("traceparent"))
        err = SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            f"Channel gateway validation failed ({len(exc.errors())} error(s))",
            status_code=422,
        )
        return JSONResponse(
            status_code=422,
            content=err.to_problem_details(instance=raw_path, trace_id=tp).model_dump(mode="json"),
            media_type="application/problem+json",
            headers={"traceparent": tp, **_CHANNEL_SECURITY_HEADERS},
        )

    @app.get("/healthz")
    async def healthz() -> dict[str, str]:
        """Return channel-gateway service health status."""
        return {"status": "ok", "service": "ssra-channel-gateway"}

    @app.post("/v1/webhooks/inbound")
    async def inbound_webhook(
        request: Request,
        x_hub_signature_256: str | None = Header(default=None, alias="X-Hub-Signature-256"),
        x_hub_timestamp: str | None = Header(default=None, alias="X-Hub-Timestamp"),
    ) -> dict[str, object]:
        """Verify inbound channel webhook HMAC, deduplicate message_id, and normalise to CloudEvents 1.0."""
        raw_bytes = await request.body()
        sig_required = (
            enforce_sig_by_default
            or not is_reference_mode()
            or x_hub_signature_256 is not None
            or x_hub_timestamp is not None
        )
        if sig_required and not verify_webhook_hmac(
            raw_bytes,
            x_hub_signature_256,
            active_secret,
            timestamp_header=x_hub_timestamp,
        ):
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                "The signature or the time of the message is missing, wrong or too old",
                status_code=401,
            )

        try:
            body = InboundChannelWebhook.model_validate_json(raw_bytes)
        except ValidationError as exc:
            raise RequestValidationError(exc.errors()) from exc
        if body.message_id in seen_message_ids:
            return {"status": "deduplicated_drop", "message_id": body.message_id}

        consent_action: str | None = None
        if _is_opt_out(body.text):
            if (
                body.sender_ref not in opted_out_senders
                and len(opted_out_senders) >= MAX_TRACKED_SENDERS
            ):
                raise SSRAError(
                    McpErrorCode.RATE_LIMITED,
                    "Opt-out registry capacity reached; please retry STOP shortly",
                    status_code=503,
                )
            opted_out_senders[body.sender_ref] = None
            consent_action = "OPTED_OUT"
        elif not sender_limiter.allow(body.sender_ref):
            raise SSRAError(
                McpErrorCode.RATE_LIMITED,
                f"Per-sender limit of {max_requests_per_sender} messages per "
                f"{rate_limit_window_seconds:g} seconds exceeded; retry later",
                status_code=429,
            )
        elif body.text.strip().upper() == "START":
            opted_out_senders.pop(body.sender_ref, None)
            consent_action = "OPTED_IN"
        if len(seen_message_ids) >= MAX_SEEN_MESSAGE_IDS:
            oldest_mid = next(iter(seen_message_ids))
            seen_message_ids.pop(oldest_mid, None)
        seen_message_ids[body.message_id] = None

        max_len = (
            182
            if body.channel == ChannelName.USSD
            else (160 if body.channel == ChannelName.SMS else 4096)
        )
        # The audit log and the traces hold the thread id, so it must not hold a phone number. A plain
        # hash would not do, because somebody can try all numbers.
        sender_key = hmac.new(
            active_secret.encode("utf-8"),
            f"thread:{body.channel.value}:{body.sender_ref.strip()}".encode(),
            hashlib.sha256,
        ).hexdigest()[:32]
        event: ConversationEvent = make_conversation_event(
            body.text,
            locale=body.locale,
            channel=body.channel,
            # A browser may name the threads that start with `thr_web_` (ADR-043), and this id can be
            # guessed, so it starts differently.
            thread_id=f"thr_in_{body.channel.value}_{sender_key}",
            max_len=max_len,
            rich_ui=body.channel == ChannelName.WEB,
        )

        return {
            "status": "normalised",
            "cloud_event": event.model_dump(mode="json"),
            "consent_action": consent_action,
            "sender_opted_out": body.sender_ref in opted_out_senders,
            "sms_metrics": compute_sms_segments(body.text)
            if body.channel == ChannelName.SMS
            else None,
        }

    @app.post("/v1/ussd/session")
    async def ussd_session(body: UssdSessionRequest) -> dict[str, object]:
        """Render a synchronous deterministic USSD screen strictly <= 182 characters."""
        screen = render_ussd_screen(
            session_id=body.session_id,
            ussd_input=body.ussd_input,
            elapsed_seconds=body.elapsed_seconds,
            locale=body.locale,
        )
        return {
            "session_id": screen.session_id,
            "response_type": screen.response_type,
            "screen_text": screen.screen_text,
            "char_length": len(screen.screen_text),
            "send_sms_followup": screen.send_sms_followup,
        }

    return app


app = create_channel_gateway_app()
