# SSRA Assist — Operational Runbooks: Docker Compose Deployment, Incident Response, Rollback & DR (`docs/runbooks/README.md`)

**Status:** v2.3 (Docker Compose 2026 Standardization, Source-Scoped Live-Watch & SHA-Pinned CPU Sunflower/Orpheus GGUF Runtime)
**Date:** 2026-12-31
**References:** [`docs/00-master-prompt.md`](../00-master-prompt.md) Sections 7, 11, 12.3, 12.5, 13, 15

> **2026 Containerization Standard:** All local, staging, production, and disaster-recovery (DR) operations standardize on **Docker Compose (`docker compose` v2.39+ / Compose Specification 2026)** using [`infra/compose/docker-compose.yml`](../../infra/compose/docker-compose.yml) and [`infra/compose/docker-compose.prod.yml`](../../infra/compose/docker-compose.prod.yml). Legacy Kubernetes deployment instructions are decommissioned across operational runbooks to eliminate multi-cluster control-plane overhead at the National Communication Authority (NCA) data centre while enforcing `read_only: true` root filesystems, `cap_drop: ["ALL"]`, `no-new-privileges:true`, `pids_limit`, and separate internal networks (ADR-057).

---

## 1. Developer, CI & Production Docker Compose Operations (`Taskfile.yml`)

| Command | Action |
|---|---|
| `task up` | Start the local hardened Docker Compose stack (`infra/compose/docker-compose.yml`), then run the in-process synthetic regression suite (`tools/smoke_test_stack.py`) with `SSRA_RUNTIME_MODE=reference` for that test step only. To test a running stack, see [Live Regression on the GPU Profile](./live-regression.md). |
| `docker compose -f infra/compose/docker-compose.gpu.yml up -d --build --wait` | Start the local/reference stack with the SHA-pinned Sunflower Q4_K_M GGUF served by the CPU-only llama.cpp image, plus optional FP8 vLLM, Qdrant, Valkey, PostgreSQL 18, frontend (`:3033`) and console (`:3034`); API (`:18000`) and runtime (`:18001`) are loopback-published. The default TTT target is `embedded`; the `vllm-fp8` profile is a separate GPU alternative. This profile does not establish production approval or governed egress parity. |
| `task settings:init`, `task settings:check` | Write `.env` for the local stack, and check a settings file before a start. See [Set Up and Change the System's Settings](./configuration.md). |
| `task stack:drill` | Start the data services and the entrance of the production stack with synthetic certificates, check them and remove everything. See [Try the data services and the entrance first](./configuration.md#try-the-data-services-and-the-entrance-first). |
| `docker compose -f infra/compose/docker-compose.yml -f infra/compose/docker-compose.documents.yml up -d --build --wait` | Start the local stack with the reading of documents. It needs the model files and two secrets first. See [Read Documents](./document-reading.md). |
| `task documents:drill -- DIR` | Start the reading of documents with the production files, synthetic certificates and the models in `DIR`, check it and remove everything. See [Read Documents](./document-reading.md#before-production). |
| Live regression | Run the three-layer live regression (public BFF and staff preview, Core API and runtime, 1,000-scenario benchmark) against a running GPU profile. See [Live Regression on the GPU Profile](./live-regression.md). |
| `task down` | Stop local Docker Compose stack cleanly (`--remove-orphans`) |
| `podman compose -f infra/compose/docker-compose.yml --profile observability up -d` | Start the SHA-pinned sovereign observability plane (`otel-collector`, `prometheus`, `alertmanager`, `loki`, `blackbox-exporter`) on `ops_net`; set `OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318` (with `OTEL_INSTRUMENTATION_GENAI_CAPTURE_CONTENT=NO_CONTENT`) and `SSRA_METRICS_TOKEN` to scrape `/metrics` across `ssra-api`, `ssra-agent-runtime`, and `agentgateway`. |
| `docker compose -f infra/compose/docker-compose.yml -f infra/compose/docker-compose.prod.yml --profile prod up -d --wait` | Validate/start the intended production/DR stack; API and runtime remain unready by design until approved providers and durable state are implemented |
| GitHub Actions `docker-publish` → `deploy-space` (on every push to `main`) | Build and sign the weightless `ssra-cx` production image, the separate `ssra-cx-rd` R&D image, and a Sunflower-free `ssra-cx-rd-weightless` rollback image. Each digest is signed independently, so an R&D signing failure does not prevent signatures for successful standard and rollback images. Deploy the `ssra-cx-rd` digest to the public Space, then wait for `RUNNING` and `GET /healthz` = 200 (ADR-032/034/035). Only `landwind22/SSRA-CX` publishes and deploys (ADR-045). It needs the Actions secrets `DOCKERHUB_USERNAME`, `DOCKERHUB_TOKEN` and `HF_TOKEN`, which can write to the Space. The R&D target runs the CPU GGUF in reference mode with `SSRA_LLM_COMPOSE_MODE=off`, so the model is served but does not word the answers ([ADR-047](../adr/0047-truthful-replies-and-a-readable-audit-log.md)); it carries an R&D disclosure, has process-local state, and must not receive real taxpayer or confidential data. No model-bearing registry cache is exported. To roll back Sunflower, find a successful main build's `ssra-cx-rd-weightless` digest in its build summary and manually dispatch with `space_image=weightless` and `weightless_digest=sha256:…`. CI verifies that existing signature and deploys the image without rebuilding; it retains the CPU speech model and ASR service. This leaves the public GGUF image in Docker Hub, and the next main-branch deployment restores it. To clean up the earlier leaked artifacts, use `revoke_gguf_artifacts=true`; this checks and removes only the recorded image/signature/cache tags and digests. Cleanup inputs default to `false`, and other branches cannot run cleanup. The original cleanup completed in run `49594316195`.
| `hf upload landwind22/ssra-assist . . --type space --delete "*" --exclude ".env*" --exclude "*.pem" --exclude "*.key" --exclude ".git/*" --exclude ".venv/*" --exclude "node_modules/*"` | Manually publish the unified Space image to the connected Hugging Face Space. The default `Dockerfile` target remains weightless. For the public R&D demo only, select `--target space-rd`; that embeds the SHA-pinned GGUF and llama.cpp CPU runtime, sets `SSRA_RUNTIME_MODE=reference`, keeps `SSRA_LLM_COMPOSE_MODE=off` so that answers show the cited passages word for word ([ADR-047](../adr/0047-truthful-replies-and-a-readable-audit-log.md)), and displays the R&D warning. Do not use this target for production. The image embeds the separate primary speech-to-text server, `Sunbird/faster-whisper-51-african-languages`, on CPU at `127.0.0.1:8003`; the gated ASR repository still requires an accepted-terms `HF_TOKEN` build secret. |
| GitHub Actions `hf-space-keepalive` (`.github/workflows/hf-space-keepalive.yml`, cron `17 */6 * * *` UTC + manual `workflow_dispatch`) | Keep the free-tier Hugging Face Space from sleeping: reads the Hub runtime stage, restarts a `SLEEPING` Space when the optional repository secret `HF_TOKEN` (fine-grained, write access to `landwind22/ssra-assist` only) is set, never restarts an owner-`PAUSED` Space, then polls the unauthenticated web liveness probe `GET /healthz` until HTTP `200` (fails the run after ~10 min). Override the target with repository variables `HF_SPACE_ID` / `HF_SPACE_URL`. GitHub disables scheduled workflows after 60 days without repository activity; re-enable from the Actions tab if that happens. |
| `uv run python tools/run_call_receptionist_hf_regression.py --url https://landwind22-ssra-assist.hf.space` | Run the live Call Receptionist & primary CPU speech regression suite against the deployed Hugging Face Space: verifies Tier-1 CPU ASR (`Sunbird/faster-whisper-51-african-languages` int8, ADR-033) and Tier-1 CPU TTS (`mradermacher/orpheus-3b-tts-multilingual-GGUF` `Q4_K_M` + SNAC 24 kHz ONNX, ADR-039) on a `SSRA_RUNTIME_MODE=reference` target; pass `--allow-asr-fallback` / `--allow-tts-fallback` when validating weightless or cloud-fallback targets (with `--allow-asr-fallback` the test recording, which a machine has spoken, may go to the outside service; these targets require target-side `FLAG_CLOUDFLARE_FALLBACK=true`, `CLOUDFLARE_ACCOUNT_ID`, and `CLOUDFLARE_API_TOKEN`) |
| `task gen` | Regenerate Pydantic v2 models, TypeScript types, Zod 4 schemas, OpenAPI 3.1 client, `infra/gateway/mcp-tool-hashes.lock.json` (41 MCP tools), CycloneDX 1.6 SBOM + ML-BOM, SLSA v1.0 provenance, and deterministic OASIS SARIF v2.1.0 security telemetry |
| `task lint` | Run Ruff check/format, `basedpyright` strict, `import-linter`, JSON Schema 2020-12 validator (41 MCP tools + lockfile parity), supply-chain verifier, SAST/DAST/CI-model verifier, `gitleaks`, Biome, and TypeScript `tsc` |
| `task sec` | Run full DevSecOps SAST, Live In-Process ASGI DAST, Gitleaks, TruffleHog v3, Trivy (`fs` + `sbom`), Frontend SAST, and `pnpm audit`. See [DevSecOps SAST, DAST, Trivy, TruffleHog & CI/CD Modelling Pipeline](./devsecops-sast-dast-cicd-pipeline.md). |
| `task test` | Run Python (`pytest` + Hypothesis, `>= 98%` coverage gate), TypeScript (`vitest`) unit/contract suites, and the lock-pinned Playwright rendered-browser suite. `task test:code` and `task test:browser` run the two halves. See [Rendered Browser Flow Assurance](./browser-flow-assurance.md). |
| `task test:documents` | Run the tests of the document reader with its own packages. `task test:code` includes them. The tests with the models are skipped where the model files are missing. |
| `task eval` | Run the 600-item reference golden dataset (`300 en`, `150 ar`, `150 pga`), OWASP Agentic `ASI01`–`ASI10` red-team suite, ASGI/DR drills, and a readiness audit that reports blockers without advancing Phase Exit Gates |

`SSRA_RUNTIME_MODE` defaults to `production`; API and agent-runtime requests fail closed until approved providers and durable stores are wired. Local Compose profiles and the explicitly labeled public R&D Space select `reference` for synthetic development. See [Reference Mode and Readiness](./reference-mode-readiness.md) and [FDE Border Offline Verification, Exemption Triage, Bank Reconciliation & Durable Outbox Operations](./fde-border-offline-verification-and-reconciliation.md). To change tax topics, or to turn the evidence check on, see [Tax Ontology and Evidence Decisions](./tax-ontology-and-evidence-decisions.md). The production overlay selects `production` and is expected to remain unready until OQ-005, OQ-013–OQ-019, and OQ-021–OQ-025 have approved implementations. OQ-020's Apache-2.0 basis is recorded in the model card; OQ-018 continues to block production model trust and deployment.

The seven-day dependency cooldown and any narrowly bounded security-fix record are governed by [Dependency Security Exceptions](./dependency-security-exceptions.md). Dependabot applies the same holdback to version updates for pnpm, uv, and GitHub Actions; GitHub security updates are not delayed by that version-update control. The record does not replace the artifact and model trust decision required by OQ-018.

Taskfile JavaScript gates first check the bounded Node 24 engine declared in `package.json`, then invoke `pnpm` through Corepack and the exact `packageManager` pin. Node 25 and later need a separately reviewed Corepack provisioner or package-manager activation design before they can run these gates. All Taskfile pytest paths direct pytest to the local `/tmp` temporary root so shared mounted temp directories cannot break its owner checks. CI provides the same supported Node and pnpm versions before it invokes Taskfile.

---

## 2. Emergency Kill Switches (Model, Tool, Channel)

> **Staff console access gate (2026-10-21):** `apps/console` is a non-operational preview. Staff, admin, audit, kill-switch, feature-flag, and knowledge-release APIs return `403 NOT_AUTHORIZED` until OQ-014 is resolved and server-verified staff authorization is implemented. Do not use the preview or API to inspect taxpayer work or issue operational commands. Follow the SSRA-approved incident procedure and authenticated control-plane method for live interventions.

Since [ADR-055](../adr/0055-stop-switches-shared-limits-and-caller-watch.md), one command stops a tool, a channel or a model. Every process obeys within about 2 seconds, and nothing has to start again. The command needs the address of the stack's Valkey in `SSRA_VALKEY_URL`.

In production only the operator's account can stop something, and the services can only read it. There, replace `task switches --` in the table by this line:

```bash
docker compose --env-file .env.production -f infra/compose/docker-compose.yml -f infra/compose/docker-compose.prod.yml --profile operator run --rm switches
```

| What is wrong | Command | What still works |
|---|---|---|
| A tool gives wrong data | `task switches -- off tool 'ledger.*' --by NAME --reason TEXT` | Everything else |
| Somebody misuses writes | `task switches -- off tool writes --by NAME --reason TEXT` | Answers and own data |
| The model invents things | `task switches -- level 4 --by NAME --reason TEXT` | Passages from the sources, word for word |
| A channel is misused | `task switches -- off channel sms --by NAME --reason TEXT` | The other channels |
| Nobody knows yet | `task switches -- level 5 --by NAME --reason TEXT` | One fixed text with the address of the e-Tax portal |

- `task switches -- list` shows what is stopped, by whom, when and why.
- `task switches -- off model '*' --by NAME --reason TEXT` stops every model. To stop a single one, give its exact name from `SSRA_LLM_MODEL` in place of `'*'`. Nobody checks that name, so look at a few answers afterwards.
- To lift a stop, use for example `task switches -- on tool 'ledger.*'`. The full service comes back with `task switches -- level 1 --by NAME --reason TEXT`.
- `Nobody knows whether this worked` means that Valkey gave no answer. The change may have arrived. Look with `list` as soon as Valkey answers again.
- The log line `stop_switches_change_not_reported` means that a stop works but is not in the audit log yet. Repair the storage of the log. The entry is tried again every 2 seconds.
- The log line `valkey_refused_command ... code=NOPERM` means that the access list of Valkey lacks a right. It is not an outage. Compare the list with `infra/openbao/openbao-agent.hcl`.
- Each stop leaves the audit event `service.stops.changed`, with the reason.
- **Valkey does not answer:** the services keep the last known stops for 60 seconds. After that, only public answers without a model work, until Valkey answers again.
- **Valkey is new or has lost its data:** outside reference mode, also only public answers work. Stop again what has to stay stopped, then run `task switches -- confirm --by NAME`.
- **The demo on Hugging Face** has no Valkey. To stop it, pause the Space. Attachments and the reading of documents have [switches on the dashboard](./document-reading.md#try-it-in-the-rd-demo).

**Practise it every quarter** on a stack without taxpayer data: stop `ledger.*`, ask for a balance, see the refusal, lift the stop and read the audit event. `services/agent-runtime/tests/test_operator_stops.py` does the same in CI.

### A caller was limited

After 5 blocked messages, 10 refused look-ups or a mixture (a blocked message counts twice) without a quiet hour in between, an account gets no personal data. It opens again an hour after the last refusal (`caller_watch.py`). General questions still work. `SsraCallerLimited` tells the operator, and the audit event `conversation.caller.limited` names the conversation. If many accounts are limited at the same time, stop the channel or the tool.

### A tool call without a plan

`SsraToolCallWithoutPlan` says that the gateway got a call without a good grant ([ADR-062](../adr/0062-each-tool-call-belongs-to-a-step-of-the-plan.md)), or one that the skill of the request may not make ([ADR-067](../adr/0067-policy-decides-what-a-skill-may-use.md)). Look for `step_not_allowed` in the log of the gateway. `reason` names the cause:

| `reason` | Meaning | What to do |
|---|---|---|
| `missing` | The caller sends no grant | Update the runtime. It is older than the gateway |
| `not_genuine` | The grant was changed, made with another key, or made by a runtime of another version | Update both services together. Compare the source of `SSRA_GATEWAY_INTERNAL_TOKEN` of both, without showing the value |
| `expired` | The grant is older than 15 seconds, or the clocks differ by more than 5 | Check the clocks of both computers |
| `other_call` | The grant is for another tool, argument, taxpayer or tier | Treat it as an incident: no version of the runtime does this |
| `over_limit` | A plan made more than 16 calls, or a grant was used twice | Treat it as an incident, and look up the plan in the audit log |
| `over_total` | One person, or one conversation, wanted more personal records or actions in ten minutes than the limit allows: 40 and 5, if the two settings in the next column are empty. The gateway counts in pieces of five minutes, so calls of up to 15 minutes ago can still count. Refused calls and a second press on the same card do not count | Look in the audit log at what the person does. If it is right, the security team may raise `SSRA_GATEWAY_PERSONAL_READS_IN_TEN_MINUTES` or `SSRA_GATEWAY_WRITES_IN_TEN_MINUTES` |
| `outside_skill` | The skill of the request may not make this call. `checks` in the log line names what does not hold | Compare the version of `ai/policies` in both services. If they are the same, treat it as an incident |
| `closed_tool` | Somebody called a tool that no skill uses | Treat it as an incident: no version of the runtime does this |

If no update is running and the cause is not clear, change `SSRA_GATEWAY_INTERNAL_TOKEN`: whoever has the old value can then sign nothing. In reference mode, `SSRA_STEP_GRANTS=observe` counts these calls and lets them pass, and `enforce` refuses them. Both need `SSRA_GATEWAY_INTERNAL_TOKEN` in both services. Without it, `enforce` refuses every call, and `observe` checks and counts nothing (`step_grants_not_checked` in the log). Outside reference mode they are always refused. `closed_tool` is refused in every mode, also without the token.

For `over_limit` and `over_total` the caller gets 429, and for `outside_skill` and `closed_tool` 403. For the other reasons it gets 503. The runtime sends no call twice, so each refusal counts once. A person who is over the total can read their records again after 15 minutes at the latest, and the assistant tells them so. General questions work all the time.

---

## 3. Reference Knowledge Release State Machine

The in-memory workflow engine supports unit tests for draft, legal review, approval, publication, and rollback state transitions. Its HTTP routes return `403 NOT_AUTHORIZED`; do not use them to publish or roll back content. OQ-014 and OQ-015 must be closed and the approved identity, maker-checker, durable audit, and snapshot storage integrations reviewed before any operational knowledge-release procedure is enabled.

---

## 4. Disaster Recovery (RPO ≤ 5 min, RTO ≤ 1 h) & Runtime Patching

- **PostgreSQL 18 PITR via Docker Compose (`postgres-wal-archiver`):** The production overlay describes the intended WAL archive topology; verify the configured backup target and restore evidence through approved infrastructure controls.
- **Scheduled Security Patching:** Subscribe to Node.js, FastAPI, Keycloak, and Linux kernel security advisories for the currently declared runtime. A future frontend framework requires its own reviewed runtime decision before it becomes a deployed dependency. A reviewed security fix that is younger than the cooldown must follow [Dependency Security Exceptions](./dependency-security-exceptions.md).
