"""Start the data services of the production stack with synthetic certificates and check them (ADR-054).

    uv run python tools/drill_production_data.py [--volumes-of-root]

PostgreSQL, its log archiver, Valkey, NATS and Keycloak start from the two Compose files under the
project name `ssra-drill`, without published ports. The files of the OpenBao agent are written as
`infra/openbao/openbao-agent.hcl` describes them, with an authority and passwords made for this run.
Afterwards nothing stays: no container, no volume, no network, no image and no file.

Works with `docker compose` and, where there is no Docker, with `podman-compose`.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from pathlib import Path
from typing import Any, NamedTuple

import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "infra" / "compose"
FILES = ("docker-compose.yml", "docker-compose.prod.yml")
AGENT = ROOT / "infra" / "openbao" / "openbao-agent.hcl"
LISTENERS = ROOT / "infra" / "security" / "listeners.yaml"
STORE = ROOT / "libs" / "ssra_security" / "src" / "ssra_security" / "replay_store.py"
PROJECT = "ssra-drill"
SERVICES = ("postgres", "postgres-wal-archiver", "valkey", "nats", "keycloak")
KEYCLOAK_MEMORY = "1300M"
START_SECONDS = 300
# The states that the conditions of `depends_on` ask for.
READY = {
    "service_started": "running",
    "service_healthy": "running healthy",
    "service_completed_successfully": "exited 0",
}
# Compose replaces these lists. It joins all others.
REPLACED_LISTS = frozenset({"command", "entrypoint", "test"})
# Lists with one entry for each folder of the container, and the part of the entry that names it.
_BY_TARGET = {"volumes": 1, "tmpfs": 0}
# Every service that reads a secret is in this group (docs/runbooks/configuration.md).
SECRETS_GROUP = 10001
_VARIABLE = re.compile(r"(?<!\$)\$\{(\w+)(?:(:?[-?+])([^${}]*))?\}")


class DrillError(Exception):
    """A service did not do what production needs."""


# --- The Compose files -------------------------------------------------------------------------


def merged(base: Any, over: Any, key: str = "") -> Any:
    """Join two parts of Compose files as Compose does: a later volume takes the place of an earlier
    one with the same target."""
    if isinstance(base, dict) and isinstance(over, dict):
        both: dict[str, Any] = {**base, **over}
        return {
            k: merged(base[k], over[k], k) if k in base and k in over else value
            for k, value in both.items()
        }
    if isinstance(base, list) and isinstance(over, list) and key not in REPLACED_LISTS:
        if key in _BY_TARGET:
            targets = {_target(entry, key) for entry in over}
            base = [entry for entry in base if _target(entry, key) not in targets]
        return [*base, *(item for item in over if item not in base)]
    return over


def _target(entry: str, key: str) -> str:
    return _VARIABLE.sub("", entry).split(":")[_BY_TARGET[key]]


def with_values(part: Any, env: Mapping[str, str]) -> Any:
    """Put the values in the place of `${NAME:-default}`, from the inside to the outside.

    podman-compose 1.3.0 leaves `${NAME:+text}` as it is, so this has to do it.
    """
    if isinstance(part, dict):
        return {k: with_values(v, env) for k, v in part.items()}
    if isinstance(part, list):
        return [with_values(v, env) for v in part]
    if not isinstance(part, str):
        return part

    def value(match: re.Match[str]) -> str:
        name, kind, default = match.groups()
        found = env.get(name, "")
        if (kind or "").endswith("+"):
            return default if found else ""
        if not found and (kind or "").endswith("?"):
            raise DrillError(f"the Compose files need {name}")
        return found or default or ""

    while (filled := _VARIABLE.sub(value, part)) != part:
        part = filled
    return part


def production() -> dict[str, Any]:
    """Return the two files of the production stack as one, with the variables still in it."""
    base, overlay = (yaml.safe_load((COMPOSE / name).read_text(encoding="utf-8")) for name in FILES)
    return merged(base, overlay)


def resolved(env: Mapping[str, str]) -> dict[str, Any]:
    """Return one Compose file with the data services and whatever they wait for.

    Changed for the drill: what `prepared` says, and less memory for Keycloak.
    """
    stack = production()
    wanted = list(SERVICES)
    for name in wanted:
        wanted += [d for d in stack["services"][name].get("depends_on", {}) if d not in wanted]
    services = {name: prepared(stack, name, env, PROJECT) for name in wanted}
    services["keycloak"]["deploy"]["resources"]["limits"]["memory"] = KEYCLOAK_MEMORY
    return compose_file(stack, services, env, PROJECT)


def prepared(
    stack: dict[str, Any], name: str, env: Mapping[str, str], project: str
) -> dict[str, Any]:
    """Return a service for a drill.

    It has no published ports and no limit for processors, because a small computer has fewer.
    """
    service = {
        k: with_values(v, env)
        for k, v in stack["services"][name].items()
        if k not in {"ports", "profiles"}
    }
    service["container_name"] = f"{project}-{name}"
    service.get("deploy", {}).get("resources", {}).get("limits", {}).pop("cpus", None)
    service["volumes"] = [_from_here(volume) for volume in service.get("volumes", [])]
    service["security_opt"] = [
        f"seccomp:{_from_here(rule.removeprefix('seccomp:'))}" if "seccomp:" in rule else rule
        for rule in service["security_opt"]
    ]
    if "build" in service:
        service["image"] = f"localhost/{project}-{name}"
        service["build"]["context"] = str((COMPOSE / service["build"]["context"]).resolve())
    return service


def compose_file(
    stack: dict[str, Any], services: dict[str, Any], env: Mapping[str, str], project: str
) -> dict[str, Any]:
    """Return a Compose file with these services and with what they use. The networks are those of
    the production stack, without the fixed names of their bridges."""
    used = {net for service in services.values() for net in service.get("networks", [])}
    files_used = {name for service in services.values() for name in service.get("secrets", [])}
    return {
        "name": project,
        "services": services,
        "networks": {
            net: {k: v for k, v in stack["networks"][net].items() if k != "driver_opts"}
            for net in sorted(used)
        },
        "secrets": {name: with_values(stack["secrets"][name], env) for name in sorted(files_used)},
        "volumes": {name: {} for name in sorted(named_volumes(services))},
    }


def _from_here(path: str) -> str:
    return str(COMPOSE.resolve() / path) if path.startswith(".") else path


def named_volumes(services: Mapping[str, Any]) -> set[str]:
    sources = {v.split(":")[0] for s in services.values() for v in s.get("volumes", [])}
    return {source for source in sources if "/" not in source}


# --- The files that the OpenBao agent writes -----------------------------------------------------


class File(NamedTuple):
    """A file with the owner and the mode that the service finds."""

    path: str
    text: str
    owner: int
    group: int
    mode: str


class Authority:
    """An internal authority that exists for one run."""

    def __init__(self) -> None:
        self._key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        self._name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "SSRA drill authority")])
        self.text = self._signed(self._name, self._key.public_key(), authority=True)

    def issue(self, name: str, *, pkcs8: bool) -> tuple[str, str]:
        """Return a certificate for a server and a client, and its key."""
        key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        form = serialization.PrivateFormat
        text = key.private_bytes(
            serialization.Encoding.PEM,
            form.PKCS8 if pkcs8 else form.TraditionalOpenSSL,
            serialization.NoEncryption(),
        ).decode()
        return self._signed(subject, key.public_key(), authority=False, host=name), text

    def _signed(
        self, subject: x509.Name, key: rsa.RSAPublicKey, *, authority: bool, host: str = ""
    ) -> str:
        now = dt.datetime.now(dt.UTC)
        usage = dict.fromkeys(
            (
                "content_commitment",
                "data_encipherment",
                "key_agreement",
                "encipher_only",
                "decipher_only",
            ),
            False,
        )
        certificate = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(self._name)
            .public_key(key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(hours=24))
            .add_extension(x509.BasicConstraints(ca=authority, path_length=None), critical=True)
            .add_extension(
                x509.KeyUsage(
                    digital_signature=not authority,
                    key_encipherment=not authority,
                    key_cert_sign=authority,
                    crl_sign=authority,
                    **usage,
                ),
                critical=True,
            )
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key), critical=False)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self._key.public_key()),
                critical=False,
            )
        )
        if not authority:
            certificate = certificate.add_extension(
                x509.SubjectAlternativeName([x509.DNSName(host)]), critical=False
            ).add_extension(
                x509.ExtendedKeyUsage(
                    [ExtendedKeyUsageOID.SERVER_AUTH, ExtendedKeyUsageOID.CLIENT_AUTH]
                ),
                critical=False,
            )
        signed = certificate.sign(self._key, hashes.SHA384())
        return signed.public_bytes(serialization.Encoding.PEM).decode()


_TEMPLATE = re.compile(
    r'^template \{\s*destination\s*=\s*"(?P<path>[^"]+)"\s*perms\s*=\s*"(?P<mode>\d+)"'
    r'.*?contents\s*=\s*(?P<contents>"(?:[^"\\]|\\.)*")\s*\}',
    re.M | re.S,
)
_MORE_FILES = re.compile(r'\.(Key|CA) \| writeToFile "([^"]+)" "(\d*)" "(\d*)" "(\d+)"')


def agent_files(text: str, authority: Authority, passwords: Mapping[str, str]) -> Iterator[File]:
    """Yield the files that the agent writes from these templates.

    The agent runs as root. A secret gets the group of its folder.
    """
    for template in _TEMPLATE.finditer(text):
        path, contents = template["path"], json.loads(template["contents"])
        if name := re.search(r'"common_name=([\w-]+)"', contents):
            certificate, key = authority.issue(
                name[1], pkcs8='"private_key_format=pkcs8"' in contents
            )
            yield File(path, certificate + authority.text, 0, 0, template["mode"])
            for what, where, owner, its_group, mode in _MORE_FILES.findall(contents):
                body = key if what == "Key" else authority.text
                yield File(where, body, int(owner or 0), int(its_group or 0), mode)
        elif "pki_int/cert/ca" in contents:
            yield File(path, authority.text, 0, 0, template["mode"])
        elif field := re.search(
            r'secret/data/ssra/prod/(\w+)" \}\}(.*)\{\{ end \}\}', contents, re.S
        ):
            # `passwords` has one value for each place in OpenBao, and one for a field that differs.
            secret = field[2]
            for name in set(re.findall(r"\{\{ \.Data\.data\.(\w+) \}\}", secret)):
                value = passwords.get(f"{field[1]}.{name}", passwords.get(field[1], ""))
                secret = secret.replace(f"{{{{ .Data.data.{name} }}}}", value)
            yield File(path, secret, 0, SECRETS_GROUP, template["mode"])


# --- The container engine --------------------------------------------------------------------------


class Engine:
    """Docker with its Compose plugin, or Podman with podman-compose."""

    def __init__(self, file: Path, project: str = PROJECT) -> None:
        self.project = project
        self.is_docker = (
            shutil.which("docker") is not None
            and not _run(["docker", "compose", "version"]).returncode
        )
        self.name = "docker" if self.is_docker else "podman"
        command = ["docker", "compose"] if self.is_docker else ["podman-compose"]
        self._compose = [*command, "-p", project, "-f", str(file)]

    def compose(self, *args: str, seconds: int = START_SECONDS + 60) -> None:
        """Run a command of Compose. podman-compose waits for ever for a service that has ended."""
        try:
            done = _run([*self._compose, *args], seconds)
        except subprocess.TimeoutExpired:
            raise DrillError(f"compose {args[0]}: not finished after {seconds} s") from None
        if done.returncode:
            raise DrillError(f"compose {args[0]} failed:\n{done.stdout[-3000:]}")

    def __call__(self, *args: str) -> subprocess.CompletedProcess[str]:
        return _run([self.name, *args])

    def must(self, *args: str) -> str:
        done = self(*args)
        if done.returncode:
            raise DrillError(f"{self.name} {args[0]} failed:\n{done.stdout[-3000:]}")
        return done.stdout.strip()

    def inside(self, service: str, script: str, **env: str) -> subprocess.CompletedProcess[str]:
        """Run a shell line in the container of a service."""
        variables = [part for k, v in env.items() for part in ("--env", f"{k}={v}")]
        return self("exec", *variables, f"{self.project}-{service}", "sh", "-c", script)

    def state(self, service: str) -> str:
        """Return for example `running healthy` or `exited 0`."""
        text = (
            '{{.State.Status}} {{if eq .State.Status "exited"}}{{.State.ExitCode}}'
            "{{else if .State.Health}}{{.State.Health.Status}}{{end}}"
        )
        return self.inspect(text, service)

    def inspect(self, form: str, service: str) -> str:
        """Return what the engine knows about a container. Podman may print a warning before it."""
        shown = self("inspect", "--format", form, f"{self.project}-{service}").stdout.strip()
        return shown.rpartition("\n")[2]

    def start(self, services: Mapping[str, Any]) -> None:
        """Start every service when the ones that it waits for are ready."""
        if self.is_docker:
            self.compose("up", "--detach", "--wait", "--wait-timeout", str(START_SECONDS))
            return
        # podman-compose does not wait, so the order comes from here.
        self.compose("up", "--no-start")
        waiting = dict(services)

        def next_ones() -> bool:
            for name, service in list(waiting.items()):
                needs = service.get("depends_on", {}).items()
                if all(self.state(other) == READY[need["condition"]] for other, need in needs):
                    self.must("start", f"{self.project}-{name}")
                    del waiting[name]
            return not waiting

        wait_for("every service could start", next_ones, START_SECONDS)


def _run(command: list[str], seconds: int | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603
        command,
        cwd=ROOT,
        timeout=seconds,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        stdin=subprocess.DEVNULL,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def wait_for(what: str, ready: Callable[[], bool], seconds: int = 60) -> None:
    end = time.monotonic() + seconds
    while not ready():
        if time.monotonic() > end:
            raise DrillError(f"{what}: not after {seconds} s")
        time.sleep(1)


# --- The drill ------------------------------------------------------------------------------------


def write_files(engine: Engine, folder: Path, files: list[File], image: str) -> None:
    """Write the files and give them to their owners. Only root can do that, so a container does."""
    lines = ["set -e"]
    for file in files:
        path = folder / file.path.removeprefix("/run/")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        path.write_text(file.text, encoding="utf-8")
        inside = shlex.quote(f"/work/{path.relative_to(folder)}")
        lines.append(f"chown {file.owner}:{file.group} {inside}; chmod {file.mode} {inside}")
    engine.must(
        "run", "--rm", "--name", f"{engine.project}-files", "--network", "none", "--user", "0:0",
        "--volume", f"{folder}:/work", "--entrypoint", "sh", image, "-c", "\n".join(lines),
    )  # fmt: skip


def check(line: str, good: bool, shown: str = "") -> None:
    if not good:
        raise DrillError(f"{line}: no\n{shown[-2000:]}")
    print(f"ok    {line}", flush=True)


def check_postgres(engine: Engine, password: str) -> None:
    def ask(query: str, database: str = "ssra_cx", **env: str) -> tuple[int, str]:
        line = f'psql "dbname={database}" -XAtc {shlex.quote(query)}'
        done = engine.inside("postgres-wal-archiver", line, PGPASSWORD=password, **env)
        return done.returncode, done.stdout.strip()

    refusal = "connection requires a valid client certificate"
    code, text = ask("select 1", PGSSLCERTMODE="disable")
    check(
        "PostgreSQL refuses a password without a certificate", code != 0 and refusal in text, text
    )
    code, text = ask("select 1", PGSSLMODE="disable")
    check(
        "PostgreSQL refuses a connection without TLS", code != 0 and "no encryption" in text, text
    )
    code, text = ask("select version from pg_stat_ssl where pid = pg_backend_pid()")
    check("PostgreSQL accepts the password with a certificate", text == "TLSv1.3", text)
    log = "ssra_cx replication=true"
    code, text = ask("IDENTIFY_SYSTEM", log, PGSSLCERTMODE="disable")
    refused = code != 0 and refusal in text
    check("PostgreSQL refuses to stream its log without a certificate", refused, text)

    def streaming() -> bool:
        query = "select count(*) from pg_stat_replication where state = 'streaming'"
        return ask(query)[1] == "1"

    wait_for("the archiver streams", streaming)
    ask("select pg_logical_emit_message(true, 'drill', 'one record')")
    code, segment = ask("select pg_walfile_name(pg_switch_wal())")
    check(
        "PostgreSQL closes a log segment",
        re.fullmatch(r"[0-9A-F]{24}", segment) is not None,
        segment,
    )
    sums: dict[str, str] = {}

    def arrived(service: str, folder: str) -> bool:
        done = engine.inside(service, f"sha256sum /var/lib/postgresql/{folder}/{segment}")
        sums[service] = done.stdout.split(" ")[0]
        return done.returncode == 0

    wait_for("the segment in the archive", lambda: arrived("postgres", "wal_archive"))
    wait_for("the segment of the archiver", lambda: arrived("postgres-wal-archiver", "wal_stream"))
    check(
        f"segment {segment} is in the archive and with the archiver",
        len(set(sums.values())) == 1,
        str(sums),
    )


def check_valkey(engine: Engine, password: str, operator_password: str) -> None:
    own = "--cert /run/pki/valkey.crt --key /run/pki/valkey.key"

    def ask(*command: str, certificate: str = own, operator: bool = False) -> str:
        line = f"valkey-cli -h valkey --tls --cacert /run/pki/ca.crt {certificate} --user "
        line += "operator " if operator else "ssra "
        return engine.inside(
            "valkey",
            line + shlex.join(command),
            REDISCLI_AUTH=operator_password if operator else password,
        ).stdout.strip()

    shown = ask("ping", certificate="")
    check("Valkey refuses a client without a certificate", "PONG" not in shown, shown)
    check("Valkey accepts a client with a certificate", ask("ping") == "PONG")
    key = "ssra:sec:drill:once"
    advance, add, count = (
        script.strip()
        for script in re.findall(r'_LUA = """(.*?)"""', STORE.read_text(encoding="utf-8"), re.S)
    )
    # A marker and one counter, with the limit 1: the same card passes again, and another one does not.
    cards = ["ssra:sec:drill:card1", "ssra:sec:drill:card1", "ssra:sec:drill:card2"]
    answers = [
        ask("set", key, "1", "NX", "EX", "60"),
        ask("set", key, "1", "NX", "EX", "60"),
        ask("exists", key),
        ask("getdel", key),
        ask("eval", advance, "1", "ssra:sec:drill:count", "7"),
        ask("eval", advance, "1", "ssra:sec:drill:count", "7"),
        *(ask("eval", add, "1", "ssra:sec:drill:sum", amount, "60") for amount in ("2", "3", "0")),
        *(
            ask("eval", count, "2", card, "ssra:sec:drill:total", *"1 60 1 1".split())
            for card in cards
        ),
    ]
    check(
        "Valkey answers the commands of the replay store",
        answers == ["OK", "", "1", "1", "7", "-1", "2", "5", "5", "1", "1", "0"],
        str(answers),
    )
    stops = "ssra:stop:drill"
    shown = ask("hset", stops, "tool:a", "x"), ask("hset", stops, "tool:a", "x", operator=True)
    check(
        "Only the operator can stop something", "NOPERM" in shown[0] and shown[1] == "1", str(shown)
    )
    shown = ask("hgetall", stops)
    check("A service reads what is stopped", shown.split() == ["tool:a", "x"], shown)
    shown = ask("eval", add, "1", stops, "1", "60"), ask("get", key, operator=True)
    check("Nobody uses the rights of the other", all("NOPERM" in s for s in shown), str(shown))
    shown = ask("config", "get", "dir")
    check("Valkey refuses other commands", "NOPERM" in shown, shown)
    # Not `restart`: Podman refuses that while the service that sets the owners has ended.
    engine.must("stop", f"{PROJECT}-valkey")
    engine.must("start", f"{PROJECT}-valkey")
    wait_for("Valkey is healthy again", lambda: engine.state("valkey") == "running healthy")
    shown = ask("get", "ssra:sec:drill:count")
    check("Valkey keeps a value over a restart", shown == "7", shown)


def check_keycloak(engine: Engine) -> None:
    script = (
        "exec 3<>/dev/tcp/127.0.0.1/8080; "
        r"printf 'GET /realms/ssra HTTP/1.0\r\nHost: localhost\r\n\r\n' >&3; cat <&3"
    )
    shown = engine("exec", f"{PROJECT}-keycloak", "bash", "-c", script).stdout
    check("Keycloak has the realm ssra", '"realm":"ssra"' in shown, shown)


def check_healthy(engine: Engine) -> None:
    def healthy() -> bool:
        # The archiver has no health check. Whether it works is seen at the log segment below.
        wanted = {name: "running healthy" for name in SERVICES} | {
            "postgres-wal-archiver": "running"
        }
        return all(engine.state(name) == state for name, state in wanted.items())

    wait_for("all services are healthy", healthy, START_SECONDS)
    check(f"{', '.join(SERVICES)} run and are healthy", True)


def listening(table: str) -> set[int]:
    """Return the ports that listen for others, from `/proc/net/tcp` and `/proc/net/tcp6`."""
    found: set[int] = set()
    for line in table.splitlines():
        words = line.split()
        if len(words) > 3 and words[3] == "0A":
            address, port = words[1].split(":")
            # The bytes of each part are in reverse: 127.0.0.1 is 0100007F.
            if not address.endswith("7F") and address != f"{'0' * 24}01000000":
                found.add(int(port, 16))
    return found


def check_listeners(engine: Engine, services: Iterable[str]) -> None:
    """Compare the ports that a service really opens with the list that somebody approved."""
    listed = yaml.safe_load(LISTENERS.read_text(encoding="utf-8"))
    for name in services:
        approved = {int(port) for file in FILES for port in listed[file].get(name, {})}
        found = listening(engine.inside(name, "cat /proc/net/tcp /proc/net/tcp6").stdout)
        shown = ", ".join(map(str, sorted(found))) or "no port"
        check(f"{name} listens on {shown}, as the list says", found == approved, str(approved))


def show_logs(engine: Engine, services: list[str]) -> None:
    for name in services:
        print(f"--- {name}: {engine.state(name)}", flush=True)
        print(engine("logs", "--tail", "40", f"{engine.project}-{name}").stdout[-6000:], flush=True)


def remove(engine: Engine, stack: dict[str, Any]) -> None:
    """Remove what has the name of the drill, also what an earlier run has left."""
    names = [f"{engine.project}-{name}" for name in (*stack["services"], "files", "first")]
    # An image can bring a volume of its own. Its name is a number, so only the container knows it.
    mounts = '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} {{end}}{{end}}'
    seen = [engine("inspect", "--type", "container", "--format", mounts, name) for name in names]
    volumes = {volume for done in seen if not done.returncode for volume in done.stdout.split()}
    engine("rm", "--force", "--volumes", *names)
    engine.compose("down", "--volumes", "--remove-orphans")
    engine("volume", "rm", *volumes, *(f"{engine.project}_{name}" for name in stack["volumes"]))
    if built := [service["image"] for service in stack["services"].values() if "build" in service]:
        engine("rmi", *built)
    found = engine("ps", "--all", "--format", "{{.Names}}").stdout.split()
    for kind in ("volume", "network"):
        found += engine(kind, "ls", "--format", "{{.Name}}").stdout.split()
    if left := [name for name in found if name.startswith(engine.project) or name in volumes]:
        raise DrillError(f"these could not be removed: {', '.join(left)}")


def drill(folder: Path, *, volumes_of_root: bool) -> None:
    passwords = {
        "postgres": secrets.token_urlsafe(24) + "$a\\b${c}'\"",
        "keycloak": secrets.token_urlsafe(24),
        "valkey": secrets.token_urlsafe(24),
    }
    operator_password = secrets.token_urlsafe(24)
    passwords["valkey.operator_password_sha256"] = hashlib.sha256(
        operator_password.encode()
    ).hexdigest()
    env = {
        "POSTGRES_PASSWORD": "the-password-is-in-the-file",
        "KEYCLOAK_ADMIN_PASSWORD": "the-password-is-in-the-file",
        "SSRA_PKI_DIR": str(folder / "ssra-pki"),
    }
    stack = resolved(env)
    for secret in stack["secrets"].values():
        secret["file"] = secret["file"].replace("/run/", f"{folder}/")
    file = folder / "compose.yml"
    file.write_text(yaml.safe_dump(stack, sort_keys=False, width=1000), encoding="utf-8")
    engine = Engine(file)
    print(f"drill with {engine.name}", flush=True)
    image = stack["services"]["postgres"]["image"]
    remove(engine, stack)
    try:
        files = list(agent_files(AGENT.read_text(encoding="utf-8"), Authority(), passwords))
        write_files(engine, folder, files, image)
        if volumes_of_root:
            for name in stack["volumes"]:
                # Podman gives an empty volume to the next user again, so the file has to stay.
                engine.must(
                    "run", "--rm", "--name", f"{PROJECT}-first", "--network", "none", "--user", "0:0",
                    "--volume", f"{PROJECT}_{name}:/first", "--entrypoint", "sh", image, "-c",
                    "touch /first/.of-root; chown 0:0 /first; chmod 755 /first",
                )  # fmt: skip
        if engine.is_docker:
            # The drill joins the two files itself. Docker has to accept them as they are, too.
            pair = (f"--file={COMPOSE / name}" for name in FILES)
            values = (f"{name}={value}" for name, value in env.items())
            done = _run(
                ["env", *values, "docker", "compose", *pair, "--profile=prod", "config", "-q"]
            )
            check("Docker accepts the two Compose files", done.returncode == 0, done.stdout)
        engine.compose("build", "keycloak", seconds=900)
        engine.start(stack["services"])
        check_healthy(engine)
        check_listeners(engine, SERVICES)
        check_postgres(engine, passwords["postgres"])
        check_valkey(engine, passwords["valkey"], operator_password)
        check_keycloak(engine)
    except BaseException:
        show_logs(engine, list(stack["services"]))
        raise
    finally:
        remove(engine, stack)


def _stop(*_: object) -> None:
    """Turn a stop from outside into an exit, so that the clean-up still runs."""
    sys.exit(143)


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument(
        "--volumes-of-root",
        action="store_true",
        help="give every volume to root first. Docker does that on its own, Podman does not",
    )
    args = parser.parse_args()
    return run(PROJECT, lambda folder: drill(folder, volumes_of_root=args.volumes_of_root))


def run(project: str, drill_in: Callable[[Path], None]) -> int:
    """Run a drill in a folder that is gone afterwards."""
    signal.signal(signal.SIGTERM, _stop)
    os.umask(0o022)
    began = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=f"{project}-") as name:
        try:
            drill_in(Path(name))
        except DrillError as error:
            print(f"FAILED {error}")
            return 1
    print(f"the drill passed in {time.monotonic() - began:.0f} s; nothing of it is left")
    return 0


if __name__ == "__main__":
    sys.exit(main())
