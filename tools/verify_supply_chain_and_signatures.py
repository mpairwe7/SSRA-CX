#!/usr/bin/env python3
"""Supply-Chain Hardening Verifier (Section 12.4 & ADR-015).

Verifies:
1. GitHub Actions workflows have explicit least-privilege permissions, immutable action SHAs,
   safe checkout settings, no `pull_request_target`, and required R1 scanner jobs.
2. `pnpm-workspace.yaml`, `pyproject.toml`, and Dependabot enforce a rolling seven-day
   cooldown and the selected package-manager trust policies.
3. The deployed frontend is the explicit Node BFF runtime, without stale Next.js configuration.
4. `ai/routing/model-routing.yaml` keeps `external_providers.enabled: false` by default (`OQ-004`).
5. `infra/edge/nginx.conf` limits every turn route and passes on only the public routes.
6. `infra/security/listeners.yaml` lists every port that a Compose file publishes or exposes. A service
   is on a network only for a connection of that list, and the firewall rules let only those through.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path
from typing import Any, NamedTuple, cast

import yaml

ROOT = Path(__file__).resolve().parents[1]
_ACTION_SHA_RE = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
_ZIZMOR_ACTION = "zizmorcore/zizmor-action@cc914d7f3750a2d13d75c7f184a1060aa0e9d482"
_GITLEAKS_ARCHIVE_SHA256 = "5bc41815076e6ed6ef8fbecc9d9b75bcae31f39029ceb55da08086315316e3ba"
_TRUFFLEHOG_ARCHIVE_SHA256 = "ed6d5c585f1e589c192c450369afb029050f76fe16e86a0cf58ee0658a67f86d"
_TRIVY_ARCHIVE_SHA256 = "1816b632dfe529869c740c0913e36bd1629cb7688bd5634f4a858c1d57c88b75"
_COMPROMISED_TRIVY_SHA256 = "822dd269ec10459572dfaaefe163dae693c344249a0161953f0d5cdd110bd2a0"
_PNPM_VERSION = "10.33.0"
_PNPM_INTEGRITY = (
    "sha512.10568bb4a6afb58c9eb3630da90cc9516417abebd3fabbe6739f0ae795728da1491e9db5a544"
    "c76ad8eb7570f5c4bb3d6c637b2cb41bfdcdb47fa823c8649319"
)
_UV_VERSION = "0.13.7"
_UV_ARCHIVE_SHA256 = "c5221ff41b7892bfc223543883600125f6a47fe845093e0f5bdff4f359196d83"
_CERTIFI_MIN_VERSION = (2026, 10, 19)
# OPA 1.23.3, released 2026-12-16 under Apache-2.0.
_OPA_RELEASE = "open-policy-agent/opa/releases/download/v1.23.3/opa_linux_amd64_static"
_OPA_SHA256 = "eb9f15fa31dcef64b0becae753dbd3e27ec6fe7641748614d4ea7903af50bd1c"
_EXECUTOR_TOOLS = "Read, Grep, Glob, Edit, Write, Bash"
_CHANGE_AGENTS = {
    "change-orchestrator": {
        "model": "claude-opus-5-6",
        "tools": f"Agent, {_EXECUTOR_TOOLS}, WebSearch, WebFetch",
    },
    "change-executor-opus": {"model": "claude-opus-5-6", "tools": _EXECUTOR_TOOLS},
    "change-executor-sonnet": {"model": "claude-sonnet-5-6", "tools": _EXECUTOR_TOOLS},
}
_DEPENDABOT_ECOSYSTEMS = ("npm", "uv", "github-actions")
_NODE_ENGINE = ">=24.0.0 <25.0.0"
_EDGE_TURN_ROUTES = (
    "/api/turns",
    "/api/chat/stream",
    "/api/conversations/forget",
    "/api/ag-ui",
    "/api/voice/asr",
    "/api/voice/tts",
    "/api/voice/receptionist/turn",
)
# Browsers reach the core API only through the web server, so no edge location passes to it.
_EDGE_CORE_API_LOCATIONS: frozenset[str] = frozenset()


def _load_workflow(workflow_path: Path) -> dict[object, object]:
    """Load one workflow and fail with a useful message when its shape is invalid."""
    raw = yaml.safe_load(workflow_path.read_text(encoding="utf-8"))
    assert isinstance(raw, dict), f"Workflow {workflow_path.name} must be a YAML mapping"
    return raw


def _workflow_triggers(workflow: dict[object, object]) -> object:
    """Return a workflow's trigger declaration despite PyYAML's YAML 1.1 `on` coercion."""
    if "on" in workflow:
        return workflow["on"]
    return workflow.get(True)


def _uses_pull_request_target(triggers: object) -> bool:
    """Identify the forbidden trigger in string, list, and mapping GitHub Actions forms."""
    if isinstance(triggers, str):
        return triggers == "pull_request_target"
    if isinstance(triggers, list):
        return any(trigger == "pull_request_target" for trigger in triggers)
    return isinstance(triggers, dict) and "pull_request_target" in triggers


def _workflow_steps(
    job: object, workflow_path: Path, job_name: object
) -> list[dict[object, object]]:
    """Return typed workflow steps while keeping policy failures actionable."""
    assert isinstance(job, dict), f"Job '{job_name}' in {workflow_path.name} must be a mapping"
    steps = job.get("steps", [])
    assert isinstance(steps, list), f"Job '{job_name}' in {workflow_path.name} must list steps"
    assert all(isinstance(step, dict) for step in steps), (
        f"Job '{job_name}' in {workflow_path.name} contains an invalid step"
    )
    return steps


def verify_workflow_integrity(workflows_dir: Path) -> None:
    """Enforce immutable GitHub Actions and least-privilege workflow defaults.

    This function accepts a directory so the regression suite can prove that a
    tag-pinned action or a missing permissions declaration is rejected.
    """
    workflow_paths = sorted(
        path for pattern in ("*.yml", "*.yaml") for path in workflows_dir.glob(pattern)
    )
    assert workflow_paths, f"No GitHub Actions workflows found in {workflows_dir}"
    for workflow_path in workflow_paths:
        workflow = _load_workflow(workflow_path)
        assert not _uses_pull_request_target(_workflow_triggers(workflow)), (
            f"Workflow {workflow_path.name} must not use pull_request_target"
        )
        assert workflow.get("permissions") == {}, (
            f"Workflow {workflow_path.name} must set permissions: {{}} at workflow scope"
        )
        jobs = workflow.get("jobs")
        assert isinstance(jobs, dict) and jobs, f"Workflow {workflow_path.name} must define jobs"
        for job_name, job in jobs.items():
            assert isinstance(job, dict), (
                f"Job '{job_name}' in {workflow_path.name} must be a mapping"
            )
            assert isinstance(job.get("permissions"), dict), (
                f"Job '{job_name}' in {workflow_path.name} must declare explicit permissions"
            )
            for step in _workflow_steps(job, workflow_path, job_name):
                uses = step.get("uses")
                if uses:
                    assert _ACTION_SHA_RE.fullmatch(str(uses)), (
                        f"Unpinned GitHub Action '{uses}' in {workflow_path.name}; must use 40-char SHA"
                    )
                    if str(uses).startswith("actions/checkout@"):
                        step_with = step.get("with", {})
                        assert (
                            isinstance(step_with, dict)
                            and step_with.get("persist-credentials") is False
                        ), (
                            f"actions/checkout in {workflow_path.name} must set persist-credentials: false"
                        )


IMAGE_PUBLISHER = "landwind22/SSRA-CX"


def _required_terms(condition: str) -> list[str]:
    """Return the terms of a workflow condition that must all hold.

    There are none beside an outer `||`, or when the condition has a form that this does not read.
    """
    terms, depth = [""], 0
    for part in re.split(r"('(?:[^']|'')*'|&&|\|\||[()])", condition):
        depth += {"(": 1, ")": -1}.get(part, 0)
        if depth < 0 or "${{" in part or (depth == 0 and part == "||"):
            return []
        if depth == 0 and part == "&&":
            terms.append("")
        else:
            terms[-1] += part
    return [" ".join(term.split()) for term in terms] if depth == 0 else []


def verify_gguf_publication_gate(root: Path) -> None:
    """Allow the GGUF only in the signed reference Space image, never production targets/caches."""
    workflow = _load_workflow(root / ".github" / "workflows" / "docker-publish.yml")
    jobs = workflow.get("jobs")
    assert isinstance(jobs, dict), "docker-publish.yml must define a jobs mapping"
    # Two publishers could deploy to the Space at the same time (ADR-045).
    guard = f"github.repository == '{IMAGE_PUBLISHER}'"
    for name, job in jobs.items():
        # Pull requests build the images in both repositories, but publish none.
        needed = f"(github.event_name == 'pull_request' || {guard})" if name == "image" else guard
        assert needed in _required_terms(str(job.get("if", ""))), (
            f"only {IMAGE_PUBLISHER} may run the {name} job"
        )
    image_job = jobs.get("image")
    assert isinstance(image_job, dict), "docker-publish.yml must define the image job"
    strategy = image_job.get("strategy")
    matrix = strategy.get("matrix") if isinstance(strategy, dict) else None
    include = matrix.get("include") if isinstance(matrix, dict) else None
    assert isinstance(include, str), (
        "docker-publish image matrix must select its include list from workflow inputs"
    )
    for marker in (
        '"name":"ssra-cx","dockerfile":"Dockerfile","target":"runtime"',
        '"name":"ssra-cx-rd","dockerfile":"Dockerfile","target":"space-rd"',
        '"name":"ssra-sunflower-llm","dockerfile":"services/llm-sunflower/Dockerfile","target":"runtime"',
        "inputs.space_image == 'weightless'",
        'fromJSON(\'[{"name":"ssra-cx-rd-weightless"',
    ):
        assert marker in include, f"docker-publish matrix is missing {marker}"
    assert '"target":"embedded"' not in include, (
        "legacy embedded service target must not appear in the public docker-publish matrix"
    )

    triggers = _workflow_triggers(workflow)
    dispatch = triggers.get("workflow_dispatch") if isinstance(triggers, dict) else None
    inputs = dispatch.get("inputs") if isinstance(dispatch, dict) else None
    assert isinstance(inputs, dict), "docker-publish manual dispatch must define explicit inputs"
    assert "embed_model" not in inputs, (
        "manual CI dispatch must not opt into ad-hoc public GGUF builds"
    )
    cleanup_input = inputs.get("revoke_gguf_artifacts")
    assert isinstance(cleanup_input, dict) and cleanup_input.get("default") is False, (
        "GGUF artifact revocation must require an explicit manual opt-in"
    )
    assert "revoke_rd_space_image" not in inputs, (
        "the temporary Space rollback must not claim to revoke public R&D image artifacts"
    )
    rollback_digest_input = inputs.get("weightless_digest")
    assert (
        isinstance(rollback_digest_input, dict) and rollback_digest_input.get("type") == "string"
    ), "manual weightless rollback must accept a previously signed image digest"
    assert "inputs.space_image != 'weightless'" in str(image_job.get("if", "")), (
        "manual rollback must not depend on a new image build"
    )
    assert image_job.get("continue-on-error") == "${{ matrix.name == 'ssra-cx-rd-weightless' }}", (
        "a failed rollback-image build must not block the R&D deployment"
    )
    image_steps = image_job.get("steps")
    assert isinstance(image_steps, list), "docker-publish image job must define build steps"
    build_step = next(
        (
            step
            for step in image_steps
            if isinstance(step, dict) and str(step.get("name", "")).startswith("Build")
        ),
        None,
    )
    assert isinstance(build_step, dict) and isinstance(build_step.get("with"), dict), (
        "docker-publish image job must define its build action inputs"
    )
    build_inputs = build_step["with"]
    assert build_inputs.get("cache-from") == (
        "${{ matrix.name != 'ssra-cx-rd' && format('type=registry,ref={0}:buildcache', env.IMAGE) || '' }}"
    ), "the R&D image must not import model-bearing registry build caches"
    assert "matrix.name != 'ssra-cx-rd'" in str(build_inputs.get("cache-to", "")), (
        "the R&D image must not export model-bearing registry build caches"
    )
    rollback_matrix, standard_matrix = include.split("||", 1)
    assert "inputs.space_image == 'weightless'" in rollback_matrix and (
        '"name":"ssra-cx-rd-weightless"' in rollback_matrix
        and '"name":"ssra-cx-rd-weightless"' in standard_matrix
    ), "main builds must prepublish the rollback image, while manual rollback skips new builds"
    sign_job = jobs.get("sign")
    sign_strategy = sign_job.get("strategy") if isinstance(sign_job, dict) else None
    sign_matrix = sign_strategy.get("matrix") if isinstance(sign_strategy, dict) else None
    sign_matrix_include = sign_matrix.get("include") if isinstance(sign_matrix, dict) else None
    assert (
        isinstance(sign_job, dict)
        and "always()" in str(sign_job.get("if", ""))
        and isinstance(sign_strategy, dict)
        and sign_strategy.get("fail-fast") is False
        and sign_job.get("continue-on-error") == "${{ matrix.name == 'ssra-cx-rd-weightless' }}"
        and isinstance(sign_matrix_include, str)
        and "ssra-cx-rd-weightless" in sign_matrix_include
        and "ssra-cx-rd" in sign_matrix_include
        and "inputs.space_image == 'weightless'" in str(sign_job.get("if", ""))
    ), "image digests must be signed independently, including after another target fails"
    sign_env = sign_job.get("env")
    sign_steps = _workflow_steps(
        sign_job, root / ".github" / "workflows" / "docker-publish.yml", "sign"
    )
    sign_run = "\n".join(str(step.get("run", "")) for step in sign_steps)
    trivy_gate_re = re.compile(
        r'if \[ "\$\{crit_vulns\}" -gt 0 \] \|\| \[ "\$\{secrets_found\}" -gt 0 \]; then[\s\S]*?\bexit 1\b[\s\S]*?fi'
    )
    trivy_pos = sign_run.find('"${trivy}" image')
    cosign_pos = sign_run.find('"${cosign}" sign')
    gate_match = trivy_gate_re.search(sign_run)
    assert (
        isinstance(sign_env, dict)
        and sign_env.get("TRIVY_VERSION") == "v0.69.3"
        and sign_env.get("TRIVY_SHA256") == _TRIVY_ARCHIVE_SHA256
        and _COMPROMISED_TRIVY_SHA256 not in sign_run
        and "v0.69.4" not in sign_run
        and '"${TRIVY_SHA256}  ${RUNNER_TEMP}/trivy.tar.gz" | sha256sum --check' in sign_run
        and trivy_pos >= 0
        and cosign_pos > trivy_pos
        and gate_match is not None
        and trivy_pos < gate_match.start() < gate_match.end() < cosign_pos
    ), (
        "docker-publish sign job must run SHA-verified Trivy v0.69.3 built OCI image scan with a blocking exit 1 gate before cosign signing"
    )
    web_runtime = (root / "apps" / "web" / "server.js").read_text(encoding="utf-8")
    assert (
        "const RND_DISCLOSURES = ${JSON.stringify(RND_DISCLOSURES)};" in web_runtime
        and "rndDisclosure.textContent = RND_DISCLOSURES[uiLocale] || RND_DISCLOSURES.en;"
        in web_runtime
    ), (
        "the browser must receive R&D disclosure translations and update them with the interface locale"
    )
    deploy_job = jobs.get("deploy-space")
    assert isinstance(deploy_job, dict), "docker-publish.yml must define the Space deployment job"
    deploy_env = deploy_job.get("env")
    assert isinstance(deploy_env, dict) and deploy_env.get("SPACE_IMAGE_REPO") == (
        "${{ inputs.space_image == 'weightless' && 'ssra-cx-rd-weightless' || 'ssra-cx-rd' }}"
    ), (
        "Space deployment must default to the R&D model image and allow a dedicated weightless rollback"
    )
    assert deploy_env.get("WEIGHTLESS_DIGEST") == "${{ inputs.weightless_digest }}", (
        "weightless rollback must deploy an operator-selected existing digest"
    )
    deploy_if = str(deploy_job.get("if", ""))
    assert (
        "always()" in deploy_if
        and "inputs.space_image == 'weightless'" in deploy_if
        and "needs.image.result == 'success'" in deploy_if
        and "needs.sign.result == 'success'" in deploy_if
    ), "rollback deployment must run when its build and signing jobs are intentionally skipped"
    deploy_steps = deploy_job.get("steps")
    assert isinstance(deploy_steps, list), (
        "Space deployment must define its digest and signature steps"
    )
    deploy_step_text = "\n".join(
        str(step.get("run", "")) for step in deploy_steps if isinstance(step, dict)
    )
    assert (
        "repositories/${SPACE_IMAGE_REPO}/tags/${tag}" in deploy_step_text
        and "Rollback requires an existing sha256 digest" in deploy_step_text
        and "IMAGE_REF=docker.io/%s/%s@%s" in deploy_step_text
        and 'verify "${IMAGE_REF}"' in deploy_step_text
        and '"FROM ${IMAGE_REF}"' in deploy_step_text
    ), "the Space must deploy the selected image by its signed immutable digest"
    assert "public GGUF image is retained" in deploy_step_text, (
        "rollback documentation must say that it does not withdraw the public GGUF artifact"
    )
    cleanup_job = jobs.get("revoke-gguf-artifacts")
    assert isinstance(cleanup_job, dict) and "inputs.revoke_gguf_artifacts" in str(
        cleanup_job.get("if", "")
    ), "GGUF artifact cleanup must be isolated behind its explicit dispatch input"
    assert "refs/heads/main" in str(cleanup_job.get("if", "")), (
        "GGUF artifact cleanup must run only from the reviewed main branch"
    )


def _find_step_with_uses(
    steps: list[dict[object, object]], action: str, workflow_name: str
) -> dict[object, object]:
    """Find an exact action reference in a required workflow job."""
    for step in steps:
        if step.get("uses") == action:
            return step
    raise AssertionError(f"{workflow_name} must use {action}")


def verify_ci_security_policy(repo_root: Path) -> None:
    """Verify the blocking R1 CI controls and workflow CODEOWNERS protection."""
    ci_path = repo_root / ".github" / "workflows" / "ci.yml"
    ci_workflow = _load_workflow(ci_path)
    jobs = ci_workflow.get("jobs")
    assert isinstance(jobs, dict), "ci.yml must define jobs"

    expected_permissions = {
        "verify": {"contents": "read"},
        "secret-history": {"contents": "read"},
        "workflow-security": {"actions": "read", "contents": "read"},
        "trivy-security": {"contents": "read"},
        "production-data": {"contents": "read"},
        "document-reader": {"contents": "read"},
        "sast-dast": {"contents": "read"},
        "frontend-security": {"contents": "read"},
    }
    for job_name, expected in expected_permissions.items():
        job = jobs.get(job_name)
        assert isinstance(job, dict), f"ci.yml must define the '{job_name}' blocking job"
        assert job.get("permissions") == expected, (
            f"ci.yml job '{job_name}' must use only {expected} permissions"
        )

    for pnpm_job_name in ("verify", "frontend-security"):
        pnpm_job_steps = _workflow_steps(jobs[pnpm_job_name], ci_path, pnpm_job_name)
        pnpm_step = _find_step_with_uses(
            pnpm_job_steps,
            "pnpm/action-setup@73e46992e05b19abd31f2f3c20e0e7370d762115",
            pnpm_job_name,
        )
        assert pnpm_step.get("with") in (None, {}), (
            "verify must derive pnpm from the integrity-pinned packageManager field instead of "
            "declaring a second action version"
        )

    for uv_job_name in (
        "verify",
        "production-data",
        "document-reader",
        "sast-dast",
        "frontend-security",
    ):
        uv_job_steps = _workflow_steps(jobs[uv_job_name], ci_path, uv_job_name)
        uv_step = _find_step_with_uses(
            uv_job_steps,
            "astral-sh/setup-uv@36300bab3f61b84e19f32b6bd26b7897f3c7e951",
            uv_job_name,
        )
        uv_with = uv_step.get("with", {})
        assert isinstance(uv_with, dict) and uv_with.get("version") == _UV_VERSION, (
            f"{uv_job_name} must pin uv {_UV_VERSION}"
        )
        assert uv_with.get("checksum") == _UV_ARCHIVE_SHA256, (
            f"{uv_job_name} must validate the pinned uv release archive checksum"
        )

    verify_run = "\n".join(
        str(step.get("run", "")) for step in _workflow_steps(jobs["verify"], ci_path, "verify")
    )
    assert (
        _OPA_RELEASE in verify_run
        and f'"{_OPA_SHA256}" "$RUNNER_TEMP/opa" | sha256sum --check' in verify_run
    ), "verify must install the reviewed OPA release and check its SHA-256"

    history_job = jobs["secret-history"]
    history_steps = _workflow_steps(history_job, ci_path, "secret-history")
    checkout = _find_step_with_uses(
        history_steps,
        "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1",
        "secret-history",
    )
    checkout_with = checkout.get("with", {})
    assert isinstance(checkout_with, dict) and checkout_with.get("fetch-depth") == 0, (
        "secret-history must checkout full reachable history with fetch-depth: 0"
    )
    history_run = "\n".join(str(step.get("run", "")) for step in history_steps)
    assert _GITLEAKS_ARCHIVE_SHA256 in history_run and "sha256sum --check" in history_run, (
        "secret-history must verify the pinned Gitleaks archive checksum"
    )
    assert _TRUFFLEHOG_ARCHIVE_SHA256 in history_run, (
        "secret-history must verify the pinned TruffleHog v3.88.15 archive checksum"
    )
    assert 'gitleaks detect --redact --log-opts="--all"' in history_run, (
        "secret-history must scan all reachable Git history with redacted output"
    )
    assert "trufflehog git file://. --results=verified --fail --no-update" in history_run, (
        "secret-history must run TruffleHog v3 verified full-history scan with --no-update"
    )

    trivy_job = jobs["trivy-security"]
    trivy_steps = _workflow_steps(trivy_job, ci_path, "trivy-security")
    trivy_run = "\n".join(str(step.get("run", "")) for step in trivy_steps)
    assert (
        _TRIVY_ARCHIVE_SHA256 in trivy_run
        and _COMPROMISED_TRIVY_SHA256 not in trivy_run
        and "v0.69.4" not in trivy_run
        and "sha256sum --check" in trivy_run
    ), (
        "trivy-security must verify the pre-compromise Trivy v0.69.3 SHA-256 checksum and reject v0.69.4"
    )
    assert (
        "trivy fs --scanners vuln,misconfig,secret" in trivy_run
        and "trivy sbom --severity HIGH,CRITICAL" in trivy_run
    ), "trivy-security must run both Trivy filesystem and CycloneDX 1.6 SBOM scans"

    sast_dast_job = jobs["sast-dast"]
    sast_dast_steps = _workflow_steps(sast_dast_job, ci_path, "sast-dast")
    sast_dast_run = "\n".join(str(step.get("run", "")) for step in sast_dast_steps)
    assert (
        "uv run ruff check ." in sast_dast_run
        and "uv run python tools/run_sast_dast_sec_pipeline.py --ci-sast-dast" in sast_dast_run
    ), "sast-dast must run Ruff Bandit SAST and the live ASGI DAST & SARIF pipeline"

    fe_sec_job = jobs["frontend-security"]
    fe_sec_steps = _workflow_steps(fe_sec_job, ci_path, "frontend-security")
    fe_sec_run = "\n".join(str(step.get("run", "")) for step in fe_sec_steps)
    assert (
        "corepack pnpm audit --audit-level=high" in fe_sec_run
        and "uv run python tools/verify_frontend_budgets_and_a11y.py" in fe_sec_run
        and "corepack pnpm exec playwright test" in fe_sec_run
    ), (
        "frontend-security must run pnpm audit, frontend budget/CSP SAST, and Playwright browser assurance"
    )

    workflow_security = jobs["workflow-security"]
    security_steps = _workflow_steps(workflow_security, ci_path, "workflow-security")
    zizmor_step = _find_step_with_uses(security_steps, _ZIZMOR_ACTION, "workflow-security")
    zizmor_with = zizmor_step.get("with", {})
    assert isinstance(zizmor_with, dict), "workflow-security must configure zizmor"
    assert zizmor_with.get("advanced-security") is False, (
        "workflow-security must fail directly instead of relying on optional Advanced Security"
    )
    assert zizmor_with.get("online-audits") is True, (
        "workflow-security must explicitly enable zizmor online audits"
    )
    assert zizmor_with.get("version") == "1.30.1", (
        "workflow-security must pin the zizmor engine version"
    )

    codeowners_path = repo_root / ".github" / "CODEOWNERS"
    codeowners_rules = codeowners_path.read_text(encoding="utf-8").splitlines()
    assert any(
        rule.startswith("/.github/workflows/**") and "@ssra-org/secops" in rule.split()
        for rule in codeowners_rules
    ), "CODEOWNERS must require SSRA SecOps review for .github/workflows/**"
    assert any(
        rule.startswith("/.github/dependabot.yml") and "@ssra-org/secops" in rule.split()
        for rule in codeowners_rules
    ), "CODEOWNERS must require SSRA SecOps review for .github/dependabot.yml"
    for folder in ("/mcp-servers/", "/infra/gateway/", "/.claude/", "/.agents/"):
        assert any(
            rule.split()[:1] == [folder] and "@ssra-org/secops" in rule.split()
            for rule in codeowners_rules
        ), f"CODEOWNERS must require SSRA SecOps review for {folder}"


def verify_dependabot_policy(repo_root: Path) -> None:
    """Require a seven-day Dependabot cooldown for managed repository ecosystems."""
    dependabot_path = repo_root / ".github" / "dependabot.yml"
    raw = yaml.safe_load(dependabot_path.read_text(encoding="utf-8"))
    assert isinstance(raw, dict), ".github/dependabot.yml must be a YAML mapping"
    assert raw.get("version") == 2, ".github/dependabot.yml must declare version: 2"
    updates = raw.get("updates")
    assert isinstance(updates, list), ".github/dependabot.yml must list update policies"

    by_ecosystem: dict[str, dict[object, object]] = {}
    for update in updates:
        assert isinstance(update, dict), "Each Dependabot update policy must be a mapping"
        ecosystem = update.get("package-ecosystem")
        if isinstance(ecosystem, str):
            by_ecosystem[ecosystem] = update

    for ecosystem in _DEPENDABOT_ECOSYSTEMS:
        policy = by_ecosystem.get(ecosystem)
        assert policy is not None, f".github/dependabot.yml must manage the '{ecosystem}' ecosystem"
        assert policy.get("directory") == "/", (
            f"Dependabot '{ecosystem}' updates must be rooted at the repository root"
        )
        schedule = policy.get("schedule")
        assert isinstance(schedule, dict) and schedule.get("interval") == "weekly", (
            f"Dependabot '{ecosystem}' updates must run weekly"
        )
        cooldown = policy.get("cooldown")
        assert isinstance(cooldown, dict) and int(cooldown.get("default-days", 0)) >= 7, (
            f"Dependabot '{ecosystem}' updates must enforce a seven-day cooldown"
        )


def _front_matter(file: Path) -> dict[str, Any]:
    """Return the header of an agent or a skill. Claude Code ignores one that is no valid YAML."""
    try:
        header = yaml.safe_load(file.read_text(encoding="utf-8").split("---\n")[1])
    except (IndexError, yaml.YAMLError) as error:
        raise AssertionError(f"{file} has no header that is valid YAML: {error}") from error
    assert isinstance(header, dict), f"{file} has no header with fields"
    return cast(dict[str, Any], header)


def verify_change_agents(repo_root: Path) -> None:
    """Keep the models and tools of the agents (ADR-046, ADR-067), and the skills in their reach."""
    for name, fields in _CHANGE_AGENTS.items():
        header = _front_matter(repo_root / ".claude" / "agents" / f"{name}.md")
        for field, value in fields.items():
            assert header.get(field) == value, (
                f".claude/agents/{name}.md must set '{field}: {value}'. Without `tools` an agent "
                "has every tool"
            )
    for folder in sorted((repo_root / ".agents" / "skills").iterdir()):
        header = _front_matter(folder / "SKILL.md")
        assert header.get("name") == folder.name and header.get("description"), (
            f".agents/skills/{folder.name}/SKILL.md must name the skill and describe it"
        )
        link = repo_root / ".claude" / "skills" / folder.name
        assert link.resolve() == folder.resolve(), (
            f".claude/skills/{folder.name} must link to .agents/skills/{folder.name}, because "
            "Claude Code reads only .claude"
        )


def verify_no_onnxruntime_telemetry(repo_root: Path) -> None:
    """The official ONNX Runtime builds report their use to Microsoft unless an image says no."""
    for dockerfile in sorted([repo_root / "Dockerfile", *repo_root.glob("services/*/Dockerfile")]):
        text = dockerfile.read_text(encoding="utf-8")
        locks = re.findall(r"services/[\w./-]*requirements\.txt", text)
        if any(
            "\nonnxruntime==" in (repo_root / lock).read_text(encoding="utf-8") for lock in locks
        ):
            assert re.search(r"^(?:ENV| {4})\s*ORT_DISABLE_TELEMETRY=1 \\$", text, re.MULTILINE), (
                f"{dockerfile.relative_to(repo_root)} must set ORT_DISABLE_TELEMETRY=1"
            )


def verify_keycloak_prod_entrypoint(entrypoint: object, tmpfs: object) -> None:
    """Verify Keycloak prod entrypoint writes 0600 tmpfs --config-file before subcommand with zero exported secret env vars."""
    entry_str = (
        " ".join(str(x) for x in entrypoint) if isinstance(entrypoint, list) else str(entrypoint)
    )
    tmpfs_items = [str(x) for x in tmpfs] if isinstance(tmpfs, list) else []
    assert "export KC_DB_PASSWORD" not in entry_str, (
        "docker-compose.prod.yml keycloak must not export KC_DB_PASSWORD in entrypoint"
    )
    assert "umask 077" in entry_str or "chmod 600" in entry_str, (
        "docker-compose.prod.yml keycloak entrypoint must restrict config file permissions to 0600 (umask 077 or chmod 600)"
    )
    assert "/opt/keycloak/data/tmp/" in entry_str and any(
        item.startswith("/opt/keycloak/data/tmp:") for item in tmpfs_items
    ), (
        "docker-compose.prod.yml keycloak must write generated config into /opt/keycloak/data/tmp tmpfs"
    )
    assert re.search(r"kc\.sh\s+--config-file=\"\$\$cfg\"\s+\"\$\$@\"", entry_str) is not None, (
        "docker-compose.prod.yml keycloak must place --config-file before the kc.sh subcommand"
    )


def verify_tofu_encryption_config(tf_text: str) -> None:
    """Verify OpenTofu 1.8+ encryption block enforces AES-GCM independently for both state and plan."""
    method_match = re.search(r'method\s+"aes_gcm"\s+"([A-Za-z0-9_-]+)"', tf_text)
    assert method_match is not None, (
        "infra/tofu/main.tf must declare an OpenTofu 1.8+ aes_gcm encryption method"
    )
    method_name = method_match.group(1)
    for block_name in ("state", "plan"):
        block_match = re.search(
            rf"\b{block_name}\s*\{{([^{{}}]*)\}}",
            tf_text,
            flags=re.DOTALL,
        )
        assert block_match is not None, (
            f"infra/tofu/main.tf encryption must declare a '{block_name}' block"
        )
        block_body = block_match.group(1)
        assert re.search(
            rf"\bmethod\s*=\s*method\.aes_gcm\.{re.escape(method_name)}\b", block_body
        ), f"infra/tofu/main.tf '{block_name}' block must reference method.aes_gcm.{method_name}"
        assert re.search(r"\benforced\s*=\s*true\b", block_body), (
            f"infra/tofu/main.tf '{block_name}' block must set enforced = true"
        )


def verify_uv_cooldown_policy(repo_root: Path) -> None:
    """Require the rolling uv cooldown with zero package-specific cooldown exceptions."""
    pyproj = tomllib.loads((repo_root / "pyproject.toml").read_text(encoding="utf-8"))
    uv_settings = pyproj.get("tool", {}).get("uv", {})
    assert isinstance(uv_settings, dict), "pyproject.toml must define [tool.uv]"
    assert uv_settings.get("required-version") == f"=={_UV_VERSION}", (
        f"pyproject.toml must pin uv to =={_UV_VERSION}"
    )
    assert uv_settings.get("exclude-newer") == "1 week", (
        "pyproject.toml must set a rolling seven-day uv exclude-newer cooldown"
    )
    assert not uv_settings.get("exclude-newer-package"), (
        "pyproject.toml must not retain expired or unreviewed exclude-newer-package overrides"
    )

    uv_lock = tomllib.loads((repo_root / "uv.lock").read_text(encoding="utf-8"))
    lock_options = uv_lock.get("options", {})
    assert isinstance(lock_options, dict), "uv.lock must define [options]"
    assert lock_options.get("exclude-newer-span") == "P1W", (
        "uv.lock must retain the rolling one-week cooldown span"
    )
    assert not lock_options.get("exclude-newer-package"), (
        "uv.lock must not retain expired or unreviewed exclude-newer-package overrides"
    )

    certifi_packages = [
        package
        for package in uv_lock.get("package", [])
        if isinstance(package, dict) and package.get("name") == "certifi"
    ]
    assert len(certifi_packages) == 1, "uv.lock must contain exactly one certifi package record"
    certifi_package = certifi_packages[0]
    certifi_ver = str(certifi_package.get("version", ""))
    parsed_ver = tuple(int(part) for part in certifi_ver.split(".") if part.isdigit())
    assert len(parsed_ver) == 3 and parsed_ver >= _CERTIFI_MIN_VERSION, (
        f"uv.lock certifi {certifi_ver!r} must be >= 2026.10.19 (GHSA-6q48-6c7w-9gw2)"
    )
    assert certifi_package.get("source") == {"registry": "https://pypi.org/simple"}, (
        "uv.lock must resolve certifi from the reviewed PyPI registry"
    )


class _EdgeDirective(NamedTuple):
    block: tuple[str, ...]
    words: tuple[str, ...]


class _EdgeLocation(NamedTuple):
    modifier: str
    pattern: str
    directives: tuple[tuple[str, ...], ...]

    def values(self, name: str) -> list[str]:
        return [" ".join(words[1:]) for words in self.directives if words[0] == name]


def _edge_directives(conf_text: str) -> list[_EdgeDirective]:
    """Return each nginx directive with the header of the block that holds it."""
    parts = cast(
        list[str],
        re.findall(
            r"""#[^\n]*|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[;{}](?=\s|$)|[^\s;]+""", conf_text
        ),
    )
    found: list[_EdgeDirective] = []
    blocks: list[tuple[str, ...]] = [()]
    words: list[str] = []
    for part in parts:
        if part.startswith("#"):
            continue
        if part not in {";", "{", "}"}:
            words.append(part)
            continue
        if words:
            found.append(_EdgeDirective(blocks[-1], tuple(words)))
        if part == "{":
            blocks.append(tuple(words))
        elif part == "}":
            blocks.pop()
        words = []
    assert len(blocks) == 1 and not words, "infra/edge/nginx.conf has an unclosed block"
    return found


def _edge_locations(directives: list[_EdgeDirective]) -> list[_EdgeLocation]:
    headers = [directive.words for directive in directives if directive.words[0] == "location"]
    assert len(set(headers)) == len(headers), "infra/edge/nginx.conf repeats a location"
    return [
        _EdgeLocation(
            modifier=header[1] if len(header) == 3 else "",
            pattern=header[-1],
            directives=tuple(
                directive.words for directive in directives if directive.block == header
            ),
        )
        for header in headers
    ]


def _edge_location_for(locations: list[_EdgeLocation], path: str) -> _EdgeLocation:
    """Choose a location as nginx does: exact, then regexes in order, then the longest prefix."""
    for location in locations:
        if location.modifier == "=" and location.pattern == path:
            return location
    longest = max(
        (
            location
            for location in locations
            if location.modifier in {"", "^~"} and path.startswith(location.pattern)
        ),
        key=lambda location: len(location.pattern),
    )
    if longest.modifier == "^~":
        return longest
    for location in locations:
        flags = re.IGNORECASE if location.modifier == "~*" else 0
        if location.modifier in {"~", "~*"} and re.search(location.pattern, path, flags):
            return location
    return longest


def verify_edge_routes(conf_text: str) -> None:
    """Verify that the edge limits every turn route and passes on only the public routes."""
    directives = _edge_directives(conf_text)
    locations = _edge_locations(directives)
    for path in _EDGE_TURN_ROUTES:
        limits = _edge_location_for(locations, path).values("limit_req")
        assert any("zone=ssra_turns_rps" in limit.split() for limit in limits), (
            f"infra/edge/nginx.conf: {path} must use the ssra_turns_rps zone"
        )
    assert _edge_location_for(locations, "/api/chat/stream").values("proxy_buffering") == ["off"], (
        "infra/edge/nginx.conf: /api/chat/stream must not be buffered"
    )
    documents = _edge_location_for(locations, "/api/documents/check")
    assert documents.values("client_max_body_size") == ["11m"] and {
        "ssra_conn_per_ip 40",
        "ssra_documents_per_visitor 1",
        "ssra_documents 16",
    } <= set(documents.values("limit_conn")), (
        "infra/edge/nginx.conf: /api/documents/check must take a document and limit how many are"
        " under way, or they fill the memory of the entrance"
    )
    # The web server reads //host/api/turns as /api/turns, but nginx looks for a location for
    # /host/api/turns, which has no turn limit.
    assert _EdgeDirective(("if", "($request_uri", "~", "^//)"), ("return", "400")) in directives, (
        "infra/edge/nginx.conf must refuse a request target that starts with //"
    )

    core_api_hosts = {"api:8000"} | {
        directive.block[1]
        for directive in directives
        if directive.block[:1] == ("upstream",) and directive.words[:2] == ("server", "api:8000")
    }
    for location in locations:
        targets = location.values("proxy_pass")
        hosts = {target.split("://")[-1].split("/")[0] for target in targets}
        assert not hosts & core_api_hosts or location.pattern in _EDGE_CORE_API_LOCATIONS, (
            f"infra/edge/nginx.conf: location '{location.pattern}' passes requests to the core API"
            " but is not in _EDGE_CORE_API_LOCATIONS"
        )
        assert not targets or not re.search(r"realms(?!/ssra)", location.pattern), (
            f"infra/edge/nginx.conf: location '{location.pattern}' must pass only the ssra realm"
        )

    for path in (
        "/realms/master/protocol/openid-connect/auth",
        "/realms/ssra2/account",
        "/v1/admin/feature-flags",
        "/v1/conversations/inbox",
        "/v1/turns",
        "/v1/webhooks/inbound-other",
    ):
        location = _edge_location_for(locations, path)
        statuses = [value.split()[0] for value in location.values("return")]
        assert statuses == ["404"] and not location.values("proxy_pass"), (
            f"infra/edge/nginx.conf: {path} must get 404 at the edge"
        )
    for path in ("/metrics", "/internal", "/mcp", "/a2a"):
        assert not _edge_location_for(locations, path).values("proxy_pass"), (
            f"infra/edge/nginx.conf: {path} must stay closed at the edge"
        )


_LISTENERS = "infra/security/listeners.yaml"
# The only port that may be open to other computers.
_EDGE_TLS = ("docker-compose.prod.yml", "edge-gateway 8443")
# The stacks that have tiers, as the files that Compose joins.
_TIERED_STACKS = (
    ("docker-compose.yml",),
    ("docker-compose.yml", "docker-compose.documents.yml"),
    ("docker-compose.yml", "docker-compose.prod.yml"),
    (
        "docker-compose.yml",
        "docker-compose.prod.yml",
        "docker-compose.documents.yml",
        "docker-compose.documents.prod.yml",
    ),
)


def _open_ports(name: str, service: dict[str, Any]) -> dict[str, set[str]]:
    """Return the ports of a service, each with the places where this computer publishes it."""
    assert service.get("network_mode", "none") == "none", (
        f"{name}: network_mode would give the service the ports of another network"
    )
    found: dict[str, set[str]] = {str(port): set() for port in service.get("expose", [])}
    for entry in service.get("ports", []):
        assert isinstance(entry, str), f"{name}: write a port as text, such as 127.0.0.1:1234:80"
        place, _, port = entry.rpartition(":")
        found.setdefault(port, set()).add(place)
    return found


def verify_listeners(listed: dict[str, Any], files: dict[str, Any]) -> None:
    """Compare the list of listeners with the ports of every Compose file, in both directions."""
    assert set(listed) == set(files), (
        f"{_LISTENERS} needs one part for each Compose file: {sorted(set(listed) ^ set(files))}"
    )
    for file, document in files.items():
        found = {
            f"{name} {port}": places
            for name, service in document["services"].items()
            for port, places in _open_ports(name, service).items()
        }
        entries = {
            f"{name} {port}": entry
            for name, ports in listed[file].items()
            for port, entry in ports.items()
        }
        for listener, places in found.items():
            assert listener in entries, f"{file}: {listener} is not in {_LISTENERS}"
            assert places == set(entries[listener].get("published", [])), (
                f"{file}: {listener} is published at {sorted(places)}. {_LISTENERS} says otherwise"
            )
            assert (file, listener) == _EDGE_TLS or all(
                place.startswith("127.0.0.1:") for place in places
            ), f"{file}: {listener} must be published at 127.0.0.1"
        for listener, entry in entries.items():
            assert listener in found, f"{_LISTENERS}: no stack has {listener} ({file})"
            assert str(entry.get("why") or "").strip(), f"{_LISTENERS}: {listener} needs a reason"


def verify_tiers(listed: dict[str, Any], files: dict[str, Any], firewall: str) -> None:
    """Verify that each service is on a network only for a connection that the list names.

    Only `edge_net` has a way out. The firewall rules are compared with the last stack.
    """
    everybody = {
        name for stack in _TIERED_STACKS for file in stack for name in files[file]["services"]
    }
    networks: dict[str, dict[str, Any]] = {}
    used_ports: dict[str, set[int]] = {}
    for stack in _TIERED_STACKS:
        networks, used_ports = {}, {}
        places: dict[str, set[str]] = {}
        reasons: set[tuple[str, str]] = set()
        for file in stack:
            for network, settings in files[file].get("networks", {}).items():
                networks[network] = networks.get(network, {}) | (settings or {})
            for name, service in files[file]["services"].items():
                places.setdefault(name, set()).update(service.get("networks", []))
                if "network_mode" in service:
                    continue
                assert places[name], f"{name} names no network, so Compose makes one with a way out"
        ways_out = {name for name, settings in networks.items() if not settings.get("internal")}
        assert ways_out == {"edge_net"}, f"only edge_net may have a way out, not {sorted(ways_out)}"

        entries = [
            (name, int(port), entry["from"])
            for file in stack
            for name, ports in listed[file].items()
            for port, entry in ports.items()
        ]
        for name, port, users in entries:
            for network, clients in users.items():
                assert network in places[name], f"{name} is not on {network}, unlike {_LISTENERS}"
                reasons.add((name, network))
                for client in clients:
                    assert client in everybody, f"{_LISTENERS}: no stack has the client {client}"
                    if client not in places:
                        continue
                    assert network in places[client], (
                        f"{client} cannot reach {name}: both have to be on {network}"
                    )
                    reasons.add((client, network))
                    # A name leads to any network that both are on.
                    for shared in places[client] & places[name]:
                        used_ports.setdefault(shared, set()).add(port)
        for name, own in places.items():
            assert not {"edge_net", "data_net"} <= own, f"{name} joins the edge and the data tier"
            for network in own:
                assert (name, network) in reasons, (
                    f"{name} is on {network}, but the list names no connection there"
                )

    bridges = {
        network: f'"{settings["driver_opts"]["com.docker.network.bridge.name"]}"'
        for network, settings in networks.items()
    }
    every_bridge = f"{{ {', '.join(bridges.values())} }}"
    table = "table inet ssra_sovereign_segmentation"
    rules = [
        table,
        f"flush {table}",
        f"{table} {{",
        "chain docker_user_forward {",
        "type filter hook forward priority -10; policy accept;",
        f"iifname {every_bridge} jump ssra_tier_isolation",
        f"oifname {every_bridge} jump ssra_tier_isolation",
        "}",
        "chain ssra_tier_isolation {",
        "ct state established,related accept",
        "ct state invalid drop",
        f"iifname != {every_bridge} oifname {bridges['edge_net']} tcp dport 8443 accept",
        *(
            f"iifname {bridge} oifname {bridge} tcp dport "
            f"{{ {', '.join(map(str, sorted(used_ports[network])))} }} accept"
            for network, bridge in bridges.items()
        ),
        'log prefix "ssra-seg-drop: " flags all counter drop',
        "}",
        "}",
    ]
    lines = (line.strip() for line in firewall.splitlines())
    written = [line for line in lines if line and not line.startswith("#")]
    assert written == rules, (
        "infra/edge/nftables-sovereign.conf must read, without its comments:\n" + "\n".join(rules)
    )


def main() -> None:
    """Verify CI action SHA pinning, 7-day cooldowns, contract SHA parity, and Docker Compose hardening."""
    # 1. Verify GitHub Actions integrity, explicit token scopes, scanners, and workflow ownership.
    wf_dir = ROOT / ".github" / "workflows"
    verify_workflow_integrity(wf_dir)
    verify_gguf_publication_gate(ROOT)
    verify_ci_security_policy(ROOT)
    verify_dependabot_policy(ROOT)
    verify_change_agents(ROOT)
    verify_no_onnxruntime_telemetry(ROOT)

    # 2. Verify pnpm's 7-day cooldown, provenance downgrade protection, and build-script deny-list.
    pnpm_ws = yaml.safe_load((ROOT / "pnpm-workspace.yaml").read_text(encoding="utf-8"))
    min_age = int(pnpm_ws.get("minimumReleaseAge", 0))
    assert min_age >= 10080, f"pnpm minimumReleaseAge {min_age} < 10080 (7 days)"
    assert pnpm_ws.get("trustPolicy") == "no-downgrade", (
        "pnpm-workspace.yaml must set trustPolicy: no-downgrade"
    )
    assert pnpm_ws.get("blockExoticSubdeps") is True, (
        "pnpm-workspace.yaml must set blockExoticSubdeps: true"
    )
    assert pnpm_ws.get("allowBuilds") == {}, (
        "pnpm-workspace.yaml must deny dependency build scripts until individually reviewed"
    )
    assert not pnpm_ws.get("minimumReleaseAgeExclude"), (
        "pnpm-workspace.yaml must not retain expired or unreviewed minimumReleaseAgeExclude overrides"
    )
    pnpm_overrides = pnpm_ws.get("overrides", {})
    assert isinstance(pnpm_overrides, dict) and pnpm_overrides.get("basic-ftp") == "6.2.6", (
        "pnpm-workspace.yaml must pin overrides.basic-ftp to 6.2.6 (CVE-2026-102990 & Dependabot alert #7 remediation)"
    )
    assert pnpm_overrides.get("tar") == "8.1.12", (
        "pnpm-workspace.yaml must pin overrides.tar to 8.1.12 (GHSA-qxp6-2fh7-hvwj & GHSA-4fq2-59rh-c7cw remediation)"
    )
    assert pnpm_overrides.get("vite") == "8.3.7", (
        "pnpm-workspace.yaml must pin overrides.vite to 8.3.7 (CVE-2026-140097 / GHSA-p4f5-76q4-ffq7 remediation)"
    )
    root_package = json.loads((ROOT / "package.json").read_text(encoding="utf-8"))
    assert root_package.get("packageManager") == f"pnpm@{_PNPM_VERSION}+{_PNPM_INTEGRITY}", (
        "package.json must pin the verified pnpm package-manager artifact"
    )
    engines = root_package.get("engines")
    assert isinstance(engines, dict) and engines.get("node") == _NODE_ENGINE, (
        f"package.json must bound Node.js to the Corepack-compatible {_NODE_ENGINE} range"
    )
    taskfile = (ROOT / "Taskfile.yml").read_text(encoding="utf-8")
    assert "node tools/verify_node_runtime.mjs" in taskfile, (
        "Taskfile.yml must fail before JavaScript gates run on an unsupported Node.js runtime"
    )
    for command in ("lint", "typecheck", "test"):
        assert f"corepack pnpm run {command}" in taskfile, (
            f"Taskfile.yml must invoke the project-pinned pnpm through Corepack for {command}"
        )

    # 3. Verify uv's pinned feature level, rolling cooldown, and sole reviewed exception.
    verify_uv_cooldown_policy(ROOT)

    # 4. The deployed applications are Node BFF servers. Fail if stale Next.js configuration resurfaces.
    for config_rel in ("apps/web/next.config.ts", "apps/console/next.config.ts"):
        assert not (ROOT / config_rel).exists(), (
            f"{config_rel} is stale: the deployed application runs its Node BFF server directly"
        )
    for package_rel in ("apps/web/package.json", "apps/console/package.json"):
        package = json.loads((ROOT / package_rel).read_text(encoding="utf-8"))
        declared = {
            dependency
            for field in (
                "dependencies",
                "devDependencies",
                "peerDependencies",
                "optionalDependencies",
            )
            for dependency in package.get(field, {})
        }
        assert "next" not in declared, (
            f"{package_rel} must not declare Next.js without an explicit runtime decision"
        )
    for dockerfile_rel, command in (
        ("apps/web/Dockerfile", 'CMD ["node", "apps/web/server.js"]'),
        ("apps/console/Dockerfile", 'CMD ["node", "apps/console/server.js"]'),
    ):
        dockerfile = (ROOT / dockerfile_rel).read_text(encoding="utf-8")
        assert command in dockerfile and "NEXT_TELEMETRY_DISABLED" not in dockerfile, (
            f"{dockerfile_rel} must identify the Node BFF server as its deployed runtime"
        )

    # 5. Verify external AI providers remain disabled by default until OQ-004 sign-off.
    routing = yaml.safe_load(
        (ROOT / "ai" / "routing" / "model-routing.yaml").read_text(encoding="utf-8")
    )
    assert routing.get("external_providers", {}).get("enabled") is False, (
        "External AI providers must remain disabled by default until OQ-004 is approved"
    )

    # 5. Verify bidirectional SCHEMA_BUNDLE_SHA256 parity between Python and TypeScript contracts
    from ssra_core import SCHEMA_BUNDLE_SHA256

    ts_contracts = (ROOT / "packages" / "contracts" / "src" / "index.ts").read_text(
        encoding="utf-8"
    )
    assert f'"{SCHEMA_BUNDLE_SHA256}"' in ts_contracts, (
        "Contract SHA-256 drift between Python (ssra_core) and TypeScript (@ssra/contracts)"
    )

    # 6. Verify 2026 Docker Compose hardening & decommissioned Kubernetes in operational runbooks
    base_compose = yaml.safe_load(
        (ROOT / "infra" / "compose" / "docker-compose.yml").read_text(encoding="utf-8")
    )
    prod_compose = yaml.safe_load(
        (ROOT / "infra" / "compose" / "docker-compose.prod.yml").read_text(encoding="utf-8")
    )
    listeners = yaml.safe_load((ROOT / _LISTENERS).read_text(encoding="utf-8"))
    compose_files = {
        path.name: yaml.safe_load(path.read_text(encoding="utf-8"))
        for path in sorted((ROOT / "infra" / "compose").glob("*.y*ml"))
    }
    verify_listeners(listeners, compose_files)
    verify_tiers(
        listeners,
        compose_files,
        (ROOT / "infra" / "edge" / "nftables-sovereign.conf").read_text(encoding="utf-8"),
    )
    assert "ports" not in base_compose.get("services", {}).get("agent-runtime", {}), (
        "agent-runtime must not publish host ports"
    )
    assert "agentgateway" in base_compose.get("services", {}), (
        "docker-compose.yml must define the governed agentgateway service"
    )
    assert (
        base_compose.get("services", {})
        .get("api", {})
        .get("depends_on", {})
        .get("nats", {})
        .get("condition")
        == "service_healthy"
    ), "api.depends_on.nats must require service_healthy"
    assert "vllm-sovereign" in prod_compose.get("services", {}), (
        "docker-compose.prod.yml must define hardened vllm-sovereign service"
    )
    # ADR-034: the reference CPU model uses the supplied SHA-256-pinned GGUF and native llama.cpp.
    # The model may be opted into for local/reference profiles but cannot join the production profile.
    sunflower_prod = prod_compose.get("services", {}).get("sunflower-llm", {})
    assert "prod" not in sunflower_prod.get("profiles", []), (
        "OQ-018-gated sunflower-llm must not be enabled by docker-compose.prod.yml's prod profile"
    )
    sunflower_df = (ROOT / "services" / "llm-sunflower" / "Dockerfile").read_text(encoding="utf-8")
    primary_model = routing["hf_cache"]["models"]["llm_primary"]
    primary_revision = str(primary_model["revision"])
    primary_sha256 = str(primary_model["sha256"])
    primary_filename = str(primary_model["model_file"])
    for dockerfile_text, dockerfile_name in (
        (sunflower_df, "services/llm-sunflower/Dockerfile"),
        ((ROOT / "Dockerfile").read_text(encoding="utf-8"), "Dockerfile"),
    ):
        assert (
            f"ARG SUNFLOWER_REVISION={primary_revision}" in dockerfile_text
            and f"ARG SUNFLOWER_REPO={primary_model['repo_id']}" in dockerfile_text
            and f"ARG SUNFLOWER_SHA256={primary_sha256}" in dockerfile_text
            and f"--checksum=sha256:{primary_sha256}" in dockerfile_text
            and f"resolve/{primary_revision}/{primary_filename}" in dockerfile_text
        ), f"{dockerfile_name} must pin the llm_primary Hub revision and artifact SHA-256"

    # ADR-039: primary CPU Orpheus-3B Q4_K_M GGUF TTS + SNAC 24 kHz ONNX decoder pins & R&D boundary
    orpheus_tts = routing["hf_cache"]["models"]["tts_orpheus_multilingual"]
    snac_vocoder = routing["hf_cache"]["models"]["tts_snac_vocoder"]
    orpheus_df = (ROOT / "services" / "tts-orpheus" / "Dockerfile").read_text(encoding="utf-8")
    for dockerfile_text, dockerfile_name in (
        (orpheus_df, "services/tts-orpheus/Dockerfile"),
        ((ROOT / "Dockerfile").read_text(encoding="utf-8"), "Dockerfile"),
    ):
        assert (
            f"ARG ORPHEUS_REPO={orpheus_tts['repo_id']}" in dockerfile_text
            and f"ARG ORPHEUS_REVISION={orpheus_tts['revision']}" in dockerfile_text
            and f"ARG ORPHEUS_SHA256={orpheus_tts['sha256']}" in dockerfile_text
            and f"--checksum=sha256:{orpheus_tts['sha256']}" in dockerfile_text
            and f"resolve/{orpheus_tts['revision']}/{orpheus_tts['model_file']}" in dockerfile_text
            and f"ARG SNAC_ONNX_REPO={snac_vocoder['repo_id']}" in dockerfile_text
            and f"ARG SNAC_ONNX_REVISION={snac_vocoder['revision']}" in dockerfile_text
            and f"ARG SNAC_ONNX_SHA256={snac_vocoder['sha256']}" in dockerfile_text
            and f"--checksum=sha256:{snac_vocoder['sha256']}" in dockerfile_text
            and f"resolve/{snac_vocoder['revision']}/{snac_vocoder['model_file']}"
            in dockerfile_text
        ), (
            f"{dockerfile_name} must pin the Orpheus GGUF and SNAC ONNX revisions and SHA-256 digests"
        )
    speecht5_tts = routing["hf_cache"]["models"]["tts_speecht5_onnx"]
    space_df_text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert (
        f'ai.ssra.tts.tier2.model.repo="{speecht5_tts["repo_id"]}"' in space_df_text
        and f'ai.ssra.tts.tier2.model.revision="{speecht5_tts["revision"]}"' in space_df_text
        and f'ai.ssra.tts.tier2.model.sha256="{speecht5_tts["sha256"]}"' in space_df_text
        and f'SPEECHT5_REPO="{speecht5_tts["repo_id"]}"' in space_df_text
        and f'SPEECHT5_REVISION="{speecht5_tts["revision"]}"' in space_df_text
        and f"--checksum=sha256:{speecht5_tts['sha256']}" in space_df_text
        and f"--checksum=sha256:{speecht5_tts['encoder_sha256']}" in space_df_text
        and f"--checksum=sha256:{speecht5_tts['vocoder_sha256']}" in space_df_text
        and f"--checksum=sha256:{speecht5_tts['tokenizer_sha256']}" in space_df_text
        and f"--checksum=sha256:{speecht5_tts['speaker_sha256']}" in space_df_text
        and f"resolve/{speecht5_tts['revision']}/{speecht5_tts['model_file']}" in space_df_text
    ), "Dockerfile must pin SpeechT5 ONNX Tier-2 TTS revisions, labels, and SHA-256 digests"
    # ADR-056: the image build makes the 8-bit decoder itself, with the ONNX Runtime that reads it
    built_decoder = f"/out/{speecht5_tts['built_decoder_file']}"
    built_decoder_sha = speecht5_tts["built_decoder_sha256"]
    assert (
        f'echo "{built_decoder_sha}  {built_decoder}" | sha256sum -c -' in space_df_text
        and f'ai.ssra.tts.tier2.decoder.sha256="{built_decoder_sha}"' in space_df_text
    ), "Dockerfile must check and label the SHA-256 digest of the SpeechT5 decoder that it makes"
    onnxruntime_pins = [
        re.findall(
            r"^onnxruntime==\S+",
            (ROOT / "services" / lock).read_text(encoding="utf-8"),
            re.MULTILINE,
        )
        for lock in ("asr-whisper/requirements.txt", "tts-speecht5/quantize-requirements.txt")
    ]
    assert onnxruntime_pins[0] and onnxruntime_pins[0] == onnxruntime_pins[1], (
        f"the SpeechT5 decoder must be made with the ONNX Runtime that reads it: {onnxruntime_pins}"
    )
    assert "llama-server" in sunflower_df and "llama-server" in space_df_text, (
        "CPU model Dockerfiles must use the native llama.cpp server"
    )
    assert not (ROOT / "services" / "llm-sunflower" / "requirements.txt").exists(), (
        "services/llm-sunflower must not retain the retired Python/Torch model requirements"
    )
    space_df = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert (
        "FROM runtime AS space-with-sunflower" in space_df
        and "FROM space-with-sunflower AS space-rd" in space_df
        and "FROM runtime AS space-rd-weightless" in space_df
        and "FROM runtime AS default" in space_df
        and "SSRA_SUNFLOWER_ENABLED=0" in space_df
    ), (
        "production Space target must remain weightless while an explicit R&D target enables the model"
    )
    space_rd = space_df.split("FROM runtime AS space-with-sunflower", 1)[1].split(
        "FROM runtime AS default", 1
    )[0]
    assert all(
        marker in space_rd
        for marker in (
            "SSRA_RUNTIME_MODE=reference",
            "SSRA_DEPLOYMENT_STAGE=r-and-d",
            "SSRA_SUNFLOWER_ENABLED=1",
            "SSRA_LOCAL_TTS_ENABLED=1",
            'SSRA_LOCAL_TTS_URL="http://127.0.0.1:8004"',
            "SSRA_LOCAL_TTS_TIER2_ENABLED=1",
            'SSRA_LOCAL_TTS_TIER2_URL="http://127.0.0.1:8006"',
            'ai.ssra.model.license="Apache-2.0"',
            'ai.ssra.tts.model.license="Apache-2.0"',
            'ai.ssra.tts.vocoder.license="MIT"',
            'ai.ssra.tts.tier2.model.license="MIT"',
            'ai.ssra.documents.models.license="Apache-2.0"',
            "SSRA_DOCUMENT_READING=on",
            "/usr/share/licenses/document-models/LICENSE",
            "/usr/share/licenses/sunflower/LICENSE",
            "/usr/share/licenses/orpheus-tts/LICENSE",
            "/usr/share/licenses/snac-24khz/LICENSE",
            "/usr/share/licenses/speecht5-tts/LICENSE",
        )
    ), (
        "the R&D target must use reference mode, enable primary LLM & Orpheus TTS models, and retain their licenses"
    )
    space_rd_stage = space_df.split("FROM space-with-sunflower AS space-rd\n", 1)[1].split(
        "\nFROM ", 1
    )[0]
    assert "SSRA_LLM_COMPOSE_MODE=off" in space_rd_stage and set(
        re.findall(r"SSRA_LLM_COMPOSE_MODE=[\"']?(\w*)", space_df)
    ) == {"off"}, "space-rd and every other image target must set SSRA_LLM_COMPOSE_MODE=off"
    space_package = space_df.split("FROM runtime AS space-with-sunflower", 1)[1].split(
        "FROM space-with-sunflower AS space-rd", 1
    )[0]
    assert (
        "SSRA_SUNFLOWER_ENABLED=0" in space_package
        and "SSRA_LOCAL_TTS_ENABLED=0" in space_package
        and "SSRA_LOCAL_TTS_TIER2_ENABLED=0" in space_package
        and (
            "SSRA_RUNTIME_MODE=reference" not in space_package
            and "SSRA_LOCAL_TTS_ENABLED=1" not in space_package
            and "SSRA_LOCAL_TTS_TIER2_ENABLED=1" not in space_package
            and "speecht5_model" not in space_package
            and "document_models" not in space_package
        )
    ), "the packaging-only target must stay disabled; only space-rd opts into model serving"
    space_runtime = space_df.split("FROM ${PYTHON_IMAGE} AS runtime", 1)[1].split(
        "FROM runtime AS space-with-sunflower", 1
    )[0]
    assert (
        "llama-server" not in space_runtime
        and "/opt/llama-cpp" not in space_runtime
        and "speecht5_model" not in space_runtime
        and "document_models" not in space_runtime
        and "SSRA_LOCAL_TTS_ENABLED=0" in space_runtime
        and "SSRA_LOCAL_TTS_TIER2_ENABLED=0" in space_runtime
    ), (
        "default Space runtime must stay weightless and not carry llama.cpp or enabled local GGUF TTS"
    )
    space_rollback = space_df.split("FROM runtime AS space-rd-weightless", 1)[1].split(
        "FROM runtime AS default", 1
    )[0]
    assert all(
        marker in space_rollback
        for marker in (
            "SSRA_RUNTIME_MODE=reference",
            "SSRA_DEPLOYMENT_STAGE=r-and-d",
            "SSRA_SUNFLOWER_ENABLED=0",
            "SSRA_LOCAL_TTS_ENABLED=0",
            "SSRA_LOCAL_TTS_TIER2_ENABLED=0",
            "SSRA_LLM_COMPOSE_MODE=off",
        )
    ), "the Space rollback must stay a disclosed, Sunflower/Orpheus-free reference deployment"
    assert "secrets" in prod_compose, (
        "docker-compose.prod.yml must define top-level file-based secrets"
    )
    base_networks = base_compose.get("networks", {})
    for seg_net in ("auth_net", "app_net", "ai_net", "data_net", "ops_net"):
        assert base_networks.get(seg_net, {}).get("internal") is True, (
            f"docker-compose.yml must micro-segment internal network '{seg_net}' with internal: true"
        )
    kc_prod = prod_compose.get("services", {}).get("keycloak", {})
    verify_keycloak_prod_entrypoint(kc_prod.get("entrypoint", []), kc_prod.get("tmpfs", []))
    kc_prod_cmd = " ".join(str(x) for x in kc_prod.get("command", []))
    assert "--vault=file" not in kc_prod_cmd, (
        "docker-compose.prod.yml keycloak must not pass build-time --vault=file to start --optimized"
    )
    assert (ROOT / "infra" / "openbao" / "openbao-agent.hcl").is_file(), (
        "Missing infra/openbao/openbao-agent.hcl tmpfs 0400 secret-rendering template"
    )
    assert (ROOT / "infra" / "tofu" / "modules" / "kms" / "main.tf").is_file(), (
        "Missing infra/tofu/modules/kms/main.tf sovereign KMS/PKI module"
    )
    tofu_root = (ROOT / "infra" / "tofu" / "main.tf").read_text(encoding="utf-8")
    verify_tofu_encryption_config(tofu_root)

    rev_paths: set[str] = set()
    for bff_svc in ("frontend", "console"):
        svc_env = prod_compose.get("services", {}).get(bff_svc, {}).get("environment", {})
        rev_path = str(svc_env.get("SSRA_REVOCATION_STORE_PATH", ""))
        assert rev_path.startswith("/var/run/ssra-revocations/"), (
            f"docker-compose.prod.yml service '{bff_svc}' must configure durable SSRA_REVOCATION_STORE_PATH"
        )
        rev_paths.add(rev_path)
    assert len(rev_paths) == 2, (
        "frontend and console must use isolated SSRA_REVOCATION_STORE_PATH files"
    )
    space_start_txt = (ROOT / "infra" / "space" / "start.sh").read_text(encoding="utf-8")
    assert "SSRA_REVOCATION_STORE_PATH=" in space_start_txt, (
        "infra/space/start.sh must wire SSRA_REVOCATION_STORE_PATH into apps/web/server.js"
    )
    verify_edge_routes((ROOT / "infra" / "edge" / "nginx.conf").read_text(encoding="utf-8"))
    nft_path = ROOT / "infra" / "edge" / "nftables-sovereign.conf"
    nft_text = nft_path.read_text(encoding="utf-8")
    assert (
        nft_path.is_file()
        and "chain ssra_tier_isolation" in nft_text
        and "counter drop" in nft_text
        and "flush table inet ssra_sovereign_segmentation" in nft_text
    ), (
        "infra/edge/nftables-sovereign.conf must define idempotent ssra_tier_isolation with counter drop"
    )
    otel_prod_cfg = yaml.safe_load(
        (ROOT / "infra" / "observability" / "otel-collector-prod-tls.yaml").read_text(
            encoding="utf-8"
        )
    )
    assert "memory_limiter" in otel_prod_cfg.get("processors", {}), (
        "otel-collector-prod-tls.yaml must configure memory_limiter processor"
    )
    assert (
        otel_prod_cfg.get("exporters", {}).get("otlphttp/loki", {}).get("endpoint")
        == "https://loki:3100/otlp"
        and otel_prod_cfg.get("exporters", {})
        .get("otlphttp/loki", {})
        .get("tls", {})
        .get("min_version")
        == "1.3"
        and otel_prod_cfg.get("exporters", {})
        .get("otlp/tempo", {})
        .get("tls", {})
        .get("min_version")
        == "1.3"
    ), "otel-collector-prod-tls.yaml must enforce TLS 1.3 mTLS for both Loki and Tempo exporters"
    for obs_name in ("loki-prod-tls.yaml", "tempo-prod-tls.yaml"):
        obs_cfg = yaml.safe_load(
            (ROOT / "infra" / "observability" / obs_name).read_text(encoding="utf-8")
        )
        srv_cfg = obs_cfg.get("server", {})
        tls_cfg = srv_cfg.get("http_tls_config", {})
        assert srv_cfg.get("tls_min_version") == "VersionTLS13", (
            f"{obs_name} must set server.tls_min_version: VersionTLS13"
        )
        assert "min_version" not in tls_cfg, (
            f"{obs_name} must not nest min_version inside server.http_tls_config (invalid dskit key)"
        )
        assert tls_cfg.get("client_auth_type") == "RequireAndVerifyClientCert", (
            f"{obs_name} must require mTLS client certificates"
        )
    _digest_re = re.compile(r"^[^@\s]+@sha256:[0-9a-f]{64}$")
    for comp_name, comp_doc in (
        ("docker-compose.yml", base_compose),
        ("docker-compose.prod.yml", prod_compose),
    ):
        for s_name, s_cfg in comp_doc.get("services", {}).items():
            img = s_cfg.get("image")
            if img:
                assert _digest_re.match(str(img)), (
                    f"Unpinned image '{img}' in {comp_name} service '{s_name}'; must include @sha256:<64-hex>"
                )
    for rb_path in sorted((ROOT / "docs" / "runbooks").glob("*.md")):
        rb_text = rb_path.read_text(encoding="utf-8")
        for forbidden in ("kubectl", "kustomize", "infra/k8s", "CloudNativePG"):
            assert forbidden not in rb_text, (
                f"Runbook {rb_path.name} still contains decommissioned Kubernetes term '{forbidden}'"
            )

    # 7. Verify Living Docs, ADR catalog, phase evidence, model card, and CycloneDX 1.6 ML-BOM traceability.
    trace_skill = ROOT / ".agents" / "skills" / "living-docs-adr-runbooks-traceability" / "SKILL.md"
    assert trace_skill.is_file(), "Missing living-docs-adr-runbooks-traceability skill"
    r1_report = ROOT / "docs" / "audit" / "phase-R1-report.md"
    assert r1_report.is_file(), "Missing R1 assurance evidence report"
    r1_report_text = r1_report.read_text(encoding="utf-8")
    assert "Gate R1" in r1_report_text and "OQ-018" in r1_report_text, (
        "R1 assurance report must retain gate and artifact-trust disposition"
    )
    adr_readme = (ROOT / "docs" / "adr" / "README.md").read_text(encoding="utf-8")
    for adr_file in sorted((ROOT / "docs" / "adr").glob("00*.md")):
        assert adr_file.name in adr_readme, (
            f"Unindexed ADR '{adr_file.name}' missing from docs/adr/README.md"
        )
    for row in adr_readme.splitlines():
        if row.startswith("| **[ADR-"):
            assert len(row.strip().strip("|").split("|")) == 5, (
                f"Incomplete row in docs/adr/README.md: {row[:60]}"
            )
    try:
        primary = routing["hf_cache"]["models"]["llm_primary"]
        primary_repo = str(primary["repo_id"])
        primary_rev = str(primary["revision"])
        primary_sha = str(primary.get("sha256") or "")
    except (KeyError, TypeError) as exc:
        raise AssertionError(
            "model-routing.yaml is missing hf_cache.models.llm_primary.repo_id or revision"
        ) from exc
    model_cards_txt = (ROOT / "docs" / "ai-governance" / "model-cards-and-datasheet.md").read_text(
        encoding="utf-8"
    )
    sbom = json.loads(
        (ROOT / "infra" / "observability" / "cyclonedx-sbom.json").read_text(encoding="utf-8")
    )
    sbom_ok = any(
        comp.get("type") == "machine-learning-model"
        and comp.get("name") == primary_repo
        and comp.get("version") == primary_rev
        and (
            not primary_sha
            or any(
                item.get("alg") == "SHA-256" and item.get("content") == primary_sha
                for item in comp.get("hashes", [])
            )
        )
        for comp in sbom.get("components", [])
    )
    assert primary_repo in model_cards_txt and primary_rev in model_cards_txt and sbom_ok, (
        f"Primary LLM '{primary_repo}@{primary_rev}' out of sync between model-routing.yaml, model-cards-and-datasheet.md, and cyclonedx-sbom.json"
    )
    for tts_key in ("tts_orpheus_multilingual", "tts_snac_vocoder", "tts_speecht5_onnx"):
        tts_cfg = routing["hf_cache"]["models"][tts_key]
        tts_repo = str(tts_cfg["repo_id"])
        tts_rev = str(tts_cfg["revision"])
        tts_sha = str(tts_cfg["sha256"])
        tts_sbom_ok = any(
            comp.get("type") == "machine-learning-model"
            and comp.get("name") == tts_repo
            and comp.get("version") == tts_rev
            and any(
                item.get("alg") == "SHA-256" and item.get("content") == tts_sha
                for item in comp.get("hashes", [])
            )
            for comp in sbom.get("components", [])
        )
        assert tts_repo in model_cards_txt and tts_rev in model_cards_txt and tts_sbom_ok, (
            f"Primary TTS component '{tts_repo}@{tts_rev}' out of sync between model-routing.yaml, model-cards-and-datasheet.md, and cyclonedx-sbom.json"
        )
    slsa_path = ROOT / "infra" / "observability" / "slsa-provenance-v1.json"
    assert slsa_path.is_file(), "Missing SLSA v1.0 provenance statement (slsa-provenance-v1.json)"
    slsa_doc = json.loads(slsa_path.read_text(encoding="utf-8"))
    assert slsa_doc.get("predicateType") == "https://slsa.dev/provenance/v1", (
        "slsa-provenance-v1.json must declare SLSA v1.0 predicateType"
    )

    # 8. Verify CIS Docker Benchmark v1.7 Non-Root Dockerfiles, .dockerignore, Seccomp, Gateway 11-MCP Catalog & OTel memory_limiter
    assert (ROOT / ".dockerignore").is_file(), "Missing .dockerignore"
    for df_rel in (
        "Dockerfile",
        "services/api/Dockerfile",
        "services/agent-runtime/Dockerfile",
        "services/channel-gateway/Dockerfile",
        "services/workers/Dockerfile",
        "services/voice/Dockerfile",
        "infra/keycloak/Dockerfile",
        "apps/web/Dockerfile",
        "apps/console/Dockerfile",
        "services/llm-sunflower/Dockerfile",
        "services/tts-orpheus/Dockerfile",
        "services/document-reader/Dockerfile",
    ):
        df_txt = (ROOT / df_rel).read_text(encoding="utf-8")
        assert "USER 10001:10001" in df_txt, (
            f"Dockerfile {df_rel} must run as non-root USER 10001:10001"
        )
        assert "HEALTHCHECK" in df_txt, f"Dockerfile {df_rel} must define a HEALTHCHECK"

    kc_df_txt = (ROOT / "infra" / "keycloak" / "Dockerfile").read_text(encoding="utf-8")
    assert "kc.sh build" in kc_df_txt and "--optimized" in kc_df_txt, (
        "infra/keycloak/Dockerfile must pre-build Quarkus image with kc.sh build and start --optimized"
    )
    assert (
        "@sha256:" in kc_df_txt
        and "/opt/keycloak/data/tmp" in kc_df_txt
        and "KC_HTTP_MANAGEMENT_PORT=9000" in kc_df_txt
        and "--transaction-xa-enabled=false" in kc_df_txt
        and "KC_HTTP_MAX_QUEUED_REQUESTS=256" in kc_df_txt
        and "-Djava.net.preferIPv4Stack=true" in kc_df_txt
    ), (
        "infra/keycloak/Dockerfile must pin @sha256:, pre-create /opt/keycloak/data/tmp, disable XA, bound queued requests, and set preferIPv4Stack"
    )
    assert "keycloak" in prod_compose.get("services", {}), (
        "docker-compose.prod.yml must define hardened keycloak production overlay"
    )
    kc_realm = json.loads(
        (ROOT / "infra" / "keycloak" / "ssra-realm.json").read_text(encoding="utf-8")
    )
    from ssra_security import validate_keycloak_realm_export

    assert validate_keycloak_realm_export(kc_realm) is True

    assert (ROOT / "infra" / "policies" / "seccomp-sovereign-default.json").is_file(), (
        "Missing infra/policies/seccomp-sovereign-default.json"
    )
    assert not (ROOT / "infra" / "k8s").exists() and not (ROOT / "infra" / "helm").exists(), (
        "Decommissioned Kubernetes directories infra/k8s and infra/helm must not exist"
    )

    gw_routes = yaml.safe_load(
        (ROOT / "infra" / "gateway" / "routes.yaml").read_text(encoding="utf-8")
    )
    mcp_servers = gw_routes.get("spec", {}).get("mcp", {}).get("servers", [])
    assert len(mcp_servers) == 11, (
        f"Expected 11 MCP servers in routes.yaml, found {len(mcp_servers)}"
    )
    for srv_entry in mcp_servers:
        srv_name = str(srv_entry["name"])
        srv_url = str(srv_entry["url"])
        port_match = re.search(r":(\d+)/mcp$", srv_url)
        assert port_match is not None, f"Invalid MCP server URL '{srv_url}' in routes.yaml"
        expected_port = port_match.group(1)
        mcp_df = ROOT / "mcp-servers" / srv_name / "Dockerfile"
        assert mcp_df.is_file(), f"Missing Dockerfile for MCP server '{srv_name}'"
        mcp_df_txt = mcp_df.read_text(encoding="utf-8")
        assert "USER 10001:10001" in mcp_df_txt, (
            f"MCP Dockerfile {mcp_df} must run as non-root USER 10001:10001"
        )
        assert "HEALTHCHECK" in mcp_df_txt, f"MCP Dockerfile {mcp_df} must define a HEALTHCHECK"
        assert (
            f"EXPOSE {expected_port}" in mcp_df_txt and f'"--port", "{expected_port}"' in mcp_df_txt
        ), f"MCP Dockerfile {mcp_df} port mismatch with routes.yaml (expected {expected_port})"

    from ssra_runtime.tools import GovernedMcpGatewayClient

    risk_tiers_cfg = yaml.safe_load(
        (ROOT / "ai" / "policies" / "risk-tiers.yaml").read_text(encoding="utf-8")
    )
    canonical_tool_tiers: dict[str, str] = risk_tiers_cfg.get("tool_tiers", {})
    gw_client = GovernedMcpGatewayClient()
    discovered_tools: dict[str, str] = {}
    for s_name, s_inst in gw_client.servers.items():
        for t_name, t_reg in s_inst.tools.items():
            t_key = f"{s_name}.{t_name}"
            discovered_tools[t_key] = t_reg.tier.value
            assert t_reg.input_schema.get("additionalProperties") is False, (
                f"MCP tool '{t_key}' input_schema must set additionalProperties: False"
            )
            assert t_reg.output_schema.get("additionalProperties") is False, (
                f"MCP tool '{t_key}' output_schema must set additionalProperties: False"
            )
    assert discovered_tools == canonical_tool_tiers, (
        "MCP tool catalog / tier drift between mcp-servers/* (41 tools) and ai/policies/risk-tiers.yaml"
    )
    tool_lock_path = ROOT / "infra" / "gateway" / "mcp-tool-hashes.lock.json"
    assert tool_lock_path.is_file(), "Missing infra/gateway/mcp-tool-hashes.lock.json"
    tool_lock = json.loads(tool_lock_path.read_text(encoding="utf-8"))
    assert tool_lock.get("tool_count") == len(discovered_tools), (
        "infra/gateway/mcp-tool-hashes.lock.json tool_count mismatch"
    )
    gw_client.verify_tool_hash_lockfile(lock_path=tool_lock_path)
    for runtime_df in (ROOT / "Dockerfile", ROOT / "services" / "agent-runtime" / "Dockerfile"):
        assert "infra/gateway/mcp-tool-hashes.lock.json" in runtime_df.read_text(
            encoding="utf-8"
        ), (
            f"{runtime_df.relative_to(ROOT)} must copy infra/gateway/mcp-tool-hashes.lock.json for fail-closed gateway startup"
        )

    otel_cfg = yaml.safe_load(
        (ROOT / "infra" / "observability" / "otel-collector-config.yaml").read_text(
            encoding="utf-8"
        )
    )
    assert "memory_limiter" in otel_cfg.get("processors", {}), (
        "otel-collector-config.yaml must configure memory_limiter processor"
    )
    _basic_auth_uri_re = re.compile(r"https?://[^/\s:@\"'`]+:[^/\s@\"'`]+@")
    for md_path in sorted((ROOT / "docs").rglob("*.md")):
        md_text = md_path.read_text(encoding="utf-8")
        assert not _basic_auth_uri_re.search(md_text), (
            f"Documentation file {md_path.relative_to(ROOT)} contains a literal Basic-Auth URI pattern that triggers TruffleHog v3 URI detector"
        )

    print(
        "Supply-chain, infra & living-docs traceability verification passed: 40-char SHA CI actions, "
        "Dependabot and package-manager 7-day cooldowns, contract SHA parity, non-root Dockerfiles, "
        "Seccomp, OTel memory_limiter, 11-server gateway, ADR catalog, and ML-BOM verified."
    )


if __name__ == "__main__":
    main()
