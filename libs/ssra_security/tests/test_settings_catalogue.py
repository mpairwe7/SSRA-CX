"""One catalogue lists every setting, and `tools/configure.py` never shows a secret (ADR-049)."""

from __future__ import annotations

import datetime as dt
import importlib.util
import stat
import sys
from pathlib import Path
from types import ModuleType

import pytest
import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

ROOT = Path(__file__).resolve().parents[3]
MARKER = "do-not-show-this-value"
_AUDIT_RULE = "has to lie in the folder that the production stack keeps"


def _load_tool() -> ModuleType:
    """Load the tool without making `tools` a runtime package."""
    spec = importlib.util.spec_from_file_location("configure", ROOT / "tools" / "configure.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["configure"] = module
    spec.loader.exec_module(module)
    return module


tool = _load_tool()
READERS = tool.readers


@pytest.fixture(autouse=True)
def the_key_of_the_entrance_is_mine(monkeypatch: pytest.MonkeyPatch) -> None:
    """Only root can give a file to user 101, so this test stands in for that user."""
    me = tool.os.getuid()
    monkeypatch.setattr(
        tool,
        "readers",
        lambda: [(s, f, me if s == "SSRA_EDGE_TLS_DIR" else u, g) for s, f, u, g in READERS()],
    )


def _finished_production_file(tmp_path: Path, **changes: str) -> Path:
    """Fill in the template as the runbook says, with secrets in a folder of this test."""
    folder = tmp_path / "secrets"
    assert tool.main(["secrets", str(folder)]) == 0
    for name in ("openbao_token", "valkey_acl", "valkey_operator_password", "alert_address"):
        (folder / name).write_text(MARKER, encoding="utf-8")
    certificates = tmp_path / "pki"
    for name in tool.certificate_folders():
        (certificates / name).mkdir(parents=True)
    entrance = tmp_path / "entrance"
    entrance.mkdir()
    for name, mode in (("tls.crt", 0o444), ("tls.key", 0o400)):
        (entrance / name).write_text(MARKER, encoding="utf-8")
        (entrance / name).chmod(mode)
    values = tool.read_env_file(ROOT / ".env.production.example")
    values = {
        name: value.replace(tool.SECRETS_FOLDER, str(folder)) for name, value in values.items()
    }
    values |= {
        "SSRA_ALERTMANAGER_WEBHOOK_FILE": str(folder / "alert_address"),
        "SSRA_VALKEY_ACL_FILE": str(folder / "valkey_acl"),
        "SSRA_VALKEY_OPERATOR_PASSWORD_FILE": str(folder / "valkey_operator_password"),
        "SSRA_PKI_DIR": str(certificates),
        "SSRA_EDGE_TLS_DIR": str(entrance),
        "KC_BOOTSTRAP_ADMIN_USERNAME": "first-admin",
        **changes,
    }
    path = tmp_path / ".env.production"
    path.write_text("".join(f"{n}={v}\n" for n, v in values.items()), encoding="utf-8")
    return path


def _check(path: Path, target: str) -> int:
    return tool.main(["check", "--env-file", str(path), "--target", target])


def test_every_setting_that_the_code_reads_is_listed_and_the_other_way_round() -> None:
    catalogue = tool.load_catalogue()
    listed = set(catalogue.by_name) | catalogue.set_by_the_images
    read = tool.names_read()
    assert read - listed == set(), "add these to infra/config/settings.yaml"
    assert listed - read == set(), "nothing reads these any more"
    assert set(catalogue.by_name) & catalogue.set_by_the_images == set()


def test_templates_and_reference_page_are_up_to_date() -> None:
    for path, text in tool.generated_files(tool.load_catalogue()).items():
        assert path.read_text(encoding="utf-8") == text, f"run `task gen` to renew {path.name}"


def test_every_decision_is_a_question_in_the_list() -> None:
    catalogue = tool.load_catalogue()
    known = set(tool.open_questions())
    waiting = {s.decision for s in catalogue.by_name.values() if s.decision}
    text = tool.QUESTIONS.read_text(encoding="utf-8")
    assert known, "the table of open questions could not be read"
    for number in waiting | set(catalogue.production_waits_for):
        assert f"**{number}**" in text


def test_no_template_holds_a_secret() -> None:
    catalogue = tool.load_catalogue()
    for target in ("local", "production", "space"):
        for line in tool.template(target, catalogue).splitlines():
            name, _, value = line.partition("=")
            setting = catalogue.by_name.get(name)
            if setting and setting.kind == "secret" and name == setting.name:
                assert value in ("", tool.TEXT_FOR_COMPOSE), name


def test_the_finished_production_file_is_right_but_production_stays_closed(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _finished_production_file(tmp_path)
    capsys.readouterr()
    assert _check(path, "production") == 0
    shown = capsys.readouterr().out
    assert "CLOSED   OQ-005" in shown
    assert "do not open production" in shown


@pytest.mark.parametrize(
    ("name", "value", "says"),
    [
        ("SSRA_LLM_COMPOSE_MODE", MARKER, "must be one of"),
        ("SSRA_EDGE_PORT", MARKER, "must be a whole number"),
        ("KC_HOSTNAME", MARKER, "must be a full address"),
        ("KC_HOSTNAME", f"https://[{MARKER}", "must be a full address"),
        ("SSRA_LLM_UPSTREAM_URL", f"https://[{MARKER}", "must be a full address"),
        ("KC_BOOTSTRAP_ADMIN_PASSWORD", MARKER, "do not pass it on"),
        ("SSRA_POSTGRES_PASSWORD_FILE", "/", "no such file"),
        ("SSRA_PKI_DIR", f"/{MARKER}", "has no folder postgres"),
        ("SSRA_EDGE_TLS_DIR", f"/{MARKER}", "has no file tls.crt"),
        ("SSRA_EDGE_TLS_DIR", f"/{MARKER}", "has no file tls.key"),
        ("SSRA_EDGE_PORT", "8443", "is also the port for TLS"),
        ("SSRA_EDGE_TRUSTED_PROXIES_FILE", f"/{MARKER}", "no such file"),
        ("SSRA_LLM_UPSTREAM_URL", f"https://{MARKER}.example/v1", "the gateway has no way out"),
        ("SSRA_DECISION_UPSTREAM_URL", f"http://{MARKER}:1/v1", "the gateway has no way out"),
        ("SSRA_CONFIRM_HMAC_SECRET", MARKER, "give SSRA_CONFIRM_HMAC_SECRET_FILE instead"),
        ("SSRA_METRICS_TOKEN_FILE", f"/{MARKER}", "no such file"),
        ("STORE_RAW_PROMPTS", "true", "must stay off"),
        ("SSRA_LLM_COMPOSE_MOD", MARKER, "no such setting"),
        ("SSRA_VOICE_CARRYOVER_HMAC_KEY", MARKER, "do not pass it on"),
        ("SSRA_ALERTMANAGER_WEBHOOK_FILE", "", "is missing"),
        ("SSRA_AUDIT_LOG_PATH", "", "must name a file on durable storage"),
        ("SSRA_AUDIT_LOG_PATH", "/tmp/audit.jsonl", _AUDIT_RULE),  # noqa: S108
        ("SSRA_AUDIT_LOG_PATH", f"/{MARKER}/audit.jsonl", _AUDIT_RULE),
        ("SSRA_AUDIT_LOG_PATH", f"{MARKER}.jsonl", _AUDIT_RULE),
        ("SSRA_AUDIT_LOG_PATH", "var/lib/ssra-audit/audit.jsonl", _AUDIT_RULE),
        ("SSRA_AUDIT_LOG_PATH", "/var/lib/ssra-audit/../x", _AUDIT_RULE),
        ("SSRA_AUDIT_LOG_PATH", "/var/lib/ssra-audit-old/audit.jsonl", _AUDIT_RULE),
        ("SSRA_AUDIT_LOG_PATH", "/var/lib/ssra-audit", _AUDIT_RULE),
        ("SSRA_AUDIT_LOG_PATH", "/var/lib/ssra-audit/", _AUDIT_RULE),
        ("METRICS_TOKEN", MARKER, "do not pass it on"),
        ("SSRA_ASR_PORT", "9000", "do not pass it on"),
        ("SSRA_ENABLE_UPSTREAM_T3_TCC", "true", "must be one of: 0, 1"),
        ("POSTGRES_PASSWORD", "", "Compose does not start without it"),
        ("SSRA_LLM_COMPOSE_MODE", "rephrase", "waits for OQ-018"),
        ("SSRA_DECISION_MODE", "shadow", "waits for OQ-026"),
    ],
)
def test_the_check_names_the_fault_and_not_the_value(
    name: str, value: str, says: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _finished_production_file(tmp_path, **{name: value})
    capsys.readouterr()
    assert _check(path, "production") == 1
    shown = capsys.readouterr().out
    assert any(name in line and says in line for line in shown.splitlines()), shown
    assert MARKER not in shown
    if says == _AUDIT_RULE:
        assert value not in shown


def test_a_weak_secret_in_a_file_is_a_fault(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    weak = tmp_path / "weak"
    weak.write_text("short", encoding="utf-8")
    path = _finished_production_file(tmp_path, SSRA_FLAG_HMAC_SECRET_FILE=str(weak))
    assert _check(path, "production") == 1
    assert "SSRA_FLAG_HMAC_SECRET" in capsys.readouterr().out


def test_secrets_are_made_once_and_only_the_owner_can_open_the_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / "secrets"
    folder.mkdir(mode=0o755)
    (folder / "metrics_token").write_text("made by somebody else", encoding="utf-8")
    assert tool.main(["secrets", str(folder)]) == 0
    first = {path.name: path.read_text(encoding="utf-8") for path in folder.iterdir()}
    assert tool.main(["secrets", str(folder)]) == 0

    assert {path.name: path.read_text(encoding="utf-8") for path in folder.iterdir()} == first
    assert first["metrics_token"] == "made by somebody else"
    assert len(set(first.values())) == len(first)
    assert stat.S_IMODE(folder.stat().st_mode) == 0o700
    # The services run under other user numbers, and Compose mounts a file as it is here.
    assert stat.S_IMODE((folder / "confirm_hmac_secret").stat().st_mode) == 0o444
    shown = capsys.readouterr().out
    assert not [name for name, value in first.items() if value in shown]


def test_the_local_file_gets_random_passwords_and_is_never_replaced(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / ".env"
    assert tool.main(["init", "--env-file", str(path)]) == 0
    written = path.read_text(encoding="utf-8")
    password = tool.read_env_file(path)["POSTGRES_PASSWORD"]
    assert len(password) >= 32
    assert password not in capsys.readouterr().out
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert _check(path, "local") == 0
    assert tool.main(["init", "--env-file", str(path)]) == 1
    assert path.read_text(encoding="utf-8") == written


def test_the_template_for_the_dashboard_passes_its_own_check(tmp_path: Path) -> None:
    path = tmp_path / "space.env"
    path.write_text(tool.template("space", tool.load_catalogue()), encoding="utf-8")
    assert _check(path, "space") == 0
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("MODE=reference", "MODE=production"), encoding="utf-8")
    assert _check(path, "space") == 1
    # The runbook for documents tells an operator to set this, so the check must accept it.
    for choice in ("on", "off"):
        path.write_text(f"{text}\nSSRA_DOCUMENT_READING={choice}\n", encoding="utf-8")
        assert _check(path, "space") == 0
    for pages, result in (("0", 1), ("1", 0), ("20", 0), ("21", 1)):
        path.write_text(f"{text}\nSSRA_DOCUMENT_MAX_PAGES={pages}\n", encoding="utf-8")
        assert _check(path, "space") == result, pages


def test_the_production_template_names_every_file_that_compose_mounts() -> None:
    text = (ROOT / "infra/compose/docker-compose.prod.yml").read_text(encoding="utf-8")
    mounted = {
        secret["file"][2:].split(":")[0] for secret in yaml.safe_load(text)["secrets"].values()
    }
    assert mounted <= set(tool.read_env_file(ROOT / ".env.production.example"))


def test_the_production_template_keeps_the_audit_log_where_compose_keeps_it() -> None:
    text = (ROOT / "infra/compose/docker-compose.prod.yml").read_text(encoding="utf-8")
    path = tool.read_env_file(ROOT / ".env.production.example").get("SSRA_AUDIT_LOG_PATH")
    assert f"${{SSRA_AUDIT_LOG_PATH:-{path}}}" in text


def test_the_local_template_is_not_finished_until_it_has_passwords(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _check(ROOT / ".env.example", "local") == 1
    assert "POSTGRES_PASSWORD" in capsys.readouterr().out


def test_values_are_read_as_compose_reads_them(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        "LOG_LEVEL=INFO # routine\nexport SSRA_LLM_MODEL='a # b' # name\n"
        'POSTGRES_USER="ssra"\nPOSTGRES_DB=a#b\n# POSTGRES_PORT=1\nLOG_FORMAT=\n',
        encoding="utf-8",
    )
    assert tool.read_env_file(path) == {
        "LOG_LEVEL": "INFO",
        "SSRA_LLM_MODEL": "a # b",
        "POSTGRES_USER": "ssra",
        "POSTGRES_DB": "a#b",
        "LOG_FORMAT": "",
    }


def test_a_key_that_was_pasted_without_quotes_is_not_shown(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / ".env"
    path.write_text(
        "LOG_LEVEL=INFO\nSSRA_LLM_MODEL=-----BEGIN KEY-----\nTopSecretPart\nEndOfTheKey==\n",
        encoding="utf-8",
    )
    assert _check(path, "local") == 1
    shown = capsys.readouterr().out
    assert "line 3" in shown
    assert "line 4" in shown
    assert "TopSecretPart" not in shown
    assert "EndOfTheKey" not in shown


def test_an_empty_password_file_is_a_fault(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "empty"
    empty.write_text("\n", encoding="utf-8")
    path = _finished_production_file(tmp_path, SSRA_POSTGRES_PASSWORD_FILE=str(empty))
    assert _check(path, "production") == 1
    assert "SSRA_POSTGRES_PASSWORD_FILE: the file is empty" in capsys.readouterr().out


def test_a_relative_path_starts_where_compose_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _finished_production_file(tmp_path)
    text = path.read_text(encoding="utf-8").replace(f"{tmp_path}/", "./")
    path.write_text(text, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert _check(path, "production") == 1

    compose = tool.COMPOSE
    for kind in ("", ".prod", ".documents", ".documents.prod"):
        name = f"docker-compose{kind}.yml"
        (tmp_path / name).write_text((compose / name).read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(tool, "COMPOSE", tmp_path)
    monkeypatch.chdir("/")
    assert _check(path, "production") == 0


def test_a_failed_write_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = tmp_path / "secrets"

    def full_disk(*_: object) -> None:
        raise OSError("no space left")

    with monkeypatch.context() as broken:
        broken.setattr(tool.os, "fchmod", full_disk)
        with pytest.raises(OSError, match="no space left"):
            tool.main(["secrets", str(folder)])
    assert list(folder.iterdir()) == []
    assert tool.main(["secrets", str(folder)]) == 0


def test_the_reference_page_names_the_gpu_stack_only_where_a_setting_arrives() -> None:
    places = {
        line.split("`")[1]: line.rsplit("|", 2)[1]
        for line in (ROOT / "docs/runbooks/configuration.md").read_text("utf-8").splitlines()
        if line.startswith("| `")
    }
    assert "GPU stack" in places["SSRA_LLM_COMPOSE_MODE"]
    assert "GPU stack" in places["SSRA_LLM_TIMEOUT_SECONDS"]
    assert "GPU stack" not in places["SSRA_PKI_DIR"]
    assert "GPU stack" not in places["SSRA_ORPHEUS_2VCPU_MAX_CHARS"]
    assert all(place.strip() for place in places.values())


def test_the_documented_production_start_includes_the_alerts() -> None:
    page = (ROOT / "docs/runbooks/configuration.md").read_text(encoding="utf-8")
    command = next(line for line in page.splitlines() if "docker-compose.prod.yml" in line)
    services = yaml.safe_load((ROOT / "infra/compose/docker-compose.prod.yml").read_text("utf-8"))[
        "services"
    ]
    for name in ("prometheus", "alertmanager"):
        assert any(f"--profile {profile} " in command for profile in services[name]["profiles"])


def test_a_prepared_folder_keeps_the_group_for_later_secrets(tmp_path: Path) -> None:
    folder = tmp_path / "secrets"
    folder.mkdir()
    folder.chmod(0o2755)
    assert tool.main(["secrets", str(folder)]) == 0
    assert stat.S_IMODE(folder.stat().st_mode) == 0o2700


def test_the_check_knows_which_user_reads_each_file() -> None:
    found = {(setting, folder): (user, groups) for setting, folder, user, groups in READERS()}
    assert found["SSRA_EDGE_TLS_DIR", ""] == (101, {101})
    assert found["SSRA_EDGE_TRUSTED_PROXIES_FILE", ""] == (101, {101})
    assert found["SSRA_VALKEY_ACL_FILE", ""] == (999, {1000, 10001})
    assert found["SSRA_PKI_DIR", "postgres"] == (999, {999, 10001})
    assert found["SSRA_PKI_DIR", "nats"] == (10001, {10001})
    assert found["SSRA_PKI_DIR", "api"] == (10001, {10001})
    assert found["SSRA_ALERTMANAGER_WEBHOOK_FILE", ""] == (65534, {65534})
    assert {folder for _, folder in found if folder} == set(tool.certificate_folders())


@pytest.mark.parametrize("mode", [0o400, 0o440, 0o600])
def test_a_secret_that_the_service_cannot_read_is_a_fault(
    mode: int, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The file belongs to whoever runs this test, as it would belong to the administrator."""
    path = _finished_production_file(tmp_path)
    (tmp_path / "secrets" / "postgres_password").chmod(mode)
    assert _check(path, "production") == 1
    shown = capsys.readouterr().out
    assert "SSRA_POSTGRES_PASSWORD_FILE: user 999 of a service cannot read it" in shown
    assert "SSRA_POSTGRES_PASSWORD_FILE: user 10001 of a service cannot read it" in shown


@pytest.mark.parametrize(
    ("owner", "group", "mode", "reads"),
    [
        (1, 2, 0o440, False),
        (1, 10001, 0o440, True),
        (999, 2, 0o400, True),
        (1, 2, 0o444, True),
        (1, 10001, 0o404, False),
    ],
)
def test_the_first_class_that_fits_decides_who_reads_a_file(
    owner: int, group: int, mode: int, reads: bool
) -> None:
    info = tool.os.stat_result((stat.S_IFREG | mode, 0, 0, 1, owner, group, 0, 0, 0, 0))
    assert tool.may(info, 999, {999, 10001}, 4) is reads


def test_a_key_belongs_to_its_service_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _finished_production_file(tmp_path)
    key = tmp_path / "pki" / "postgres" / "postgres.key"
    key.write_text(MARKER, encoding="utf-8")
    key.chmod(0o400)
    fault = "SSRA_PKI_DIR: postgres/postgres.key has to belong to user"
    assert _check(path, "production") == 1
    assert f"{fault} 999 with mode 0400" in capsys.readouterr().out

    me = tool.os.getuid()
    monkeypatch.setattr(tool, "readers", lambda: [("SSRA_PKI_DIR", "postgres", me, {0})])
    assert _check(path, "production") == 0
    key.chmod(0o440)
    capsys.readouterr()
    assert _check(path, "production") == 1
    shown = capsys.readouterr().out
    assert fault in shown
    assert MARKER not in shown


@pytest.mark.parametrize(
    ("file", "mode", "says"),
    [
        ("tls.key", 0o440, "tls.key has to belong to user"),
        ("tls.crt", 0o000, "cannot read tls.crt"),
        ("", 0o300, "cannot read it"),
        ("", 0o000, "cannot look at it (Permission denied)"),
    ],
)
def test_the_entrance_can_read_its_certificate_and_keeps_its_key(
    file: str, mode: int, says: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _finished_production_file(tmp_path)
    place = tmp_path / "entrance" / file
    before = place.stat().st_mode
    place.chmod(mode)
    try:
        assert _check(path, "production") == 1
    finally:
        place.chmod(before)
    shown = capsys.readouterr().out
    assert f"SSRA_EDGE_TLS_DIR: {says}" in shown or (
        "SSRA_EDGE_TLS_DIR: user" in shown and says in shown
    )
    assert "has no file" not in shown
    assert MARKER not in shown


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("# nobody\n", None),
        ("set_real_ip_from 192.0.2.10; # balancer\n  set_real_ip_from 2001:db8::/32;\n", None),
        ("set_real_ip_from 0.0.0.0/0;\n", "line 1 names every computer"),
        ("# all\nset_real_ip_from ::/0;\n", "line 2 names every computer"),
        ("set_real_ip_from 192.0.2.10\n", "line 1 is not"),
        ("set_real_ip_from balancer.example;\n", "line 1 is not"),
        ("set_real_ip_from 192.0.2.300;\n", "line 1 is not"),
        ("real_ip_header X-Real-IP;\n", "line 1 is not"),
    ],
)
def test_the_file_of_the_trusted_proxies_names_addresses_only(
    text: str, says: str | None, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    file = tmp_path / "proxies.conf"
    file.write_text(text, encoding="utf-8")
    path = _finished_production_file(tmp_path, SSRA_EDGE_TRUSTED_PROXIES_FILE=str(file))
    assert _check(path, "production") == (0 if says is None else 1)
    shown = capsys.readouterr().out
    assert says is None or f"SSRA_EDGE_TRUSTED_PROXIES_FILE: {says}" in shown


def test_the_shipped_list_of_proxies_passes_the_check(tmp_path: Path) -> None:
    shipped = str(ROOT / "infra/edge/trusted-proxies.conf")
    path = _finished_production_file(tmp_path, SSRA_EDGE_TRUSTED_PROXIES_FILE=shipped)
    assert _check(path, "production") == 0


def test_the_gateway_may_use_a_model_of_the_stack(tmp_path: Path) -> None:
    path = _finished_production_file(
        tmp_path,
        SSRA_LLM_UPSTREAM_URL="http://vllm-sovereign:8001/v1",
        SSRA_DECISION_UPSTREAM_URL="http://sunflower-llm:8001/v1",
    )
    assert _check(path, "production") == 0


def _authority(name: str, signed_by: str) -> bytes:
    key = ec.generate_private_key(ec.SECP384R1())
    now = dt.datetime.now(dt.UTC)
    subject, issuer = (
        x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, n)]) for n in (name, signed_by)
    )
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(1)
        .not_valid_before(now)
        .not_valid_after(now + dt.timedelta(days=1))
        .sign(key, hashes.SHA384())
    )
    return certificate.public_bytes(serialization.Encoding.PEM)


def test_an_entry_that_cannot_be_looked_at_is_a_fault_and_the_check_goes_on(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _finished_production_file(tmp_path)
    (tmp_path / "pki/postgres/postgres.key").symlink_to("nowhere")
    for closed, entry in (("pki/nats", "postgres/postgres.key"), ("pki", "postgres")):
        (tmp_path / closed).chmod(0)
        try:
            assert _check(path, "production") == 1
        finally:
            (tmp_path / closed).chmod(0o755)
        shown = capsys.readouterr().out
        assert f"SSRA_PKI_DIR: cannot look at {entry} (" in shown
        assert "SSRA_PKI_DIR: cannot look at nats (Permission denied)" in shown
        assert "has no folder" not in shown


def test_an_authority_without_its_root_is_a_fault(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """PostgreSQL and Valkey then refuse every certificate (seen in the drill of ADR-054)."""
    path = _finished_production_file(tmp_path)
    file = tmp_path / "pki" / "postgres" / "ca.crt"
    root, middle = _authority("root", "root"), _authority("middle", "root")
    for content, faults in ((root, 0), (middle + root, 0), (middle, 1), (b"no certificate", 1)):
        file.write_bytes(content)
        assert _check(path, "production") == faults
    assert "SSRA_PKI_DIR: postgres/ca.crt has to hold" in capsys.readouterr().out


def test_reading_documents_in_production_needs_its_approval_scanner_and_keys(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = _finished_production_file(tmp_path, SSRA_DOCUMENT_READING="on")
    capsys.readouterr()
    assert _check(path, "production") == 1
    shown = capsys.readouterr().out
    missing = ("READING_APPROVAL", "SCANNER_ADDRESS", "GATEWAY_TOKEN_FILE", "READER_TOKEN_FILE")
    for name in missing:
        assert f"SSRA_DOCUMENT_{name}: is missing" in shown
    assert "SSRA_DOCUMENT_GATEWAY_URL" not in shown

    key = tmp_path / "document_key"
    key.write_text(MARKER, encoding="utf-8")
    values = {
        "SSRA_DOCUMENT_READING_APPROVAL": "SSRA/ICT/synthetic/1",
        "SSRA_DOCUMENT_SCANNER_ADDRESS": "clamd:3310",
        "SSRA_DOCUMENT_GATEWAY_TOKEN_FILE": str(key),
        "SSRA_DOCUMENT_READER_TOKEN_FILE": str(key),
    }
    with path.open("a", encoding="utf-8") as file:
        file.write("".join(f"{name}={value}\n" for name, value in values.items()))
    # Every value is right, and it still waits for SSRA.
    assert _check(path, "production") == 1
    shown = capsys.readouterr().out
    assert "WRONG" not in shown
    assert "SSRA_DOCUMENT_READING: waits for OQ-017" in shown
    assert MARKER not in shown

    with path.open("a", encoding="utf-8") as file:
        file.write("SSRA_DOCUMENT_GATEWAY_URL=http://agentgateway:8090\n")
        file.write("SSRA_DOCUMENT_READER_URL=http://document-reader:8004\n")
        file.write("SSRA_DOCUMENT_READING_APPROVAL=pending\n")
    assert _check(path, "production") == 1
    shown = capsys.readouterr().out
    for name in ("GATEWAY", "READER"):
        assert f"SSRA_DOCUMENT_{name}_URL: has to start with https://" in shown
    assert "SSRA_DOCUMENT_READING_APPROVAL: has to be the reference of a paper" in shown
