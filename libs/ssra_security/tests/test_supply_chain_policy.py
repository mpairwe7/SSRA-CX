"""Regression tests for repository-owned CI supply-chain policy checks."""

from __future__ import annotations

import importlib.util
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import cast

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
VERIFY_SUPPLY_CHAIN_PATH = REPOSITORY_ROOT / "tools" / "verify_supply_chain_and_signatures.py"
# OPA 1.23.3, `opa_linux_amd64_static`.
_OPA_SHA256 = "eb9f15fa31dcef64b0becae753dbd3e27ec6fe7641748614d4ea7903af50bd1c"


def _workflow_verifier() -> Callable[[Path], None]:
    """Load the policy function without making tools a runtime package."""
    spec = importlib.util.spec_from_file_location("supply_chain_verifier", VERIFY_SUPPLY_CHAIN_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return cast(Callable[[Path], None], module.__dict__["verify_workflow_integrity"])


def _write_workflow(
    tmp_path: Path,
    uses: str,
    *,
    include_permissions: bool = True,
    filename: str = "fixture.yml",
) -> Path:
    """Create the smallest representative workflow fixture for policy validation."""
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    permissions = "permissions: {}\n" if include_permissions else ""
    (workflows_dir / filename).write_text(
        "\n".join(
            (
                "name: fixture",
                permissions.rstrip(),
                "jobs:",
                "  verify:",
                "    permissions: {}",
                "    runs-on: ubuntu-latest",
                "    steps:",
                f"      - uses: {uses}",
                "        with:",
                "          persist-credentials: false",
                "",
            )
        ),
        encoding="utf-8",
    )
    return workflows_dir


def _dependabot_verifier() -> Callable[[Path], None]:
    """Load the Dependabot policy check without making tools a runtime package."""
    spec = importlib.util.spec_from_file_location("supply_chain_verifier", VERIFY_SUPPLY_CHAIN_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return cast(Callable[[Path], None], module.__dict__["verify_dependabot_policy"])


def _ci_security_policy_verifier() -> Callable[[Path], None]:
    """Load the CI-specific policy check without making tools a runtime package."""
    spec = importlib.util.spec_from_file_location("supply_chain_verifier", VERIFY_SUPPLY_CHAIN_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return cast(Callable[[Path], None], module.__dict__["verify_ci_security_policy"])


def _uv_cooldown_policy_verifier() -> Callable[[Path], None]:
    """Load the uv cooldown policy check without making tools a runtime package."""
    spec = importlib.util.spec_from_file_location("supply_chain_verifier", VERIFY_SUPPLY_CHAIN_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return cast(Callable[[Path], None], module.__dict__["verify_uv_cooldown_policy"])


def _write_uv_policy_fixture(
    tmp_path: Path,
    *,
    pyproject_override: str = "",
    lock_override: str = "",
    certifi_version: str = "2026.11.20",
) -> None:
    """Create the smallest lock pair that satisfies the zero-exception uv cooldown policy."""
    (tmp_path / "pyproject.toml").write_text(
        f"""[tool.uv]
required-version = "==0.13.7"
exclude-newer = "1 week"
{pyproject_override}""",
        encoding="utf-8",
    )
    (tmp_path / "uv.lock").write_text(
        f'''version = 1

[options]
exclude-newer-span = "P1W"
{lock_override}
[[package]]
name = "certifi"
version = "{certifi_version}"
source = {{ registry = "https://pypi.org/simple" }}
''',
        encoding="utf-8",
    )


def test_workflow_policy_rejects_tag_pinned_action(tmp_path: Path) -> None:
    """A mutable action tag must fail before an unsafe workflow can merge."""
    workflows_dir = _write_workflow(tmp_path, "actions/checkout@v4")

    with pytest.raises(AssertionError, match="Unpinned GitHub Action"):
        _workflow_verifier()(workflows_dir)


def test_workflow_policy_requires_default_permissions(tmp_path: Path) -> None:
    """Every workflow must deny token scopes until a job opts in explicitly."""
    workflows_dir = _write_workflow(
        tmp_path,
        "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
        include_permissions=False,
    )

    with pytest.raises(AssertionError, match="permissions"):
        _workflow_verifier()(workflows_dir)


@pytest.mark.parametrize(
    "trigger",
    (
        "on: pull_request_target",
        "on: [pull_request, pull_request_target]",
        "on:\n  pull_request_target: {}",
    ),
)
def test_workflow_policy_rejects_all_pull_request_target_trigger_forms(
    tmp_path: Path, trigger: str
) -> None:
    """The forbidden trigger must fail for each valid GitHub Actions YAML form."""
    workflows_dir = _write_workflow(
        tmp_path,
        "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
    )
    workflow_path = workflows_dir / "fixture.yml"
    workflow_path.write_text(
        f"{trigger}\n{workflow_path.read_text(encoding='utf-8')}", encoding="utf-8"
    )

    with pytest.raises(AssertionError, match="pull_request_target"):
        _workflow_verifier()(workflows_dir)


def test_workflow_policy_checks_yaml_extension(tmp_path: Path) -> None:
    """A `.yaml` workflow must receive the same immutable-action validation as `.yml`."""
    workflows_dir = _write_workflow(tmp_path, "actions/checkout@v4", filename="fixture.yaml")

    with pytest.raises(AssertionError, match="Unpinned GitHub Action"):
        _workflow_verifier()(workflows_dir)


def test_dependabot_policy_rejects_a_short_cooldown(tmp_path: Path) -> None:
    """Dependency update automation must retain the repository's seven-day holdback."""
    dependabot_dir = tmp_path / ".github"
    dependabot_dir.mkdir()
    (dependabot_dir / "dependabot.yml").write_text(
        """version: 2
updates:
  - package-ecosystem: npm
    directory: /
    schedule: {interval: weekly}
    cooldown: {default-days: 6}
  - package-ecosystem: uv
    directory: /
    schedule: {interval: weekly}
    cooldown: {default-days: 7}
  - package-ecosystem: github-actions
    directory: /
    schedule: {interval: weekly}
    cooldown: {default-days: 7}
""",
        encoding="utf-8",
    )

    with pytest.raises(AssertionError, match="seven-day cooldown"):
        _dependabot_verifier()(tmp_path)


def test_ci_policy_rejects_duplicate_pnpm_version_source(tmp_path: Path) -> None:
    """CI must use the integrity-pinned packageManager declaration as its only pnpm source."""
    source = (REPOSITORY_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    action = "uses: pnpm/action-setup@73e46992e05b19abd31f2f3c20e0e7370d762115 # v6.1.1"
    assert action in source
    fixture = source.replace(
        action,
        f'{action}\n        with:\n          version: "10.33.0"',
        1,
    )
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "ci.yml").write_text(fixture, encoding="utf-8")
    (tmp_path / ".github" / "CODEOWNERS").write_text(
        "/.github/workflows/** @ssra-org/secops\n/.github/dependabot.yml @ssra-org/secops\n",
        encoding="utf-8",
    )

    with pytest.raises(AssertionError, match="derive pnpm"):
        _ci_security_policy_verifier()(tmp_path)


def test_uv_policy_rejects_any_pyproject_package_cooldown_exception(tmp_path: Path) -> None:
    _write_uv_policy_fixture(
        tmp_path,
        pyproject_override='exclude-newer-package = { requests = "2026-10-21T00:00:00Z" }\n',
    )

    with pytest.raises(AssertionError, match="exclude-newer-package"):
        _uv_cooldown_policy_verifier()(tmp_path)


def test_uv_policy_rejects_any_lockfile_package_cooldown_exception(tmp_path: Path) -> None:
    _write_uv_policy_fixture(
        tmp_path,
        lock_override='[options.exclude-newer-package]\ncertifi = "2026-10-21T00:00:00Z"\n',
    )

    with pytest.raises(AssertionError, match="exclude-newer-package"):
        _uv_cooldown_policy_verifier()(tmp_path)


def test_uv_policy_rejects_vulnerable_certifi_version(tmp_path: Path) -> None:
    _write_uv_policy_fixture(tmp_path, certifi_version="2026.10.18")

    with pytest.raises(AssertionError, match="GHSA-6q48-6c7w-9gw2"):
        _uv_cooldown_policy_verifier()(tmp_path)


def _sec_pipeline_module() -> dict[str, object]:
    """Load `tools/run_sast_dast_sec_pipeline.py` for direct regression testing."""
    sec_path = REPOSITORY_ROOT / "tools" / "run_sast_dast_sec_pipeline.py"
    spec = importlib.util.spec_from_file_location("sec_pipeline_runner", sec_path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.__dict__


def test_ci_policy_rejects_compromised_trivy_v0694_in_workflow(tmp_path: Path) -> None:
    """CI policy must block the March 2026 compromised Trivy v0.69.4 release."""
    source = (REPOSITORY_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    fixture = source.replace("v0.69.3", "v0.69.4")
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "ci.yml").write_text(fixture, encoding="utf-8")
    (tmp_path / ".github" / "CODEOWNERS").write_text(
        "/.github/workflows/** @ssra-org/secops\n/.github/dependabot.yml @ssra-org/secops\n",
        encoding="utf-8",
    )

    with pytest.raises(AssertionError, match=r"Trivy v0\.69\.3"):
        _ci_security_policy_verifier()(tmp_path)


def test_ci_policy_rejects_missing_trufflehog_verification_in_secret_history(
    tmp_path: Path,
) -> None:
    """secret-history must retain SHA-256 verified TruffleHog v3 with --no-update."""
    source = (REPOSITORY_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    fixture = source.replace(
        "trufflehog git file://. --results=verified --fail --no-update",
        "trufflehog git file://. --results=verified --fail",
    )
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "ci.yml").write_text(fixture, encoding="utf-8")
    (tmp_path / ".github" / "CODEOWNERS").write_text(
        "/.github/workflows/** @ssra-org/secops\n/.github/dependabot.yml @ssra-org/secops\n",
        encoding="utf-8",
    )

    with pytest.raises(AssertionError, match="TruffleHog v3"):
        _ci_security_policy_verifier()(tmp_path)


def _copy_ci(target: Path) -> Path:
    (target / ".github" / "workflows").mkdir(parents=True)
    for name in ("workflows/ci.yml", "CODEOWNERS"):
        shutil.copy(REPOSITORY_ROOT / ".github" / name, target / ".github" / name)
    return target / ".github"


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("/v1.23.3/opa_linux_amd64_static", "/latest/opa_linux_amd64_static"),
        (_OPA_SHA256, "0" * 64),
        ('"$RUNNER_TEMP/opa" | sha256sum --check', '"$RUNNER_TEMP/opa"'),
    ],
)
def test_ci_asks_exactly_the_policy_engine_that_was_reviewed(
    old: str, new: str, tmp_path: Path
) -> None:
    workflow = _copy_ci(tmp_path) / "workflows" / "ci.yml"
    _ci_security_policy_verifier()(tmp_path)
    text = workflow.read_text(encoding="utf-8")
    assert text.count(old) == 1
    workflow.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(AssertionError, match="OPA"):
        _ci_security_policy_verifier()(tmp_path)


@pytest.mark.parametrize("folder", ["/.claude/", "/.agents/", "/mcp-servers/", "/infra/gateway/"])
def test_what_gives_rights_to_tools_has_an_owner(folder: str, tmp_path: Path) -> None:
    owners = _copy_ci(tmp_path) / "CODEOWNERS"
    rules = owners.read_text(encoding="utf-8").splitlines()
    owners.write_text("\n".join(r for r in rules if not r.startswith(folder)), encoding="utf-8")
    with pytest.raises(AssertionError, match=folder):
        _ci_security_policy_verifier()(tmp_path)


def test_python_sast_rejects_eval_and_unbounded_httpx_client(tmp_path: Path) -> None:
    """Python AST SAST must block dangerous sinks (including import aliases), SQL +, and unbounded httpx."""
    mod = _sec_pipeline_module()
    sast_fn = cast(Callable[[Path], list[dict[str, str]]], mod["run_python_ast_and_agentic_sast"])

    libs_dir = tmp_path / "libs" / "sample"
    libs_dir.mkdir(parents=True)
    bad_file = libs_dir / "bad.py"
    bad_file.write_text("x = eval('1 + 1')\n", encoding="utf-8")

    with pytest.raises(AssertionError, match="SAST-PY-01"):
        sast_fn(tmp_path)

    bad_file.write_text(
        "from pickle import loads as decode_blob\nx = decode_blob(b'123')\n",
        encoding="utf-8",
    )
    with pytest.raises(AssertionError, match="SAST-PY-01"):
        sast_fn(tmp_path)

    bad_file.write_text(
        'def q(session, uid):\n    return session.execute("SELECT * FROM t WHERE id = " + uid)\n',
        encoding="utf-8",
    )
    with pytest.raises(AssertionError, match="SAST-PY-02"):
        sast_fn(tmp_path)

    bad_file.write_text("import httpx\nclient = httpx.Client()\n", encoding="utf-8")
    with pytest.raises(AssertionError, match="SAST-PY-03"):
        sast_fn(tmp_path)

    bad_file.write_text('import httpx\nres = httpx.get("https://example.com")\n', encoding="utf-8")
    with pytest.raises(AssertionError, match="SAST-PY-03"):
        sast_fn(tmp_path)


def test_frontend_sast_rejects_raw_innerhtml_assignment(tmp_path: Path) -> None:
    """Frontend SAST must reject raw innerHTML, +=, and insertAdjacentHTML sinks while allowing ==."""
    mod = _sec_pipeline_module()
    fe_sast_fn = cast(Callable[[Path], list[dict[str, str]]], mod["run_frontend_and_bff_sast"])

    web_src = tmp_path / "apps" / "web" / "src"
    web_src.mkdir(parents=True)
    target = web_src / "xss.ts"
    target.write_text(
        "export function render(el: HTMLElement, html: string) { el.innerHTML += html; }\n",
        encoding="utf-8",
    )

    with pytest.raises(AssertionError, match="SAST-FE-01"):
        fe_sast_fn(tmp_path)

    target.write_text(
        'export function render(el: HTMLElement, html: string) { el.insertAdjacentHTML("beforeend", html); }\n',
        encoding="utf-8",
    )
    with pytest.raises(AssertionError, match="SAST-FE-01"):
        fe_sast_fn(tmp_path)


def test_scanner_runner_rejects_unverified_path_binary(tmp_path: Path) -> None:
    """Scanner command runner must reject binaries outside the SHA-256 verified cache root or with wrong digest."""
    mod = _sec_pipeline_module()
    run_cmd = cast(Callable[..., None], mod["_run_verified_scanner_cmd"])
    cache_root_fn = cast(Callable[[], Path], mod["_get_owner_safe_scanner_cache_root"])

    with pytest.raises(AssertionError, match="ssra-verified-scanners"):
        run_cmd(
            ["/usr/bin/gitleaks", "detect"],
            cwd=tmp_path,
            expected_binary_sha256="0" * 64,
        )

    cache_root = cache_root_fn()
    fake_bin = cache_root / "tampered-scanner"
    fake_bin.write_bytes(b"#!/bin/sh\nexit 0\n")
    fake_bin.chmod(0o700)
    try:
        with pytest.raises(AssertionError, match="TOCTOU binary SHA-256 mismatch"):
            run_cmd(
                [str(fake_bin)],
                cwd=tmp_path,
                expected_binary_sha256="f" * 64,
            )
    finally:
        fake_bin.unlink(missing_ok=True)


def test_cicd_pipeline_model_and_live_asgi_dast_suite_pass() -> None:
    """Repository CI/CD model parity, Python/Frontend SAST, Live ASGI/BFF DAST, and SARIF builder must pass."""
    mod = _sec_pipeline_module()
    verify_model = cast(Callable[[Path], list[dict[str, str]]], mod["verify_cicd_pipeline_model"])
    py_sast = cast(Callable[[Path], list[dict[str, str]]], mod["run_python_ast_and_agentic_sast"])
    fe_sast = cast(Callable[[Path], list[dict[str, str]]], mod["run_frontend_and_bff_sast"])
    live_dast = cast(Callable[[], list[dict[str, str]]], mod["run_live_in_process_dast"])
    build_sarif = cast(
        Callable[[list[dict[str, str]]], dict[str, object]], mod["build_sarif_report"]
    )

    summaries = [
        *verify_model(REPOSITORY_ROOT),
        *py_sast(REPOSITORY_ROOT),
        *fe_sast(REPOSITORY_ROOT),
        *live_dast(),
    ]
    assert len(summaries) == 6
    sarif = build_sarif(summaries)
    assert sarif["version"] == "2.1.0"
    runs = sarif["runs"]
    assert isinstance(runs, list) and len(runs) == 1
    run_obj = runs[0]
    assert isinstance(run_obj, dict)
    assert isinstance(run_obj.get("invocations"), list) and len(run_obj["invocations"]) == 1
    assert isinstance(run_obj.get("artifacts"), list) and len(run_obj["artifacts"]) == 6


def test_gguf_gate_rejects_nonblocking_trivy_oci_scan(tmp_path: Path) -> None:
    """Removing `exit 1` from the blocking Trivy OCI image scan gate must fail verification."""
    verifier_path = REPOSITORY_ROOT / "tools" / "verify_supply_chain_and_signatures.py"
    spec = importlib.util.spec_from_file_location("supply_chain_verifier_trivy", verifier_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    gate_fn = cast(Callable[[Path], None], mod.verify_gguf_publication_gate)

    wf_src = (REPOSITORY_ROOT / ".github" / "workflows" / "docker-publish.yml").read_text(
        encoding="utf-8"
    )
    tampered = wf_src.replace(
        '            echo "::error::Blocking Trivy OCI image scan failed for ${ref} (critical_vulns=${crit_vulns}, secrets=${secrets_found})."\n            exit 1',
        '            echo "::error::Blocking Trivy OCI image scan failed for ${ref} (critical_vulns=${crit_vulns}, secrets=${secrets_found})."',
        1,
    )
    assert tampered != wf_src
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "docker-publish.yml").write_text(tampered, encoding="utf-8")
    web_dir = tmp_path / "apps" / "web"
    web_dir.mkdir(parents=True)
    (web_dir / "server.js").write_text(
        (REPOSITORY_ROOT / "apps" / "web" / "server.js").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    with pytest.raises(AssertionError, match="blocking exit 1 gate"):
        gate_fn(tmp_path)


def _assert_publication_gate_rejects(tmp_path: Path, job: str, old: str, new: str) -> None:
    """Change one condition of a publishing job and expect the gate to name that job (ADR-045)."""
    verifier_path = REPOSITORY_ROOT / "tools" / "verify_supply_chain_and_signatures.py"
    spec = importlib.util.spec_from_file_location("supply_chain_verifier_publisher", verifier_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    gate_fn = cast(Callable[[Path], None], mod.verify_gguf_publication_gate)

    source = (REPOSITORY_ROOT / ".github" / "workflows" / "docker-publish.yml").read_text(
        encoding="utf-8"
    )
    before, start, rest = source.partition(f"\n  {job}:\n")
    tampered = rest.replace(old, new, 1)
    assert tampered != rest
    workflows_dir = tmp_path / ".github" / "workflows"
    workflows_dir.mkdir(parents=True)
    (workflows_dir / "docker-publish.yml").write_text(before + start + tampered, encoding="utf-8")
    with pytest.raises(AssertionError, match=f"may run the {job} job"):
        gate_fn(tmp_path)


@pytest.mark.parametrize("job", ["image", "sign", "revoke-gguf-artifacts", "deploy-space"])
def test_only_one_repository_may_publish(tmp_path: Path, job: str) -> None:
    _assert_publication_gate_rejects(tmp_path, job, "'landwind22/SSRA-CX'", "'mpairwe7/SSRA-CX'")


@pytest.mark.parametrize(
    "wider",
    [
        "{guard} || 'mpairwe7/SSRA-CX' == github.repository",
        "({guard} || github.repository_owner == 'mpairwe7')",
        "(github.event_name == 'pull_request' || {guard})",
        "true",
        "{guard} && '(' == '(' || true",
        "{guard} && 'it''s (' != '' || true",
        "{guard} && (true || true",
        "{guard} }}}} ${{{{ true || true",
    ],
)
def test_a_wider_condition_does_not_let_a_second_repository_publish(
    tmp_path: Path, wider: str
) -> None:
    guard = "github.repository == 'landwind22/SSRA-CX'"
    _assert_publication_gate_rejects(tmp_path, "sign", guard, wider.format(guard=guard))


def test_keycloak_entrypoint_and_tofu_encryption_verifiers_reject_regressions() -> None:
    """Negative fixtures must fail when Keycloak config permissions or OpenTofu state/plan enforcement regress."""
    verifier_path = REPOSITORY_ROOT / "tools" / "verify_supply_chain_and_signatures.py"
    spec = importlib.util.spec_from_file_location("supply_chain_verifier_p3", verifier_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    check_kc = cast(Callable[[object, object], None], mod.verify_keycloak_prod_entrypoint)
    check_tofu = cast(Callable[[str], None], mod.verify_tofu_encryption_config)

    good_entry = [
        "/bin/bash",
        "-c",
        'set -eu; umask 077; cfg=/opt/keycloak/data/tmp/keycloak.conf; exec /opt/keycloak/bin/kc.sh --config-file="$$cfg" "$$@"',
        "--",
    ]
    good_tmpfs = ["/opt/keycloak/data/tmp:rw,noexec,nosuid,size=64m"]
    check_kc(good_entry, good_tmpfs)

    bad_umask = [s.replace("umask 077", "umask 022") for s in good_entry]
    with pytest.raises(AssertionError, match="0600"):
        check_kc(bad_umask, good_tmpfs)

    with pytest.raises(AssertionError, match="tmpfs"):
        check_kc(good_entry, ["/var/cache:rw,noexec,nosuid,size=64m"])

    bad_order = [
        s.replace('--config-file="$$cfg" "$$@"', '"$$@" --config-file="$$cfg"') for s in good_entry
    ]
    with pytest.raises(AssertionError, match="subcommand"):
        check_kc(bad_order, good_tmpfs)

    good_tofu = (REPOSITORY_ROOT / "infra" / "tofu" / "main.tf").read_text(encoding="utf-8")
    check_tofu(good_tofu)

    bad_plan = good_tofu.replace(
        "plan {\n      method   = method.aes_gcm.state_cipher\n      enforced = true\n    }",
        "plan {\n      method   = method.aes_gcm.state_cipher\n      enforced = false\n    }",
        1,
    )
    assert bad_plan != good_tofu
    with pytest.raises(AssertionError, match="'plan' block must set enforced = true"):
        check_tofu(bad_plan)

    bad_state = good_tofu.replace(
        "state {\n      method   = method.aes_gcm.state_cipher\n      enforced = true\n    }",
        "state {\n      method   = method.aes_gcm.state_cipher\n      enforced = false\n    }",
        1,
    )
    assert bad_state != good_tofu
    with pytest.raises(AssertionError, match="'state' block must set enforced = true"):
        check_tofu(bad_state)


def _load_verifier_function(name: str) -> Callable[[Path], None]:
    """Load one policy check without making tools a runtime package."""
    spec = importlib.util.spec_from_file_location("supply_chain_verifier", VERIFY_SUPPLY_CHAIN_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return cast(Callable[[Path], None], module.__dict__[name])


def _verify_change_agents(repo_root: Path) -> None:
    _load_verifier_function("verify_change_agents")(repo_root)


def _copy_change_agents(target: Path) -> Path:
    for folder in (".agents", ".claude"):
        shutil.copytree(REPOSITORY_ROOT / folder, target / folder, symlinks=True)
    return target


def test_change_agents_keep_the_models_the_owner_chose(tmp_path: Path) -> None:
    _verify_change_agents(_copy_change_agents(tmp_path))
    agent = tmp_path / ".claude/agents/change-executor-sonnet.md"
    text = agent.read_text().replace("claude-sonnet-5-6", "sonnet")
    agent.write_text(f"{text}\nAn example in the text:\nmodel: claude-sonnet-5-6\n")
    with pytest.raises(AssertionError, match="change-executor-sonnet"):
        _verify_change_agents(tmp_path)


@pytest.mark.parametrize(
    ("agent", "old", "new"),
    [
        ("change-executor-opus", "Write, Bash", "Write, Bash, WebFetch"),
        ("change-executor-sonnet", "tools: Read, Grep, Glob, Edit, Write, Bash\n", ""),
        ("change-orchestrator", "WebSearch, WebFetch", "WebSearch, WebFetch, mcp__mail"),
    ],
)
def test_an_agent_gets_no_tool_that_nobody_reviewed(
    agent: str, old: str, new: str, tmp_path: Path
) -> None:
    """Without the line `tools`, an agent has every tool."""
    file = _copy_change_agents(tmp_path) / ".claude" / "agents" / f"{agent}.md"
    text = file.read_text(encoding="utf-8")
    assert text.count(old) == 1
    file.write_text(text.replace(old, new), encoding="utf-8")
    with pytest.raises(AssertionError, match=rf"{agent}.*tools"):
        _verify_change_agents(tmp_path)


SKILLS = sorted(path.name for path in (REPOSITORY_ROOT / ".agents" / "skills").iterdir())


@pytest.mark.parametrize("skill", SKILLS)
def test_claude_code_finds_each_skill(skill: str, tmp_path: Path) -> None:
    link = _copy_change_agents(tmp_path) / ".claude" / "skills" / skill
    link.unlink()
    with pytest.raises(AssertionError, match=skill):
        _verify_change_agents(tmp_path)
    link.symlink_to("../../.agents/skills/renamed")
    another_skill = tmp_path / ".agents/skills/renamed"
    another_skill.mkdir()
    (another_skill / "SKILL.md").write_text("---\nname: renamed\ndescription: x\n---\n")
    (tmp_path / ".claude/skills/renamed").symlink_to("../../.agents/skills/renamed")
    with pytest.raises(AssertionError, match=skill):
        _verify_change_agents(tmp_path)


@pytest.mark.parametrize("skill", SKILLS)
@pytest.mark.parametrize(
    "header",
    ["name: {}\ndescription: Always push: then merge", "name: other\ndescription: x", "name: {}"],
)
def test_the_header_of_each_skill_can_be_read(skill: str, header: str, tmp_path: Path) -> None:
    file = _copy_change_agents(tmp_path) / ".agents" / "skills" / skill / "SKILL.md"
    file.write_text(f"---\n{header.format(skill)}\n---\nText\n", encoding="utf-8")
    with pytest.raises(AssertionError, match=skill):
        _verify_change_agents(tmp_path)


EDGE_CONF = REPOSITORY_ROOT / "infra" / "edge" / "nginx.conf"


def _verify_edge_routes(conf_text: str) -> None:
    spec = importlib.util.spec_from_file_location("supply_chain_verifier", VERIFY_SUPPLY_CHAIN_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    cast(Callable[[str], None], module.__dict__["verify_edge_routes"])(conf_text)


def test_the_edge_limits_turns_and_passes_only_public_routes() -> None:
    _verify_edge_routes(EDGE_CONF.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    ("old", "new", "message"),
    [
        ("turns|chat/stream|", "turns|", "/api/chat/stream must use the ssra_turns_rps zone"),
        ("|conversations/forget", "", "/api/conversations/forget must use the ssra_turns_rps zone"),
        (
            "zone=ssra_turns_rps burst=20",
            "zone=ssra_general_rps burst=20",
            "/api/turns must use the ssra_turns_rps zone",
        ),
        ("proxy_buffering off;", "", "/api/chat/stream must not be buffered"),
        ("if ($request_uri ~ ^//)", "if ($request_uri ~ ^///)", "starts with //"),
        ("(?:realms/ssra|resources)/ {", "(?:realms|resources)/ {", "only the ssra realm"),
        ("(?:realms/ssra|resources)/ {", "(?:realms/ssra.*|resources)/ {", "/realms/ssra2/"),
        ("location ~* ^/realms(?:/|$)", "location ~* ^/realms-off$", "/realms/master/"),
        (
            "location /v1/ {",
            "location /v1/ {\n            proxy_pass http://api:8000;",
            "location '/v1/' passes requests to the core API",
        ),
        (
            "location = /v1/analytics/feedback {",
            "location ~ ^/v1/a {",
            "/v1/admin/feature-flags must get 404",
        ),
        ("mcp|a2a", "mcp", "/a2a must stay closed"),
        ("limit_conn ssra_documents 16;", "", "/api/documents/check must take a document"),
        ("location = /api/documents/check {", "location = /x {", "/api/documents/check must"),
    ],
)
def test_the_edge_check_rejects_a_wider_route(old: str, new: str, message: str) -> None:
    source = EDGE_CONF.read_text(encoding="utf-8")
    changed = source.replace(old, new)
    assert changed != source
    with pytest.raises(AssertionError, match=re.escape(message)):
        _verify_edge_routes(changed)


@pytest.mark.parametrize("package", ["onnxruntime==1.32.0", "numpy==2.5.5"])
@pytest.mark.parametrize("switch", ["    ORT_DISABLE_TELEMETRY=1 \\\n", ""])
def test_an_image_with_onnxruntime_must_switch_its_telemetry_off(
    tmp_path: Path, package: str, switch: str
) -> None:
    """The official builds report their use to Microsoft by default (ADR-058)."""
    service = tmp_path / "services" / "reader"
    service.mkdir(parents=True)
    (tmp_path / "Dockerfile").write_text("FROM scratch\n", encoding="utf-8")
    (service / "requirements.txt").write_text(f"# locked\n{package} \\\n", encoding="utf-8")
    (service / "Dockerfile").write_text(
        "FROM scratch\nCOPY services/reader/requirements.txt /tmp/requirements.txt\n"
        f"ENV PYTHONUNBUFFERED=1 \\\n{switch}    HOME=/tmp\n",
        encoding="utf-8",
    )
    verify = _load_verifier_function("verify_no_onnxruntime_telemetry")
    if package.startswith("onnxruntime") and not switch:
        with pytest.raises(AssertionError, match="ORT_DISABLE_TELEMETRY"):
            verify(tmp_path)
    else:
        verify(tmp_path)
