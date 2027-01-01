"""Sovereign Air-Gap & Production Safety Readiness Gate (NIST SP 800-218 SSDF PO.1.1, OWASP LLM03, ASI10).

Enforces:
1. Sovereign Mode (`SSRA_SOVEREIGN_MODE=true` / `SOVEREIGN_MODE=true`):
   - Zero commercial cloud LLM API keys (`OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `GEMINI_API_KEY`, etc.) in environment (logs variable names only, never secret values).
   - `HF_HUB_OFFLINE=1` active for local HuggingFace weight loading.
   - All configured inference/vector endpoints (`SSRA_VLLM_SUNFLOWER_URL`, `SSRA_VLLM_REASONER_URL`, `SSRA_ORPHEUS_TTS_URL`, `SSRA_QDRANT_URL`) resolve strictly to localhost, loopback, RFC 1918 private IPs, or single-label Docker Compose service names.
2. Production Safety Gate (any `SSRA_RUNTIME_MODE` but `reference`, or a non-development `SSRA_ENV` / `APP_ENV`):
   - Rejects default development HMAC secrets (`ssra-dev-hmac-key`, `dev-insecure-change-me`).
   - Rejects `LLM_TRUST_REMOTE_CODE=true` and `STORE_RAW_PROMPTS=true`.
   - Rejects a missing `SSRA_AUDIT_LOG_PATH`, which would keep the audit ledger in memory only.
   - Rejects a missing `SSRA_VALKEY_URL`, which would let each process accept a confirmation once.
   - Rejects an agent-runtime that would run tools in its own process or reach the gateway without TLS.
   - Rejects world-writable (`S_IWOTH`) audit/flag storage directories.
   - Rejects persisted feature-flag overrides that disable protected security controls (`PROTECTED_SECURITY_FLAGS`).
"""

from __future__ import annotations

import ipaddress
import os
import re
import stat
from collections.abc import Mapping
from typing import Literal
from urllib.parse import urlparse

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.serialization import load_pem_private_key
from ssra_core import McpErrorCode, SSRAError
from ssra_core.deployment import RuntimeMode

# The two services that check their settings here before they start.
type GovernedService = Literal["agentgateway", "agent-runtime"]

COMMERCIAL_CLOUD_KEY_ENV_VARS: tuple[str, ...] = (
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GROQ_API_KEY",
    "OPENROUTER_API_KEY",
    "AZURE_OPENAI_API_KEY",
    "HF_TOKEN",
    "HUGGING_FACE_HUB_TOKEN",
    "ELEVENLABS_API_KEY",
    "DEEPGRAM_API_KEY",
    "TWILIO_AUTH_TOKEN",
    "AWS_SECRET_ACCESS_KEY",
    "GOOGLE_APPLICATION_CREDENTIALS",
    "CF_AIG_TOKEN",
    "TYPESAFE_API_KEY",
    "CLOUDFLARE_API_TOKEN",
)

SOVEREIGN_ENDPOINT_ENV_VARS: tuple[str, ...] = (
    "SSRA_VLLM_SUNFLOWER_URL",
    "SSRA_VLLM_REASONER_URL",
    "SSRA_ORPHEUS_TTS_URL",
    "SSRA_LOCAL_ASR_URL",
    "SSRA_LOCAL_TTS_URL",
    "SSRA_LOCAL_TTS_TIER2_URL",
    "SSRA_QDRANT_URL",
    "VLLM_BASE_URL",
    "REASONER_BASE_URL",
    "SSRA_AGENTGATEWAY_URL",
    "SSRA_LLM_GATEWAY_URL",
    "SSRA_LLM_UPSTREAM_URL",
    "SSRA_DECISION_GATEWAY_URL",
    "SSRA_DECISION_UPSTREAM_URL",
    "KEYCLOAK_URL",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
)

PROTECTED_SECURITY_FLAGS: frozenset[str] = frozenset(
    {
        "numeric_provenance",
        "opa_policy_gate",
        "pii_redaction",
        "audit_ledger",
        "auth_required",
        "voice_consent",
        "FF_NUMERIC_PROVENANCE",
        "FF_OPA_POLICY_GATE",
        "FF_PII_REDACTION",
    }
)

_INSECURE_DEFAULT_SECRETS: frozenset[str] = frozenset(
    {
        "ssra-dev-hmac-key",
        "ssra-dev-confirm-hmac-key",
        "ssra-openbao-transit-dev-key",
        "ssra-dev-webhook-key",
        "dev-insecure-change-me",
        "changeme",
    }
)
INSECURE_DEFAULT_SECRETS: frozenset[str] = _INSECURE_DEFAULT_SECRETS
DEV_RUNTIME_ENVS: frozenset[str] = frozenset({"local", "dev", "development", "test"})
MIN_PRODUCTION_SECRET_CHARS = 32


def is_non_development(env: Mapping[str, str] | None = None) -> bool:
    """Return True unless the deployment says it is a development or reference one.

    `SSRA_RUNTIME_MODE` alone is enough: a missing or unknown mode is production, so a deployment
    that forgets a variable gets the strict checks and never the public development keys.
    """
    active_env = env if env is not None else os.environ
    declared_env = (active_env.get("SSRA_ENV") or active_env.get("APP_ENV") or "").strip().lower()
    if declared_env and declared_env not in DEV_RUNTIME_ENVS:
        return True
    runtime_mode = (active_env.get("SSRA_RUNTIME_MODE") or "").strip().lower()
    return runtime_mode != RuntimeMode.REFERENCE.value


def read_secret_file(path_value: str) -> str:
    cleaned = path_value.strip()
    if not cleaned:
        return ""
    try:
        with open(cleaned, encoding="utf-8") as fh:
            return fh.read().strip()
    except (OSError, UnicodeDecodeError) as exc:
        raise RuntimeError(f"Configured secret file '{cleaned}' could not be read: {exc}") from exc


def _is_private_key_pem(pem: str) -> bool:
    try:
        load_pem_private_key(pem.encode(), password=None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        return False
    return True


def metrics_scrape_token() -> str:
    """Return the token that `/metrics` demands, or an empty string when none is configured."""
    return (
        (os.environ.get("SSRA_METRICS_TOKEN") or "").strip()
        or read_secret_file(os.environ.get("SSRA_METRICS_TOKEN_FILE") or "")
        or (os.environ.get("METRICS_TOKEN") or "").strip()
    )


def resolve_runtime_secret(
    *,
    explicit_secret: str | None = None,
    env_var: str,
    file_env_var: str,
    dev_fallback: str | None = None,
    env: Mapping[str, str] | None = None,
    force_required: bool = False,
) -> str:
    active_env = env if env is not None else os.environ
    raw = (explicit_secret or "").strip() or (active_env.get(env_var) or "").strip()
    if not raw:
        file_path = (active_env.get(file_env_var) or "").strip()
        if file_path:
            raw = read_secret_file(file_path)
    is_non_dev = is_non_development(active_env)
    if is_non_dev or force_required:
        if (
            not raw
            or raw in INSECURE_DEFAULT_SECRETS
            or (is_non_dev and len(raw) < MIN_PRODUCTION_SECRET_CHARS)
        ):
            raise RuntimeError(
                f"{env_var} (or {file_env_var}) must be a non-default secret"
                + (f" >= {MIN_PRODUCTION_SECRET_CHARS} chars" if is_non_dev else "")
            )
    if not raw:
        if dev_fallback is None:
            raise RuntimeError(f"{env_var} (or {file_env_var}) must be configured")
        raw = dev_fallback
    return raw


_COMPOSE_SERVICE_HOST_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$", re.IGNORECASE)
_RFC1918_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)


def _truthy(value: str | None) -> bool:
    return (value or "").strip().lower() in {"1", "true", "yes", "on"}


# The reference of a paper, such as "SSRA/ICT/2027/014". Words such as "no" or "pending" and the
# placeholder of a runbook are no approval.
_APPROVAL_RE = re.compile(r"(?=.*[0-9])[^\s<>][^<>\r\n]{4,198}[^\s<>]")


def is_approval_reference(text: str) -> bool:
    """Tell whether a setting names a written approval of SSRA."""
    return _APPROVAL_RE.fullmatch(text.strip()) is not None


def is_allowed_sovereign_host(
    hostname: str | None,
    *,
    allow_host_docker_internal: bool = True,
) -> bool:
    """Return True if `hostname` is localhost, loopback, RFC 1918 private IP, or a single-label Compose service."""
    if not hostname:
        return False
    host = hostname.strip().lower()
    allowed_names = (
        {"localhost", "host.docker.internal"} if allow_host_docker_internal else {"localhost"}
    )
    if host in allowed_names:
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." not in host and bool(_COMPOSE_SERVICE_HOST_RE.match(host))
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return True
    if isinstance(ip, ipaddress.IPv4Address):
        return any(ip in net for net in _RFC1918_NETWORKS)
    return ip in ipaddress.IPv6Network("fc00::/7")


def _is_world_writable(path: str) -> bool:
    """Return True when `path` exists on disk and has the world-writable `S_IWOTH` bit set."""
    try:
        return bool(os.stat(path).st_mode & stat.S_IWOTH)
    except OSError:
        return False


def _read_env_or_file(env: Mapping[str, str], env_var: str) -> str:
    val = (env.get(env_var) or "").strip()
    if val:
        return val
    file_path = (env.get(f"{env_var}_FILE") or "").strip()
    if not file_path:
        return ""
    try:
        return read_secret_file(file_path)
    except RuntimeError:
        return ""


def _tool_transport_errors(env: Mapping[str, str]) -> list[str]:
    """The runtime reaches the tools only through the gateway, with a certificate on both sides."""
    errors: list[str] = []
    if (env.get("SSRA_MCP_TRANSPORT") or "").strip().lower() != "http":
        errors.append(
            "PRODUCTION_SAFETY: SSRA_MCP_TRANSPORT must be http in production, so that every tool call goes through the gateway."
        )
    if not (env.get("SSRA_AGENTGATEWAY_URL") or "").strip().startswith("https://"):
        errors.append(
            "PRODUCTION_SAFETY: SSRA_AGENTGATEWAY_URL must be the https address of the gateway in production."
        )
    errors += [
        f"PRODUCTION_SAFETY: {name} must be the https address of the gateway in production, or empty."
        for name in ("SSRA_LLM_GATEWAY_URL", "SSRA_DECISION_GATEWAY_URL")
        if (url := (env.get(name) or "").strip()) and not url.startswith("https://")
    ]
    if not (env.get("SSRA_GATEWAY_PKI_DIR") or "").strip():
        errors.append(
            "PRODUCTION_SAFETY: SSRA_GATEWAY_PKI_DIR must name the folder with the certificate for the gateway in production."
        )
    return errors


def evaluate_sovereign_and_production_readiness(
    env: Mapping[str, str] | None = None,
    *,
    service: GovernedService = "agentgateway",
    persisted_flag_overrides: Mapping[str, bool] | None = None,
) -> list[str]:
    """Evaluate sovereign air-gap and production safety invariants, returning a list of violation descriptions.

    Only the gateway mints tool tokens, so only it needs their secret.
    """
    active_env = env if env is not None else os.environ
    errors: list[str] = []

    sovereign_mode = _truthy(active_env.get("SSRA_SOVEREIGN_MODE")) or _truthy(
        active_env.get("SOVEREIGN_MODE")
    )
    is_prod = is_non_development(active_env)
    if sovereign_mode:
        for key_var in COMMERCIAL_CLOUD_KEY_ENV_VARS:
            if (active_env.get(key_var) or "").strip():
                # Log ONLY the variable name, never the secret value
                errors.append(
                    f"SOVEREIGN_MODE: commercial API key environment variable {key_var} must not be set."
                )
        if not _truthy(active_env.get("HF_HUB_OFFLINE")):
            errors.append(
                "SOVEREIGN_MODE: HF_HUB_OFFLINE must be '1' to enforce air-gapped weight loading."
            )
        for url_var in SOVEREIGN_ENDPOINT_ENV_VARS:
            raw_url = (active_env.get(url_var) or "").strip()
            if not raw_url:
                continue
            parsed = urlparse(raw_url)
            if parsed.scheme not in {"http", "https"} or not is_allowed_sovereign_host(
                parsed.hostname,
                allow_host_docker_internal=not is_prod,
            ):
                errors.append(
                    f"SOVEREIGN_MODE: {url_var} must resolve to localhost, RFC 1918 private IP, or a local Compose service."
                )

    if is_prod:
        for sec_var in (
            "SSRA_CONFIRM_HMAC_SECRET",
            "SSRA_FLAG_HMAC_SECRET",
            "SSRA_TOKEN_EXCHANGE_SECRET",
            "SSRA_CHANNEL_WEBHOOK_SECRET",
            "SSRA_METRICS_TOKEN",
            "SSRA_GATEWAY_INTERNAL_TOKEN",
        ):
            if sec_var == "SSRA_TOKEN_EXCHANGE_SECRET" and service != "agentgateway":
                continue
            val = _read_env_or_file(active_env, sec_var)
            if (
                not val
                or val in _INSECURE_DEFAULT_SECRETS
                or len(val) < MIN_PRODUCTION_SECRET_CHARS
            ):
                errors.append(
                    f"PRODUCTION_SAFETY: {sec_var} (or {sec_var}_FILE) must be set to a strong (>= {MIN_PRODUCTION_SECRET_CHARS} char) non-default secret in production."
                )
        transit_key = _read_env_or_file(active_env, "SSRA_OPENBAO_TRANSIT_KEY")
        openbao_addr = (active_env.get("OPENBAO_ADDR") or "").strip()
        if not openbao_addr and (
            not transit_key
            or transit_key in _INSECURE_DEFAULT_SECRETS
            or len(transit_key) < MIN_PRODUCTION_SECRET_CHARS
        ):
            errors.append(
                f"PRODUCTION_SAFETY: set OPENBAO_ADDR or a strong (>= {MIN_PRODUCTION_SECRET_CHARS} char) SSRA_OPENBAO_TRANSIT_KEY (or _FILE) in production."
            )
        if not _is_private_key_pem(
            _read_env_or_file(active_env, "SSRA_OIDC_SIGNING_PRIVATE_KEY_PEM")
        ):
            errors.append(
                "PRODUCTION_SAFETY: SSRA_OIDC_SIGNING_PRIVATE_KEY_PEM (or _FILE) must hold an unencrypted PEM private key in production."
            )
        if _truthy(active_env.get("LLM_TRUST_REMOTE_CODE")):
            errors.append(
                "PRODUCTION_SAFETY: LLM_TRUST_REMOTE_CODE=true is prohibited in production (OWASP LLM03)."
            )
        if _truthy(active_env.get("STORE_RAW_PROMPTS")):
            errors.append(
                "PRODUCTION_SAFETY: STORE_RAW_PROMPTS=true violates data minimisation in production."
            )
        if not (active_env.get("SSRA_AUDIT_LOG_PATH") or "").strip():
            errors.append(
                "PRODUCTION_SAFETY: SSRA_AUDIT_LOG_PATH must name a file on durable storage in production."
            )
        if not (active_env.get("SSRA_VALKEY_URL") or "").strip():
            errors.append(
                "PRODUCTION_SAFETY: SSRA_VALKEY_URL must be set in production, or a confirmation could be used once in each process."
            )
        runtime_mode = (active_env.get("SSRA_RUNTIME_MODE") or "").strip().lower()
        if service == "agent-runtime" and runtime_mode != RuntimeMode.REFERENCE.value:
            errors += _tool_transport_errors(active_env)
        for dir_var in ("SSRA_AUDIT_DIR", "SSRA_DATA_DIR"):
            dir_path = (active_env.get(dir_var) or "").strip()
            if dir_path and _is_world_writable(dir_path):
                errors.append(
                    f"PRODUCTION_SAFETY: {dir_var} points to a world-writable directory; restrict permissions to 0750/0700."
                )
        if persisted_flag_overrides:
            disabled_protected = sorted(
                name
                for name, enabled in persisted_flag_overrides.items()
                if name in PROTECTED_SECURITY_FLAGS and not enabled
            )
            if disabled_protected:
                errors.append(
                    "PRODUCTION_SAFETY: persisted flag override(s) attempt to disable protected security control(s): "
                    + ", ".join(disabled_protected)
                )

    return errors


def assert_sovereign_and_production_readiness(
    env: Mapping[str, str] | None = None,
    *,
    service: GovernedService = "agentgateway",
    persisted_flag_overrides: Mapping[str, bool] | None = None,
) -> None:
    """Raise `SSRAError` (`503 UPSTREAM_UNAVAILABLE`) when any sovereign or production safety invariant fails."""
    errors = evaluate_sovereign_and_production_readiness(
        env, service=service, persisted_flag_overrides=persisted_flag_overrides
    )
    if errors:
        raise SSRAError(
            McpErrorCode.UPSTREAM_UNAVAILABLE,
            "Sovereign / Production Safety Gate failed: " + "; ".join(errors),
            status_code=503,
        )
