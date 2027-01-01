"""Start the entrance of the production stack with a synthetic certificate and check it (ADR-057).

    uv run python tools/drill_edge.py

nginx starts from the two Compose files, on the networks of the production stack and without published
ports. A small nginx stands in for each service behind it, for PostgreSQL and for Valkey. Two more are
a visitor and a load balancer. Afterwards nothing stays: no container, no network and no file.

It shares its code with `tools/drill_production_data.py`, and works with Docker and with Podman.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml
from drill_production_data import (
    Authority,
    DrillError,
    Engine,
    File,
    check,
    check_listeners,
    compose_file,
    prepared,
    production,
    remove,
    run,
    wait_for,
    write_files,
)

PROJECT = "ssra-edge-drill"
EDGE = "edge-gateway"
# The users of nginx in its container.
NGINX = 101
BEHIND = {"frontend": 3000, "console": 3001, "channel-gateway": 8002, "keycloak": 8080}
DATA = {"postgres": 5432, "valkey": 6379}
# Stands on the data tier, so it shows that the two places of DATA really listen.
ON_THE_DATA_TIER = "agent-runtime"
STAND_INS = (*BEHIND, *DATA, ON_THE_DATA_TIER)
GUESTS = ("visitor", "balancer")
PARTS = 6
STAND_IN = """
worker_processes 1;
pid /tmp/nginx.pid;
error_log /dev/stderr warn;
events { worker_connections 128; }
http {
    access_log off;
    client_body_temp_path /tmp/client_temp;
    proxy_temp_path /tmp/proxy_temp;
    fastcgi_temp_path /tmp/fastcgi_temp;
    uwsgi_temp_path /tmp/uwsgi_temp;
    scgi_temp_path /tmp/scgi_temp;
    server {
        %(listen)s
        default_type application/json;
        client_max_body_size 20m;
        # The web servers send this header too, and the entrance has to replace it.
        add_header Strict-Transport-Security "max-age=1; includeSubDomains; preload";
        location / {
            return 200 '{"service":"$hostname","address":"$http_x_forwarded_for","scheme":"$http_x_forwarded_proto"}';
        }
        location = /api/chat/stream {
            default_type text/event-stream;
            limit_rate_after 1;
            limit_rate 40;
            return 200 "%(parts)s";
        }
    }
}
"""


def drill_stack(folder: Path) -> dict[str, Any]:
    """Return one Compose file with the real entrance and the stand-ins on their real networks."""
    env = {
        "POSTGRES_PASSWORD": "unused",
        "KEYCLOAK_ADMIN_PASSWORD": "unused",
        "SSRA_EDGE_TLS_DIR": str(folder / "tls"),
        "SSRA_EDGE_TRUSTED_PROXIES_FILE": str(folder / "trusted-proxies.conf"),
    }
    stack = production()
    edge = prepared(stack, EDGE, env, PROJECT)
    edge["depends_on"] = {name: {"condition": "service_started"} for name in STAND_INS}
    networks = {name: stack["services"][name]["networks"] for name in STAND_INS}
    services = {
        name: {
            "image": edge["image"],
            "container_name": f"{PROJECT}-{name}",
            "hostname": name,
            "user": edge["user"],
            "read_only": True,
            "tmpfs": ["/tmp:rw,noexec,nosuid,size=8m"],  # noqa: S108
            "cap_drop": ["ALL"],
            "security_opt": ["no-new-privileges:true"],
            "volumes": [
                f"{folder}/stand-in.conf:/etc/nginx/nginx.conf:ro",
                f"{folder}/authority:/drill:ro",
            ],
            "networks": networks.get(name, ["edge_net"]),
        }
        for name in (*STAND_INS, *GUESTS)
    }
    return compose_file(stack, {**services, EDGE: edge}, env, PROJECT)


def stand_in() -> str:
    """Return the configuration of a stand-in, which listens on every port that one of them needs."""
    ports = sorted({*BEHIND.values(), *DATA.values()})
    return STAND_IN % {
        "listen": " ".join(f"listen {port};" for port in ports),
        "parts": "".join(f"data: part {n} {'.' * 24}\\n\\n" for n in range(1, PARTS + 1)),
    }


# --- Requests -------------------------------------------------------------------------------------


def curl(engine: Engine, who: str, *args: str) -> tuple[int, str]:
    """Run curl in the container of a guest. It trusts the authority of this run only."""
    common = ("--silent", "--show-error", "--max-time", "20", "--cacert", "/drill/ca.crt")
    done = engine("exec", f"{PROJECT}-{who}", "curl", *common, *args)
    return done.returncode, done.stdout


def url(path: str, *, tls: bool = True) -> str:
    return f"https://{EDGE}:8443{path}" if tls else f"http://{EDGE}:8080{path}"


def stating(address: str) -> tuple[str, str]:
    return "--header", f"X-Forwarded-For: {address}"


def seen(engine: Engine, who: str, *args: str, path: str = "/") -> dict[str, str]:
    """Return what the service behind the entrance was told about a request."""
    _, text = curl(engine, who, *args, url(path))
    try:
        return json.loads(text)
    except ValueError:
        raise DrillError(f"{path}: no service answered\n{text[-2000:]}") from None


def statuses(engine: Engine, who: str, addresses: list[str]) -> list[str]:
    """Ask for the sign-in page once for each of these stated addresses, as fast as one can."""
    args: list[str] = []
    for address in addresses:
        each = ("--silent", "--cacert", "/drill/ca.crt", "--output", "/dev/null")
        args += [
            *(("--next",) if args else ()),
            *each, "--write-out", r"%{http_code}\n", *stating(address), url("/signin"),
        ]  # fmt: skip
    return curl(engine, who, *args)[1].split()


def address_of(engine: Engine, name: str) -> str:
    form = "{{range .NetworkSettings.Networks}}{{.IPAddress}} {{end}}"
    (address,) = engine.inspect(form, name).split()
    return address


# --- The checks -----------------------------------------------------------------------------------


def check_tls(engine: Engine) -> None:
    code, text = curl(engine, "visitor", "--verbose", "--tlsv1.3", url("/"))
    agreed = re.search(r"SSL connection using (.*)", text)
    good = not code and agreed is not None and "TLSv1.3" in agreed[1]
    check("A visitor gets TLS 1.3", good and "X25519MLKEM768" in text, text)
    code, text = curl(engine, "visitor", "--tls-max", "1.2", url("/"))
    check("TLS 1.2 is refused", code != 0 and "protocol version" in text, text)
    plain = url("/").replace("https:", "http:")
    _, text = curl(engine, "visitor", "--write-out", "%{http_code}", plain)
    refused = text.endswith("400") and '"service"' not in text
    check("Plain HTTP on the port for TLS is refused", refused, text)

    def hsts(**where: bool) -> list[str]:
        _, text = curl(
            engine, "visitor", "--dump-header", "-", "--output", "/dev/null", url("/", **where)
        )
        return re.findall(r"(?i)^strict-transport-security: *(.*?)\r?$", text, re.M)

    found = hsts(), hsts(tls=False)
    check("HSTS comes over TLS only, for one host", found == (["max-age=63072000"], []), str(found))


def check_routes(engine: Engine) -> None:
    for path, service in {
        "/": "frontend",
        "/console/en": "console",
        "/v1/webhooks/inbound": "channel-gateway",
        "/realms/ssra/account": "keycloak",
    }.items():
        told = seen(engine, "visitor", path=path)
        good = (told["service"], told["scheme"]) == (service, "https")
        check(f"{path} reaches {service}", good, str(told))
    for path, status in {
        "/realms/master/": "404",
        "/realms/master/protocol/openid-connect/auth": "404",
        "/metrics": "403",
        "/v1/turns": "404",
    }.items():
        _, text = curl(engine, "visitor", "--write-out", "%{http_code}", url(path))
        check(f"{path} is closed", text.endswith(status) and '"service"' not in text, text)


def check_documents(engine: Engine) -> None:
    for size, status in ((9_000_000, "200"), (12_000_000, "413")):
        ask = f"curl --silent --cacert /drill/ca.crt --data-binary @- {url('/api/documents/check')}"
        script = f"head -c {size} /dev/zero | {ask} --output /dev/null --write-out '%{{http_code}}'"
        shown = engine.inside("visitor", script).stdout
        check(f"A document of {size} bytes gets {status}", shown.strip() == status, shown)


def check_stream(engine: Engine) -> None:
    """The stand-in writes slowly. If the entrance waited for the end, all parts would come at once."""
    line = f"curl --silent --no-buffer --cacert /drill/ca.crt {url('/api/chat/stream')}"
    script = f"""{line} | while read -r word part rest; do
        [ "$word" = data: ] && read -r now _ < /proc/uptime && echo "$now"; done"""
    shown = engine.inside("visitor", script).stdout
    times = [float(word) for word in shown.split()]
    good = len(times) == PARTS and times[-1] - times[0] > 2 and times[1] < times[-1] - 1
    check("A streaming answer arrives in parts", good, shown)


def check_nobody_is_named(engine: Engine) -> None:
    told = seen(engine, "balancer", *stating("198.51.100.7"))
    own = address_of(engine, "balancer")
    check("While no proxy is named, nobody is believed", told["address"] == own, str(told))


def check_named_proxy(engine: Engine, names: Path) -> None:
    names.write_text(f"set_real_ip_from {address_of(engine, 'balancer')};\n", encoding="utf-8")
    engine.must("exec", f"{PROJECT}-{EDGE}", "nginx", "-s", "reload")

    def believed() -> bool:
        return seen(engine, "balancer", *stating("198.51.100.7"))["address"] == "198.51.100.7"

    wait_for("the named proxy is believed", believed)
    check("A named proxy states the address of its visitor", True)
    told = seen(engine, "balancer", *stating("203.0.113.5, 198.51.100.7"))
    good = told["address"] == "198.51.100.7"
    check("A visitor behind it cannot add an address of their own", good, str(told))
    told = seen(engine, "visitor", *stating("198.51.100.7"))
    good = told["address"] == address_of(engine, "visitor")
    check("Somebody who is not named is not believed", good, str(told))

    first = statuses(engine, "balancer", ["198.51.100.1"] * 60)
    second = statuses(engine, "balancer", ["198.51.100.2"] * 5)
    shown = f"{first}\n{second}"
    check("One visitor behind the proxy meets the limit", {"200", "429"} == set(first), shown)
    check("Another one has a limit of their own", second == ["200"] * 5, shown)
    shown = statuses(engine, "visitor", [f"198.51.100.{n}" for n in range(1, 61)])
    good = {"200", "429"} == set(shown)
    check("Somebody who is not named gets one limit for 60 stated addresses", good, str(shown))

    one_line = statuses(engine, "balancer", [f"2001:db8:0:1::{n:x}" for n in range(1, 61)])
    other_line = statuses(engine, "balancer", ["2001:db8:0:2::1"] * 5)
    good = {"200", "429"} == set(one_line) and other_line == ["200"] * 5
    check("One IPv6 network of 64 bits has one limit", good, f"{one_line}\n{other_line}")
    mapped = statuses(engine, "balancer", [f"::ffff:192.0.2.{n}" for n in range(1, 41)])
    check("IPv4 addresses written as IPv6 stay apart", mapped == ["200"] * 40, str(mapped))


def check_tiers(engine: Engine) -> None:
    places = {name: (address_of(engine, name), port) for name, port in DATA.items()}

    def opens(who: str, host: str, port: int) -> bool:
        return not engine.inside(who, f"nc -z -w 2 {host} {port}").returncode

    for name, (address, port) in places.items():
        good = opens(ON_THE_DATA_TIER, name, port) and opens(ON_THE_DATA_TIER, address, port)
        check(f"{ON_THE_DATA_TIER} on the data tier reaches {name}", good)
        for who in (EDGE, *(n for n in BEHIND if n != "keycloak")):
            reached = opens(who, name, port) or opens(who, address, port)
            check(f"{who} on the edge tier cannot reach {name}", not reached, address)
    shown = engine.inside(ON_THE_DATA_TIER, "ip route").stdout
    check(f"{ON_THE_DATA_TIER} has no way out", "default" not in shown and "dev" in shown, shown)


def certificate(authority: Authority) -> list[File]:
    text, key = authority.issue(EDGE, pkcs8=True)
    return [
        File("/run/tls/tls.crt", text + authority.text, 0, 0, "0444"),
        File("/run/tls/tls.key", key, NGINX, NGINX, "0400"),
    ]


def check_certificate(engine: Engine, folder: Path, image: str) -> None:
    new = Authority()
    write_files(engine, folder, certificate(new), image)
    (folder / "authority" / "ca.crt").write_text(new.text, encoding="utf-8")
    code, text = curl(engine, "visitor", url("/"))
    check("A new certificate does not count by itself", code != 0, text)
    engine.must("exec", f"{PROJECT}-{EDGE}", "nginx", "-s", "reload")
    wait_for("the new certificate", lambda: not curl(engine, "visitor", url("/"))[0])
    check("A new certificate counts after a reload", True)

    (folder / "tls" / "tls.key").unlink()
    engine.must("stop", f"{PROJECT}-{EDGE}")
    engine("start", f"{PROJECT}-{EDGE}")
    reason = 'cannot load certificate key "/etc/nginx/ssra/tls/tls.key"'
    wait_for(
        "the entrance says what is missing",
        lambda: reason in engine("logs", f"{PROJECT}-{EDGE}").stdout,
    )
    code, text = curl(engine, "visitor", url("/edge/healthz", tls=False))
    # Docker calls a stopped container "unhealthy", so look at the whole state.
    state = engine.state(EDGE)
    good = code != 0 and state != "running healthy"
    shown = f"{state}\n{text}"
    check("Without its key the entrance does not start, also not with plain HTTP", good, shown)


def drill(folder: Path) -> None:
    stack = drill_stack(folder)
    file = folder / "compose.yml"
    file.write_text(yaml.safe_dump(stack, sort_keys=False, width=1000), encoding="utf-8")
    (folder / "stand-in.conf").write_text(stand_in(), encoding="utf-8")
    # The file that names nobody, as production mounts it when the operator gives no other.
    names = folder / "trusted-proxies.conf"
    shipped = Path(__file__).resolve().parents[1] / "infra" / "edge" / "trusted-proxies.conf"
    names.write_text(shipped.read_text(encoding="utf-8"), encoding="utf-8")
    authority = Authority()
    (folder / "authority").mkdir()
    (folder / "authority" / "ca.crt").write_text(authority.text, encoding="utf-8")
    engine = Engine(file, PROJECT)
    print(f"drill with {engine.name}", flush=True)
    image = stack["services"][EDGE]["image"]
    remove(engine, stack)
    try:
        write_files(engine, folder, certificate(authority), image)
        engine.start(stack["services"])
        wait_for("the entrance is healthy", lambda: engine.state(EDGE) == "running healthy")
        check("The entrance runs and is healthy", True)
        check_listeners(engine, [EDGE])
        check_tls(engine)
        check_routes(engine)
        check_documents(engine)
        check_stream(engine)
        check_nobody_is_named(engine)
        check_named_proxy(engine, names)
        check_tiers(engine)
        check_certificate(engine, folder, image)
    except BaseException:
        lines = engine("logs", f"{PROJECT}-{EDGE}").stdout.splitlines()
        # Without the access log and the refused requests, which would hide the rest.
        print(f"--- {EDGE}: {engine.state(EDGE)}", flush=True)
        rest = [n for n in lines if not n.startswith("{") and "limiting requests" not in n]
        print("\n".join(rest)[-6000:], flush=True)
        raise
    finally:
        remove(engine, stack)


if __name__ == "__main__":
    sys.exit(run(PROJECT, drill))
