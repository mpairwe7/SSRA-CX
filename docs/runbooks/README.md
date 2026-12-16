# SSRA Assist — Operational Runbooks: Docker Compose Deployment, Incident Response, Rollback & DR (`docs/runbooks/README.md`)

**Status:** v2.2 (Docker Compose 2026 Standardization, Source-Scoped Live-Watch & SHA-Pinned CPU GGUF Runtime)
**Date:** 2026-12-15
**References:** [`docs/00-master-prompt.md`](../00-master-prompt.md) Sections 7, 11, 12.3, 12.5, 13, 15

> **2026 Containerization Standard:** All local, staging, production, and disaster-recovery (DR) operations standardize on **Docker Compose (`docker compose` v2.39+ / Compose Specification 2026)** using [`infra/compose/docker-compose.yml`](../../infra/compose/docker-compose.yml) and [`infra/compose/docker-compose.prod.yml`](../../infra/compose/docker-compose.prod.yml). Legacy Kubernetes deployment instructions are decommissioned across operational runbooks to eliminate multi-cluster control-plane overhead at the National Communication Authority (NCA) data centre while enforcing `read_only: true` root filesystems, `cap_drop: ["ALL"]`, `no-new-privileges:true`, `pids_limit`, and `sovereign_internal_net` (`internal: true`) network segmentation.

---

## 1. Developer, CI & Production Docker Compose Operations (`Taskfile.yml`)

| Command | Action |
|---|---|
| `task up` | Start the local hardened Docker Compose stack (`infra/compose/docker-compose.yml`), then run the in-process synthetic regression suite (`tools/smoke_test_stack.py`) with `SSRA_RUNTIME_MODE=reference` for that test step only. To test a running stack, see [Live Regression on the GPU Profile](./live-regression.md). |
| `docker compose -f infra/compose/docker-compose.gpu.yml up -d --build --wait` | Start the local/reference stack with the SHA-pinned Sunflower Q4_K_M GGUF served by the CPU-only llama.cpp image, plus optional FP8 vLLM, Qdrant, Valkey, PostgreSQL 18, frontend (`:3033`) and console (`:3034`); API (`:18000`) and runtime (`:18001`) are loopback-published. The default TTT target is `embedded`; the `vllm-fp8` profile is a separate GPU alternative. This profile does not establish production approval or governed egress parity. |
| Live regression | Run the three-layer live regression (public BFF and staff preview, Core API and runtime, 1,000-scenario benchmark) against a running GPU profile. See [Live Regression on the GPU Profile](./live-regression.md). |
| `task down` | Stop local Docker Compose stack cleanly (`--remove-orphans`) |
| `docker compose -f infra/compose/docker-compose.yml -f infra/compose/docker-compose.prod.yml --profile prod up -d --wait` | Validate/start the intended production/DR stack; API and runtime remain unready by design until approved providers and durable state are implemented |
| GitHub Actions `docker-publish` → `deploy-space` (on every push to `main`) | Build and sign the weightless `ssra-cx` production image, the separate `ssra-cx-rd` R&D image, and a Sunflower-free `ssra-cx-rd-weightless` rollback image. Each digest is signed independently, so an R&D signing failure does not prevent signatures for successful standard and rollback images. Deploy the `ssra-cx-rd` digest to the public Space, then wait for `RUNNING` and `GET /healthz` = 200 (ADR-032/034/035). The R&D target runs the CPU GGUF in reference mode with `SSRA_LLM_COMPOSE_MODE=rephrase`; it carries an R&D disclosure, has process-local state, and must not receive real taxpayer or confidential data. No model-bearing registry cache is exported. To roll back Sunflower, find a successful main build's `ssra-cx-rd-weightless` digest in its build summary and manually dispatch with `space_image=weightless` and `weightless_digest=sha256:…`. CI verifies that existing signature and deploys the image without rebuilding; it retains the CPU speech model and ASR service. This leaves the public GGUF image in Docker Hub, and the next main-branch deployment restores it. To clean up the earlier leaked artifacts, use `revoke_gguf_artifacts=true`; this checks and removes only the recorded image/signature/cache tags and digests. Cleanup inputs default to `false`, and other branches cannot run cleanup. The original cleanup completed in run `49594316195`.
| `hf upload landwind22/ssra-assist . . --type space --delete "*" --exclude ".env*" --exclude "*.pem" --exclude "*.key" --exclude ".git/*" --exclude ".venv/*" --exclude "node_modules/*"` | Manually publish the unified Space image to the connected Hugging Face Space. The default `Dockerfile` target remains weightless. For the public R&D demo only, select `--target space-rd`; that embeds the SHA-pinned GGUF and llama.cpp CPU runtime, sets `SSRA_RUNTIME_MODE=reference`, enables model phrasing, and displays the R&D warning. Do not use this target for production. The image embeds the separate primary speech-to-text server, `Sunbird/faster-whisper-51-african-languages`, on CPU at `127.0.0.1:8003`; the gated ASR repository still requires an accepted-terms `HF_TOKEN` build secret. |
| GitHub Actions `hf-space-keepalive` (`.github/workflows/hf-space-keepalive.yml`, cron `17 */6 * * *` UTC + manual `workflow_dispatch`) | Keep the free-tier Hugging Face Space from sleeping: reads the Hub runtime stage, restarts a `SLEEPING` Space when the optional repository secret `HF_TOKEN` (fine-grained, write access to `landwind22/ssra-assist` only) is set, never restarts an owner-`PAUSED` Space, then polls the unauthenticated web liveness probe `GET /healthz` until HTTP `200` (fails the run after ~10 min). Override the target with repository variables `HF_SPACE_ID` / `HF_SPACE_URL`. GitHub disables scheduled workflows after 60 days without repository activity; re-enable from the Actions tab if that happens. |
| `uv run python tools/run_call_receptionist_hf_regression.py --url https://landwind22-ssra-assist.hf.space` | Run the live Call Receptionist & Cloudflare Workers AI voice/speech fallback (`@cf/openai/whisper-large-v3-turbo`, `@cf/deepgram/aura-2-en`, `@cf/myshell-ai/melotts`) regression suite against the deployed Hugging Face Space (requires Space variable `SSRA_RUNTIME_MODE=reference`, `FLAG_CLOUDFLARE_FALLBACK=true`, and Space secrets `CLOUDFLARE_ACCOUNT_ID` and `CLOUDFLARE_API_TOKEN`; otherwise the runtime fails closed with HTTP `503`) |
| `task gen` | Regenerate Pydantic v2 models, TypeScript types, Zod 4 schemas, OpenAPI 3.1 client, CycloneDX 1.6 SBOM + ML-BOM, SLSA v1.0 provenance, and deterministic OASIS SARIF v2.1.0 security telemetry |
| `task lint` | Run Ruff check/format, `basedpyright` strict, `import-linter`, JSON Schema 2020-12 validator (33 MCP tools), supply-chain verifier, SAST/DAST/CI-model verifier, `gitleaks`, Biome, and TypeScript `tsc` |
| `task sec` | Run full DevSecOps SAST, Live In-Process ASGI DAST, Gitleaks, TruffleHog v3, Trivy (`fs` + `sbom`), Frontend SAST, and `pnpm audit`. See [DevSecOps SAST, DAST, Trivy, TruffleHog & CI/CD Modelling Pipeline](./devsecops-sast-dast-cicd-pipeline.md). |
| `task test` | Run Python (`pytest` + Hypothesis, `>= 98%` coverage gate), TypeScript (`vitest`) unit/contract suites, and the lock-pinned Playwright rendered-browser suite. See [Rendered Browser Flow Assurance](./browser-flow-assurance.md). |
| `task eval` | Run the 600-item reference golden dataset (`300 en`, `150 ar`, `150 pga`), OWASP Agentic `ASI01`–`ASI10` red-team suite, ASGI/DR drills, and a readiness audit that reports blockers without advancing Phase Exit Gates |

`SSRA_RUNTIME_MODE` defaults to `production`; API and agent-runtime requests fail closed until approved providers and durable stores are wired. Local Compose profiles and the explicitly labeled public R&D Space select `reference` for synthetic development. See [Reference Mode and Readiness](./reference-mode-readiness.md). The production overlay selects `production` and is expected to remain unready until OQ-005, OQ-013–OQ-019, and OQ-021–OQ-022 have approved implementations. OQ-020's Apache-2.0 basis is recorded in the model card; OQ-018 continues to block production model trust and deployment.

The seven-day dependency cooldown and any narrowly bounded security-fix record are governed by [Dependency Security Exceptions](./dependency-security-exceptions.md). Dependabot applies the same holdback to version updates for pnpm, uv, and GitHub Actions; GitHub security updates are not delayed by that version-update control. The record does not replace the artifact and model trust decision required by OQ-018.

Taskfile JavaScript gates first check the bounded Node 24 engine declared in `package.json`, then invoke `pnpm` through Corepack and the exact `packageManager` pin. Node 25 and later need a separately reviewed Corepack provisioner or package-manager activation design before they can run these gates. All Taskfile pytest paths direct pytest to the local `/tmp` temporary root so shared mounted temp directories cannot break its owner checks. CI provides the same supported Node and pnpm versions before it invokes Taskfile.

---

## 2. Emergency Kill Switches (Model, Tool, Channel)

> **Staff console access gate (2026-10-21):** `apps/console` is a non-operational preview. Staff, admin, audit, kill-switch, feature-flag, and knowledge-release APIs return `403 NOT_AUTHORIZED` until OQ-014 is resolved and server-verified staff authorization is implemented. Do not use the preview or API to inspect taxpayer work or issue operational commands. Follow the SSRA-approved incident procedure and authenticated control-plane method for live interventions.

1. **Model Kill Switch / Force Degradation Ladder:**
   - No production HTTP or environment-variable kill switch is wired in this reference implementation. `SSRAConversationRuntime.set_kill_switches(...)` changes only that in-process runtime instance and is not a production control plane.
   - During an incident, use the separately approved SSRA infrastructure procedure to isolate or stop affected services, and record the action in the authorized incident system. Do not rely on a local reference-mode control.
2. **Upstream T3 Tools (`OQ-001`, `OQ-006`):** The documented environment-variable toggles are not wired as runtime controls. Do not use them to enable or disable tools; providers and controls remain subject to the relevant SSRA approvals.
3. **Per-Channel Kill Switch:** No operational channel-control API is available in this reference build. Use the separately approved infrastructure incident procedure to isolate channel services.

---

## 3. Reference Knowledge Release State Machine

The in-memory workflow engine supports unit tests for draft, legal review, approval, publication, and rollback state transitions. Its HTTP routes return `403 NOT_AUTHORIZED`; do not use them to publish or roll back content. OQ-014 and OQ-015 must be closed and the approved identity, maker-checker, durable audit, and snapshot storage integrations reviewed before any operational knowledge-release procedure is enabled.

---

## 4. Disaster Recovery (RPO ≤ 5 min, RTO ≤ 1 h) & Runtime Patching

- **PostgreSQL 18 PITR via Docker Compose (`postgres-wal-archiver`):** The production overlay describes the intended WAL archive topology; verify the configured backup target and restore evidence through approved infrastructure controls.
- **Scheduled Security Patching:** Subscribe to Node.js, FastAPI, Keycloak, and Linux kernel security advisories for the currently declared runtime. A future frontend framework requires its own reviewed runtime decision before it becomes a deployed dependency. A reviewed security fix that is younger than the cooldown must follow [Dependency Security Exceptions](./dependency-security-exceptions.md).
