"""Image targets keep model wording off and log JSON; production needs a durable audit log path."""

from __future__ import annotations

import json
import re
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
from ssra_core import SSRAError
from ssra_security import (
    assert_sovereign_and_production_readiness,
    evaluate_sovereign_and_production_readiness,
)

_ROOT = Path(__file__).resolve().parents[3]
_COMPOSE_DIR = _ROOT / "infra" / "compose"
_AUDIT_VAR = "SSRA_AUDIT_LOG_PATH"
_AUDIT_PATH = "/var/lib/ssra-audit/audit.jsonl"
_AUDIT_SERVICES = [
    ("docker-compose.yml", "agent-runtime"),
    ("docker-compose.prod.yml", "agent-runtime"),
    ("docker-compose.prod.yml", "agentgateway"),
    ("docker-compose.gpu.yml", "ssra-agent-runtime"),
]
_IMAGE_TARGETS = ("runtime", "space-rd", "space-rd-weightless", "default")

_PRODUCTION_ENV = {
    "SSRA_RUNTIME_MODE": "production",
    "SSRA_CONFIRM_HMAC_SECRET": "c" * 32,
    "SSRA_FLAG_HMAC_SECRET": "f" * 32,
    "SSRA_TOKEN_EXCHANGE_SECRET": "t" * 32,
    "SSRA_CHANNEL_WEBHOOK_SECRET": "w" * 32,
    "SSRA_METRICS_TOKEN": "m" * 32,
    "SSRA_OPENBAO_TRANSIT_KEY": "k" * 32,
    "SSRA_GATEWAY_INTERNAL_TOKEN": "g" * 32,
    "SSRA_VALKEY_URL": "rediss://valkey:6379",
    "SSRA_OIDC_SIGNING_PRIVATE_KEY_PEM": Ed25519PrivateKey.generate()
    .private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption())
    .decode(),
}


def _dockerfile_stages() -> dict[str, tuple[str, dict[str, str]]]:
    """Map each stage of the root Dockerfile to its parent and the `ENV` values that it sets."""
    text = (_ROOT / "Dockerfile").read_text(encoding="utf-8")
    lines = [line for line in text.splitlines() if not line.lstrip().startswith("#")]
    stages: dict[str, tuple[str, dict[str, str]]] = {}
    env: dict[str, str] = {}
    for instruction in re.sub(r"\\\n", " ", "\n".join(lines)).splitlines():
        if stage := re.match(r"FROM\s+(\S+)\s+AS\s+(\S+)", instruction, re.IGNORECASE):
            env = {}
            stages[stage[2]] = (stage[1], env)
        elif re.match(r"ENV\s", instruction, re.IGNORECASE):
            pairs = re.findall(r'(\w+)=("[^"]*"|\S*)', instruction)
            env.update({key: value.strip('"') for key, value in pairs})
    return stages


def _image_env(target: str) -> dict[str, str]:
    stages = _dockerfile_stages()
    parent, own = stages[target]
    return {**(_image_env(parent) if parent in stages else {}), **own}


@pytest.mark.parametrize("target", _IMAGE_TARGETS)
def test_every_image_target_shows_extractive_answers_and_logs_json(target: str) -> None:
    env = _image_env(target)
    assert env["SSRA_LLM_COMPOSE_MODE"] == "off"
    assert env["LOG_FORMAT"] == "json"


def test_only_the_demo_image_reads_documents_and_it_has_the_approved_models() -> None:
    """Production stays closed and holds no model weights (OQ-017, OQ-018, ADR-059)."""
    stages = _dockerfile_stages()
    assert [name for name, (_, env) in stages.items() if "SSRA_DOCUMENT_READING" in env] == [
        "space-rd"
    ]
    assert _image_env("space-rd")["SSRA_DOCUMENT_READING"] == "on"

    text = (_ROOT / "Dockerfile").read_text(encoding="utf-8")
    bodies = {
        part.split("\n", 1)[0].split()[-1]: part for part in re.split(r"(?m)^FROM ", text)[1:]
    }
    for asset in ("document_models", "document_reader_packages"):
        users = [name for name, body in bodies.items() if f"--from={asset}" in body]
        assert users == ["space-rd"]
    added = re.findall(
        r"ADD --checksum=sha256:(\w+) \\\n\s+(\S+) \\\n\s+(\S+)", bodies["document_models"]
    )
    lock = json.loads(
        (_ROOT / "libs/ssra_documents/src/ssra_documents/models.lock.json").read_text("utf-8")
    )
    assert sorted(added) == sorted(
        (
            digest,
            f"https://huggingface.co/{model['repository']}/resolve/{model['revision']}/{file}",
            f"/{model['name']}/{file}",
        )
        for model in lock["models"].values()
        for file, digest in model["files"].items()
    )


def test_no_stage_turns_model_wording_on_or_overrides_the_log_format() -> None:
    stages = _dockerfile_stages()
    assert {env.get("SSRA_LLM_COMPOSE_MODE", "off") for _, env in stages.values()} == {"off"}
    assert [name for name, (_, env) in stages.items() if "LOG_FORMAT" in env] == ["runtime"]


def test_the_demo_image_still_serves_the_model() -> None:
    env = _image_env("space-rd")
    assert env["SSRA_RUNTIME_MODE"] == "reference"
    assert env["SSRA_SUNFLOWER_ENABLED"] == "1"


def test_only_the_space_images_trust_one_proxy() -> None:
    """The proxy of a Hugging Face Space adds one entry (OQ-027). Elsewhere that could be forged."""
    hops = {target: _image_env(target).get("SSRA_TRUSTED_PROXY_HOPS") for target in _IMAGE_TARGETS}
    assert hops == {"runtime": None, "default": None, "space-rd": "1", "space-rd-weightless": "1"}


def _compose(name: str) -> dict[str, Any]:
    return yaml.safe_load((_COMPOSE_DIR / name).read_text(encoding="utf-8"))


@pytest.mark.parametrize("service", ["api", "agentgateway", "agent-runtime", "channel-gateway"])
def test_base_stack_python_services_log_json(service: str) -> None:
    """JSON is the default, and the production file on top of the base file keeps it."""
    base, production = (
        _compose(name)["services"][service]["environment"]
        for name in ("docker-compose.yml", "docker-compose.prod.yml")
    )
    for env in (base, base | production):
        assert env.get("LOG_FORMAT") == "${LOG_FORMAT:-json}"


def _audit_volume(name: str, service: str) -> str:
    """Return the named volume that holds the service's audit log; fail if there is none."""
    doc = _compose(name)
    cfg = doc["services"][service]
    assert cfg["environment"][_AUDIT_VAR] == f"${{{_AUDIT_VAR}:-{_AUDIT_PATH}}}"
    directory = str(PurePosixPath(_AUDIT_PATH).parent)
    mounts = [str(volume).split(":") for volume in cfg["volumes"] if isinstance(volume, str)]
    [source] = [mount[0] for mount in mounts if mount[1:] == [directory, "rw"]]
    assert source in doc["volumes"], f"{name} does not declare the volume {source}"
    return source


@pytest.mark.parametrize(("name", "service"), _AUDIT_SERVICES)
def test_the_audit_log_is_on_a_declared_named_volume(name: str, service: str) -> None:
    assert _audit_volume(name, service)


def test_no_two_services_share_an_audit_volume() -> None:
    """Two processes must never append to one hash chain."""
    mounted_by: dict[str, set[str]] = {}
    for path in _COMPOSE_DIR.glob("docker-compose*.yml"):
        for service, cfg in _compose(path.name)["services"].items():
            for volume in cfg.get("volumes", []):
                source = volume["source"] if isinstance(volume, dict) else volume.split(":")[0]
                mounted_by.setdefault(source, set()).add(service)
    for name, service in _AUDIT_SERVICES:
        assert mounted_by[_audit_volume(name, service)] == {service}


@pytest.mark.parametrize("audit_env", [{}, {_AUDIT_VAR: ""}, {_AUDIT_VAR: "  "}])
def test_production_does_not_start_without_an_audit_log_path(audit_env: dict[str, str]) -> None:
    env = {**_PRODUCTION_ENV, **audit_env}
    [error] = evaluate_sovereign_and_production_readiness(env)
    assert _AUDIT_VAR in error
    with pytest.raises(SSRAError, match=_AUDIT_VAR):
        assert_sovereign_and_production_readiness(env)


def test_production_starts_with_an_audit_log_path() -> None:
    env = {**_PRODUCTION_ENV, _AUDIT_VAR: "/var/lib/ssra-audit/audit.jsonl"}
    assert_sovereign_and_production_readiness(env)


@pytest.mark.parametrize("address", ("", "  ", None))
def test_production_does_not_start_without_the_shared_store_of_used_tokens(
    address: str | None,
) -> None:
    """Without it, each process remembers by itself which confirmation was used."""
    env = {**_PRODUCTION_ENV, _AUDIT_VAR: "/var/lib/ssra-audit/audit.jsonl"}
    env.pop("SSRA_VALKEY_URL")
    if address is not None:
        env["SSRA_VALKEY_URL"] = address
    [error] = evaluate_sovereign_and_production_readiness(env)
    assert "SSRA_VALKEY_URL" in error


def test_reference_mode_needs_no_audit_log_path() -> None:
    assert_sovereign_and_production_readiness({"SSRA_RUNTIME_MODE": "reference"})
