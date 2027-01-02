"""Governed MCP 2026-07-28 client routing all calls through agentgateway (Section 5, 6.1, 8).

Enforces:
- Stateless MCP 2026-07-28 headers (`Mcp-Method`, `Mcp-Name`, `traceparent`)
- RFC 8693 OAuth 2.1 subject token exchange for T1-T3 tools
- Tool description SHA-256 hash pinning to block description drift / rug-pull attacks
- Typed `ToolArtifact` storage
"""

from __future__ import annotations

import copy
import functools
import json
import os
import time
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
import yaml
from ssra_core import (
    AuthLevel,
    McpErrorCode,
    RiskTier,
    SSRAError,
    UpstreamCircuitBreaker,
    ensure_w3c_traceparent,
    execute_with_idempotent_retry,
    get_active_traceparent,
    new_id,
)
from ssra_core.deployment import is_reference_mode
from ssra_mcp import (
    MCP_PROTOCOL_VERSION,
    RegisteredTool,
    StatelessMcpServer,
    validate_mcp_transport_headers,
)
from ssra_mcp_appointments import create_appointments_mcp_server
from ssra_mcp_cases import create_cases_mcp_server
from ssra_mcp_customs import create_customs_mcp_server
from ssra_mcp_knowledge import create_knowledge_mcp_server
from ssra_mcp_ledger import create_ledger_mcp_server
from ssra_mcp_notifications import create_notifications_mcp_server
from ssra_mcp_official_channels import create_official_channels_mcp_server
from ssra_mcp_payments_info import create_payments_info_mcp_server
from ssra_mcp_tax_facts import create_tax_facts_mcp_server
from ssra_mcp_taxpayer import create_taxpayer_mcp_server
from ssra_mcp_tcc import create_tcc_mcp_server
from ssra_security import (
    STEP_GRANT_META_KEY,
    ConfirmationTokenManager,
    PlannedCall,
    SharedState,
    StopSwitches,
    TokenExchangeService,
    ValkeySecurityReplayStore,
    compute_least_privilege_mcp_scope,
    identity_tokens_required,
)

from ssra_runtime.caller_watch import CallerWatch, Signal, too_many_refusals
from ssra_runtime.guardrails.injection import check_prompt_injection
from ssra_runtime.plan import OverTotalError
from ssra_runtime.schemas import ToolArtifact, TurnBudget
from ssra_runtime.skill_policy import SKILL_POLICY, no_skill_uses
from ssra_runtime.tools.gateway_link import (
    IDENTITY_TOKEN_HEADER,
    TIME_LEFT_HEADER,
    client_tls,
    service_authorization,
    step_grants,
)

_RISK_TIERS_FILE = Path(__file__).resolve().parents[5] / "ai" / "policies" / "risk-tiers.yaml"
_TOOL_LOCK_FILE = (
    Path(__file__).resolve().parents[5] / "infra" / "gateway" / "mcp-tool-hashes.lock.json"
)
MAX_TOOL_LIST_ITEMS: int = 25

# The proof of who the running turn acts for. It stays out of the graph's state, which is stored.
_identity_token: ContextVar[str | None] = ContextVar("ssra_identity_token", default=None)


@contextmanager
def acting_with(identity_token: str | None) -> Generator[None]:
    """Send this identity token with the tool calls that are made inside the block."""
    before = _identity_token.set(identity_token)
    try:
        yield
    finally:
        _identity_token.reset(before)


def bound_overlong_tool_output(raw_sc: dict[str, Any]) -> dict[str, Any]:
    """Bound overlong list collections in MCP tool outputs (Toolathlon Section 5.2 context governor)."""
    bounded: dict[str, Any] = {}
    truncated = False
    for k, v in raw_sc.items():
        if isinstance(v, list) and k != "numeric_claims" and len(v) > MAX_TOOL_LIST_ITEMS:
            bounded[k] = v[:MAX_TOOL_LIST_ITEMS]
            truncated = True
        else:
            bounded[k] = v
    if truncated:
        bounded["_truncated_items"] = True
    return bounded


@functools.lru_cache(maxsize=1)
def _load_canonical_tool_tiers() -> dict[str, str]:
    raw = yaml.safe_load(_RISK_TIERS_FILE.read_text(encoding="utf-8"))
    return {str(k): str(v) for k, v in raw.get("tool_tiers", {}).items()}


def load_mcp_tool_hash_lock(lock_path: Path = _TOOL_LOCK_FILE) -> dict[str, dict[str, Any]]:
    """Load the OWASP MCP02/03/09 tool-hash supply-chain lockfile or fail closed (403)."""
    if not lock_path.is_file():
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            f"Missing MCP tool-hash lockfile '{lock_path}' (OWASP MCP02/03/09)",
            status_code=403,
        )
    try:
        raw = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            f"Malformed MCP tool-hash lockfile '{lock_path}' (OWASP MCP02/03/09)",
            status_code=403,
        ) from exc
    tools_raw = raw.get("tools") if isinstance(raw, dict) else None
    if not isinstance(tools_raw, dict) or not tools_raw:
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            f"Invalid MCP tool-hash lockfile schema at '{lock_path}'",
            status_code=403,
        )
    return {str(k): v for k, v in tools_raw.items() if isinstance(v, dict)}


_LOOKUP_REFUSALS = (McpErrorCode.NOT_FOUND, McpErrorCode.NOT_AUTHORIZED)


def changes_something(tool: RegisteredTool) -> bool:
    return (
        not tool.annotations.readOnlyHint
        or tool.annotations.destructiveHint
        or tool.tier in (RiskTier.T2, RiskTier.T3)
    )


class GovernedMcpGatewayClient:
    """Routes runtime tool calls through agentgateway policy, token exchange, circuit breakers, and hash-pin checks."""

    def __init__(
        self,
        *,
        token_service: TokenExchangeService | None = None,
        confirmation_manager: ConfirmationTokenManager | None = None,
        replay_store: SharedState | None = None,
        allow_open_world: bool = False,
        stop_switches: StopSwitches | None = None,
        tool_lock_path: Path | None = None,
        gateway_base_url: str | None = None,
        http_transport: httpx.BaseTransport | None = None,
        http_timeout_seconds: float = 10.0,
        allow_env_http_transport: bool = True,
    ) -> None:
        effective_store = (
            replay_store if replay_store is not None else ValkeySecurityReplayStore.from_env()
        )
        self.confirmation_manager = confirmation_manager or ConfirmationTokenManager(
            replay_store=effective_store
        )
        self.allow_open_world = allow_open_world
        self.stop_switches = stop_switches or StopSwitches()
        self.watch = CallerWatch(effective_store)
        self._canonical_tool_tiers = _load_canonical_tool_tiers()
        resolved_gw_url = (gateway_base_url or "").strip().rstrip("/")
        env_http_requested = (
            allow_env_http_transport
            and not resolved_gw_url
            and os.getenv("SSRA_MCP_TRANSPORT", "").strip().lower() == "http"
        )
        if env_http_requested:
            resolved_gw_url = os.getenv("SSRA_AGENTGATEWAY_URL", "").strip().rstrip("/")
            if not resolved_gw_url and http_transport is None:
                raise SSRAError(
                    McpErrorCode.UPSTREAM_UNAVAILABLE,
                    "SSRA_MCP_TRANSPORT=http requires SSRA_AGENTGATEWAY_URL to be configured",
                    status_code=503,
                )
        if (
            allow_env_http_transport
            and not is_reference_mode()
            and not resolved_gw_url.startswith("https://")
        ):
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                "Outside reference mode every tool call goes through the gateway: set "
                "SSRA_MCP_TRANSPORT=http and an https SSRA_AGENTGATEWAY_URL",
                status_code=503,
            )
        if resolved_gw_url:
            parsed = urlparse(resolved_gw_url)
            host = (parsed.hostname or "").lower()
            is_loopback = host in ("127.0.0.1", "localhost")
            if (
                parsed.scheme not in ("http", "https")
                or (parsed.scheme == "http" and not is_loopback)
                or not host
                or parsed.username is not None
                or parsed.password is not None
            ):
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    f"MCP HTTP gateway URL '{resolved_gw_url}' blocked by transport security guard",
                    status_code=403,
                )
            validate_mcp_transport_headers(parsed.netloc, None)
        self._gateway_base_url = resolved_gw_url or None
        self._tls = client_tls() if resolved_gw_url.startswith("https://") else None
        self._http_timeout_seconds = max(0.5, float(http_timeout_seconds))
        self._http_client: httpx.Client | None = (
            httpx.Client(
                verify=self._tls.context if self._tls else True,
                base_url=self._gateway_base_url or "http://127.0.0.1:8090",
                transport=http_transport,
                trust_env=False,
            )
            if (self._gateway_base_url is not None or http_transport is not None)
            else None
        )
        # The gateway then checks the identity token and mints the tool token. This process cannot.
        self._gateway_mints_tokens = self._http_client is not None and identity_tokens_required()
        self._token_service = (
            None
            if self._gateway_mints_tokens
            else token_service or TokenExchangeService(replay_store=effective_store)
        )
        self._servers: dict[str, StatelessMcpServer] = {
            "knowledge": create_knowledge_mcp_server(),
            "tax-facts": create_tax_facts_mcp_server(),
            "official-channels": create_official_channels_mcp_server(),
            "taxpayer": create_taxpayer_mcp_server(),
            "ledger": create_ledger_mcp_server(),
            "payments-info": create_payments_info_mcp_server(),
            "tcc": create_tcc_mcp_server(),
            "customs": create_customs_mcp_server(),
            "cases": create_cases_mcp_server(),
            "appointments": create_appointments_mcp_server(),
            "notifications": create_notifications_mcp_server(),
        }
        self._circuit_breakers: dict[str, UpstreamCircuitBreaker] = {
            srv_name: UpstreamCircuitBreaker(
                upstream_name=f"mcp-{srv_name}",
                failure_threshold=3,
                recovery_timeout_seconds=30,
                max_half_open_probes=1,
            )
            for srv_name in self._servers
        }
        # Share the same token and confirmation manager across governed servers
        for srv in self._servers.values():
            if self._token_service is not None:
                srv.token_service = self._token_service
            srv.confirmation_manager = self.confirmation_manager

        # Pin tool description & combined schema SHA-256 hashes & scan for MCP03:2025 tool poisoning, shadowing, and tier drift at startup
        self._pinned_description_hashes: dict[str, str] = {}
        self._pinned_combined_hashes: dict[str, str] = {}
        self.verify_no_cross_server_tool_shadowing()
        for srv_name, srv in self._servers.items():
            for tool_name, tool in srv.tools.items():
                tool_key = f"{srv_name}.{tool_name}"
                self.scan_tool_metadata_for_poisoning(
                    srv_name,
                    tool_name,
                    tool.description,
                    tool.input_schema,
                    tool.output_schema,
                )
                if self._canonical_tool_tiers:
                    expected_tier = self._canonical_tool_tiers.get(tool_key)
                    if expected_tier != tool.tier.value:
                        raise SSRAError(
                            McpErrorCode.NOT_AUTHORIZED,
                            f"Tool tier drift detected for '{tool_key}': server declared '{tool.tier.value}', policy requires '{expected_tier}'",
                            status_code=403,
                        )
                self._pinned_description_hashes[tool_key] = tool.description_sha256
                self._pinned_combined_hashes[tool_key] = tool.combined_sha256
        self.verify_tool_hash_lockfile(lock_path=tool_lock_path or _TOOL_LOCK_FILE)

    def verify_tool_hash_lockfile(self, *, lock_path: Path = _TOOL_LOCK_FILE) -> None:
        """Fail closed if mounted MCP servers drift from `infra/gateway/mcp-tool-hashes.lock.json`."""
        locked = load_mcp_tool_hash_lock(lock_path)
        mounted_keys = set(self._pinned_combined_hashes)
        locked_keys = set(locked)
        if mounted_keys != locked_keys:
            extra = sorted(mounted_keys - locked_keys)
            missing = sorted(locked_keys - mounted_keys)
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                f"MCP tool-hash lockfile parity failure (extra={extra}, missing={missing})",
                status_code=403,
            )
        for srv_name, srv in self._servers.items():
            for tool_name, tool in srv.tools.items():
                tool_key = f"{srv_name}.{tool_name}"
                if locked[tool_key] != tool.manifest_entry(srv_name):
                    raise SSRAError(
                        McpErrorCode.NOT_AUTHORIZED,
                        f"OWASP MCP02/03/09 tool-hash lock mismatch for '{tool_key}'",
                        status_code=403,
                    )

    def get_active_knowledge_snapshot_version(self) -> str:
        """Return the authoritative active snapshot_version from the mounted knowledge MCP server."""
        kn_server = self._servers.get("knowledge")
        adapter = kn_server.adapter if kn_server is not None else None
        snap = getattr(adapter, "snapshot_version", None) if adapter is not None else None
        if isinstance(snap, str) and snap.strip():
            return snap.strip()
        return ""

    def verify_no_cross_server_tool_shadowing(self) -> None:
        """Prevent duplicate tool names or cross-server tool shadowing across the 11 MCP servers (CVE-2026-30856 / MCP03)."""
        seen_tools: dict[str, str] = {}
        for srv_name, srv in self._servers.items():
            for tool_name in srv.tools:
                if tool_name in seen_tools:
                    raise SSRAError(
                        McpErrorCode.NOT_AUTHORIZED,
                        f"Cross-server tool name collision/shadowing detected: '{tool_name}' on both '{seen_tools[tool_name]}' and '{srv_name}' (CVE-2026-30856)",
                        status_code=403,
                    )
                seen_tools[tool_name] = srv_name

    @staticmethod
    def scan_tool_metadata_for_poisoning(
        srv_name: str,
        tool_name: str,
        description: str,
        input_schema: dict[str, Any],
        output_schema: dict[str, Any] | None = None,
    ) -> None:
        """Scan MCP tool descriptions and JSON schemas for embedded prompt injection (CSA July 2026 MCP03:2025)."""
        desc_scan = check_prompt_injection(description)
        in_scan = check_prompt_injection(
            json.dumps(input_schema, sort_keys=True, ensure_ascii=False)
        )
        out_scan = (
            check_prompt_injection(json.dumps(output_schema, sort_keys=True, ensure_ascii=False))
            if output_schema is not None
            else None
        )
        if desc_scan.is_blocked or in_scan.is_blocked or (out_scan and out_scan.is_blocked):
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                f"MCP03 tool metadata poisoning detected in '{srv_name}.{tool_name}'",
                status_code=403,
            )

    @property
    def token_service(self) -> TokenExchangeService:
        """Return the service that mints and checks tool tokens, if this process has one."""
        if self._token_service is None:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED, "Only the gateway mints tool tokens", status_code=403
            )
        return self._token_service

    @property
    def servers(self) -> dict[str, StatelessMcpServer]:
        return dict(self._servers)

    @property
    def circuit_breakers(self) -> dict[str, UpstreamCircuitBreaker]:
        return dict(self._circuit_breakers)

    @property
    def pinned_description_hashes(self) -> dict[str, str]:
        return dict(self._pinned_description_hashes)

    @property
    def pinned_combined_hashes(self) -> dict[str, str]:
        return dict(self._pinned_combined_hashes)

    def override_pinned_hash_for_testing(self, tool_key: str, new_hash: str) -> None:
        self._pinned_description_hashes[tool_key] = new_hash

    def override_pinned_combined_hash_for_testing(self, tool_key: str, new_hash: str) -> None:
        self._pinned_combined_hashes[tool_key] = new_hash

    @property
    def gateway_base_url(self) -> str | None:
        return self._gateway_base_url

    def close(self) -> None:
        if self._http_client is not None:
            self._http_client.close()

    def _invoke_over_http(
        self,
        *,
        http_client: httpx.Client,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
        credentials: dict[str, str],
        traceparent: str,
        ends: float | None,
        is_read: bool,
        grant: str | None,
    ) -> dict[str, Any]:
        headers: dict[str, str] = {
            "Mcp-Method": "tools/call",
            "Mcp-Name": server_name,
            "MCP-Protocol-Version": MCP_PROTOCOL_VERSION,
            "traceparent": traceparent,
            **credentials,
        }
        timeout = self._http_timeout_seconds
        if ends is not None:
            left = max(0.0, ends - time.monotonic())
            headers[TIME_LEFT_HEADER] = str(int(left * 1000))
            if is_read:  # Nobody would know whether a write that is given up was carried out.
                timeout = min(timeout, max(0.001, left))
        meta = {
            "io.modelcontextprotocol/protocolVersion": MCP_PROTOCOL_VERSION,
            "traceparent": traceparent,
        }
        if grant is not None:
            meta[STEP_GRANT_META_KEY] = grant
        payload: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": new_id("rpc"),
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": arguments},
            "_meta": meta,
        }
        if self._tls is not None:
            self._tls.renew()
        try:
            resp = http_client.post("/mcp", json=payload, headers=headers, timeout=timeout)
        except httpx.HTTPError as exc:
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                f"MCP HTTP transport error for '{server_name}.{tool_name}': {type(exc).__name__}",
                status_code=503,
            ) from exc

        parsed_json: Any = None
        json_ok = False
        try:
            parsed_json = resp.json()
            json_ok = True
        except ValueError:
            parsed_json = None

        if resp.status_code != 200:
            err_obj = parsed_json.get("error", {}) if isinstance(parsed_json, dict) else {}
            if not isinstance(err_obj, dict):
                err_obj = {}
            err_msg = str(err_obj.get("message") or f"MCP HTTP gateway error {resp.status_code}")
            if err_obj.get("over_total") is True:
                raise OverTotalError
            if resp.status_code == 429:
                retry_after = resp.headers.get("Retry-After")
                suffix = f" (Retry-After={retry_after}s)" if retry_after else ""
                raise SSRAError(McpErrorCode.RATE_LIMITED, f"{err_msg}{suffix}", status_code=429)
            if resp.status_code in (401, 403):
                raw_code = str(err_obj.get("code") or "")
                code = (
                    McpErrorCode.STEP_UP_REQUIRED
                    if raw_code == McpErrorCode.STEP_UP_REQUIRED.value
                    else McpErrorCode.NOT_AUTHORIZED
                )
                raise SSRAError(code, err_msg, status_code=resp.status_code)
            if resp.status_code in (400, 409, 422):
                raise SSRAError(
                    McpErrorCode.VALIDATION_FAILED, err_msg, status_code=resp.status_code
                )
            if resp.status_code == 404:
                raise SSRAError(McpErrorCode.NOT_FOUND, err_msg, status_code=404)
            raise SSRAError(McpErrorCode.UPSTREAM_UNAVAILABLE, err_msg, status_code=503)

        if not json_ok or not isinstance(parsed_json, dict):
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                f"MCP HTTP gateway returned malformed JSON for '{server_name}.{tool_name}'",
                status_code=503,
            )
        raw_sc = parsed_json.get("structuredContent", parsed_json.get("structured_content"))
        raw_prov = parsed_json.get("provenance", {})
        if not isinstance(raw_sc, dict) or not isinstance(raw_prov, dict):
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                f"MCP HTTP gateway returned invalid artifact schema for '{server_name}.{tool_name}'",
                status_code=503,
            )
        return {
            "structuredContent": raw_sc,
            "provenance": raw_prov,
            "data_classification": parsed_json.get("data_classification", "PUBLIC"),
        }

    def is_confirmed(
        self, tool_name: str, arguments: dict[str, Any], conversation_id: str | None
    ) -> bool:
        """Tell whether the call names a confirmation of this tool from this conversation.

        The server of the tool checks the rest: the arguments, the time, and that it is used once.
        """
        token = arguments.get("confirmation_token")
        record = self.confirmation_manager.get_record(token) if isinstance(token, str) else None
        return record is not None and (record.tool_name, record.conversation_id) == (
            tool_name,
            conversation_id,
        )

    def invoke_tool(
        self,
        *,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any],
        auth_level: AuthLevel = AuthLevel.ANONYMOUS,
        subject_ref: str | None = None,
        step_up_verified_at: datetime | None = None,
        conversation_id: str | None = None,
        traceparent: str | None = None,
        budget: TurnBudget | None = None,
        call: PlannedCall | None = None,
    ) -> ToolArtifact:
        """Invoke an MCP tool through agentgateway policy, token exchange, and circuit-breaker guards.

        `conversation_id` limits a confirmation to its own conversation. `call` names the step of the
        plan, and a gateway in another process gets it as a signed grant (ADR-062).
        """
        if budget is not None:
            if budget.tool_calls_used >= budget.max_tool_calls:
                raise SSRAError(
                    McpErrorCode.RATE_LIMITED,
                    f"Turn tool-call budget ({budget.max_tool_calls}) exceeded (ASI08/ASI10 guard)",
                    status_code=429,
                )
            budget.refuse_if_late(f"{server_name}.{tool_name}")
            budget.tool_calls_used += 1
        srv = self._servers.get(server_name)
        if srv is None:
            raise SSRAError(
                McpErrorCode.NOT_FOUND,
                f"Unknown MCP server '{server_name}' at agentgateway",
                status_code=404,
            )
        tool = srv.tools.get(tool_name)
        if tool is None:
            raise SSRAError(
                McpErrorCode.NOT_FOUND,
                f"Unknown MCP tool '{server_name}.{tool_name}'",
                status_code=404,
            )

        tool_key = f"{server_name}.{tool_name}"
        if not SKILL_POLICY.is_open(tool_key):
            # Also where the tools run inside the runtime, with no gateway before them (ADR-067).
            raise no_skill_uses(tool_key)
        if self.stop_switches.current().stops_tool(server_name, tool_name, tool.tier):
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                f"MCP tool '{tool_key}' is stopped",
                status_code=503,
            )

        is_personal = tool.tier != RiskTier.T0 and subject_ref is not None
        if is_personal and self.watch.is_limited(
            subject_ref=subject_ref, conversation_id=conversation_id
        ):
            raise too_many_refusals()

        # Verify tool description & schema hashes have not drifted (Section 8.3 & OWASP MCP02/03/09)
        expected_hash = self._pinned_description_hashes.get(tool_key)
        expected_combined = self._pinned_combined_hashes.get(tool_key)
        if expected_hash != tool.description_sha256 or expected_combined != tool.combined_sha256:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                f"Tool description or schema hash drift detected for '{tool_key}'",
                status_code=403,
            )

        # Enforce tool annotations at the gateway (Section 8.3)
        if tool.annotations.openWorldHint and not self.allow_open_world:
            raise SSRAError(
                McpErrorCode.NOT_AUTHORIZED,
                f"Gateway blocked openWorldHint=True tool '{tool_key}' under sovereign egress policy",
                status_code=403,
            )
        is_state_changing = changes_something(tool)
        if is_state_changing:
            if not arguments.get("confirmation_token") or not arguments.get("idempotency_key"):
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    f"Gateway annotation policy: state-changing tool '{tool_key}' requires confirmation_token and idempotency_key",
                    status_code=403,
                )

        # Perform OAuth 2.1 RFC 8693 token exchange with progressive least-privilege scope for T1-T3 tools
        credentials: dict[str, str] = {}
        needs_identity = tool.tier in (RiskTier.T1, RiskTier.T2, RiskTier.T3)
        if self._gateway_mints_tokens:
            credentials = service_authorization()
            identity_token = _identity_token.get()
            if needs_identity and identity_token is not None:
                credentials[IDENTITY_TOKEN_HEADER] = identity_token
        elif needs_identity:
            least_priv_scope = compute_least_privilege_mcp_scope(srv.audience, tool.tier)
            exchanged = self.token_service.mint_exchanged_token(
                audience=srv.audience,
                auth_level=auth_level,
                subject_ref=subject_ref,
                step_up_verified_at=step_up_verified_at,
                conversation_id=conversation_id,
                scope=least_priv_scope,
            )
            credentials = {
                "Authorization": f"Bearer {exchanged}",
                "X-SSRA-Auth-Level": auth_level.value,
            }
            if subject_ref is not None:
                credentials["X-SSRA-Subject-Ref"] = subject_ref

        grants = step_grants() if call is not None and self._http_client is not None else None
        grant = (
            grants.sign(
                call,
                tool=tool_key,
                tier=tool.tier,
                arguments=arguments,
                subject_ref=subject_ref,
            )
            if grants is not None and call is not None
            else None
        )

        resolved_tp = ensure_w3c_traceparent(traceparent or get_active_traceparent())
        cb = self._circuit_breakers[server_name]
        is_retryable_read = bool(tool.annotations.readOnlyHint and tool.annotations.idempotentHint)

        # Toolathlon & arXiv:2610.10062: Turn-scoped repetition loop detector & read memoization
        fingerprint = f"{tool_key}:{subject_ref or 'anon'}:{json.dumps(arguments, sort_keys=True, separators=(',', ':'), default=str)}"
        if budget is not None:
            prev_calls = budget.tool_call_counts.get(fingerprint, 0)
            if is_state_changing and prev_calls >= 1:
                raise SSRAError(
                    McpErrorCode.RATE_LIMITED,
                    f"Duplicate state-changing tool call '{tool_key}' blocked within turn (TOOL_LOOP_DETECTED)",
                    status_code=429,
                )
            if prev_calls >= budget.max_identical_tool_calls:
                raise SSRAError(
                    McpErrorCode.RATE_LIMITED,
                    f"Repetitive tool call loop detected for '{tool_key}' (> {budget.max_identical_tool_calls} identical calls; TOOL_LOOP_DETECTED)",
                    status_code=429,
                )
            budget.tool_call_counts[fingerprint] = prev_calls + 1
            can_memoize = (
                is_retryable_read
                and prev_calls == 1
                and fingerprint in budget.memoized_read_artifacts
            )
            if can_memoize:
                return ToolArtifact.model_validate(
                    copy.deepcopy(budget.memoized_read_artifacts[fingerprint])
                )

        def _call_once() -> dict[str, Any]:
            """Execute a single governed MCP tool call under circuit-breaker protection."""
            if budget is not None:
                budget.refuse_if_late(tool_key)
            is_probe = cb.acquire_call_permission()
            try:
                http_client = self._http_client
                if http_client is not None:
                    res = self._invoke_over_http(
                        http_client=http_client,
                        server_name=server_name,
                        tool_name=tool_name,
                        arguments=arguments,
                        credentials=credentials,
                        traceparent=resolved_tp,
                        ends=budget.ends_monotonic if budget is not None else None,
                        is_read=not is_state_changing,
                        grant=grant,
                    )
                else:
                    res = srv.handle_call_tool(
                        tool_name=tool_name,
                        arguments=arguments,
                        bearer_token=credentials.get("Authorization"),
                        traceparent=resolved_tp,
                    )
                cb.record_success()
                return res
            except SSRAError as exc:
                # A read that we gave up early says nothing about the health of the server.
                is_our_limit = not is_state_changing and budget is not None and budget.is_late
                if (
                    exc.code == McpErrorCode.UPSTREAM_UNAVAILABLE
                    and "disabled until SSRA confirms" not in exc.message
                    and not is_our_limit
                ):
                    cb.record_failure()
                elif is_probe:
                    cb.release_half_open_probe()
                raise
            except Exception:
                cb.record_failure()
                raise

        # The process that runs the tool counts the refusals, so that each one counts once.
        counts_refusals = is_personal and self._http_client is None
        note_refusal = functools.partial(
            self.watch.note,
            Signal.REFUSED_LOOKUP,
            subject_ref=subject_ref,
            conversation_id=conversation_id,
        )
        try:
            envelope, _attempts = execute_with_idempotent_retry(
                _call_once,
                is_idempotent=is_retryable_read,
                # The gateway in another process tries a read again, so nobody does it here as well.
                max_attempts=1 if self._http_client is not None else 2,
                should_retry=lambda exc: (
                    # Without time left, the first error says what happened: the source was asked.
                    not (budget is not None and budget.is_late)
                    and (
                        not isinstance(exc, SSRAError)
                        or exc.code == McpErrorCode.UPSTREAM_UNAVAILABLE
                    )
                ),
            )
        except SSRAError as exc:
            if counts_refusals and exc.code in _LOOKUP_REFUSALS:
                note_refusal()
            raise
        if (
            counts_refusals
            and McpErrorCode.NOT_FOUND.value in envelope["structuredContent"].values()
        ):
            note_refusal()
        artifact = ToolArtifact(
            id=new_id("art"),
            server=server_name,
            tool=tool_name,
            tier=tool.tier,
            structured_content=bound_overlong_tool_output(dict(envelope["structuredContent"])),
            provenance=dict(envelope["provenance"]),
            data_classification=str(envelope["data_classification"]),
        )
        if budget is not None and is_retryable_read:
            budget.memoized_read_artifacts[fingerprint] = copy.deepcopy(
                artifact.model_dump(mode="json")
            )
        return artifact
