"""The shipped Compose files must give each Python service what its start-up check demands."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from ssra_security import evaluate_sovereign_and_production_readiness, resolve_runtime_secret
from ssra_security.readiness import GovernedService

_COMPOSE_DIR = Path(__file__).resolve().parents[3] / "infra" / "compose"
_OPENBAO_AGENT = _COMPOSE_DIR.parent / "openbao" / "openbao-agent.hcl"
_VARIABLE_RE = re.compile(r"\$\{\w+(?::-(?P<default>[^}]*)|:\+[^}]*)?\}")


_PRIVATE_KEY_PEM = (
    Ed25519PrivateKey.generate()
    .private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    .decode()
)


def _service_env(service: str, *files: str) -> tuple[dict[str, str], set[str]]:
    """Merge a service's `environment` and `secrets` as Compose does, with no host variable set."""
    env: dict[str, str] = {}
    secrets: set[str] = set()
    declared: set[str] = set()
    for name in files:
        doc: dict[str, Any] = yaml.safe_load((_COMPOSE_DIR / name).read_text(encoding="utf-8"))
        cfg = doc["services"].get(service, {})
        for key, value in cfg.get("environment", {}).items():
            env[key] = _VARIABLE_RE.sub(lambda m: m.group("default") or "", str(value))
        secrets |= set(cfg.get("secrets", []))
        declared |= set(doc.get("secrets", {}))
    assert secrets <= declared, f"{service} mounts undeclared secrets: {secrets - declared}"
    return env, secrets


def _with_mounted_secrets(env: dict[str, str], secrets: set[str], root: Path) -> dict[str, str]:
    mounted = dict(env)
    for key, value in env.items():
        name = value.removeprefix("/run/secrets/")
        if value != name:
            assert name in secrets, f"{key} points at {value}, which is not mounted"
            secret = _PRIVATE_KEY_PEM if name.endswith("_pem") else f"{name}-{'s' * 32}\n"
            (root / name).write_text(secret, encoding="utf-8")
            mounted[key] = str(root / name)
    return mounted


@pytest.mark.parametrize("service", ["agentgateway", "agent-runtime"])
def test_production_overlay_supplies_every_secret_the_readiness_check_demands(
    service: GovernedService, tmp_path: Path
) -> None:
    env, secrets = _service_env(service, "docker-compose.yml", "docker-compose.prod.yml")
    env = _with_mounted_secrets(env, secrets, tmp_path)
    assert env["SSRA_RUNTIME_MODE"] == "production"
    assert evaluate_sovereign_and_production_readiness(env, service=service) == []


def test_only_the_gateway_can_sign_tool_tokens_in_production() -> None:
    files = ("docker-compose.yml", "docker-compose.prod.yml")
    services = yaml.safe_load((_COMPOSE_DIR / files[1]).read_text(encoding="utf-8"))["services"]
    holders = {
        service
        for service in services
        for env, secrets in [_service_env(service, *files)]
        if "token_exchange_secret" in secrets or any("TOKEN_EXCHANGE" in name for name in env)
    }
    assert holders == {"agentgateway"}


def test_the_gateway_and_its_callers_use_certificates_in_production() -> None:
    doc = yaml.safe_load((_COMPOSE_DIR / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    gateway, runtime = doc["services"]["agentgateway"], doc["services"]["agent-runtime"]
    assert gateway["command"] == ["python", "-m", "ssra_runtime.gateway_tls"]
    assert gateway["healthcheck"]["test"] == ["CMD", *gateway["command"], "health"]
    assert runtime["environment"]["SSRA_AGENTGATEWAY_URL"] == "https://agentgateway:8090"
    for service in (gateway, runtime):
        assert service["environment"]["SSRA_GATEWAY_PKI_DIR"] == "/run/pki"
    scrape = _COMPOSE_DIR / doc["services"]["prometheus"]["volumes"][0].split(":")[0]
    (job,) = yaml.safe_load(scrape.read_text(encoding="utf-8"))["scrape_configs"]
    assert job["scheme"] == "https"
    assert job["tls_config"]["cert_file"] == "/run/pki/client.crt"


@pytest.mark.parametrize(
    ("setting", "value"),
    [
        ("SSRA_MCP_TRANSPORT", ""),
        ("SSRA_MCP_TRANSPORT", "asgi"),
        ("SSRA_AGENTGATEWAY_URL", ""),
        ("SSRA_AGENTGATEWAY_URL", "http://agentgateway:8090"),
        ("SSRA_LLM_GATEWAY_URL", "http://agentgateway:8090/v1"),
        ("SSRA_DECISION_GATEWAY_URL", "http://agentgateway:8090/v1"),
        ("SSRA_GATEWAY_PKI_DIR", ""),
    ],
)
def test_the_runtime_does_not_start_beside_the_gateway(
    setting: str, value: str, tmp_path: Path
) -> None:
    env, secrets = _service_env("agent-runtime", "docker-compose.yml", "docker-compose.prod.yml")
    env = _with_mounted_secrets(env, secrets, tmp_path) | {setting: value}
    (error,) = evaluate_sovereign_and_production_readiness(env, service="agent-runtime")
    assert setting in error


def test_a_reference_stack_named_staging_may_keep_its_tools_inside(tmp_path: Path) -> None:
    env, secrets = _service_env("agent-runtime", "docker-compose.yml", "docker-compose.prod.yml")
    env = _with_mounted_secrets(env, secrets, tmp_path) | {
        "SSRA_RUNTIME_MODE": "reference",
        "SSRA_ENV": "staging",
        "SSRA_MCP_TRANSPORT": "",
    }
    assert evaluate_sovereign_and_production_readiness(env, service="agent-runtime") == []


@pytest.mark.parametrize(
    ("setting", "bad_value"),
    [
        ("SSRA_GATEWAY_INTERNAL_TOKEN", "x"),
        ("SSRA_FLAG_HMAC_SECRET", "x"),
        ("SSRA_OIDC_SIGNING_PRIVATE_KEY_PEM", "not a key " + "s" * 32),
    ],
)
def test_production_does_not_start_with_an_unusable_secret(
    setting: str, bad_value: str, tmp_path: Path
) -> None:
    env, secrets = _service_env("agentgateway", "docker-compose.yml", "docker-compose.prod.yml")
    env = _with_mounted_secrets(env, secrets, tmp_path)
    Path(env[f"{setting}_FILE"]).write_text(bad_value, encoding="utf-8")
    errors = evaluate_sovereign_and_production_readiness(env)
    assert len(errors) == 1
    assert setting in errors[0]


def _secret(env: dict[str, str], name: str) -> str:
    return resolve_runtime_secret(env_var=name, file_env_var=f"{name}_FILE", env=env)


def test_production_overlay_shares_one_token_between_the_gateway_and_its_caller(
    tmp_path: Path,
) -> None:
    files = ("docker-compose.yml", "docker-compose.prod.yml")
    tokens = {
        _secret(
            _with_mounted_secrets(*_service_env(service, *files), tmp_path),
            "SSRA_GATEWAY_INTERNAL_TOKEN",
        )
        for service in ("agentgateway", "agent-runtime")
    }
    assert len(tokens) == 1


def test_production_overlay_supplies_the_channel_webhook_secret(tmp_path: Path) -> None:
    env, secrets = _service_env("channel-gateway", "docker-compose.yml", "docker-compose.prod.yml")
    assert _secret(_with_mounted_secrets(env, secrets, tmp_path), "SSRA_CHANNEL_WEBHOOK_SECRET")


def test_the_openbao_agent_renders_every_secret_file_the_production_overlay_mounts() -> None:
    doc = yaml.safe_load((_COMPOSE_DIR / "docker-compose.prod.yml").read_text(encoding="utf-8"))
    mounted = {
        _VARIABLE_RE.sub(lambda m: m.group("default") or "", secret["file"])
        for name, secret in doc["secrets"].items()
        if name != "valkey_operator_password"  # The operator makes it; OpenBao has only its hash.
    }
    agent = _OPENBAO_AGENT.read_text(encoding="utf-8")
    rendered = set(re.findall(r'(?:destination|path)\s*=\s*"(/run/ssra-secrets/[^"]+)"', agent))
    assert mounted == rendered


def test_production_overlay_leaves_no_service_in_reference_mode() -> None:
    base = yaml.safe_load((_COMPOSE_DIR / "docker-compose.yml").read_text(encoding="utf-8"))
    in_reference_mode = {
        name
        for name, cfg in base["services"].items()
        if cfg.get("environment", {}).get("SSRA_RUNTIME_MODE") == "reference"
    }
    assert {"api", "agent-runtime", "frontend", "console"} <= in_reference_mode
    for service in in_reference_mode:
        env, _ = _service_env(service, "docker-compose.yml", "docker-compose.prod.yml")
        assert env["SSRA_RUNTIME_MODE"] == "production", service


@pytest.mark.parametrize("service", ["api", "agentgateway", "agent-runtime", "channel-gateway"])
def test_base_stack_declares_reference_mode(service: str) -> None:
    env, _ = _service_env(service, "docker-compose.yml")
    assert evaluate_sovereign_and_production_readiness(env) == []


@pytest.mark.parametrize(
    "name", ["docker-compose.yml", "docker-compose.gpu.yml", "docker-compose.prod.yml"]
)
def test_every_published_port_listens_on_loopback_only(name: str) -> None:
    doc = yaml.safe_load((_COMPOSE_DIR / name).read_text(encoding="utf-8"))
    # The operator of the production stack chooses the address of this one port. It speaks TLS only.
    tls_of_the_entrance = "${SSRA_EDGE_TLS_ADDRESS:-127.0.0.1}:${SSRA_EDGE_TLS_PORT:-8443}:8443"
    if name == "docker-compose.prod.yml":
        doc["services"]["edge-gateway"]["ports"].remove(tls_of_the_entrance)
    reachable_from_outside = {
        f"{service} {port}"
        for service, cfg in doc["services"].items()
        for port in cfg.get("ports", [])
        if not str(port).startswith("127.0.0.1:")
    }
    assert reachable_from_outside == set()


@pytest.mark.parametrize(
    "path",
    ["compose/docker-compose.yml", "compose/docker-compose.gpu.yml", "space/start.sh"],
)
def test_reference_stacks_mint_and_verify_tokens_in_one_process(path: str) -> None:
    """Token keys are per process here; a stack that sends MCP calls over HTTP must share one."""
    text = (_COMPOSE_DIR.parent / path).read_text(encoding="utf-8")
    assert "SSRA_MCP_TRANSPORT" not in text


def test_base_stack_passes_the_operators_gateway_token_to_both_ends() -> None:
    doc = yaml.safe_load((_COMPOSE_DIR / "docker-compose.yml").read_text(encoding="utf-8"))
    for service in ("agentgateway", "agent-runtime"):
        value = doc["services"][service]["environment"]["SSRA_GATEWAY_INTERNAL_TOKEN"]
        assert value == "${SSRA_GATEWAY_INTERNAL_TOKEN:-}"


@pytest.mark.parametrize(
    "files",
    [("docker-compose.yml",), ("docker-compose.yml", "docker-compose.prod.yml")],
    ids=["base", "production"],
)
@pytest.mark.parametrize(
    ("service", "names"),
    [
        (
            "frontend",
            {
                "SSRA_TRUSTED_PROXY_HOPS",
                "SSRA_LIMIT_CONCURRENT_CALLS",
                "SSRA_LIMIT_CONCURRENT_CALLS_PER_CLIENT",
                "SSRA_LIMIT_TURNS_BURST",
                "SSRA_LIMIT_TURNS_PER_MINUTE",
                "SSRA_LIMIT_VOICE_BURST",
                "SSRA_LIMIT_VOICE_PER_MINUTE",
                "SSRA_LIMIT_SIGN_IN_BURST",
                "SSRA_LIMIT_SIGN_IN_PER_MINUTE",
                "SSRA_LIMIT_FORGET_BURST",
                "SSRA_LIMIT_FORGET_PER_MINUTE",
            },
        ),
        ("agent-runtime", {"SSRA_VOICE_SILENT_SESSION_TTL_SECONDS"}),
    ],
)
def test_the_limits_of_the_operator_reach_the_service_that_applies_them(
    service: str, names: set[str], files: tuple[str, ...]
) -> None:
    """An empty value means the default of the code, and for the proxy hops that nobody set them."""
    env: dict[str, str] = {}
    for name in files:
        doc = yaml.safe_load((_COMPOSE_DIR / name).read_text(encoding="utf-8"))
        env |= doc["services"][service]["environment"]
    assert {name: env.get(name) for name in names} == {name: f"${{{name}:-}}" for name in names}
