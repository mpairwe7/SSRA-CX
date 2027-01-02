"""Set up and check the settings of SSRA Assist (ADR-049). `infra/config/settings.yaml` lists them.

    python tools/configure.py init                     write .env with random local passwords
    python tools/configure.py secrets DIR              write the missing production secrets as files
    python tools/configure.py check --env-file FILE [--target local|production|space]
    python tools/configure.py template space           lines for the dashboard of the public demo
    python tools/configure.py generate                 renew the templates and the reference page

No command prints the value of a secret. A check names the setting only.
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import posixpath
import re
import secrets
import stat
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any, Literal, get_args
from urllib.parse import urlparse

import yaml
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from ssra_security.readiness import (
    evaluate_sovereign_and_production_readiness,
    is_approval_reference,
)

ROOT = Path(__file__).resolve().parents[1]
CATALOGUE = ROOT / "infra" / "config" / "settings.yaml"
REFERENCE_PAGE = ROOT / "docs" / "runbooks" / "configuration.md"
QUESTIONS = ROOT / "docs" / "open-questions.md"
COMPOSE = ROOT / "infra" / "compose"
SECRETS_FOLDER = "/run/ssra-secrets"
# The folders that the production stack mounts when a setting is empty.
FOLDERS = {"SSRA_PKI_DIR": "/run/ssra-pki", "SSRA_EDGE_TLS_DIR": "/run/ssra-edge-tls"}
EDGE_TLS = ROOT / "infra" / "edge" / "tls.conf"
# Compose stops when these names are empty. The production stack then takes the password from the file.
TEXT_FOR_COMPOSE = "the-password-is-in-the-file"
CODE_FOLDERS = ("services/", "libs/", "apps/", "mcp-servers/", "packages/", "infra/")
# The user of every image that this repository builds.
OWN_USER = "10001:10001"
TABLES_START = "<!-- settings: written by tools/configure.py -->"

Target = Literal["local", "production", "space"]
_SWITCH_VALUES = frozenset({"0", "1", "true", "false"})
_READ_IN_CODE = re.compile(
    r"""(?:getenv\(|environ\[|\.get\(|_env\w*\(|env_or_file\(\w+,|\benv_var=|\benv\.|process\.env\[|\blimit\(|_SETTING = )\s*["']?"""
    r"""([A-Z][A-Z0-9]*_[A-Z0-9_]+)\b"""
)
_READ_IN_SHELL = re.compile(r"\$\{([A-Z][A-Z0-9]*_[A-Z0-9_]+)")
_ENV_LINE = re.compile(
    r"""^[ \t]*(?:export[ \t]+)?([A-Z][A-Z0-9]*_[A-Z0-9_]+)[ \t]*="""
    r"""[ \t]*(?:"([^"]*)"|'([^']*)'|(.*?))(?:[ \t]+\#.*)?[ \t]*$""",
    re.M,
)
_FAMILY = re.compile(
    r"^(SSRA|LLM|VLLM|OTEL|OPENBAO|KC|KEYCLOAK|INTERNAL|PUBLIC|NEXT|POSTGRES|SUNFLOWER|REASONER|ORPHEUS"
    r"|SPEECHT5|WHISPER|HF|TRANSFORMERS|CLOUDFLARE|CF|STT|TTS|FLAG|GEMINI|LOG|STORE|WAL|APP|METRICS|SOVEREIGN)_"
)


@dataclass(frozen=True)
class Setting:
    """One entry of the catalogue."""

    name: str
    what: str
    kind: str = "text"
    values: tuple[str, ...] = ()
    local: str | None = None
    production: str | None = None
    space: str | None = None
    decision: str | None = None
    danger: str | None = None
    most: int | None = None
    file: str | None = None
    generate: bool | str = False

    @property
    def names(self) -> tuple[str, ...]:
        return (self.name, self.file) if self.file else (self.name,)

    @property
    def file_name(self) -> str:
        """Name of the secret in the folder that the production stack reads."""
        return (self.file or self.name).removeprefix("SSRA_").removesuffix("_FILE").lower()

    def for_target(self, target: Target) -> str | None:
        return {"local": self.local, "production": self.production, "space": self.space}[target]


@dataclass(frozen=True)
class Group:
    """Settings that belong together."""

    title: str
    settings: tuple[Setting, ...]
    note: str = ""


@dataclass(frozen=True)
class Catalogue:
    """All settings, and the names that the images set for themselves."""

    groups: tuple[Group, ...]
    set_by_the_images: frozenset[str]
    production_waits_for: tuple[str, ...]
    by_name: dict[str, Setting] = field(default_factory=dict[str, Setting])


def _setting(name: str, entry: dict[str, Any]) -> Setting:
    fields: dict[str, Any] = {**entry, "values": tuple(entry.get("values", ()))}
    return Setting(name=name, **fields)


def load_catalogue(path: Path = CATALOGUE) -> Catalogue:
    raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8"))
    groups = tuple(
        Group(
            title=group["title"],
            note=group.get("note", ""),
            settings=tuple(_setting(name, entry) for name, entry in group["settings"].items()),
        )
        for group in raw["groups"]
    )
    by_name = {name: s for group in groups for s in group.settings for name in s.names}
    return Catalogue(
        groups=groups,
        set_by_the_images=frozenset(raw["set_by_the_images"]),
        production_waits_for=tuple(raw["production_waits_for"]),
        by_name=by_name,
    )


def names_read(folders: tuple[str, ...] = CODE_FOLDERS) -> set[str]:
    """Return every setting that the code, start scripts and Compose files in these folders read."""
    listed = subprocess.run(
        ["git", "ls-files"],  # noqa: S607
        cwd=ROOT,
        capture_output=True,
        encoding="utf-8",
        check=True,
    ).stdout.splitlines()
    found: set[str] = set()
    for name in listed:
        if not name.startswith(folders):
            continue
        if "/tests/" in name or name.endswith((".test.ts", ".test.js")):
            continue
        if name.endswith((".py", ".js", ".ts", ".tsx")):
            pattern = _READ_IN_CODE
        elif name.endswith(".sh") or (name.startswith("infra/compose/") and name.endswith(".yml")):
            pattern = _READ_IN_SHELL
        else:
            continue
        found.update(pattern.findall((ROOT / name).read_text(encoding="utf-8")))
    return {name for name in found if _FAMILY.match(name)}


def _compose_file(name: str) -> dict[str, Any]:
    return yaml.safe_load((COMPOSE / name).read_text(encoding="utf-8"))


def names_passed_on(stack: Literal["base", "production", "gpu", "documents"]) -> set[str]:
    """Return the names from a .env file that have an effect in this stack.

    The production file replaces the variables and commands of the base file that it sets itself.
    In the GPU stack, some services get the whole .env file. What they read is in their Dockerfile.
    """
    if stack == "gpu":
        services = _compose_file("docker-compose.gpu.yml")["services"].values()
        code: set[str] = set()
        for service in services:
            if service.get("env_file") and service.get("build"):
                dockerfile = (ROOT / service["build"]["dockerfile"]).read_text(encoding="utf-8")
                copied = re.findall(r"^COPY (?:--\S+ )*(\S+) ", dockerfile, re.M)
                code.update(
                    f"{folder}/" for folder in copied if f"{folder}/".startswith(CODE_FOLDERS)
                )
        return names_read(tuple(code)) | set(
            _READ_IN_SHELL.findall(yaml.safe_dump(list(services), width=10**6))
        )
    if stack == "documents":
        overlays = [_compose_file(f"docker-compose.documents{kind}.yml") for kind in ("", ".prod")]
        return set(_READ_IN_SHELL.findall(yaml.safe_dump(overlays, width=10**6)))
    base = _compose_file("docker-compose.yml")
    parts: list[object] = [base]
    if stack == "production":
        overlay = _compose_file("docker-compose.prod.yml")
        for name, service in base["services"].items():
            own = overlay["services"].get(name, {})
            for key in own.get("environment", {}):
                service.get("environment", {}).pop(key, None)
            for key in ("command", "entrypoint", "healthcheck", "image"):
                if key in own:
                    service.pop(key, None)
        parts.append(overlay)
    return set(_READ_IN_SHELL.findall(yaml.safe_dump(parts, width=10**6)))


def certificate_folders(*, with_documents: bool = True) -> list[str]:
    """Return the folders with certificates that the production stack mounts."""
    files = ["docker-compose.prod.yml"]
    files += ["docker-compose.documents.prod.yml"] if with_documents else []
    text = "".join((COMPOSE / file).read_text(encoding="utf-8") for file in files)
    return re.findall(r"\$\{SSRA_PKI_DIR[^}]*\}/([\w-]+):", text)


def readers() -> list[tuple[str, str, int, set[int]]]:
    """Return what production mounts from this computer, and who reads it.

    Each entry has the setting, the folder in it, the user of the service and its groups.
    """
    kinds = ("", ".prod", ".documents", ".documents.prod")
    files = [_compose_file(f"docker-compose{kind}.yml") for kind in kinds]
    parts = [file["services"] for file in files]
    secret_files = {
        name: secret["file"]
        for file in files[1:]
        for name, secret in file.get("secrets", {}).items()
    }
    found: list[tuple[str, str, int, set[int]]] = []
    for name in sorted({name for part in parts for name in part}):
        service = [part.get(name, {}) for part in parts]
        user, group = [OWN_USER, *(s["user"] for s in service if "user" in s)][-1].split(":")
        groups = {int(group), *(int(g) for s in service for g in s.get("group_add", []))}
        mounts = [secret_files[n] for s in service for n in s.get("secrets", [])]
        mounts += [
            volume for s in service for volume in s.get("volumes", []) if isinstance(volume, str)
        ]
        for mount in mounts:
            if match := re.match(r"\$\{(SSRA_\w+_(?:FILE|DIR)):-[^}]*\}(?:/([\w-]+))?", mount):
                found.append((match[1], match[2] or "", int(user), groups))
    return found


def may(info: os.stat_result, user: int, groups: set[int], need: int) -> bool:
    """Tell whether this user has these rights (4 to read, 5 to open a folder)."""
    shift = 6 if info.st_uid == user else 3 if info.st_gid in groups else 0
    return (info.st_mode >> shift) & need == need


def _mount_faults(env: Mapping[str, str], faulty: set[str]) -> list[str]:
    """Return the files that a service cannot use. Docker keeps the owner and the mode of a file."""
    faults: list[str] = []
    for setting, folder, user, groups in readers():
        value = env.get(setting) or FOLDERS.get(setting, "")
        path = COMPOSE / value / folder
        if not value or setting in faulty:
            continue
        is_folder = setting in FOLDERS
        try:
            if not may(path.stat(), user, groups, 5 if is_folder else 4):
                faults.append(f"{setting}: user {user} of a service cannot read {folder or 'it'}")
            files = sorted(path.iterdir()) if is_folder else []
        except (FileNotFoundError, NotADirectoryError):
            continue  # Another check names what is missing.
        except OSError as problem:
            faults.append(f"{setting}: cannot look at {folder or 'it'} ({problem.strerror})")
            continue
        for file in files:
            name = f"{folder}/{file.name}" if folder else file.name
            try:
                info = file.stat()
            except OSError as problem:
                faults.append(f"{setting}: cannot look at {name} ({problem.strerror})")
                continue
            if file.suffix == ".key":
                if info.st_uid != user or info.st_mode & 0o077 or not info.st_mode & 0o400:
                    faults.append(f"{setting}: {name} has to belong to user {user} with mode 0400")
            elif not may(info, user, groups, 4):
                faults.append(f"{setting}: user {user} of a service cannot read {name}")
            if file.name == "ca.crt" and not _has_a_root(file):
                faults.append(
                    f"{setting}: {name} has to hold the authority that signed itself too, or "
                    "PostgreSQL and Valkey refuse every certificate"
                )
    return faults


def _is_absent(path: Path, is_kind: Callable[[int], bool] = stat.S_ISDIR) -> bool:
    try:
        return not is_kind(path.stat().st_mode)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False  # It cannot be looked at, which `_mount_faults` says.


def _has_a_root(file: Path) -> bool:
    try:
        found = x509.load_pem_x509_certificates(file.read_bytes())
    except (OSError, ValueError):
        return False
    return any(certificate.subject == certificate.issuer for certificate in found)


def _entrance_faults(env: Mapping[str, str], faulty: set[str]) -> list[str]:
    """Return why the entrance of the production stack would not start or would believe anybody."""
    folder = COMPOSE / (env.get("SSRA_EDGE_TLS_DIR") or FOLDERS["SSRA_EDGE_TLS_DIR"])
    needed = re.findall(r"^ssl_certificate\S*\s+.*/([\w.]+);", EDGE_TLS.read_text("utf-8"), re.M)
    faults = [
        f"SSRA_EDGE_TLS_DIR: has no file {name}, and the entrance does not start without it"
        for name in needed
        if _is_absent(folder / name, stat.S_ISREG)
    ]
    if (env.get("SSRA_EDGE_PORT") or "8088") == (env.get("SSRA_EDGE_TLS_PORT") or "8443"):
        faults.append(
            "SSRA_EDGE_PORT: is also the port for TLS (SSRA_EDGE_TLS_PORT). Use 8088 for plain HTTP"
        )
    name = "SSRA_EDGE_TRUSTED_PROXIES_FILE"
    if env.get(name) and name not in faulty:
        lines = (COMPOSE / env[name]).read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(lines, start=1):
            text = line.partition("#")[0].strip()
            match = re.fullmatch(r"set_real_ip_from\s+(\S+);", text)
            try:
                trusted = ipaddress.ip_network(match[1], strict=False) if match else None
            except ValueError:
                trusted = None
            if trusted is not None and trusted.prefixlen == 0:
                faults.append(f"{name}: line {number} names every computer")
            elif text and trusted is None:
                faults.append(f"{name}: line {number} is not `set_real_ip_from ADDRESS;`")
    return faults


def _models_out_of_reach(env: Mapping[str, str], faulty: set[str]) -> list[str]:
    """Return the addresses of models that the gateway cannot reach: its networks are internal."""
    inside = {
        name
        for file in ("docker-compose.yml", "docker-compose.prod.yml")
        for name, service in _compose_file(file)["services"].items()
        if "ai_net" in service.get("networks", [])
    }
    return [
        f"{name}: the gateway has no way out, so it reaches only a model in the stack"
        for name in ("SSRA_LLM_UPSTREAM_URL", "SSRA_DECISION_UPSTREAM_URL")
        if env.get(name) and name not in faulty and urlparse(env[name]).hostname not in inside
    ]


def _document_faults(env: Mapping[str, str]) -> list[str]:
    """Return what keeps the reading of documents closed although it is switched on (ADR-058)."""
    if env.get("SSRA_DOCUMENT_READING") != "on":
        return []
    needed = ("READING_APPROVAL", "SCANNER_ADDRESS", "GATEWAY_TOKEN_FILE", "READER_TOKEN_FILE")
    faults = [
        f"SSRA_DOCUMENT_{name}: is missing, and no document is read without it"
        for name in needed
        if not env.get(f"SSRA_DOCUMENT_{name}")
    ]
    approval = env.get("SSRA_DOCUMENT_READING_APPROVAL")
    if approval and not is_approval_reference(approval):
        faults.append(
            "SSRA_DOCUMENT_READING_APPROVAL: has to be the reference of a paper, with a digit"
        )
    if not env.get("SSRA_DOCUMENT_GATEWAY_URL", "").startswith("https://"):
        faults.append("SSRA_DOCUMENT_GATEWAY_URL: has to start with https://")
    if not (env.get("SSRA_DOCUMENT_READER_URL") or "https://").startswith("https://"):
        faults.append("SSRA_DOCUMENT_READER_URL: has to start with https://")
    return faults


def audit_folders() -> set[str]:
    """Return the folders that the production stack keeps for audit logs."""
    text = (COMPOSE / "docker-compose.prod.yml").read_text(encoding="utf-8")
    return set(re.findall(r"- \w+_audit_log:([^:\s]+)", text))


def _lies_in_every(folders: set[str], file: str) -> bool:
    """Tell whether *file* lies in each of these folders of a container, below the folder itself."""
    path = PurePosixPath(posixpath.normpath(file))
    return bool(folders) and all(PurePosixPath(folder) in path.parents for folder in folders)


def names_that_need_text() -> set[str]:
    """Return the names without which Docker Compose stops, also when production reads a file instead."""
    text = (COMPOSE / "docker-compose.yml").read_text(encoding="utf-8")
    return set(re.findall(r"\$\{([A-Z0-9_]+):\?", text))


def open_questions() -> dict[str, str]:
    """Return the title of every question in the table that is still open."""
    row = re.compile(r"^\| \*\*(OQ-\d+)\*\* \| \*\*(.+?):?\*\*.*🔴 Open", re.M)
    return dict(row.findall(QUESTIONS.read_text(encoding="utf-8")))


def read_env_file(path: Path) -> dict[str, str]:
    """Read a .env file as Compose does: a comment starts at a `#` after a space, outside quotes."""
    return {
        match[1]: match[2] or match[3] or match[4] or ""
        for match in _ENV_LINE.finditer(path.read_text(encoding="utf-8"))
    }


def odd_lines(path: Path) -> list[int]:
    """Return the numbers of the lines that hold no setting, such as the rest of a pasted key."""
    text = path.read_text(encoding="utf-8")
    known: set[int] = set()
    for match in _ENV_LINE.finditer(text):
        first = text.count("\n", 0, match.start()) + 1
        known.update(range(first, first + match[0].count("\n") + 1))
    return [
        number
        for number, line in enumerate(text.split("\n"), start=1)
        if number not in known and line.strip() and not line.lstrip().startswith("#")
    ]


def _file_fault(value: str) -> str | None:
    """Return what is wrong with a file. Compose starts a relative path at its own folder."""
    path = COMPOSE / value
    if not path.is_file() or not os.access(path, os.R_OK):
        return "there is no such file here, or it cannot be read"
    return None if path.read_bytes().strip() else "the file is empty"


def _is_address(value: str) -> bool:
    try:
        address = urlparse(value)
    except ValueError:
        return False
    return bool(address.scheme and address.netloc)


def _value_fault(setting: Setting, value: str) -> str | None:
    if setting.danger is not None and value.lower() in {setting.danger, "1"}:
        return "must stay off"
    if value.startswith("replace_with"):
        return "still holds the placeholder"
    if setting.kind == "choice" and value not in setting.values:
        return f"must be one of: {', '.join(setting.values)}"
    if setting.kind == "switch" and value.lower() not in _SWITCH_VALUES:
        return "must be true, false, 1 or 0"
    if setting.kind == "integer" and not value.isdecimal():
        return "must be a whole number"
    if setting.most is not None and not 1 <= int(value) <= setting.most:
        return f"must be from 1 to {setting.most}"
    if setting.kind == "number" and not re.fullmatch(r"\d+(\.\d+)?", value):
        return "must be a number"
    if setting.kind == "url" and not _is_address(value):
        return "must be a full address, such as http://host:1234"
    return None


def find_faults(env: Mapping[str, str], target: Target, catalogue: Catalogue) -> list[str]:
    """Return what is wrong with these settings. A line holds names and rules, never a value."""
    faults: list[str] = []
    reached = names_passed_on("production") | names_passed_on("documents")
    faulty: set[str] = set()
    for name, value in env.items():
        setting = catalogue.by_name.get(name)
        if setting is None and name not in catalogue.set_by_the_images:
            faults.append(f"{name}: no such setting. Is it misspelled?")
            continue
        fault = _value_fault(setting, value) if setting and value and name == setting.name else None
        if fault:
            faults.append(f"{name}: {fault}")
            faulty.add(name)
        if target != "production" or not value:
            continue
        if setting and name == setting.name and setting.file in reached:
            if value != TEXT_FOR_COMPOSE:
                faults.append(
                    f"{name}: give {setting.file} instead, so that the secret is not in this file"
                )
        elif name not in reached:
            faults.append(
                f"{name}: the production Compose files do not pass it on, so it does nothing"
            )
        elif setting and name.endswith("_FILE") and (file_fault := _file_fault(value)):
            faults.append(f"{name}: {file_fault}")
            faulty.update(setting.names)
        elif name == "SSRA_AUDIT_LOG_PATH" and not _lies_in_every(audit_folders(), value):
            faults.append(
                f"{name}: the file has to lie in the folder that the production stack keeps "
                "(docs/runbooks/configuration.md)"
            )
            faulty.add(name)
    for setting in catalogue.by_name.values():
        wanted = setting.for_target(target)
        by_file = setting.file if target == "production" else None
        if wanted == "required" and not env.get(by_file or setting.name):
            faults.append(f"{by_file or setting.name}: is missing")
            faulty.update(setting.names)
        elif (
            target == "space"
            and wanted not in (None, "optional")
            and env.get(setting.name) != wanted
        ):
            faults.append(f"{setting.name}: must be {wanted}")
    if target != "space":
        faults += [
            f"{name}: is empty, and Compose does not start without it"
            for name in sorted(names_that_need_text())
            if not env.get(name)
        ]
    if target == "production":
        faults += [
            f"SSRA_PKI_DIR: has no folder {name} with the certificates of that service"
            for name in certificate_folders(with_documents=env.get("SSRA_DOCUMENT_READING") == "on")
            if _is_absent(COMPOSE / (env.get("SSRA_PKI_DIR") or FOLDERS["SSRA_PKI_DIR"]) / name)
        ]
        faults += _entrance_faults(env, faulty)
        faults += _models_out_of_reach(env, faulty)
        faults += _document_faults(env)
        faults += _mount_faults(env, faulty)
        started = {
            **{
                name: str(COMPOSE / value) if value and name.endswith("_FILE") else value
                for name, value in env.items()
                if name not in faulty
            },
            "SSRA_RUNTIME_MODE": "production",
            "SSRA_SOVEREIGN_MODE": "true",
            "HF_HUB_OFFLINE": "1",
            "SSRA_VALKEY_URL": "rediss://valkey:6379",
            "SSRA_MCP_TRANSPORT": "http",
            "SSRA_AGENTGATEWAY_URL": "https://agentgateway:8090",
            "SSRA_GATEWAY_PKI_DIR": "/run/pki",
        }
        rules = (
            *evaluate_sovereign_and_production_readiness(started, service="agentgateway"),
            *evaluate_sovereign_and_production_readiness(started, service="agent-runtime"),
        )
        for rule in rules:
            if not any(re.search(rf"\b{name}\b", rule) for name in faulty):
                faults.append(rule)
    return list(dict.fromkeys(faults))


def undecided(env: Mapping[str, str], catalogue: Catalogue) -> list[str]:
    """Return the settings that are switched on although SSRA has not decided about them."""
    still_open = open_questions()
    off = {"", "0", "false", "off"}
    return [
        f"{setting.name}: waits for {setting.decision} ({still_open[setting.decision]})"
        for setting in catalogue.by_name.values()
        if setting.decision in still_open
        and setting.kind in {"switch", "choice"}
        and env.get(setting.name, "").lower() not in off
    ]


def template(target: Target, catalogue: Catalogue) -> str:
    """Return the lines of a .env file. A secret and a required value stay empty."""
    needs_text = names_that_need_text()
    lines = [
        f"# SSRA Assist: settings for {target}. Written by tools/configure.py from settings.yaml."
    ]
    if target != "space":
        lines.append("# Meaning of each line: docs/runbooks/configuration.md")
    for group in catalogue.groups:
        chosen = [s for s in group.settings if s.for_target(target) not in (None, "optional")]
        if not chosen:
            continue
        lines += ["", f"# {group.title}"]
        for s in chosen:
            value = s.for_target(target)
            if target == "production" and s.kind == "secret" and s.file:
                lines.append(f"{s.file}={SECRETS_FOLDER}/{s.file_name}")
                if s.name in needs_text:
                    lines.append(f"{s.name}={TEXT_FOR_COMPOSE}")
            else:
                lines.append(
                    f"{s.name}={'' if value == 'required' or s.kind == 'secret' else value}"
                )
    return "\n".join(lines) + "\n"


def reference_tables(catalogue: Catalogue) -> str:
    """Return the tables of the reference page."""
    stacks = {
        "GPU stack": names_passed_on("gpu"),
        "base stack": names_passed_on("base"),
        "production stack": names_passed_on("production"),
        "documents overlay": names_passed_on("documents"),
    }
    parts: list[str] = []
    for group in catalogue.groups:
        parts += [f"### {group.title}", ""]
        if group.note:
            parts += [group.note, ""]
        parts += ["| Setting | What it does | Values | Works in |", "|---|---|---|---|"]
        for s in group.settings:
            values = ", ".join(f"`{v}`" for v in s.values) or {"text": "", "url": "address"}.get(
                s.kind, s.kind
            )
            places = [stack for stack, names in stacks.items() if names & set(s.names)]
            if s.space:
                places.append("Space dashboard")
            names = " or ".join(f"`{n}`" for n in s.names)
            waits = f" Production waits for {s.decision}." if s.decision else ""
            parts.append(f"| {names} | {s.what}{waits} | {values} | {', '.join(places)} |")
        parts.append("")
    return "\n".join(parts)


def _new_secret(setting: Setting) -> str:
    if setting.generate != "pem":
        return secrets.token_urlsafe(48)
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    return key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode()


def _write_new(path: Path, text: str, mode: int) -> None:
    """Create a complete file or none. An existing file is never replaced."""
    unfinished = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    try:
        with os.fdopen(
            os.open(unfinished, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w"
        ) as handle:
            handle.write(text)
            os.fchmod(handle.fileno(), mode)
        os.link(unfinished, path)
    finally:
        unfinished.unlink(missing_ok=True)


def write_secrets(folder: Path, catalogue: Catalogue) -> tuple[list[str], list[str]]:
    """Write each missing secret under the name that the production stack expects.

    Compose mounts a secret with the permissions that it has here, and the services run under other
    user numbers. So the folder is closed to everybody else, and the files in it can be read.
    """
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    # The mark that gives new files the group of the folder stays (docs/runbooks/configuration.md).
    folder.chmod(0o700 | (folder.stat().st_mode & stat.S_ISGID))
    made: list[str] = []
    kept: list[str] = []
    for setting in dict.fromkeys(catalogue.by_name.values()):
        if not (setting.generate and setting.file):
            continue
        name = setting.file_name
        if (folder / name).exists():
            kept.append(name)
            continue
        _write_new(folder / name, _new_secret(setting), 0o444)
        made.append(name)
    return made, kept


def write_local_env(path: Path, catalogue: Catalogue) -> None:
    """Write a .env file for this computer, with random passwords."""
    lines: list[str] = []
    for line in template("local", catalogue).splitlines():
        setting = catalogue.by_name.get(line.partition("=")[0])
        make = setting is not None and setting.kind == "secret" and setting.generate is True
        lines.append(line + _new_secret(setting) if setting and make else line)
    _write_new(path, "\n".join(lines) + "\n", 0o600)


def generated_files(catalogue: Catalogue) -> dict[Path, str]:
    page = REFERENCE_PAGE.read_text(encoding="utf-8")
    return {
        ROOT / ".env.example": template("local", catalogue),
        ROOT / ".env.production.example": template("production", catalogue),
        REFERENCE_PAGE: page.partition(TABLES_START)[0]
        + TABLES_START
        + "\n\n"
        + reference_tables(catalogue).rstrip()
        + "\n",
    }


def _check(path: Path, target: Target, catalogue: Catalogue) -> int:
    env = read_env_file(path)
    faults = [
        f"line {number}: holds no setting. Give a value of several lines in quotes or as a file"
        for number in odd_lines(path)
    ]
    faults += find_faults(env, target, catalogue)
    for fault in faults:
        print(f"WRONG    {fault}")
    if target == "production":
        waiting = undecided(env, catalogue)
        for line in waiting:
            print(f"DECIDE   {line}")
        faults += waiting
        still_open = open_questions()
        closed = [n for n in catalogue.production_waits_for if n in still_open]
        for number in closed:
            print(f"CLOSED   {number}: {still_open[number]}")
        if closed:
            print(
                "Right settings alone do not open production. It answers 503 until SSRA has answered "
                "the questions above and approved the start (docs/runbooks/configuration.md)."
            )
    print(
        f"{len(faults)} to correct in {path.name}" if faults else f"{path.name}: settings are right"
    )
    return 1 if faults else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init").add_argument("--env-file", type=Path, default=ROOT / ".env")
    commands.add_parser("secrets").add_argument("folder", type=Path)
    commands.add_parser("template").add_argument("target", choices=get_args(Target))
    check = commands.add_parser("check")
    check.add_argument("--env-file", type=Path, default=ROOT / ".env")
    check.add_argument("--target", choices=get_args(Target), default="local")
    commands.add_parser("generate")
    args = parser.parse_args(argv)
    catalogue = load_catalogue()

    if args.command == "check":
        return _check(args.env_file, args.target, catalogue)
    if args.command == "template":
        print(template(args.target, catalogue), end="")
    elif args.command == "init":
        try:
            write_local_env(args.env_file, catalogue)
        except FileExistsError:
            print(f"{args.env_file} exists already and was not changed")
            return 1
        print(f"{args.env_file} written, readable by you only")
    elif args.command == "secrets":
        made, kept = write_secrets(args.folder, catalogue)
        print(f"written: {', '.join(made) or 'nothing'}")
        print(f"already there and not changed: {', '.join(kept) or 'nothing'}")
    else:
        for path, text in generated_files(catalogue).items():
            path.write_text(text, encoding="utf-8")
            print(path.relative_to(ROOT))
    return 0


if __name__ == "__main__":
    sys.exit(main())
