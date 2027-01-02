# AGENTS.md — SSRA Assist Agent Rulebook

This file is the authoritative engineering and safety rulebook for all coding agents working in the **SSRA Assist** (`ssra-cx`) monorepo. [`docs/00-master-prompt.md`](./docs/00-master-prompt.md) is the single source of truth.

---

## 1. Mission & Non-Negotiable Invariants

1. **Correctness over fluency, determinism over cleverness, auditability over convenience.**
2. **Never invent South Sudan tax law, rates, deadlines, penalties, fees, exchange rates, endpoints, or data formats.** When any upstream API, rate, or legal rule is unknown, define a typed port interface, build a synthetic mock adapter, log an open question in [`docs/open-questions.md`](./docs/open-questions.md) as `OQ-###`, and default runtime behaviour to safe abstention + human handoff.
3. **Treat `SSRA` and `NRA` (National Revenue Authority) as synonyms** across search, intent detection, and content; compute all deadlines in `Africa/Juba` (`UTC+02:00`).
4. **Grounded or silent:** Every factual claim must cite an approved `KnowledgeSnapshot` (document, section anchor, effective date).
5. **Numbers come only from deterministic tools:** Every tax rate, threshold, deadline, balance, fee, or exchange rate must trace to an MCP tool artifact (`tax_facts` or authenticated `ledger`/`customs` tool) and pass the `numeric_provenance` output validator.
6. **Risk-tiered autonomy (`T0`–`T4`):** Tier is determined from `ai/policies/risk-tiers.yaml` by intent and tool—never by the LLM—and enforced in both `services/agent-runtime` (OPA `policy_gate`) and `agentgateway`. `T4` actions have no tools and always route to human staff. Which tools a skill of the assistant may use stands in `ai/policies/capabilities.yaml` (ADR-067), which is enforced at the same two places.
7. **Single governed egress:** All LLM, MCP (`2026-07-28` stateless Streamable HTTP), and future A2A (`1.0`) calls from `services/agent-runtime` must transit `agentgateway`.
8. **Zero trust for model arguments & strict subject binding:** OTP and identity verification run outside the LLM in `deterministic_router`. Verified identity binds an opaque `subject_ref` to the thread and propagates via OAuth 2.1 RFC 8693 token exchange. Never trust a TIN or subject identifier emitted by a model.
9. **Closed Generative UI Registry:** The agent may only request registered components (`BalanceCard`, `FilingStatusTimeline`, `PaymentInstructionsCard`, `CalculatorForm`, `CitationList`, `ConfirmActionSheet`, `HandoffCard`) validated by Zod 4. Never emit raw HTML or JavaScript from a model.
10. **Truthful interface state:** Never present local-storage role choices as authorization, client-selected staff IDs as identity, or sample/stale telemetry as live. Staff dashboards and actions require server-verified staff sessions and server-side authorization. Every displayed live metric needs a trusted source and observation time; missing or stale provenance must be visible.
11. **Reference mode only for fixtures and the declared R&D Space:** `SSRA_RUNTIME_MODE` defaults to `production`; missing or invalid configuration must fail closed. Set `reference` in local Compose/tests or the public Hugging Face R&D demo only under ADR-035, with a visible demo label and no real taxpayer or confidential data. Never use process-local stores, synthetic identity/document results, sample appointment inventory, synthetic analytics, or `InMemorySaver` as production service. Do not switch a production deployment to reference mode to bypass an open question or readiness gate.

---

## 2. Stop and Ask a Human Before

- Performing any irreversible infrastructure or data operation;
- Adding a dependency with non-permissive licensing or export-control/sanctions implications (`OQ-012`);
- Touching real taxpayer data, production credentials, or confidential legal drafts (use synthetic data only);
- Changing any risk-tier assignment in `ai/policies/risk-tiers.yaml` (requires an SSRA-approved ADR);
- Relaxing any security, privacy, guardrail, or supply-chain control;
- Advancing across a Phase Exit Gate (`Gate 0` through `Gate 4`).

---

## 3. Supply-Chain & Dependency Policy (2026 Hardening)

- **7-Day Cooldown:** Never adopt a package release younger than 7 days (`pnpm` `minimumReleaseAge: 10080`, `uv` `exclude-newer`), unless it is a reviewed security patch.
- **Verify & Pin:** Before adding or upgrading any dependency, check its official release notes, pin the exact version and cryptographic hash in lockfiles, and record the verification date in `docs/PROGRESS.md`.
- **CI Digest Pinning:** Pin every GitHub Action, container image, and scanner tool by immutable SHA-256 digest or commit SHA.
- **GGUF R&D boundary:** The public Hugging Face demo may use the SHA-pinned Apache-2.0 GGUF artifacts (Sunflower text model under ADR-034/035 and Orpheus-3B Multilingual Q4_K_M TTS + MIT SNAC 24 kHz ONNX decoder under ADR-039) only through the dedicated `space-rd` image, in reference mode, signed by CI, with no model-bearing registry cache and an explicit R&D disclosure. The model does not word the demo's answers: the image sets `SSRA_LLM_COMPOSE_MODE=off` (ADR-047). The default `runtime` image and production Compose profile stay weightless while OQ-018 is open. Main builds prepublish and sign the separate `space-rd-weightless` reference image. A manual rollback verifies and deploys an existing signed digest supplied as `weightless_digest`; it does not depend on a new image build, disables Sunflower and Orpheus GGUF while retaining CPU ASR, and leaves the public GGUF artifacts in place. The next main deployment restores the model image. The five models of the document reader (ADR-058) are in `space-rd` too, for evaluation, and in no other image (ADR-059). This does not authorize production use; keep the demo free of real taxpayer or confidential data. Cleanup operations must verify image digests before deletion.
- **Production security state and telemetry:** `apps/web` and `apps/console` use separate persistent volumes and explicit `SSRA_REVOCATION_STORE_PATH` files (`frontend_revocation_state` and `console_revocation_state`). The production Compose overlay starts `otel-collector`, Loki, and Tempo under both `prod` and `dr` profiles. `api` and `agent-runtime` send OTLP/HTTP over HTTPS to `otel-collector:4318`; the exporter loads `OTEL_EXPORTER_OTLP_CERTIFICATE`, `OTEL_EXPORTER_OTLP_CLIENT_CERTIFICATE`, and `OTEL_EXPORTER_OTLP_CLIENT_KEY` for TLS 1.3 mTLS. Collector and Tempo certificate reload intervals must remain below the 24-hour OpenBao leaf lifetime. `SSRA_AUDIT_LOG_PATH` names the audit log file, and production start-up refuses to run without it (ADR-047). The Compose stacks keep it in `/var/lib/ssra-audit` on the volumes `agent_runtime_audit_log` (base and production), `agentgateway_audit_log` (production, its own, because two processes must never append to one hash chain) and `ssra_agent_runtime_audit_log` (GPU stack).

---

## 4. Workflow, Codebase Navigation & Definition of Done

- **Keep Living Docs, ADRs & Runbooks Current (`living-docs-adr-runbooks-traceability` & `keep-docs-current` skills):** Update `AGENTS.md`, `docs/PROGRESS.md`, affected ADR(s) in `docs/adr/`, `docs/ai-governance/model-cards-and-datasheet.md`, `docs/open-questions.md`, and affected runbooks (`docs/runbooks/`) in the **same commit and PR** as any architectural, model, config, or code update, and run `task gen` + `task lint` (`tools/verify_supply_chain_and_signatures.py`) to enforce traceability.
- **Codebase Knowledge Graph (`graphify`):** Once the repository scaffold is created, maintain and query `graphify-out/GRAPH_REPORT.md` before broad file exploration, using only SSRA-approved local/configured backends with zero secrets or PII.
- **Changes with several parts (`orchestrate-changes` skill, ADR-046):** In Claude Code, `/orchestrate-changes <the change>` lets Opus 5.6 plan the change and hand its parts to Opus 5.6 and Sonnet 5.6 executors. It ends with a commit on a branch. Ship that branch as section 5 says.
- **Tax topics are data (ADR-041):** Add or change the words that lead to a topic in `knowledge/ontology/tax-topics.jsonld`, not in Python. Measure with `tools/eval_retrieval.py`, never read the `test` questions, and run `task gen` to renew the manifest. Keep `SSRA_DECISION_MODE=off` in production while OQ-004 and OQ-026 are open.
- **Commands:** Use `Taskfile.yml` as the single entry point:
  - `task up` — start local stack with mock upstreams via rootless `podman compose` (Docker Compose fallback) (`infra/compose/docker-compose.yml` & `tools/smoke_test_stack.py`)
  - `task prune` — prune dangling container images, unused builder cache, and old temporary logs to conserve disk space
  - `podman compose -f infra/compose/docker-compose.gpu.yml up -d --build` (or `docker compose ... --wait`) — start the local/reference stack with the SHA-256-pinned Sunflower Q4_K_M GGUF served by CPU-only `llama.cpp` (`--flash-attn on`, Q8_0 KV cache, bounded 512 MiB prompt cache, continuous batching, microbatching; ADR-034/035), plus local HF cache + Qdrant + Valkey + PostgreSQL 18. The optional FP8 vLLM alternative uses `--profile vllm-fp8 --scale ssra-sunflower-llm=0`, `VLLM_BASE_URL=http://ssra-vllm-sunflower-fp8:8001/v1`, and `LLM_MODEL=Sunbird/Sunflower-Qwen3.5-9B`. The GGUF remains blocked from production by OQ-018. See `tools/run_1000_complex_ngrok_benchmark.py` for the 1,000-scenario live Ngrok stress/load verification.
  - `task lint` — run Biome, TypeScript `tsc`, Ruff, `basedpyright` (strict), `import-linter`, supply-chain verifier, and SAST/DAST/CI-model verifier
  - `task sec` — run full DevSecOps SAST, Live In-Process ASGI DAST, Gitleaks, TruffleHog v3, Trivy (`fs` + `sbom`), Frontend SAST, and `pnpm audit`
  - `task test` — run Vitest, pytest, Hypothesis property tests, contract tests, and Playwright rendered-browser assurance
  - `task test:documents` — run the tests of `services/document-reader` with its own packages (part of `task test:code`). A new model file or a changed rule for numbers needs a new measurement first (`docs/ai-governance/document-reading-evaluation.md`, ADR-058)
  - `task documents:drill -- DIR` — start reader, gateway and core API with the production files and the models in `DIR`, and check them. CI job `document-reader` does the same
  - `docker compose -f infra/compose/docker-compose.yml -f infra/compose/docker-compose.documents.yml up -d --build --wait` — start the local stack with the reading of documents (`docs/runbooks/document-reading.md`). Never give the text of a document to a model
  - `task eval` — run deterministic and golden evaluation slices
  - `uv run python tools/run_call_receptionist_hf_regression.py` — run the Call Receptionist regression suite against `https://landwind22-ssra-assist.hf.space`; verifies primary CPU STT `Sunbird/faster-whisper-51-african-languages` int8 (ADR-033; `SSRA_ASR_CPU_THREADS=auto`, `SSRA_ASR_BEAM_SIZE=auto`, `without_timestamps=True`, `temperature=0.0`, `OMP_WAIT_POLICY=PASSIVE`) and primary CPU TTS `mradermacher/orpheus-3b-tts-multilingual-GGUF` `Q4_K_M` + SNAC 24 kHz ONNX (ADR-039; `127.0.0.1:8004` + `:8005` in `space-rd`), or pass `--allow-asr-fallback` / `--allow-tts-fallback` to check only the Cloudflare Workers AI / Gemini fallback chain. See `docs/product/call-receptionist-audit-2026-12.md`.
  - `task settings:check -- --target production --env-file FILE` — check a settings file. A new setting needs an entry in `infra/config/settings.yaml`; `task gen` writes the `.env` templates and `docs/runbooks/configuration.md` from it (ADR-049)
  - `task gen` — regenerate Pydantic v2, TypeScript, Zod, OpenAPI client types, CycloneDX 1.6 SBOM/ML-BOM, SLSA v1.0 provenance, and OASIS SARIF v2.1.0 security telemetry from `packages/contracts` and `services/api`
- **Definition of Done (every task):**
  1. Code, tests (unit, contract, property where relevant), and docs updated; strict types; lint clean.
  2. Threat-model delta noted; no secrets committed; dependency changes pinned and justified.
  3. AI changes: eval slice passed; prompt, model, or knowledge version bumped; changelog entry written.
  4. OpenTelemetry spans, metrics, and Presidio-redacted structured logs added.
  5. UI changes verified for WCAG 2.2 AA accessibility, low-bandwidth budgets (≤ 150 KB gzip first-load JS), and i18n (`en`, `pga`, and RTL `ar`).
  6. ADR written in `docs/adr/` for any decision with a real reversal cost.

---

## 5. Mandatory Feature-Branch, Pull Request, CI & CodeRabbit Workflow (`pr-ci-coderabbit-workflow`)

1. **Never push directly to `main`:** Every code, configuration, knowledge-base, or documentation change must be committed to a feature/fix branch (`feat/<slug>`, `fix/<slug>`, `chore/<slug>`) branched from the latest `origin/main`.
2. **Two repositories, `landwind22` first:** The project lives in `landwind22/SSRA-CX` and `mpairwe7/SSRA-CX`. CI and review run on `landwind22`. Before every push or PR command, select the account that owns the target repository: `gh auth switch --user <account> && gh api user --jq .login`.
3. **Open a Pull Request & Preserve Issue State (`no-issue-autoclose` skill):** Push the branch to `landwind22` and open the PR there against `main` with bare `(#N)` issue references only (never `fixes #N`, `closes #N`, or `resolves #N`).
4. **Watch CI & Resolve Any Failures Immediately:** Run `gh pr checks <PR> --watch`. If a step fails, read `gh run view <RUN_ID> --log-failed`, fix the root cause on the feature branch, push, and repeat until 100% of CI checks are green.
5. **Resolve All CodeRabbit (`coderabbitai[bot]`) & Reviewer Comments:** Read `gh api repos/landwind22/SSRA-CX/pulls/<PR>/comments`, `/reviews`, and `/issues/<PR>/comments`. Address every actionable finding on the branch before merging.
6. **Merge to `main` on Both Accounts Only When CI is 100% Green:** Push the commit that passed to `mpairwe7`, open a PR there, and merge it with `gh pr merge <PR> --squash --delete-branch`. Check first that it is the commit that passed CI and that no review comment is open in either repository. Then push the merged `main` to `landwind22`, so both branches are the same commit.

<!-- BEGIN:turborepo-agent-rules -->

# This is NOT the Turborepo you know

Turborepo configuration, task behavior, and CLI commands can vary between installed versions and may differ from your training data. Resolve the `turbo` package from this file's directory or relevant workspace; in monorepos, it may not be visible from the repository root. For example, run `node -p "require.resolve('turbo/package.json')"` from a workspace that depends on `turbo`.

Read `docs/README.md` inside that installed package first, then read the relevant pages from its `docs/` directory before changing Turborepo configuration or commands. Heed deprecation notices. These bundled docs match the installed package version and are available without network access.

This block is written and re-added by `turbo` before repository-scoped commands when an AI agent is detected. In the Turborepo source repository, its template is defined in `crates/turborepo-cli/src/cli/agent_guidance.rs`. Removing the managed block while updates are enabled means a later qualifying invocation will add it again. Set `"agentGuidance": false` in the root `turbo.json` or `turbo.jsonc` to opt out; this does not remove an existing block. Keep the block committed with your work to avoid an uncommitted change on the next agent invocation.
<!-- END:turborepo-agent-rules -->
