"""The entrance and the network tiers of the stacks, checked without containers (ADR-057).

`tools/drill_edge.py` starts the same entrance for real. CI runs it with Docker.
"""

from __future__ import annotations

import copy
import importlib.util
import json
import re
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import ModuleType
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]
COMPOSE = ROOT / "infra" / "compose"
EDGE = ROOT / "infra" / "edge"
OBSERVABILITY = ROOT / "infra" / "observability"
BASE, OVERLAY = "docker-compose.yml", "docker-compose.prod.yml"
ENV = {"POSTGRES_PASSWORD": "x", "KEYCLOAK_ADMIN_PASSWORD": "x"}


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "tools" / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


data_drill = _load("drill_production_data")
edge_drill = _load("drill_edge")
verifier = _load("verify_supply_chain_and_signatures")


def _yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _production() -> dict[str, Any]:
    return data_drill.merged(_yaml(COMPOSE / BASE), _yaml(COMPOSE / OVERLAY))


def _networks(service: dict[str, Any]) -> set[str]:
    return set(service.get("networks", []))


def _directives(name: str) -> list[tuple[str, ...]]:
    """Return the directives of a file of nginx, without the blocks around them."""
    text = (EDGE / name).read_text(encoding="utf-8")
    return [directive.words for directive in verifier._edge_directives(text)]


def _values(name: str, directive: str) -> list[str]:
    return [" ".join(words[1:]) for words in _directives(name) if words[0] == directive]


def _mounts(stack: dict[str, Any]) -> dict[str, str]:
    """Return what the entrance mounts, by its place in the container."""
    volumes = data_drill.with_values(stack["services"]["edge-gateway"]["volumes"], ENV)
    return {volume.split(":")[1]: volume.split(":")[0] for volume in volumes}


# --- Who may state the address of a visitor -------------------------------------------------------


def test_only_a_proxy_that_the_operator_names_states_an_address() -> None:
    assert _values("nginx.conf", "real_ip_header") == ["X-Forwarded-For"]
    assert _values("nginx.conf", "real_ip_recursive") == ["on"]
    assert _values("nginx.conf", "set_real_ip_from") == []
    assert _directives("trusted-proxies.conf") == []
    (folder,) = (v for v in _values("nginx.conf", "include") if "http.d" in v)
    mounts = _mounts(_production())
    (place,) = (p for p in mounts if "trusted-proxies" in p)
    assert Path(folder).parent == Path(place).parent
    assert Path(place).match(Path(folder).name)
    assert (COMPOSE / mounts[place]).resolve() == EDGE / "trusted-proxies.conf"


def test_every_limit_counts_visitors() -> None:
    zones = _values("nginx.conf", "limit_req_zone") + _values("nginx.conf", "limit_conn_zone")
    # One limit is for all visitors together: the documents that wait in memory (ADR-058).
    zones.remove("$server_name zone=ssra_documents:1m")
    assert len(zones) == 5
    assert {zone.split()[0] for zone in zones} == {"$ssra_visitor"}


def test_the_documents_that_wait_at_the_entrance_fit_in_its_memory() -> None:
    (limit,) = (v for v in _values("nginx.conf", "limit_conn") if v.startswith("ssra_documents "))
    sizes = (v for v in _values("nginx.conf", "client_max_body_size") if v.endswith("m"))
    largest = max(int(size.removesuffix("m")) for size in sizes)
    edge = _production()["services"]["edge-gateway"]
    memory = {
        mount.split(":")[0]: int(mount.rpartition("size=")[2].split(",")[0].removesuffix("m"))
        for mount in edge["tmpfs"]
    }
    assert int(limit.split()[1]) * largest + 32 <= memory["/tmp"]  # noqa: S108 - in the container
    whole = int(edge["deploy"]["resources"]["limits"]["memory"].removesuffix("M"))
    assert sum(memory.values()) + 128 <= whole


def test_the_services_get_the_address_that_the_limits_use() -> None:
    passed_on = [v for v in _values("nginx.conf", "proxy_set_header") if "X-Forwarded-For" in v]
    assert len(passed_on) == len(_values("nginx.conf", "proxy_pass"))
    assert set(passed_on) == {"X-Forwarded-For $remote_addr"}
    # The entrance sends one address, so the web server takes the first one from the right. An older
    # settings file cannot say otherwise. In the other stacks the operator knows what is in front.
    hops = "SSRA_TRUSTED_PROXY_HOPS"
    assert _production()["services"]["frontend"]["environment"][hops] == "1"
    assert _yaml(COMPOSE / BASE)["services"]["frontend"]["environment"][hops] == f"${{{hops}:-}}"


# --- TLS ------------------------------------------------------------------------------------------


def test_production_ends_tls_1_3_and_nothing_older() -> None:
    mounts = _mounts(_production())
    (folder,) = (v for v in _values("nginx.conf", "include") if "server.d" in v)
    (place,) = (p for p in mounts if Path(p).parent == Path(folder).parent)
    assert (COMPOSE / mounts[place]).resolve() == EDGE / "tls.conf"
    assert _values("tls.conf", "listen") == ["8443 ssl"]
    assert _values("tls.conf", "ssl_protocols") == ["TLSv1.3"]
    for directive in ("ssl_certificate", "ssl_certificate_key"):
        (file,) = _values("tls.conf", directive)
        assert mounts[str(Path(file).parent)] == "/run/ssra-edge-tls"
    assert [path.name for path in EDGE.glob("*.template")] == []


def test_nothing_covers_what_the_entrance_mounts() -> None:
    """In the image, /var/run leads to /run. Podman may mount it last, over a folder in /run."""
    stack = _production()
    in_memory = {
        re.sub("^/var/run", "/run", place.split(":")[0])
        for place in stack["services"]["edge-gateway"]["tmpfs"]
    }
    assert "/run" in in_memory
    covered = {p for p in _mounts(stack) if any(map(Path(p).is_relative_to, in_memory))}
    assert covered == set()


def test_the_local_stack_has_no_certificate_and_does_not_ask_for_one() -> None:
    assert list(_mounts(_yaml(COMPOSE / BASE))) == ["/etc/nginx/nginx.conf"]
    assert _values("nginx.conf", "listen") == ["8080"]


def test_hsts_comes_from_the_place_where_tls_ends_and_binds_one_host_only() -> None:
    """Whether the whole domain follows is for its owner to decide."""
    (header,) = (v for v in _values("nginx.conf", "add_header") if "Strict-Transport" in v)
    assert header == "Strict-Transport-Security $ssra_hsts always"
    text = (EDGE / "nginx.conf").read_text(encoding="utf-8")
    chosen = re.search(r"map \$https \$ssra_hsts \{(.*?)\}", text, re.S)
    assert chosen is not None
    assert chosen[1].split() == ["default", '"";', "on", '"max-age=63072000";']
    assert "Strict-Transport-Security" in _values("nginx.conf", "proxy_hide_header")


def test_plain_http_is_for_this_computer_only() -> None:
    ports = _production()["services"]["edge-gateway"]["ports"]
    assert ports == [
        "127.0.0.1:${SSRA_EDGE_PORT:-8088}:8080",
        "${SSRA_EDGE_TLS_ADDRESS:-127.0.0.1}:${SSRA_EDGE_TLS_PORT:-8443}:8443",
    ]


# --- Tiers ----------------------------------------------------------------------------------------


def test_no_service_of_the_edge_tier_is_on_the_data_tier() -> None:
    services = _production()["services"]
    edge = {name for name, service in services.items() if "edge_net" in _networks(service)}
    data = {name for name, service in services.items() if "data_net" in _networks(service)}
    assert edge == {"edge-gateway", "frontend", "console", "channel-gateway"}
    assert {"postgres", "valkey", "nats"} <= data
    assert edge & data == set()


def test_only_the_edge_tier_has_a_way_out() -> None:
    for stack in (_yaml(COMPOSE / BASE), _production()):
        ways_out = {n for n, network in stack["networks"].items() if not network.get("internal")}
        assert ways_out == {"edge_net"}


def _addresses(part: object) -> Iterator[str]:
    """Yield the host of every address in this part of a Compose file."""
    if isinstance(part, dict):
        part = list(part.values())
    if isinstance(part, list):
        for item in part:
            yield from _addresses(item)
    elif isinstance(part, str):
        for address in re.findall(r"(?:https?|rediss?|postgresql)://[\w.-]+", part):
            yield urlsplit(address).hostname or ""


# The Compose files give these services an address that their code does not use. When that changes, put
# the service on the network of the other one and into infra/security/listeners.yaml.
NAMED_BUT_NOT_ASKED = (
    (
        "api",
        "valkey",
        "services/api/src/**/*.py",
        r"create_(?:async_)?engine\(|ReplayStore|Valkey\w*\(|StopSwitch|nats\.connect",
    ),
    ("console", "api", "apps/console/**/*.[jt]s", r"env\.INTERNAL_\w+_URL"),
)


@pytest.mark.parametrize("production", [False, True])
def test_a_service_shares_a_network_with_every_service_that_its_settings_name(
    production: bool,
) -> None:
    stack = _production() if production else _yaml(COMPOSE / BASE)
    services = data_drill.with_values(stack["services"], ENV)
    named = {
        (name, host)
        for name, service in services.items()
        for host in _addresses([service.get("environment", {}), service.get("command", [])])
        if host in services and host != name
    }
    named -= {(name, host) for name, host, _, _ in NAMED_BUT_NOT_ASKED}
    assert {("frontend", "agent-runtime"), ("keycloak", "postgres")} <= named
    for name, host in named:
        assert _networks(services[name]) & _networks(services[host]), f"{name} -> {host}"


@pytest.mark.parametrize(("name", "host", "sources", "opens"), NAMED_BUT_NOT_ASKED)
def test_a_service_without_a_network_opens_no_connection(
    name: str, host: str, sources: str, opens: str
) -> None:
    files = [path for path in ROOT.glob(sources) if "node_modules" not in path.parts]
    assert files
    assert [p.name for p in files if re.search(opens, p.read_text(encoding="utf-8"))] == []
    services = _production()["services"]
    assert not _networks(services[name]) & _networks(services[host])


# Prometheus also asks for these. They belong to no stack that has a Prometheus.
ELSEWHERE = {
    "ssra-qdrant",
    "valkey-exporter",
    "node-exporter",
    "dcgm-exporter",
    "ssra-vllm-sunflower-fp8",
    "ssra-vllm-reasoner",
}


@pytest.mark.parametrize("name", ["routes.yaml", "routes.vllm-fp8.yaml"])
def test_the_routes_name_a_port_on_which_the_model_listens(name: str) -> None:
    model = urlsplit(_yaml(ROOT / "infra" / "gateway" / name)["spec"]["llm"]["upstream"])
    listed = _yaml(ROOT / "infra" / "security" / "listeners.yaml")
    ports = {p for f in (BASE, OVERLAY) for p in listed[f].get(model.hostname, {})}
    assert str(model.port) in ports


@pytest.mark.parametrize("realm", ["ssra-realm.json", "ssra-realm.dev.json"])
def test_keycloak_has_a_way_out_before_it_asks_another_provider(realm: str) -> None:
    """Without one, each sign-in through the national provider would fail (ADR-057, OQ-005)."""
    providers = json.loads((ROOT / "infra" / "keycloak" / realm).read_text(encoding="utf-8"))
    is_asked = any(p.get("enabled", True) for p in providers["identityProviders"])
    for stack in (_yaml(COMPOSE / BASE), _production()):
        networks = _networks(stack["services"]["keycloak"])
        has_way_out = any(not stack["networks"][n].get("internal") for n in networks)
        assert has_way_out or not is_asked


def test_prometheus_and_the_probes_reach_what_they_ask() -> None:
    stack = _production()
    found_on: dict[str, set[str]] = {}
    for name, service in stack["services"].items():
        networks = service.get("networks", {})
        for network in networks:
            own = (networks[network] or {}) if isinstance(networks, dict) else {}
            for alias in (name, *own.get("aliases", [])):
                found_on.setdefault(alias, set()).add(network)
    asked = {("prometheus", "alertmanager"), ("prometheus", "blackbox-exporter")}
    for file in ("prometheus.yml", "scrape-agentgateway-prod-tls.yml"):
        for job in _yaml(OBSERVABILITY / file)["scrape_configs"]:
            asker = "blackbox-exporter" if job["job_name"] == "blackbox-http" else "prometheus"
            targets = [t for config in job.get("static_configs", []) for t in config["targets"]]
            asked |= {(asker, re.sub(r"^http://", "", t).split(":")[0]) for t in targets}
    asked -= {("prometheus", host) for host in {*ELSEWHERE, "localhost"}}
    assert ("blackbox-exporter", "ssra-frontend") in asked
    for asker, host in asked:
        assert host in found_on, host
        assert _networks(stack["services"][asker]) & found_on[host], f"{asker} -> {host}"


# --- The list of listeners ------------------------------------------------------------------------


type Change = Callable[[dict[str, Any]], object]


def _verify(change: Change = lambda _: None) -> None:
    """Run the check on the real files after one change."""
    parts = copy.deepcopy(
        {
            "list": _yaml(ROOT / "infra" / "security" / "listeners.yaml"),
            "files": {path.name: _yaml(path) for path in sorted(COMPOSE.glob("*.yml"))},
            "nft": (EDGE / "nftables-sovereign.conf").read_text(encoding="utf-8"),
        }
    )
    change(parts)
    verifier.verify_listeners(parts["list"], parts["files"])
    verifier.verify_tiers(parts["list"], parts["files"], parts["nft"])


def _service(parts: dict[str, Any], name: str, file: str = BASE) -> dict[str, Any]:
    return parts["files"][file]["services"][name]


def test_every_listener_is_listed_and_every_tier_has_its_reason() -> None:
    _verify()


WRONG_LISTENERS: list[tuple[Change, str]] = [
    (lambda p: _service(p, "nats")["ports"].append("127.0.0.1:1:1"), "nats 1 is not in"),
    (lambda p: _service(p, "loki").update(expose=["3100", "99"]), "loki 99 is not in"),
    (lambda p: _service(p, "loki").pop("expose"), "no stack has loki 3100"),
    (lambda p: p["list"][BASE].pop("valkey"), "valkey 6379 is not in"),
    (
        lambda p: _service(p, "postgres").update(ports=["5432:5432"]),
        "postgres 5432 is published at",
    ),
    (
        lambda p: _service(p, "postgres").update(ports=["127.0.0.1:${X:-5432}:5432"]),
        "postgres 5432 is published at",
    ),
    (
        lambda p: (
            _service(p, "valkey").update(ports=["10.0.0.1:6379:6379"]),
            p["list"][BASE]["valkey"]["6379"].update(published=["10.0.0.1:6379"]),
        ),
        "valkey 6379 must be published at 127.0.0.1",
    ),
    (
        lambda p: (
            _service(p, "valkey").update(ports=["${A:-127.0.0.1}:6379:6379"]),
            p["list"][BASE]["valkey"]["6379"].update(published=["${A:-127.0.0.1}:6379"]),
        ),
        "valkey 6379 must be published at 127.0.0.1",
    ),
    (
        lambda p: _service(p, "nats").update(ports=[{"target": 4222, "published": 4222}]),
        "nats: write a port as text",
    ),
    (lambda p: _service(p, "api").update(network_mode="host"), "api: network_mode"),
    (lambda p: p["list"][BASE]["api"]["8000"].update(why=" "), "api 8000 needs a reason"),
    (
        lambda p: p["files"].update({"docker-compose.new.yml": {"services": {}}}),
        "docker-compose.new.yml",
    ),
]


@pytest.mark.parametrize(("change", "says"), WRONG_LISTENERS)
def test_the_check_names_a_listener_that_nobody_approved(change: Change, says: str) -> None:
    with pytest.raises(AssertionError, match=re.escape(says)):
        _verify(change)


WRONG_TIERS: list[tuple[Change, str]] = [
    (
        lambda p: _service(p, "console")["networks"].append("data_net"),
        "console joins the edge and the data tier",
    ),
    (
        lambda p: _service(p, "console")["networks"].append("app_net"),
        "console is on app_net, but the list names no connection there",
    ),
    (
        lambda p: _service(p, "nats", OVERLAY).update(networks=["app_net"]),
        "nats is on app_net, but the list names no connection there",
    ),
    (
        lambda p: _service(p, "switches", OVERLAY).update(networks=["ops_net"]),
        "switches cannot reach valkey: both have to be on data_net",
    ),
    (
        lambda p: p["list"][BASE]["valkey"]["6379"]["from"]["data_net"].append("nobody"),
        "no stack has the client nobody",
    ),
    (lambda p: _service(p, "nats").pop("networks"), "nats names no network"),
    (lambda p: p["files"][BASE]["networks"]["ops_net"].pop("internal"), "ops_net"),
    (
        lambda p: p["files"][OVERLAY]["networks"]["data_net"].update(internal=False),
        "data_net",
    ),
    (
        lambda p: p.update(nft=p["nft"].replace("dport { 5432", "dport { 22, 5432")),
        "nftables-sovereign.conf",
    ),
    (
        lambda p: p.update(nft=p["nft"].replace("dport 8443", "dport { 8080, 8443 }")),
        "nftables-sovereign.conf",
    ),
    (lambda p: p.update(nft=p["nft"].replace(', "br-ops"', "")), "nftables-sovereign.conf"),
]


@pytest.mark.parametrize(("change", "says"), WRONG_TIERS)
def test_the_check_names_a_service_that_reaches_too_much_or_too_little(
    change: Change, says: str
) -> None:
    with pytest.raises(AssertionError, match=re.escape(says)):
        _verify(change)


# --- The drill ------------------------------------------------------------------------------------


def test_the_drill_starts_the_entrance_of_the_production_stack() -> None:
    drill, real = edge_drill.drill_stack(Path("/drill")), _production()
    edge, model = drill["services"]["edge-gateway"], real["services"]["edge-gateway"]
    for key in ("image", "user", "read_only", "cap_drop", "tmpfs", "networks", "healthcheck"):
        assert edge[key] == model[key], key
    assert [v.split(":")[1:] for v in edge["volumes"]] == [[p, "ro"] for p in _mounts(real)]
    mounted = {Path(volume.split(":")[0]).resolve() for volume in edge["volumes"]}
    assert {EDGE / "nginx.conf", EDGE / "tls.conf"} <= mounted
    for name, service in drill["services"].items():
        assert "ports" not in service, name
        if name not in edge_drill.GUESTS:
            assert service["networks"] == real["services"][name]["networks"], name
    for network, settings in drill["networks"].items():
        assert settings.get("internal") == real["networks"][network].get("internal"), network


def test_ci_runs_the_drill() -> None:
    job = _yaml(ROOT / ".github" / "workflows" / "ci.yml")["jobs"]["production-data"]
    steps = [step.get("run", "") for step in job["steps"]]
    assert "uv run python tools/drill_edge.py" in steps


@pytest.mark.parametrize(
    ("line", "ports"),
    [
        ("00000000:1F90 00000000:0000 0A", {8080}),
        ("0100007F:1F90 00000000:0000 0A", set()),
        ("0B00007F:A001 00000000:0000 0A", set()),
        ("00000000000000000000000000000000:20FB 0:0 0A", {8443}),
        ("00000000000000000000000001000000:20FB 0:0 0A", set()),
        ("0000000000000000FFFF00000100007F:20FB 0:0 0A", set()),
        ("00000000:1F90 0200590A:0000 01", set()),
    ],
)
def test_the_drills_find_the_ports_that_a_service_opens_for_others(
    line: str, ports: set[int]
) -> None:
    table = f"  sl  local_address rem_address   st tx_queue\n   0: {line} 00000000:00000000\n"
    assert data_drill.listening(table) == ports
