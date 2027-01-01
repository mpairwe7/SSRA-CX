"""FastAPI Modular Monolith (`services/api`) assembling all 9 bounded contexts (Section 10.2-10.4)."""

from __future__ import annotations

import hmac
from collections.abc import Awaitable, Callable

import httpx
from fastapi import FastAPI, Header, Request, Response
from fastapi.responses import JSONResponse
from ssra_core import (
    METRICS_CONTENT_TYPE,
    ClientError,
    McpErrorCode,
    SSRAError,
    WebVitalsBatch,
    ensure_w3c_traceparent,
    metrics,
    record_client_error,
    record_web_vitals,
)
from ssra_core.deployment import is_reference_mode
from ssra_security import metrics_scrape_token

from ssra_api.admin.api import router as admin_router
from ssra_api.analytics_api.api import router as analytics_router
from ssra_api.appointments.api import router as appointments_router
from ssra_api.cases.api import router as cases_router
from ssra_api.consent.api import router as consent_router
from ssra_api.conversations.api import router as conversations_router
from ssra_api.documents.api import router as documents_router
from ssra_api.documents.application import DocumentChecks
from ssra_api.documents.domain import DocumentRefusedError
from ssra_api.identity_link.api import router as identity_link_router
from ssra_api.knowledge_admin.api import router as knowledge_admin_router
from ssra_api.middleware import SECURITY_HEADERS, install_api_conventions_middleware
from ssra_api.taxpayer_check import TaxpayerCheck

# These routes keep nothing in the process, and their own settings decide whether they are open.
_DOCUMENT_ROUTES = "/v1/documents/"


def create_api_app(
    *, document_gateway_transport: httpx.AsyncBaseTransport | None = None
) -> FastAPI:
    """Create the SSRA Assist Core API FastAPI application assembling all 9 bounded contexts."""
    app = FastAPI(
        title="SSRA Assist Core API",
        version="0.1.0",
        description="Modular monolith API for SSRA Assist (South Sudan Revenue Authority).",
    )
    app.openapi_version = "3.1.0"
    install_api_conventions_middleware(app)
    app.state.taxpayer_check = TaxpayerCheck()
    app.state.document_checks = DocumentChecks()
    app.state.document_gateway_transport = document_gateway_transport

    @app.middleware("http")
    async def reference_runtime_guard(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        """Keep process-local and synthetic API handlers unavailable outside explicit reference mode."""
        is_reference = is_reference_mode()
        path = str(request.scope.get("path", "/"))
        if not is_reference and not path.startswith(_DOCUMENT_ROUTES):
            traceparent = ensure_w3c_traceparent(request.headers.get("traceparent"))
            error = SSRAError(
                code=McpErrorCode.UPSTREAM_UNAVAILABLE,
                message=(
                    "Core API is unavailable until approved providers and durable persistence "
                    "are configured; set SSRA_RUNTIME_MODE=reference only for local fixtures."
                ),
                status_code=503,
            )
            return JSONResponse(
                status_code=503,
                content=error.to_problem_details(instance=path, trace_id=traceparent).model_dump(
                    mode="json"
                ),
                media_type="application/problem+json",
                headers={"traceparent": traceparent, **SECURITY_HEADERS},
            )
        response = await call_next(request)
        if is_reference:
            response.headers["X-SSRA-Runtime-Mode"] = "reference"
        return response

    @app.exception_handler(SSRAError)
    async def ssra_error_handler(request: Request, exc: SSRAError) -> JSONResponse:
        """Convert SSRAError exceptions into RFC 9457 Problem Details JSON responses."""
        traceparent = ensure_w3c_traceparent(request.headers.get("traceparent"))
        raw_path = str(request.scope.get("path", "/"))
        content = exc.to_problem_details(instance=raw_path, trace_id=traceparent).model_dump(
            mode="json"
        )
        headers = {"traceparent": traceparent, **SECURITY_HEADERS}
        if isinstance(exc, DocumentRefusedError):
            # RFC 9457 allows more members. This one is a fixed word for the web page.
            content["reason"] = exc.reason.value
            if exc.retry_after_seconds is not None:
                headers["Retry-After"] = str(exc.retry_after_seconds)
        return JSONResponse(
            status_code=exc.status_code,
            content=content,
            media_type="application/problem+json",
            headers=headers,
        )

    @app.get("/healthz", tags=["system"])
    async def healthz() -> dict[str, str]:
        """Return Core API service health status."""
        return {"status": "ok", "service": "ssra-api"}

    @app.get("/metrics", include_in_schema=False)
    async def prometheus_metrics(
        request: Request,
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> Response:
        """Return Prometheus text exposition gated by a dedicated read-only `METRICS_TOKEN`."""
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
            traceparent = ensure_w3c_traceparent(request.headers.get("traceparent"))
            err = SSRAError(
                code=McpErrorCode.NOT_AUTHORIZED,
                message="Valid Bearer METRICS_TOKEN required to scrape /metrics.",
                status_code=401,
            )
            return JSONResponse(
                status_code=401,
                content=err.to_problem_details(
                    instance="/metrics", trace_id=traceparent
                ).model_dump(mode="json"),
                media_type="application/problem+json",
                headers={"traceparent": traceparent, **SECURITY_HEADERS},
            )
        return Response(
            content=metrics.to_prometheus(),
            status_code=200,
            media_type=METRICS_CONTENT_TYPE,
            headers=SECURITY_HEADERS,
        )

    @app.post("/v1/telemetry/vitals", status_code=204, include_in_schema=False)
    async def ingest_web_vitals(request: Request) -> Response:
        """Ingest anonymous Core Web Vitals (`LCP`, `INP`, `CLS`, `FCP`, `TTFB`) beacons."""
        raw_bytes = await request.body()
        try:
            batch = WebVitalsBatch.model_validate_json(raw_bytes)
        except Exception as exc:
            raise SSRAError(
                code=McpErrorCode.VALIDATION_FAILED,
                message="Invalid WebVitalsBatch telemetry payload.",
                status_code=422,
            ) from exc
        record_web_vitals(batch)
        return Response(status_code=204, headers=SECURITY_HEADERS)

    @app.post("/v1/telemetry/errors", status_code=204, include_in_schema=False)
    async def ingest_client_error(request: Request) -> Response:
        """Ingest anonymous client error reports (message-free to prevent PII leakage)."""
        raw_bytes = await request.body()
        try:
            report = ClientError.model_validate_json(raw_bytes)
        except Exception as exc:
            raise SSRAError(
                code=McpErrorCode.VALIDATION_FAILED,
                message="Invalid ClientError telemetry payload.",
                status_code=422,
            ) from exc
        record_client_error(report)
        return Response(status_code=204, headers=SECURITY_HEADERS)

    app.include_router(conversations_router)
    app.include_router(identity_link_router)
    app.include_router(cases_router)
    app.include_router(appointments_router)
    app.include_router(knowledge_admin_router)
    app.include_router(consent_router)
    app.include_router(analytics_router)
    app.include_router(admin_router)
    app.include_router(documents_router)
    return app


app = create_api_app()
