"""Every pinned container image has to exist. The registries themselves are asked by CI (ADR-053)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml
from ssra_core import SSRAError
from ssra_security import validate_keycloak_realm_export

ROOT = Path(__file__).resolve().parents[3]
DIGEST = "sha256:" + "a" * 64


def _load_tool() -> ModuleType:
    path = ROOT / "tools" / "verify_image_pins.py"
    spec = importlib.util.spec_from_file_location("verify_image_pins", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["verify_image_pins"] = module
    spec.loader.exec_module(module)
    return module


tool = _load_tool()


@pytest.mark.parametrize(
    ("name", "location"),
    [
        ("nats:2.14.11-alpine", ("registry-1.docker.io", "library/nats")),
        ("nats", ("registry-1.docker.io", "library/nats")),
        ("valkey/valkey:8.1.13-alpine", ("registry-1.docker.io", "valkey/valkey")),
        ("quay.io/keycloak/keycloak:26.8.4", ("quay.io", "keycloak/keycloak")),
        ("registry.example:5000/team/app", ("registry.example:5000", "team/app")),
    ],
)
def test_an_image_name_leads_to_its_registry(name: str, location: tuple[str, str]) -> None:
    assert tool.Pin(name, DIGEST).location == location


def test_dockerfiles_and_compose_files_are_read_alike() -> None:
    pins = tool.pins_in(
        (
            f"FROM quay.io/keycloak/keycloak:26.8.4@{DIGEST} AS builder\n",
            f"  image: nats:2.14.11-alpine@{DIGEST}\n  image: nats:2.14.11-alpine@{DIGEST}\n",
            "  image: ${SSRA_POSTGRES_IMAGE:-local-postgres:18}\n",
        )
    )
    assert pins == [
        tool.Pin("nats:2.14.11-alpine", DIGEST),
        tool.Pin("quay.io/keycloak/keycloak:26.8.4", DIGEST),
    ]


@pytest.mark.parametrize("status", [404, 401, 0])
def test_an_image_counts_only_when_the_registry_confirms_it(status: int) -> None:
    good, bad = tool.Pin("nats:1", DIGEST), tool.Pin("nats:2", DIGEST)
    lines = tool.missing({good: 200, bad: status})
    assert lines == [f"nats:2@{DIGEST}: the registry answers {status}"]


def test_the_command_fails_for_a_missing_image(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gone = {"nats"}

    def registry(pin: Any) -> int:
        return 404 if pin.name.split(":")[0] in gone else 200

    monkeypatch.setattr(tool, "ask_registry", registry)
    assert tool.main() == 1
    assert capsys.readouterr().out.count("the registry answers 404") == 1
    gone.clear()
    assert tool.main() == 0


@pytest.mark.parametrize("name", ["postgres", "valkey"])
def test_a_data_service_does_not_start_as_root(name: str) -> None:
    """Without the dropped privileges, root can neither write the data nor change the user."""
    path = ROOT / "infra" / "compose" / "docker-compose.yml"
    service = yaml.safe_load(path.read_text(encoding="utf-8"))["services"][name]
    assert service["cap_drop"] == ["ALL"]
    assert not service["user"].startswith("0")


def _realm(name: str = "ssra-realm.json") -> dict[str, Any]:
    return json.loads((ROOT / "infra" / "keycloak" / name).read_text(encoding="utf-8"))


def test_no_sign_in_goes_to_a_provider_that_nobody_has_named() -> None:
    for name in ("ssra-realm.json", "ssra-realm.dev.json"):
        (provider,) = _realm(name)["identityProviders"]
        assert provider["enabled"] is False
        for key in ("issuer", "authorizationUrl", "tokenUrl", "jwksUrl"):
            assert urlsplit(provider["config"][key]).hostname == "national-idp.invalid"


def test_a_realm_file_that_keycloak_would_refuse_is_found_here() -> None:
    realm = _realm()
    (provider,) = realm["identityProviders"]
    without_keys = {k: v for k, v in provider["config"].items() if k != "jwksUrl"}
    mapping = {**realm["scopeMappings"][0], "clientId": "ssra-staff-console"}
    for change, reason in (
        ({"identityProviders": [{**provider, "config": without_keys}]}, "without an https jwksUrl"),
        ({"identityProviders": [{**provider, "enabled": True}]}, "must stay disabled"),
        ({"scopeMappings": [mapping]}, r"fields \['clientId'\]"),
    ):
        with pytest.raises(SSRAError, match=reason):
            validate_keycloak_realm_export({**realm, **change})
