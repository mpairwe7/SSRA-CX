"""API Conventions & Security Middleware (Section 10.4, RFC 9457, CVE-2026-48710, CVE-2026-54283).

Enforces:
1. W3C `traceparent` generation & propagation
2. RFC 9112 §3.2 `Host` header validation and raw ASGI `scope["path"]` routing (`CVE-2026-48710` / `CVE-2026-54282`)
3. Request payload size cap (`MAX_REQUEST_BODY_BYTES = 1_048_576`, `CVE-2026-54283`)
4. IETF `Idempotency-Key` replay with SHA-256 request-body binding (`422` on mutated payload), `409` while the
   original request is still running, and bounded FIFO cache
5. Strong `ETag` / `If-None-Match` (`304 Not Modified`)
6. Standard government HTTP security headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`)
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Awaitable, Callable
from contextlib import ExitStack

from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from pydantic import BaseModel, ConfigDict
from ssra_core import (
    MAX_TELEMETRY_BODY_BYTES,
    bind_w3c_trace_context,
    ensure_w3c_traceparent,
    install_logging,
    metrics,
    record_http_security_event,
    route_label_from_scope,
)

MAX_REQUEST_BODY_BYTES = 1_048_576
MAX_IDEMPOTENCY_ENTRIES = 2048
DOCUMENT_BODY_PATHS = frozenset({"/v1/documents/check", "/v1/documents/ask"})
_VALID_HOST_RE = re.compile(r"^[A-Za-z0-9.\[\]:-]+$")

SECURITY_HEADERS: dict[str, str] = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Strict-Transport-Security": "max-age=63072000; includeSubDomains",
    "Permissions-Policy": "geolocation=(), microphone=(), camera=()",
}


class CursorPage[T](BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[T]
    next_cursor: str | None = None
    has_more: bool = False


def generate_w3c_traceparent() -> str:
    """Mint a cryptographically random W3C Trace Context traceparent header."""
    trace_id = os.urandom(16).hex()
    span_id = os.urandom(8).hex()
    return f"00-{trace_id}-{span_id}-01"


async def _read_bounded_request_body(request: Request, max_bytes: int) -> bytes | None:
    """Verify Content-Length and stream request chunks while enforcing max_bytes before buffering."""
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


def _problem_response(
    *,
    status_code: int,
    code: str,
    title: str,
    detail: str,
    instance: str,
    traceparent: str,
    retry_after_seconds: int | None = None,
) -> Response:
    """Build an RFC 9457 application/problem+json HTTP error response with security headers."""
    body = json.dumps(
        {
            "type": f"https://ssra.gov.ss/problems/{code.lower()}",
            "title": title,
            "status": status_code,
            "detail": detail,
            "instance": instance,
            "code": code,
            "trace_id": traceparent,
            "retriable": retry_after_seconds is not None,
        }
    ).encode("utf-8")
    headers = {"traceparent": traceparent, **SECURITY_HEADERS}
    if retry_after_seconds is not None:
        headers["Retry-After"] = str(retry_after_seconds)
    return Response(
        content=body,
        status_code=status_code,
        media_type="application/problem+json",
        headers=headers,
    )


def install_api_conventions_middleware(app: FastAPI) -> None:
    """Install API security, Host validation, bounded body streaming, Idempotency-Key, and ETag middleware."""
    install_logging("ssra-assist-api")
    idempotency_cache: dict[str, tuple[str, int, bytes, str]] = {}
    idempotency_in_flight: set[str] = set()

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(request: Request, exc: RequestValidationError) -> Response:
        """Convert FastAPI RequestValidationError into an RFC 9457 Problem Details 422 response."""
        raw_path = str(request.scope.get("path", "/"))
        traceparent = ensure_w3c_traceparent(request.headers.get("traceparent"))
        return _problem_response(
            status_code=422,
            code="VALIDATION_FAILED",
            title="Request Validation Failed",
            detail=f"Invalid request parameters ({len(exc.errors())} validation error(s)).",
            instance=raw_path,
            traceparent=traceparent,
        )

    @app.middleware("http")
    async def api_conventions_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        """Enforce RFC 9112 Host grammar, streaming body limits, caller-scoped idempotency, and ETag headers."""
        start_perf = time.perf_counter()
        raw_path = str(request.scope.get("path", "/"))
        with (
            ExitStack() as on_exit,
            bind_w3c_trace_context(
                request.headers.get("traceparent"),
                request_id=request.headers.get("x-request-id"),
            ) as (traceparent, _trace_id, _span_id),
        ):
            # 1. Validate Host header per RFC 9112 §3.2 (CVE-2026-48710 & CVE-2026-54282)
            host_header = request.headers.get("host", "localhost")
            if not host_header or not _VALID_HOST_RE.match(host_header):
                metrics.inc(
                    "http_requests_total",
                    labels={"method": request.method, "path": "__unmatched__", "status": "400"},
                )
                metrics.inc(
                    "http_errors_total",
                    labels={"method": request.method, "path": "__unmatched__", "status": "400"},
                )
                return _problem_response(
                    status_code=400,
                    code="INVALID_HOST_HEADER",
                    title="Invalid Host Header",
                    detail="Malformed HTTP Host header rejected per RFC 9112 §3.2.",
                    instance=raw_path,
                    traceparent=traceparent,
                )

            # 2. Enforce request payload cap before/during streaming chunk consumption (CVE-2026-54283)
            route_max_bytes = (
                MAX_TELEMETRY_BODY_BYTES
                if raw_path.startswith("/v1/telemetry/")
                else MAX_REQUEST_BODY_BYTES
            )
            # The document routes read their own body, up to their own size and time (ADR-058, ADR-061).
            bounded_body = (
                b""
                if raw_path in DOCUMENT_BODY_PATHS
                else await _read_bounded_request_body(request, route_max_bytes)
            )
            if bounded_body is None:
                metrics.inc(
                    "http_requests_total",
                    labels={"method": request.method, "path": "__unmatched__", "status": "413"},
                )
                metrics.inc(
                    "http_errors_total",
                    labels={"method": request.method, "path": "__unmatched__", "status": "413"},
                )
                record_http_security_event(
                    method=request.method,
                    status_code=413,
                    route="__unmatched__",
                    reason="PAYLOAD_TOO_LARGE",
                )
                return _problem_response(
                    status_code=413,
                    code="PAYLOAD_TOO_LARGE",
                    title="Content Too Large",
                    detail=f"Request body exceeds maximum allowed size of {route_max_bytes} bytes.",
                    instance=raw_path,
                    traceparent=traceparent,
                )
            req_bytes = bounded_body

            idem_key = request.headers.get("Idempotency-Key")
            is_authenticated_req = any(
                request.headers.get(h)
                for h in ("authorization", "x-ssra-subject-ref", "x-ssra-staff-id")
            )
            base_sec_headers = (
                {"Cache-Control": "private, no-store", **SECURITY_HEADERS}
                if is_authenticated_req
                else SECURITY_HEADERS
            )
            caller_ctx = (
                f"{request.headers.get('authorization', '')}:"
                f"{request.headers.get('x-ssra-subject-ref', '')}"
            )
            caller_scope = hashlib.sha256(caller_ctx.encode("utf-8")).hexdigest()[:16]
            cache_key = (
                f"{caller_scope}:{request.method}:{raw_path}:{idem_key}"
                if request.method == "POST" and idem_key
                else None
            )
            req_body_sha256 = ""
            if cache_key:
                req_body_sha256 = hashlib.sha256(req_bytes).hexdigest()
                if cache_key in idempotency_cache:
                    # An answer given before does not replace the check of an identity token.
                    credentials = request.headers.get("authorization")
                    if credentials and (
                        refusal := request.app.state.taxpayer_check.refusal_to_repeat(
                            credentials, path=raw_path
                        )
                    ):
                        return _problem_response(
                            status_code=refusal.status_code,
                            code=refusal.code.value,
                            title="Not Authorized",
                            detail=refusal.message,
                            instance=raw_path,
                            traceparent=traceparent,
                        )
                    stored_sha, status_code, cached_body, media_type = idempotency_cache[cache_key]
                    if stored_sha != req_body_sha256:
                        return _problem_response(
                            status_code=422,
                            code="IDEMPOTENCY_KEY_PAYLOAD_MISMATCH",
                            title="Idempotency-Key Payload Mismatch",
                            detail="Idempotency-Key was reused with a different request payload.",
                            instance=raw_path,
                            traceparent=traceparent,
                        )
                    return Response(
                        content=cached_body,
                        status_code=status_code,
                        media_type=media_type,
                        headers={
                            "traceparent": traceparent,
                            "X-Idempotency-Replayed": "true",
                            **base_sec_headers,
                        },
                    )
                if cache_key in idempotency_in_flight:
                    return _problem_response(
                        status_code=409,
                        code="IDEMPOTENCY_KEY_IN_FLIGHT",
                        title="Request Still in Progress",
                        detail="A request with this Idempotency-Key is still being processed; retry shortly.",
                        instance=raw_path,
                        traceparent=traceparent,
                        retry_after_seconds=1,
                    )
                idempotency_in_flight.add(cache_key)
                on_exit.callback(idempotency_in_flight.discard, cache_key)

            response = await call_next(request)
            elapsed_ms = (time.perf_counter() - start_perf) * 1000.0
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

            response.headers["traceparent"] = traceparent
            for hk, hv in base_sec_headers.items():
                response.headers.setdefault(hk, hv)

            content_type = (response.media_type or response.headers.get("content-type", "")).lower()
            if content_type.startswith("text/event-stream"):
                response.headers.setdefault("Cache-Control", "no-cache, no-transform")
                response.headers.setdefault("X-Accel-Buffering", "no")
                return response

            cacheable_get_response = (
                request.method == "GET"
                and raw_path.startswith("/v1/")
                and 200 <= response.status_code < 300
            )
            cacheable_idempotency_key = cache_key if 200 <= response.status_code < 300 else None
            if cacheable_get_response or cacheable_idempotency_key:
                body_chunks: list[bytes] = []
                async for chunk in response.body_iterator:  # type: ignore[attr-defined]
                    if isinstance(chunk, str):
                        body_chunks.append(chunk.encode("utf-8"))
                    else:
                        body_chunks.append(bytes(chunk))
                raw_body = b"".join(body_chunks)

                if cacheable_get_response:
                    etag = f'"{hashlib.sha256(raw_body).hexdigest()[:32]}"'
                    if request.headers.get("If-None-Match") == etag:
                        return Response(
                            status_code=304,
                            headers={"ETag": etag, "traceparent": traceparent, **base_sec_headers},
                        )
                    response.headers["ETag"] = etag

                if cacheable_idempotency_key:
                    if len(idempotency_cache) >= MAX_IDEMPOTENCY_ENTRIES:
                        oldest_key = next(iter(idempotency_cache))
                        idempotency_cache.pop(oldest_key, None)
                    idempotency_cache[cacheable_idempotency_key] = (
                        req_body_sha256,
                        response.status_code,
                        raw_body,
                        response.media_type or "application/json",
                    )
                    response.headers["X-Idempotency-Replayed"] = "false"

                return Response(
                    content=raw_body,
                    status_code=response.status_code,
                    headers=dict(response.headers),
                    media_type=response.media_type,
                )

            return response
