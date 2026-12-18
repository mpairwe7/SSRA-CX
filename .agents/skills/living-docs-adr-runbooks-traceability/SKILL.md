---
name: living-docs-adr-runbooks-traceability
description: Mandatory December 2026 Living Documentation, ADR (MADR 4.0), Diátaxis Runbook, Model Card, Voice/CPU Audit, CycloneDX 1.6 ML-BOM, SLSA v1.0, and OASIS SARIF v2.1.0 traceability workflow (ISO/IEC 42001 Clause 7.5, NIST AI RMF GOVERN 1.4 & EU AI Act Art. 12/50). Trigger on EVERY code, config, model, knowledge, voice, UI, or infrastructure change so docs/PROGRESS.md, docs/adr/, docs/runbooks/, docs/product/, docs/ai-governance/, docs/security/, and AGENTS.md never drift.
---

# Living Docs, ADRs & Runbooks Traceability Skill (December 2026 Standard)

Aligned with **ISO/IEC 42001:2023 Clause 7.5 (Documented Information)**, **NIST AI RMF 1.0 & AI 600-1 (`GOVERN 1.4`, `MAP 4.2`, `MEASURE 2.6`)**, **EU AI Act Articles 12 (Record-Keeping) & 50 (Transparency)**, **MADR 4.0**, **Diátaxis**, **CycloneDX v1.6 (`ECMA-424` SBOM + ML-BOM + Data-BOM)**, **SLSA v1.0 Provenance**, **OASIS SARIF v2.1.0 Errata 01**, and **WCAG 2.2 AA**, every code, configuration, model, knowledge-base, voice/serving, UI/UX, or infrastructure change **must** update all affected documentation and machine-readable governance artifacts in the **same commit and Pull Request**.

---

## 1. Mandatory Same-PR Traceability Matrix

Whenever you modify any file in the repository, verify and update the corresponding living documentation artifacts before committing:

| Change Category | Source Files Touched | Mandatory Documentation & Traceability Updates (Same PR) |
|---|---|---|
| **Architecture, Stack, Gateway/LB, or Containerization** | `services/*`, `libs/*`, `mcp-servers/*`, `infra/compose/*`, `infra/edge/*`, `infra/gateway/*` | 1. Author a new MADR 4.0 ADR (`docs/adr/00XX-*.md`) or update the superseded ADR.<br>2. Register the ADR in `docs/adr/README.md`.<br>3. Update `docs/architecture/overview.md` and `docs/PROGRESS.md` (with threat-model delta). |
| **AI Models, CPU/GPU Serving, Prompts, Voice, or Corpus** | `ai/routing/model-routing.yaml`, `ai/prompts/*`, `knowledge/*`, `services/llm-sunflower/*`, `services/asr-whisper/*`, `services/voice/*`, `infra/space/start.sh` | 1. Run `task gen` to regenerate `infra/observability/cyclonedx-sbom.json` (CycloneDX 1.6 ML-BOM + Data-BOM), `infra/observability/slsa-provenance-v1.json`, and `knowledge/snapshot-manifest-2026.10.1.json`.<br>2. Update `docs/ai-governance/model-cards-and-datasheet.md` and `docs/product/call-receptionist-audit-*.md` (when voice/ASR/TTS changes).<br>3. Update `docs/PROGRESS.md` and `AGENTS.md`. |
| **Operations, Podman/Compose, DR, Kill Switches, or Env Vars** | `infra/compose/*`, `Taskfile.yml`, `Dockerfile`, `services/api/src/ssra_api/admin/*` | 1. Update affected Diátaxis runbooks (`docs/runbooks/README.md`, `live-regression.md`, `dr-restore-drill.md`, `ai-incident-playbook.md`).<br>2. Verify zero decommissioned commands (`kubectl`, `kustomize`, `infra/k8s`, `CloudNativePG`) appear in `docs/runbooks/*.md`. |
| **Security, Auth, Privacy, Guardrails, or Supply Chain** | `libs/ssra_security/*`, `services/agent-runtime/src/ssra_runtime/guardrails/*`, `packages/ui/server-auth.js`, `pyproject.toml`, `pnpm-workspace.yaml` | 1. Run `task gen` to refresh `infra/observability/sast-dast-sarif-v2.1.0.json`.<br>2. Update `docs/security/threat-model.md` and `docs/security/controls-and-pentest-matrix.md`.<br>3. Record exact version/digest/CVE verification dates in `docs/PROGRESS.md`. |
| **Open Questions or Upstream Port Assumptions** | `libs/ssra_adapters/*`, `mcp-servers/*`, `infra/*` | 1. Log or update `OQ-###` in `docs/open-questions.md` with owner, blocking gate, and fail-closed runtime fallback.<br>2. Verify `tools/generate_commissioner_audit_pack.py` reflects the updated register. |
| **API Contracts, Schemas, or Frontend / Voice UX** | `packages/contracts/*`, `services/api/*`, `apps/web/*`, `apps/console/*`, `packages/ui/*` | 1. Run `task gen` to synchronize `services/api/openapi.json` and `packages/api-client/src/index.ts`.<br>2. Verify WCAG 2.2 AA, low-bandwidth JS budgets (`verify_frontend_budgets_and_a11y.py`), and `en`/`pga`/`ar` RTL parity.<br>3. Update `docs/PROGRESS.md`. |

---

## 2. Auditability & Anti-Drift Rules (ISO/IEC 42001 Clause 7.5)

1. **Truthful Evidence Separation:** Distinguish clearly between *local/reference tests*, *live R&D Space telemetry*, and *SSRA production approvals* (never claim production sign-off while `OQ-###` gates remain open).
2. **Deterministic Machine-Readable Telemetry:** Keep `cyclonedx-sbom.json`, `slsa-provenance-v1.json`, `sast-dast-sarif-v2.1.0.json`, `snapshot-manifest-2026.10.1.json`, and `tools/generate_commissioner_audit_pack.py` deterministic and zero-secret.
3. **Every Change Carries a Threat-Model Delta:** Record what risks were closed, what residual risks remain, and whether any new runtime dependency was added (`Zero new runtime dependencies added` when none).

---

## 3. Mandatory Verification Protocol Before Opening or Merging Any PR

1. **Regenerate Derived Artifacts (`task gen`)**:
   - Synchronize contracts, OpenAPI, corpus manifest, CycloneDX 1.6 SBOM/ML-BOM, SLSA v1.0 provenance, and OASIS SARIF v2.1.0.
2. **Grep for Stale Identifiers & Port/Model Drift**:
   - Check `docs/`, `infra/`, and `AGENTS.md` for retired model tags, stale ports, or superseded flags.
3. **Run Automated Traceability, Security & Quality Gates**:
   - Execute `task lint && task test && task eval` (including `tools/verify_supply_chain_and_signatures.py`, `tools/run_sast_dast_sec_pipeline.py`, `tools/verify_frontend_budgets_and_a11y.py`, and `git diff --exit-code` after `task gen`).
