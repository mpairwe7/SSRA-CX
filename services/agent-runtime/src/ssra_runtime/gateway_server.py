"""Governed AI Gateway HTTP Service (`agentgateway` reference enforcement server — Sections 5, 8.1-8.5, 13).

Enforces:
- Stateless MCP 2026-07-28 header routing (`Mcp-Method` and `Mcp-Name`)
- `tools/list` with the tools that the level of the caller may use, kept for server-declared `ttlMs`
- No `tasks/*` and no `elicitation/create`, because no skill uses them (ADR-067)
- Per-invocation OPA policy, OAuth 2.1 RFC 8693 token exchange, and tool description SHA-256 hash pinning
- Daily limits for the cost of all model calls and the tokens of one conversation (`spending.py`)
- Reserved A2A v1.0 boundary (`/a2a/v1`) blocked while stub `"enabled": false` (ADR-014)
- Governed LLM route (`/v1/chat/completions`, ADR-0032): policy-gate tier header required (`T4`
  refused), minimal sanitized body, forced model, `max_tokens` cap, sovereign-only upstream
  (`SSRA_LLM_UPSTREAM_URL`), and upstream error text never echoed back
- Typed evidence decisions (`/v1/evidence-decisions`, ADR-041): see `ssra_runtime.decision_route`
- Document readings (`/v1/document-readings`, ADR-058): see `ssra_runtime.document_route`
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import math
import os
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

import httpx
from fastapi import FastAPI, Header, Request, Response
from fastapi.responses import JSONResponse
from ssra_core import (
    METRICS_CONTENT_TYPE,
    AuthLevel,
    McpErrorCode,
    RiskTier,
    SSRAError,
    bind_w3c_trace_context,
    install_logging,
    metrics,
)
from ssra_core.deployment import is_reference_mode
from ssra_llm import (
    CONVERSATION_HEADER,
    DEFAULT_MAX_TOKENS_CAP,
    RISK_TIER_HEADER,
    VllmServingGuard,
    parse_risk_tier,
    sanitize_chat_egress_request,
)
from ssra_mcp import (
    MCP_PROTOCOL_VERSION,
    mcp_method_requires_token,
    missing_mcp_token_error,
    parse_mcp_request,
    read_bounded_mcp_json_body,
    validate_mcp_transport_headers,
)
from ssra_security import (
    RETRIEVAL_ONLY_LEVEL,
    RUNTIME_AUDIENCE,
    STEP_GRANT_META_KEY,
    HashChainedAuditLedger,
    IdentityRefusedError,
    IdentityTokenVerifier,
    InMemorySecurityReplayStore,
    KeycloakOidcSecurityService,
    SharedState,
    StopSwitches,
    SubjectTokenClaims,
    ValkeySecurityReplayStore,
    VerifiedIdentity,
    assert_sovereign_and_production_readiness,
    compute_least_privilege_mcp_scope,
    identity_tokens_required,
    is_allowed_sovereign_host,
    metrics_scrape_token,
    read_secret_file,
    record_refusal,
)

from ssra_runtime.decision_route import register_evidence_decision_route
from ssra_runtime.document_route import register_document_route
from ssra_runtime.personal_totals import WAIT_SECONDS
from ssra_runtime.plan import OverTotalError
from ssra_runtime.schemas import TurnBudget
from ssra_runtime.spending import DailySpending, TokenPrices
from ssra_runtime.step_gate import StepGate, may_use
from ssra_runtime.tools import GovernedMcpGatewayClient
from ssra_runtime.tools.gateway_link import IDENTITY_TOKEN_HEADER, TIME_LEFT_HEADER
from ssra_runtime.tools.mcp_client import changes_something

# No single call can use more. A larger number in a reply is an error of the model server.
_MOST_TOKENS = 1_000_000
_LONGEST_TURN_MS = 600_000
_CONVERSATION_REF_RE = re.compile(r"[0-9a-f]{32}")
_SAFE_SUBJECT_REF_RE = re.compile(r"^[A-Za-z0-9_:-]{3,64}$")
_JUBA_TZ = timezone(timedelta(hours=2))
_logger = logging.getLogger("ssra_runtime.agentgateway")


def _first_key_line(raw: str) -> str:
    for line in raw.splitlines():
        cleaned = line.strip()
        if cleaned and not cleaned.startswith("#"):
            return cleaned
    return ""


def _read_env_or_file(env_var: str, file_env_var: str, *, strip_comments: bool = False) -> str:
    direct = (os.environ.get(env_var) or "").strip()
    raw = direct if direct else read_secret_file(os.environ.get(file_env_var) or "")
    return _first_key_line(raw) if strip_comments else raw


def _parse_mcp_authorization(authorization: str) -> tuple[str, str]:
    raw = authorization.strip()
    parts = raw.split(None, 1)
    if len(parts) != 2:
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            "Malformed Authorization header; expected 'Bearer <token>' or 'DPoP <token>'",
            status_code=401,
        )
    scheme, token = parts[0].lower(), parts[1].strip()
    if scheme not in {"bearer", "dpop"} or not token:
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            "Unsupported Authorization scheme; expected Bearer or DPoP",
            status_code=401,
        )
    return scheme, token


def _json_object(parent: dict[str, Any], field: str) -> dict[str, Any]:
    value = parent.get(field, {})
    if not isinstance(value, dict):
        raise SSRAError(
            McpErrorCode.VALIDATION_FAILED,
            f"MCP '{field}' must be a JSON object (JSON-RPC Invalid params -32602)",
            status_code=400,
        )
    return dict(value)


def _is_internal_gateway_authorized(authorization: str | None) -> bool:
    expected = _read_env_or_file("SSRA_GATEWAY_INTERNAL_TOKEN", "SSRA_GATEWAY_INTERNAL_TOKEN_FILE")
    if not expected:
        return not identity_tokens_required()
    raw_auth = (authorization or "").strip()
    provided = raw_auth[7:].strip() if raw_auth.lower().startswith("bearer ") else ""
    return bool(provided) and hmac.compare_digest(
        provided.encode("utf-8"), expected.encode("utf-8")
    )


class _IdentityExchange:
    """Turns the proof of a taxpayer into the right to call a tool (RFC 8693).

    The runtime shows who it is with the internal token, and for whom it calls with the identity token
    that the taxpayer's request brought. It cannot state a taxpayer itself.
    """

    def __init__(self) -> None:
        self._verifier = IdentityTokenVerifier.from_env(RUNTIME_AUDIENCE)
        self.audit_ledger = HashChainedAuditLedger.from_env()

    def identify(
        self,
        *,
        authorization: str | None,
        identity_token: str | None,
        states_a_taxpayer: bool,
        server_name: str,
    ) -> VerifiedIdentity | None:
        """Return the proven taxpayer, or None for an anonymous call."""
        try:
            if not _is_internal_gateway_authorized(authorization):
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    "The gateway does not know the calling service",
                    status_code=401,
                )
            if states_a_taxpayer:
                raise IdentityRefusedError(
                    "NO_TOKEN" if identity_token is None else "CLAIM_MISMATCH"
                )
            if identity_token is None:
                return None
            if self._verifier is None:
                raise IdentityRefusedError("NO_VERIFIER")
            return self._verifier.verify(identity_token, thread_id=None)
        except SSRAError as exc:
            is_identity = isinstance(exc, IdentityRefusedError)
            record_refusal(
                self.audit_ledger,
                actor="ssra-agentgateway",
                action="identity.access.refused",
                resource=f"mcp://{server_name}",
                payload={
                    "error_code": exc.code.value,
                    "status_code": exc.status_code,
                    "stage": "token_exchange",
                    "reason_code": exc.reason_code if is_identity else "UNKNOWN_SERVICE",
                },
            )
            raise


def _llm_error(status: int, code: McpErrorCode, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status, content={"error": {"code": code.value, "message": message}}
    )


def _env_int(name: str, default: int) -> int:
    try:
        value = int(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return value if value > 0 else default


def _env_float(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, "") or default)
    except ValueError:
        return default
    return value if value > 0 else default


def _most_tokens_read(messages: list[dict[str, str]]) -> int:
    """Count the bytes of the text that the model reads, because a token has at least one.

    `chat_template.jinja` of the pinned model puts these marks around the messages.
    """
    text = "".join(f"<|im_start|>{m['role']}\n{m['content']}<|im_end|>\n" for m in messages)
    return len(f"{text}<|im_start|>assistant\n<think>\n\n</think>\n\n".encode())


def _stated_usage(payload: dict[str, Any]) -> tuple[int, int] | None:
    """Return the tokens read and written according to a model reply, or None if it is not clear."""
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return None
    read, written = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if type(read) is not int or type(written) is not int:
        return None
    return (
        (read, written) if 0 <= min(read, written) <= max(read, written) <= _MOST_TOKENS else None
    )


def create_agentgateway_app(
    *,
    daily_usd_cap: float | None = None,
    llm_transport: httpx.AsyncBaseTransport | None = None,
    decision_transport: httpx.AsyncBaseTransport | None = None,
    document_transport: httpx.AsyncBaseTransport | None = None,
    replay_store: SharedState | None = None,
    stop_switches: StopSwitches | None = None,
) -> FastAPI:
    """Create the governed AI Gateway FastAPI application enforcing MCP 2026-07-28 and spend caps."""
    assert_sovereign_and_production_readiness()
    install_logging("ssra-agentgateway")
    app = FastAPI(title="SSRA Assist AI Gateway (agentgateway)", version="1.0.0")
    effective_replay_store = (
        replay_store if replay_store is not None else ValkeySecurityReplayStore.from_env()
    )
    gateway = GovernedMcpGatewayClient(
        allow_env_http_transport=False,
        replay_store=effective_replay_store,
        stop_switches=stop_switches,
    )
    oidc_security = KeycloakOidcSecurityService(replay_store=effective_replay_store)
    identity_exchange = _IdentityExchange() if identity_tokens_required() else None
    if identity_exchange is not None:
        gateway.watch.audit_ledger = identity_exchange.audit_ledger
    tools_list_cache: dict[tuple[str, AuthLevel], tuple[float, str, dict[str, Any]]] = {}
    counters: SharedState = effective_replay_store or InMemorySecurityReplayStore()
    spending = DailySpending(counters, daily_usd_cap=daily_usd_cap)
    step_gate = StepGate(counters)

    async def _is_model_stopped(model: str) -> bool:
        stops = await asyncio.to_thread(gateway.stop_switches.current)
        return stops.stops_model(model) or stops.service_level >= RETRIEVAL_ONLY_LEVEL

    register_evidence_decision_route(
        app,
        is_model_stopped=_is_model_stopped,
        is_authorized=_is_internal_gateway_authorized,
        spending=spending,
        transport=decision_transport,
    )
    register_document_route(
        app,
        is_model_stopped=_is_model_stopped,
        state=counters,
        transport=document_transport,
    )

    @app.middleware("http")
    async def gateway_trace_middleware(request: Request, call_next: Any) -> Response:
        """Bind W3C traceparent and request_id for correlated gateway logs and downstream calls."""
        with bind_w3c_trace_context(
            request.headers.get("traceparent"),
            request_id=request.headers.get("x-request-id"),
        ) as (tp, _trace_id, _span_id):
            resp: Response = await call_next(request)
            resp.headers.setdefault("traceparent", tp)
            return resp

    @app.get("/metrics", include_in_schema=False)
    async def gateway_prometheus_metrics(
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> Response:
        """Return Prometheus metrics for agentgateway gated by Bearer `METRICS_TOKEN`."""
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
            return JSONResponse(
                status_code=401,
                content={
                    "error": {
                        "code": McpErrorCode.NOT_AUTHORIZED.value,
                        "message": "Valid Bearer METRICS_TOKEN required to scrape /metrics.",
                    }
                },
            )
        # Without calls, nobody would notice that the switches cannot be read.
        await asyncio.to_thread(gateway.stop_switches.current)
        return Response(
            content=metrics.to_prometheus(), status_code=200, media_type=METRICS_CONTENT_TYPE
        )

    @app.get("/healthz")
    async def healthz() -> dict[str, Any]:
        """Return gateway health, daily spend, and pinned tool count."""
        return {
            "status": "ok",
            "service": "ssra-agentgateway",
            "daily_spend_usd": await asyncio.to_thread(spending.spent_usd),
            "daily_usd_cap": spending.daily_usd_cap,
            "pinned_tools_count": len(gateway.pinned_description_hashes),
        }

    @app.get("/.well-known/oauth-protected-resource/gateway")
    @app.get("/.well-known/oauth-protected-resource")
    async def oauth_protected_resource() -> dict[str, Any]:
        """Return RFC 9728 OAuth 2.0 Protected Resource Metadata for agentgateway."""
        return {
            "resource": "https://mcp.ssra.gov.ss/gateway",
            "authorization_servers": ["https://sso.ssra.gov.ss/realms/ssra"],
            "scopes_supported": [f"mcp:{s}:read" for s in sorted(gateway.servers)],
            "bearer_methods_supported": ["header"],
            "mcp_protocol_version": MCP_PROTOCOL_VERSION,
        }

    @app.post("/v1/spend/record")
    async def record_spend(
        request: Request,
        authorization: str | None = Header(default=None, alias="Authorization"),
    ) -> JSONResponse:
        """Add a cost in USD (internal auth required), or refuse it if today's limit would be passed."""
        if not _is_internal_gateway_authorized(authorization):
            return _llm_error(
                401,
                McpErrorCode.NOT_AUTHORIZED,
                "Valid Bearer SSRA_GATEWAY_INTERNAL_TOKEN required for /v1/spend/record",
            )
        try:
            body = await read_bounded_mcp_json_body(request)
        except SSRAError as exc:
            return JSONResponse(
                status_code=exc.status_code,
                content={"error": {"code": exc.code.value, "message": exc.message}},
            )
        raw_cost = body.get("cost_usd", 0.0)
        try:
            delta = float(raw_cost)
        except (TypeError, ValueError, OverflowError):
            delta = -1.0
        invalid_delta = isinstance(raw_cost, bool) or not math.isfinite(delta) or delta < 0.0
        if invalid_delta:
            return JSONResponse(
                status_code=400,
                content={
                    "error": {
                        "code": McpErrorCode.VALIDATION_FAILED.value,
                        "message": "cost_usd must be a finite non-negative number",
                    }
                },
            )
        try:
            if delta > 0:
                await asyncio.to_thread(spending.reserve, delta)
        except SSRAError as exc:
            return _llm_error(exc.status_code, exc.code, exc.message)
        return JSONResponse(
            status_code=200,
            content={
                "daily_spend_usd": await asyncio.to_thread(spending.spent_usd),
                "daily_usd_cap": spending.daily_usd_cap,
            },
        )

    @app.post("/mcp")
    async def route_mcp(
        request: Request,
        mcp_method: str | None = Header(default=None, alias="Mcp-Method"),
        mcp_name: str | None = Header(default=None, alias="Mcp-Name"),
        mcp_protocol_version: str | None = Header(default=None, alias="MCP-Protocol-Version"),
        mcp_session_id: str | None = Header(default=None, alias="Mcp-Session-Id"),
        authorization: str | None = Header(default=None, alias="Authorization"),
        x_ssra_identity_token: str | None = Header(default=None, alias=IDENTITY_TOKEN_HEADER),
        dpop: str | None = Header(default=None, alias="DPoP"),
        if_none_match: str | None = Header(default=None, alias="If-None-Match"),
        x_ssra_auth_level: str = Header(default="ANONYMOUS", alias="X-SSRA-Auth-Level"),
        x_ssra_subject_ref: str | None = Header(default=None, alias="X-SSRA-Subject-Ref"),
        traceparent: str | None = Header(default=None, alias="traceparent"),
        time_left_ms: int | None = Header(
            default=None, alias=TIME_LEFT_HEADER, ge=0, le=_LONGEST_TURN_MS
        ),
    ) -> Response:
        """Route stateless MCP 2026-07-28 requests with zero-trust Bearer token verification."""
        arrived = time.monotonic()
        if not is_reference_mode():
            # The bundled MCP servers answer from synthetic fixtures (AGENTS invariant 11).
            unavailable = SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                "MCP tools are unavailable until approved SSRA connectors are configured; "
                "set SSRA_RUNTIME_MODE=reference only for local fixtures.",
                status_code=503,
            )
            return JSONResponse(
                status_code=503,
                content=unavailable.to_problem_details(
                    instance="/mcp", trace_id=traceparent
                ).model_dump(mode="json"),
                media_type="application/problem+json",
            )
        try:
            validate_mcp_transport_headers(
                request.headers.get("host"),
                request.headers.get("origin"),
                x_forwarded_host=request.headers.get("x-forwarded-host"),
            )
            if mcp_session_id is not None:
                raise SSRAError(
                    McpErrorCode.VALIDATION_FAILED,
                    "Legacy Mcp-Session-Id header is prohibited by stateless MCP 2026-07-28 (SEP-2567)",
                    status_code=400,
                )
            if await asyncio.to_thread(spending.is_cap_reached):
                raise SSRAError(
                    McpErrorCode.RATE_LIMITED,
                    "Daily AI gateway spend cap reached",
                    status_code=429,
                )
            if not mcp_method or not mcp_name:
                raise SSRAError(
                    McpErrorCode.VALIDATION_FAILED,
                    "Stateless MCP 2026-07-28 requires Mcp-Method and Mcp-Name headers",
                    status_code=400,
                )

            srv = gateway.servers.get(mcp_name)
            if srv is None:
                raise SSRAError(
                    McpErrorCode.NOT_FOUND,
                    f"Unknown MCP server '{mcp_name}'",
                    status_code=404,
                )

            try:
                resolved_auth_level = AuthLevel(x_ssra_auth_level)
            except ValueError as exc:
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    f"Invalid X-SSRA-Auth-Level header '{x_ssra_auth_level}'",
                    status_code=401,
                ) from exc

            resolved_subject_ref = x_ssra_subject_ref.strip() if x_ssra_subject_ref else None
            if resolved_subject_ref is not None and not _SAFE_SUBJECT_REF_RE.match(
                resolved_subject_ref
            ):
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    "Malformed X-SSRA-Subject-Ref header rejected",
                    status_code=403,
                )
            dpop_clean = (dpop or "").strip()
            verified_raw_tok: str | None = None
            verified_claims: SubjectTokenClaims | None = None
            step_up_verified_at: datetime | None = None
            conversation_id: str | None = None
            is_proven = False
            if identity_exchange is not None:
                proven = await asyncio.to_thread(
                    identity_exchange.identify,
                    authorization=authorization,
                    identity_token=x_ssra_identity_token,
                    states_a_taxpayer=resolved_auth_level != AuthLevel.ANONYMOUS
                    or resolved_subject_ref is not None,
                    server_name=mcp_name,
                )
                if proven is not None:
                    resolved_auth_level = proven.auth_level
                    resolved_subject_ref = proven.subject_ref
                    step_up_verified_at = proven.step_up_verified_at
                    conversation_id = proven.thread_id
                    is_proven = True
            elif authorization:
                auth_scheme, raw_tok = _parse_mcp_authorization(authorization)
                if bool(dpop_clean) != (auth_scheme == "dpop"):
                    raise SSRAError(
                        McpErrorCode.NOT_AUTHORIZED,
                        "RFC 9449 §7.1 requires DPoP proof header if and only if Authorization scheme is DPoP",
                        status_code=401,
                    )

                def _verify_bound_dpop(bound_jkt: str) -> str:
                    return oidc_security.verify_dpop_proof_jwt(
                        dpop_clean,
                        expected_htm=request.method,
                        expected_htu=str(request.url),
                        bound_access_token=raw_tok,
                        expected_cnf_jkt=bound_jkt,
                    ).cnf_jkt

                claims = await asyncio.to_thread(
                    gateway.token_service.verify_exchanged_token,
                    raw_tok,
                    expected_audience=srv.audience,
                    required_tier=RiskTier.T0,
                    expected_resource=f"https://mcp.ssra.gov.ss/servers/{srv.audience}",
                    dpop_jkt_verifier=_verify_bound_dpop if auth_scheme == "dpop" else None,
                )
                if (
                    resolved_subject_ref is not None
                    and claims.sub is not None
                    and resolved_subject_ref != claims.sub
                ):
                    raise SSRAError(
                        McpErrorCode.NOT_AUTHORIZED,
                        "Confused deputy blocked: X-SSRA-Subject-Ref does not match Bearer token sub claim",
                        status_code=403,
                    )
                if x_ssra_auth_level != "ANONYMOUS" and resolved_auth_level != claims.auth_level:
                    raise SSRAError(
                        McpErrorCode.NOT_AUTHORIZED,
                        "Confused deputy blocked: X-SSRA-Auth-Level does not match Bearer token auth_level claim",
                        status_code=403,
                    )
                resolved_auth_level = claims.auth_level
                resolved_subject_ref = claims.sub
                step_up_verified_at = claims.step_up_verified_at
                conversation_id = claims.conversation_id
                verified_raw_tok = raw_tok
                verified_claims = claims
                is_proven = True
            elif dpop_clean:
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    "RFC 9449 DPoP proof header requires a bound Authorization token",
                    status_code=401,
                )

            if not is_proven:
                if mcp_method_requires_token(mcp_method):
                    raise missing_mcp_token_error()
                if mcp_method not in ("server/discover", "tools/list") and (
                    resolved_auth_level != AuthLevel.ANONYMOUS or resolved_subject_ref is not None
                ):
                    raise SSRAError(
                        McpErrorCode.NOT_AUTHORIZED,
                        "Asserted X-SSRA-Auth-Level or X-SSRA-Subject-Ref requires a verified Bearer token",
                        status_code=401,
                    )

            body = await read_bounded_mcp_json_body(request)
            mcp_request = parse_mcp_request(body)
            meta: dict[str, Any] = body.get("_meta", {})
            proto = str(
                meta.get(
                    "io.modelcontextprotocol/protocolVersion",
                    meta.get("protocolVersion", MCP_PROTOCOL_VERSION),
                )
            )
            if proto != MCP_PROTOCOL_VERSION:
                raise SSRAError(
                    McpErrorCode.VALIDATION_FAILED,
                    f"Unsupported MCP protocolVersion '{proto}'; expected '{MCP_PROTOCOL_VERSION}'",
                    status_code=400,
                )
            if mcp_protocol_version and mcp_protocol_version.strip() != proto:
                raise SSRAError(
                    McpErrorCode.VALIDATION_FAILED,
                    "MCP-Protocol-Version header does not match _meta protocolVersion (HeaderMismatch -32020)",
                    status_code=400,
                )
            if mcp_request.method != mcp_method:
                raise SSRAError(
                    McpErrorCode.VALIDATION_FAILED,
                    "Mcp-Method header does not match body method",
                    status_code=400,
                )

            if mcp_method == "server/discover":
                discovered = srv.handle_server_discover()
                # The server can do more. The gateway passes on no more than the tools.
                discovered["capabilities"] = {"tools": discovered["capabilities"]["tools"]}
                return JSONResponse(status_code=200, content=discovered)

            if mcp_method == "tools/list":
                now_ms = time.monotonic() * 1000.0
                # A level that nobody proved shows no more than a visitor sees.
                level = resolved_auth_level if is_proven else AuthLevel.ANONYMOUS
                cached = tools_list_cache.get((mcp_name, level))
                if cached is None or now_ms >= cached[0]:
                    listing = srv.handle_list_tools()
                    for t_item in listing.get("tools", []):
                        t_key = f"{mcp_name}.{t_item['name']}"
                        desc_drift = gateway.pinned_description_hashes.get(t_key) != t_item.get(
                            "descriptionSha256"
                        )
                        schema_drift = gateway.pinned_combined_hashes.get(t_key) != t_item.get(
                            "combinedSha256"
                        )
                        if desc_drift or schema_drift:
                            raise SSRAError(
                                McpErrorCode.NOT_AUTHORIZED,
                                f"Gateway detected tool hash drift on tools/list for '{t_key}'",
                                status_code=403,
                            )
                    listing["tools"] = [
                        item
                        for item in listing["tools"]
                        if may_use(
                            f"{mcp_name}.{item['name']}", srv.tools[item["name"]].tier, level
                        )
                    ]
                    ttl_ms = int(listing.get("_meta", {}).get("ttlMs", srv.ttl_ms))
                    digest = hashlib.sha256(
                        json.dumps(listing, sort_keys=True).encode("utf-8")
                    ).hexdigest()[:16]
                    etag = f'W/"{digest}"'
                    cached = (now_ms + ttl_ms, etag, listing)
                    tools_list_cache[mcp_name, level] = cached

                _, etag, listing_payload = cached
                ttl_sec = max(1, int(srv.ttl_ms // 1000))
                cache_headers = {
                    "ETag": etag,
                    "Cache-Control": f"private, max-age={ttl_sec}",
                }
                if if_none_match and if_none_match.strip() == etag:
                    return Response(status_code=304, headers=cache_headers)
                return JSONResponse(
                    status_code=200,
                    content=listing_payload,
                    headers=cache_headers,
                )

            params = mcp_request.params
            if mcp_method != "tools/call":
                raise SSRAError(
                    McpErrorCode.VALIDATION_FAILED,
                    f"Unsupported MCP method '{mcp_method}' at agentgateway, because no skill uses it",
                    status_code=400,
                )

            tool_name = str(params.get("name", ""))
            arguments = _json_object(params, "arguments")
            tool_def = srv.tools.get(tool_name)
            if (
                tool_def is not None
                and verified_raw_tok is not None
                and verified_claims is not None
            ):
                await asyncio.to_thread(
                    gateway.token_service.verify_exchanged_token,
                    verified_raw_tok,
                    expected_audience=srv.audience,
                    required_tier=tool_def.tier,
                    expected_resource=f"https://mcp.ssra.gov.ss/servers/{srv.audience}",
                    expected_dpop_jkt=verified_claims.cnf_jkt,
                )
            if tool_def is not None:
                is_approved = await asyncio.to_thread(
                    gateway.is_confirmed, tool_name, arguments, conversation_id
                )
                await asyncio.to_thread(
                    step_gate.admit,
                    meta.get(STEP_GRANT_META_KEY),
                    tool=f"{mcp_name}.{tool_name}",
                    tier=tool_def.tier,
                    is_read=not changes_something(tool_def),
                    arguments=arguments,
                    auth_level=resolved_auth_level,
                    subject_ref=resolved_subject_ref,
                    conversation_id=conversation_id,
                    is_approved=is_approved,
                )

            artifact = await asyncio.to_thread(
                gateway.invoke_tool,
                server_name=mcp_name,
                tool_name=tool_name,
                arguments=arguments,
                auth_level=resolved_auth_level,
                subject_ref=resolved_subject_ref,
                step_up_verified_at=step_up_verified_at,
                conversation_id=conversation_id,
                traceparent=traceparent,
                budget=None
                if time_left_ms is None
                else TurnBudget(deadline_monotonic=arrived + time_left_ms / 1000),
            )
            return JSONResponse(
                status_code=200,
                content=artifact.model_dump(mode="json"),
            )
        except SSRAError as err:
            err_headers: dict[str, str] = {}
            if err.status_code in (401, 403) and mcp_name:
                aud = f"mcp-{mcp_name}"
                res_meta_url = (
                    f"https://mcp.ssra.gov.ss/.well-known/oauth-protected-resource/servers/{aud}"
                )
                target_tier = (
                    RiskTier.T3 if err.code == McpErrorCode.STEP_UP_REQUIRED else RiskTier.T1
                )
                req_scope = compute_least_privilege_mcp_scope(aud, target_tier)
                oauth_err = (
                    "insufficient_scope"
                    if err.code == McpErrorCode.STEP_UP_REQUIRED
                    else err.code.value.lower()
                )
                err_headers["WWW-Authenticate"] = (
                    f'Bearer realm="{aud}", '
                    f'resource="https://mcp.ssra.gov.ss/servers/{aud}", '
                    f'resource_metadata="{res_meta_url}", '
                    f'scope="{req_scope}", '
                    f'error="{oauth_err}"'
                )
            err_payload: dict[str, Any] = {"code": err.code.value, "message": err.message}
            if err.status_code in (429, 503):
                err_headers["Retry-After"] = "30"
                err_payload["retryable"] = True
                err_payload["retry_after_seconds"] = 30
            if isinstance(err, OverTotalError):
                # Who comes back after 30 seconds is refused again.
                err_headers["Retry-After"] = str(WAIT_SECONDS)
                err_payload |= {"over_total": True, "retry_after_seconds": WAIT_SECONDS}
            return JSONResponse(
                status_code=err.status_code,
                content={"error": err_payload},
                headers=err_headers,
            )

    @app.post("/v1/chat/completions")
    async def route_llm_chat(
        request: Request,
        risk_tier: str | None = Header(default=None, alias=RISK_TIER_HEADER),
        authorization: str | None = Header(default=None, alias="Authorization"),
        conversation: str | None = Header(default=None, alias=CONVERSATION_HEADER),
    ) -> JSONResponse:
        """Forward a governed, sanitized chat completion to the sovereign text model (ADR-0032)."""
        if not _is_internal_gateway_authorized(authorization):
            return _llm_error(
                401,
                McpErrorCode.NOT_AUTHORIZED,
                "Valid Bearer SSRA_GATEWAY_INTERNAL_TOKEN required for /v1/chat/completions",
            )
        upstream = (os.environ.get("SSRA_LLM_UPSTREAM_URL") or "").strip()
        parsed = urlparse(upstream)
        if not upstream or parsed.scheme not in {"http", "https"}:
            return _llm_error(503, McpErrorCode.UPSTREAM_UNAVAILABLE, "LLM route is not configured")
        if not is_allowed_sovereign_host(parsed.hostname):
            return _llm_error(
                403,
                McpErrorCode.NOT_AUTHORIZED,
                "LLM upstream must be a sovereign (local/private) endpoint",
            )
        try:
            tier = parse_risk_tier(risk_tier)
            body = await read_bounded_mcp_json_body(request)
            forwarded = sanitize_chat_egress_request(
                body,
                forced_model=(os.environ.get("SSRA_LLM_MODEL") or "").strip() or None,
                max_tokens_cap=_env_int("SSRA_LLM_MAX_TOKENS_CAP", DEFAULT_MAX_TOKENS_CAP),
            )
        except SSRAError as exc:
            return _llm_error(exc.status_code, exc.code, exc.message)
        if await _is_model_stopped(str(forwarded["model"])):
            return _llm_error(503, McpErrorCode.UPSTREAM_UNAVAILABLE, "The model is stopped")
        started = time.monotonic()
        upstream_headers: dict[str, str] = {}
        if request.headers.get("traceparent"):
            upstream_headers["traceparent"] = request.headers["traceparent"]
        try:
            upstream_api_key = _read_env_or_file(
                "SSRA_LLM_UPSTREAM_API_KEY",
                "SSRA_LLM_UPSTREAM_API_KEY_FILE",
                strip_comments=True,
            )
        except RuntimeError:
            return _llm_error(
                503,
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                "LLM upstream API key file is unavailable",
            )
        if upstream_api_key:
            upstream_headers["Authorization"] = f"Bearer {upstream_api_key}"
        most_read = _most_tokens_read(forwarded["messages"])
        most_written = int(forwarded["max_tokens"])
        is_named = conversation is not None and _CONVERSATION_REF_RE.fullmatch(conversation)
        try:
            prices = TokenPrices.from_env()
            reserved = await asyncio.to_thread(
                spending.reserve,
                prices.cost(most_read, most_written),
                conversation=conversation if is_named and conversation else "unnamed",
                tokens=most_read + most_written,
            )
        except SSRAError as exc:
            return _llm_error(exc.status_code, exc.code, exc.message)
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(
                    _env_float("SSRA_LLM_UPSTREAM_TIMEOUT_SECONDS", 10.0), connect=5.0
                ),
                trust_env=False,
                transport=llm_transport,
            ) as client:
                resp = await client.post(
                    upstream.rstrip("/") + "/chat/completions",
                    json=forwarded,
                    headers=upstream_headers or None,
                )
            payload = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            _logger.warning(
                "llm_upstream_error tier=%s error=%s",
                tier.value,
                VllmServingGuard.sanitize_upstream_error(type(exc).__name__),
            )
            if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout)):
                await asyncio.to_thread(spending.settle, reserved, usd=0.0)  # Nothing was sent.
            return _llm_error(502, McpErrorCode.UPSTREAM_UNAVAILABLE, "LLM upstream unavailable")
        latency_ms = int((time.monotonic() - started) * 1000)
        if resp.status_code != 200 or not isinstance(payload, dict):
            _logger.warning("llm_upstream_status tier=%s status=%d", tier.value, resp.status_code)
            return _llm_error(
                502, McpErrorCode.UPSTREAM_UNAVAILABLE, "LLM upstream returned an error"
            )
        if (stated := _stated_usage(payload)) is not None:
            await asyncio.to_thread(
                spending.settle, reserved, usd=prices.cost(*stated), tokens=sum(stated)
            )
        _logger.info("llm_route_ok tier=%s latency_ms=%d", tier.value, latency_ms)
        return JSONResponse(status_code=200, content=payload)

    @app.post("/a2a/v1")
    async def a2a_boundary_stub() -> JSONResponse:
        """Reject A2A v1.0 requests while the interoperability boundary is disabled in MVP (ADR-014)."""
        return JSONResponse(
            status_code=403,
            content={
                "error": {
                    "code": McpErrorCode.NOT_AUTHORIZED.value,
                    "message": "A2A v1.0 boundary is reserved and disabled in MVP (ADR-014).",
                }
            },
        )

    return app


gateway_app = create_agentgateway_app()
