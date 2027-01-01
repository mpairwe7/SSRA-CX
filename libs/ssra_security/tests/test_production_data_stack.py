"""What the data services of the production stack need to start, checked without containers (ADR-054).

`tools/drill_production_data.py` starts the same files for real. CI runs it with Docker.
"""

from __future__ import annotations

import importlib.util
import re
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
import yaml
from ssra_security.stop_switches import STOP_KEY_PREFIX

ROOT = Path(__file__).resolve().parents[3]
ENV = {"POSTGRES_PASSWORD": "x", "KEYCLOAK_ADMIN_PASSWORD": "x", "SSRA_PKI_DIR": "/pki"}
# The users of the services of this repository (the Dockerfiles say so).
OWN_IMAGE = "10001:10001"


def _load_tool() -> ModuleType:
    path = ROOT / "tools" / "drill_production_data.py"
    spec = importlib.util.spec_from_file_location("drill_production_data", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["drill_production_data"] = module
    spec.loader.exec_module(module)
    return module


tool = _load_tool()


@pytest.fixture(scope="module")
def stack() -> dict[str, Any]:
    return tool.resolved(ENV)


def _synthetic(place: str) -> str:
    """Return the value that the test puts in this place of OpenBao."""
    return f"synthetic-{place}"


@pytest.fixture(scope="module")
def files() -> dict[str, Any]:
    """The files of the agent, by path."""
    places = ("postgres", "valkey", "valkey.operator_password_sha256", "keycloak")
    passwords = {place: _synthetic(place) for place in places}
    text = tool.AGENT.read_text(encoding="utf-8")
    written = {f.path: f for f in tool.agent_files(text, tool.Authority(), passwords)}
    token = re.search(r'path = "(/run/ssra-secrets/openbao_token)"\s+mode = (\d+)', text)
    assert token is not None
    return {token[1]: tool.File(token[1], "", 0, tool.SECRETS_GROUP, token[2]), **written}


def _production() -> dict[str, Any]:
    """All services of both files."""
    parts = [
        yaml.safe_load((tool.COMPOSE / name).read_text(encoding="utf-8"))["services"]
        for name in ("docker-compose.yml", "docker-compose.prod.yml")
    ]
    names = {name for part in parts for name in part}
    return {n: tool.merged(parts[0].get(n, {}), parts[1].get(n, {})) for n in names}


def _ids(service: dict[str, Any]) -> tuple[int, set[int]]:
    user, group = service.get("user", OWN_IMAGE).split(":")
    return int(user), {int(group), *map(int, service.get("group_add", []))}


def test_every_volume_has_its_owner_before_a_data_service_starts(stack: dict[str, Any]) -> None:
    """Docker gives a new volume to root, and the services have no privilege to change that."""
    owners = stack["services"]["data-volume-owners"]
    places = dict(volume.split(":")[:2] for volume in owners["volumes"])
    assert set(places) == tool.named_volumes(stack["services"])
    assert owners["entrypoint"] == ["chown"]
    owner, *handed_over = owners["command"]
    assert set(handed_over) == set(places.values())
    for name in ("postgres", "postgres-wal-archiver", "valkey"):
        service = stack["services"][name]
        assert service["user"].split(":")[0] == owner.split(":")[0]
        assert service["depends_on"]["data-volume-owners"] == {
            "condition": "service_completed_successfully"
        }


def test_the_one_service_that_runs_as_root_can_only_change_owners(stack: dict[str, Any]) -> None:
    owners = stack["services"]["data-volume-owners"]
    assert owners["cap_drop"] == ["ALL"]
    assert owners["cap_add"] == ["CHOWN"]
    assert owners["network_mode"] == "none"
    assert owners["read_only"] is True
    assert "no-new-privileges:true" in owners["security_opt"]
    for name, service in _production().items():
        if service.get("user", OWN_IMAGE).startswith("0"):
            assert name == "data-volume-owners"


def test_postgresql_asks_every_client_for_a_certificate(stack: dict[str, Any]) -> None:
    service = stack["services"]["postgres"]
    (mounted,) = [v for v in service["volumes"] if v.endswith(":/etc/postgresql/pg_hba.conf:ro")]
    assert "hba_file=/etc/postgresql/pg_hba.conf" in service["command"]
    text = Path(mounted.split(":")[0]).read_text(encoding="utf-8")
    rules = [line.split() for line in text.splitlines() if line.strip() and line[0] != "#"]
    assert "trust" not in text
    for kind, database, *_, method in (rule[:5] for rule in rules):
        assert kind in {"local", "hostssl"}
        if kind == "hostssl" and database == "replication":
            assert method == "cert"
    others = [rule for rule in rules if rule[0] == "hostssl" and rule[1] != "replication"]
    assert others
    for rule in others:
        assert rule[4:] == ["scram-sha-256", "clientcert=verify-ca"]


def test_the_archiver_has_a_certificate_for_the_user_of_the_database(files: dict[str, Any]) -> None:
    text = tool.AGENT.read_text(encoding="utf-8")
    (template,) = [t for t in tool._TEMPLATE.finditer(text) if "wal-archiver.crt" in t["path"]]
    assert "common_name=ssra" in template["contents"]
    assert "/run/ssra-pki/wal-archiver/wal-archiver.key" in files


@pytest.mark.parametrize(
    "service",
    [*tool.SERVICES, "api", "agentgateway", "agent-runtime", "channel-gateway", "prometheus"],
)
def test_a_service_can_read_the_files_that_the_agent_writes(
    service: str, files: dict[str, Any]
) -> None:
    """Docker mounts a file with the owner and the mode that it has on the host."""
    config = _production()[service]
    user, groups = _ids(config)
    wanted = {f"/run/ssra-secrets/{name}" for name in config.get("secrets", [])}
    if any("SSRA_METRICS_TOKEN_FILE" in volume for volume in config.get("volumes", [])):
        wanted.add("/run/ssra-secrets/metrics_token")
    folders = re.findall(r"\$\{SSRA_PKI_DIR[^}]*\}/([\w-]+):", " ".join(config.get("volumes", [])))
    for folder in folders:
        mine = {path for path in files if path.startswith(f"/run/ssra-pki/{folder}/")}
        assert mine, folder
        wanted |= mine
    assert wanted
    for path in wanted:
        file, mode = files[path], int(files[path].mode, 8)
        readable = {
            "owner": mode & 0o400 and file.owner == user,
            "group": mode & 0o040 and file.group in groups,
            "everybody": mode & 0o004,
        }
        assert any(readable.values()), f"{service} cannot read {path}"
        if path.endswith(".key"):
            assert (file.owner, mode & 0o077) == (user, 0), f"{path} is open to others"


def test_no_secret_is_open_to_everybody(files: dict[str, Any]) -> None:
    for path, file in files.items():
        if path.endswith(".key") or "/ssra-secrets/" in path:
            assert int(file.mode, 8) & 0o007 == 0, path


def test_the_access_list_of_valkey_fits_the_replay_store(files: dict[str, Any]) -> None:
    store = tool.STORE.read_text(encoding="utf-8")
    used = set(re.findall(r'_execute\(\s*"([A-Z]+)"', store))
    used |= set(re.findall(r"redis\.call\('([A-Z]+)'", store))
    default, *users = files["/run/ssra-secrets/valkey_acl"].text.strip().splitlines()
    assert default == "user default off"
    service, operator = (line.split() for line in users)

    def allowed(words: list[str]) -> set[str]:
        return {word[1:].upper() for word in words if word[0] == "+"}

    assert service[:4] == ["user", "ssra", "on", f">{_synthetic('valkey')}"]
    assert operator[:4] == [
        "user",
        "operator",
        "on",
        f"#{_synthetic('valkey.operator_password_sha256')}",
    ]
    change_a_stop = {"HSET", "HDEL"}
    assert allowed(service) == used - change_a_stop | {"PING"}
    assert allowed(operator) == {*change_a_stop, "HGETALL", "PING"}
    stops = f"{STOP_KEY_PREFIX}stop:*"
    assert [word for word in service if word[0] in "~%"] == ["~ssra:sec:*", f"%R~{stops}"]
    assert [word for word in operator if word[0] in "~%"] == [f"~{stops}"]


def test_only_the_operator_has_the_password_that_stops_something() -> None:
    services = _production()
    assert "operator_password " not in tool.AGENT.read_text(encoding="utf-8")
    having = {n for n, s in services.items() if "valkey_operator_password" in s.get("secrets", [])}
    assert having == {"switches"}
    assert services["switches"]["profiles"] == ["operator"]
    assert services["switches"]["environment"]["SSRA_VALKEY_USERNAME"] == "operator"


def test_alerts_start_with_production() -> None:
    services = _production()
    for name in ("prometheus", "alertmanager", "blackbox-exporter"):
        assert {"prod", "dr"} <= set(services[name]["profiles"]), name


def test_keycloak_gets_every_character_of_a_password(stack: dict[str, Any], tmp_path: Path) -> None:
    """In its file, `\\\\` is one backslash and `\\\\$` a dollar sign that starts no expression."""
    script = stack["services"]["keycloak"]["entrypoint"][2].replace("$$", "$")
    function = re.search(r"esc\(\) \{.*?\}; ", script)
    assert function is not None
    secret = tmp_path / "secret"
    secret.write_text("a$b${c}$$d\\e'\"\n", encoding="utf-8")
    shown = subprocess.run(  # noqa: S603
        ["/bin/bash", "-c", f'{function[0]} esc "$1"', "--", str(secret)],
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout
    assert shown == r"""a\\$b\\${c}\\$\\$d\\e'""" + '"'


def test_keycloak_can_write_where_it_has_to(stack: dict[str, Any]) -> None:
    """A temporary folder over a folder of the image belongs to root and takes over its mode."""
    service = stack["services"]["keycloak"]
    assert service["read_only"] is True
    options = dict(entry.split(":", 1) for entry in service["tmpfs"])
    for folder in ("tmp", "transaction-logs"):
        assert "mode=1777" in options[f"/opt/keycloak/data/{folder}"].split(",")
    for option in service["environment"]["JAVA_OPTS_KC_HEAP"].split():
        assert option.startswith("-X")


def test_a_limit_that_is_written_twice_has_one_value() -> None:
    """The Compose specification wants the same number in `pids_limit` and in `deploy`."""
    for name, service in _production().items():
        limits = service.get("deploy", {}).get("resources", {}).get("limits", {})
        if "pids" in limits:
            assert service.get("pids_limit", limits["pids"]) == limits["pids"], name


def test_the_drill_starts_the_production_services_and_opens_no_port(stack: dict[str, Any]) -> None:
    assert set(stack["services"]) == {*tool.SERVICES, "data-volume-owners"}
    for service in stack["services"].values():
        assert "ports" not in service
        assert service["cap_drop"] == ["ALL"]
        assert service["container_name"].startswith("ssra-drill-")
        seccomp, _ = sorted(service["security_opt"], reverse=True)
        assert Path(seccomp.removeprefix("seccomp:")).is_file()
    assert stack["networks"]["data_net"]["internal"] is True
    assert "${" not in yaml.safe_dump(stack).replace("$${", "")


def test_no_security_option_is_in_both_files() -> None:
    """Docker Compose 2 refuses the two files if an option of a service is in both."""
    base, overlay = (
        yaml.safe_load((ROOT / "infra/compose" / name).read_text(encoding="utf-8"))["services"]
        for name in tool.FILES
    )
    for name in base.keys() & overlay.keys():
        options = [s.get("security_opt", []) for s in (base[name], overlay[name])]
        assert not set(options[0]) & set(options[1]), name


def test_two_files_are_joined_as_compose_joins_them() -> None:
    base = {
        "command": ["a"],
        "healthcheck": {"test": ["CMD", "a"], "retries": 5},
        "volumes": ["./x:/data:ro", "kept:/kept"],
        "tmpfs": ["/tmp:size=1m"],  # noqa: S108
        "networks": ["one"],
    }
    over = {
        "command": ["b"],
        "healthcheck": {"test": ["CMD", "b"]},
        "volumes": ["${X:-/run/y}/z:/data:ro"],
        "tmpfs": ["/tmp:size=2m"],  # noqa: S108
        "networks": ["one", "two"],
    }
    assert tool.merged(base, over) == {
        "command": ["b"],
        "healthcheck": {"test": ["CMD", "b"], "retries": 5},
        "volumes": ["kept:/kept", "${X:-/run/y}/z:/data:ro"],
        "tmpfs": ["/tmp:size=2m"],  # noqa: S108
        "networks": ["one", "two"],
    }


def test_values_take_the_place_of_variables() -> None:
    env = {"A": "1", "EMPTY": ""}
    for text, expected in (
        ("${A}", "1"),
        ("${B:-${A:-x}}", "1"),
        ("${B:-${C:-x}}", "x"),
        ("${EMPTY:-x}", "x"),
        ("${A:+/file}", "/file"),
        ("${EMPTY:+/file}", ""),
        ("$${A} $$1", "$${A} $$1"),
    ):
        assert tool.with_values({"k": [text]}, env) == {"k": [expected]}
    with pytest.raises(tool.DrillError, match="need B"):
        tool.with_values("${B:?B must be set}", env)
