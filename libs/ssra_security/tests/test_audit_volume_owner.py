"""The runtime image owns the audit log directory, so a new named volume there is writable."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
import yaml

_ROOT = Path(__file__).resolve().parents[3]
_COMPOSE_DIR = _ROOT / "infra" / "compose"
_RUNTIME_DOCKERFILE = "services/agent-runtime/Dockerfile"
_AUDIT_VAR = "SSRA_AUDIT_LOG_PATH"


def _load(name: str) -> dict[str, Any]:
    return yaml.safe_load((_COMPOSE_DIR / name).read_text(encoding="utf-8"))


def _audit_services() -> list[tuple[str, str, str, str]]:
    """List each Compose service with an audit log: file, service, its Dockerfile and directory."""
    base = _load("docker-compose.yml")["services"]
    found: list[tuple[str, str, str, str]] = []
    for path in sorted(_COMPOSE_DIR.glob("docker-compose*.yml")):
        for name, service in _load(path.name).get("services", {}).items():
            env = service.get("environment") or {}
            if not isinstance(env, dict) or _AUDIT_VAR not in env:
                continue
            # The production file is an overlay: the build section comes from the base file.
            build = service.get("build") or base[name]["build"]
            path_in_image = env[_AUDIT_VAR].removeprefix(f"${{{_AUDIT_VAR}:-").removesuffix("}")
            directory = str(PurePosixPath(path_in_image).parent)
            found.append((path.name, name, build["dockerfile"], directory))
    return found


def test_the_services_with_an_audit_log_are_known() -> None:
    assert len(_audit_services()) >= 4


@pytest.mark.parametrize(("compose", "service", "dockerfile", "directory"), _audit_services())
def test_the_image_creates_the_audit_directory_for_its_own_user(
    compose: str, service: str, dockerfile: str, directory: str
) -> None:
    assert dockerfile == _RUNTIME_DOCKERFILE, f"{compose}: {service} runs another image"
    text = (_ROOT / dockerfile).read_text(encoding="utf-8")
    before_user, user, _ = text.partition("\nUSER 10001:10001")
    assert user
    created = re.search(
        rf"^RUN install -d -o 10001 -g 10001 -m 0700 {re.escape(directory)}$",
        before_user,
        flags=re.MULTILINE,
    )
    assert created is not None, f"{dockerfile} does not create {directory} for uid 10001"
