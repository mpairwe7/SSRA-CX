# FDE December 2026 SSRA Operational Resilience Suite Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Deliver a 4-phase Forward Deployed Engineer (FDE) resilience suite closing SSRA's 2025–2026 offline verification, border/exemption/reconciliation, Tax Administration 3.0, durable persistence, and Ops Console readiness gaps under strict fail-closed governance.

**Architecture:** Modular extensions across `libs/ssra_security` (Ed25519 W3C VC 2.0 offline verifier), `libs/ssra_adapters` + `services/agent-runtime` + `services/channel-gateway` (typed border/exemption/reconciliation/e-Invoice/e-Audit ports, circuit breakers, Field-Officer Assist, USSD), `services/api` (SQLAlchemy 2.x durable outbox, checkpoints, VC revocations, RLS helper, Alembic `0002`), and `packages/ui/ops-console.js` (truthful FDE readiness & VC inspector).

**Tech Stack:** Python 3.14, `cryptography` 50.0.2 (Ed25519), Pydantic v2, SQLAlchemy 2.1.4, Alembic, FastAPI, Node.js ESM, Playwright, Biome, Ruff, basedpyright.

**Spec:** `docs/superpowers/specs/2026-12-18-fde-ssra-resilience-suite-design.md`

## Global Constraints

- Never invent South Sudan tax rates, deadlines, fees, FX rates, or live upstream URLs (`AGENTS.md` Invariant #2).
- Never modify `ai/policies/risk-tiers.yaml`.
- Keep `SSRA_RUNTIME_MODE=production` fail-closed (`OQ-014`, `OQ-015`, `OQ-018`, `OQ-019`).
- Zero new third-party dependencies.
- Maintain `>= 98.0%` overall and domain Python line coverage (`tools/check_coverage_gate.py`).
- Zero `fetch(`, inline `style=`, emojis, Unicode arrows, or HTML-tag regexes in `packages/ui/ops-console.js`.

## Review Focus

- **Tampered/malformed compact QR strings (`SSRAVC2:...`)**: Must return structured `INVALID_FORMAT` / `INVALID_SIGNATURE` without raising unhandled exceptions or leaking stack traces.
- **Expired or >90-day MoFP Letter of No Objection**: Must fail verification (`EXPIRED` or `EXCEEDS_MAX_VALIDITY_WINDOW`) in `Africa/Juba` time even when cryptographically signed.
- **Unconfigured issuer trust root in production**: Must fail closed with `TRUST_ROOT_UNCONFIGURED`; never accept self-embedded public keys from the QR payload.
- **Non-primitive or PII-laden payloads in durable checkpoint/outbox stores**: Outbox must recursively redact PII and reject duplicate idempotency keys without duplicate rows; checkpoint store must reject non-primitive objects and recover state cleanly across process restarts.
- **Auditor read-only SoD in RLS transactions**: Attempting a write under `staff_role="auditor"` must be blocked at the transaction guard level.

---

### Task 1 (Phase 1): W3C Verifiable Credentials 2.0 Offline Ed25519 Verifier

**Files:**
- Create: `libs/ssra_security/src/ssra_security/verifiable_credentials.py`
- Modify: `libs/ssra_security/src/ssra_security/__init__.py`
- Test: `libs/ssra_security/tests/test_verifiable_credentials.py`

**Interfaces:**
- Produces: `VcCredentialType`, `VcVerificationStatus`, `VerifiableCredentialEnvelope`, `VcVerificationResult`, `IssuerTrustRegistry`, `generate_ed25519_issuer_keypair`, `issue_verifiable_credential`, `encode_vc_qr_payload`, `decode_vc_qr_payload`, `verify_verifiable_credential`, `verify_vc_qr_payload`

- [ ] **Step 1:** Write failing unit & property tests in `libs/ssra_security/tests/test_verifiable_credentials.py` covering valid signing/verification, compact `SSRAVC2:` round-trip, tamper detection, `TRUST_ROOT_UNCONFIGURED`, `UNTRUSTED_ISSUER`, `REVOKED`, `EXPIRED`, `NOT_YET_VALID`, 90-day max validity window on `LETTER_OF_NO_OBJECTION`, `INVALID_FORMAT`, and `OFFLINE_STATUTORY_SNAPSHOT` verification.
- [ ] **Step 2:** Run `pytest libs/ssra_security/tests/test_verifiable_credentials.py -v` and confirm failure.
- [ ] **Step 3:** Implement `verifiable_credentials.py` and re-export in `libs/ssra_security/src/ssra_security/__init__.py`.
- [ ] **Step 4:** Re-run pytest and confirm 100% pass.

---

### Task 2 (Phase 2): Frontline Border, Exemption, Reconciliation & Tax Admin 3.0 Ports + Field-Officer Assist + USSD

**Files:**
- Create: `libs/ssra_adapters/src/ssra_adapters/fde_ports.py`
- Modify: `libs/ssra_adapters/src/ssra_adapters/__init__.py`
- Modify: `services/agent-runtime/src/ssra_runtime/field_officer.py`
- Modify: `services/channel-gateway/src/ssra_channel_gateway/ussd.py`
- Create: `libs/ssra_adapters/tests/test_fde_ports.py`
- Modify: `services/channel-gateway/tests/test_channel_gateway.py`
- Create: `services/agent-runtime/tests/test_field_officer_fde.py`

**Interfaces:**
- Consumes: `UpstreamCircuitBreaker`, `IssuerTrustRegistry`, `verify_vc_qr_payload`, `evaluate_sovereign_and_production_readiness`
- Produces: `EBorderAndExemptionPort`, `MockEBorderAndExemptionAdapter`, `BankPaymentReconciliationPort`, `MockBankPaymentReconciliationAdapter`, `TaxAdmin30InteroperabilityPort`, `MockTaxAdmin30Adapter`, `FdeReadinessReport`, `evaluate_fde_deployment_readiness`

- [ ] **Step 1:** Write failing tests for all 3 FDE ports (including circuit-breaker open fail-closed, production fail-closed without reference mode, manual-cash receipt rejection, B2B e-Invoice arithmetic mismatch detection, `subject_ref`-bound e-Audit lookup, and FDE readiness evaluation), expanded Field-Officer Assist tasks (`VERIFY_OFFLINE_VC`, `CHECK_EPERMIT`, `CHECK_EXEMPTION_NO_OBJECTION`, `RECONCILE_BANK_RECEIPT`), and USSD options `6` and `7` (`en` + `pga`, `<= 182` chars).
- [ ] **Step 2:** Run pytest on the new tests and confirm failure.
- [ ] **Step 3:** Implement `fde_ports.py`, extend `field_officer.py`, and extend `ussd.py`.
- [ ] **Step 4:** Re-run pytest across `libs/ssra_adapters`, `services/agent-runtime`, and `services/channel-gateway` and confirm pass.

---

### Task 3 (Phase 3): Durable Core Persistence (SQLAlchemy 2.x Outbox, Checkpoints, VC Revocations, RLS & Alembic 0002)

**Files:**
- Modify: `services/api/src/ssra_api/database.py`
- Create: `services/api/alembic/versions/0002_durable_fde_state_and_outbox.py`
- Create: `services/api/src/ssra_api/durable_persistence.py`
- Create: `services/api/tests/test_durable_persistence.py`

**Interfaces:**
- Consumes: `PostgresRlsSessionContext`, `OutboxCloudEvent`, `redact_pii`, `verify_checkpoint_primitives_only`
- Produces: `OutboxEventORM`, `RuntimeCheckpointORM`, `VcRevocationORM`, `OutboxBrokerPublisher`, `SqlAlchemyDurableOutboxStore`, `SqlAlchemyRuntimeCheckpointStore`, `SqlAlchemyVcRevocationStore`, `execute_in_rls_transaction`

- [ ] **Step 1:** Write failing tests in `services/api/tests/test_durable_persistence.py` proving: (a) transactional CloudEvents 1.0 staging with PII redaction, idempotency deduplication, broker publish & dead-letter after `max_attempts`, and fail-closed `503` without publisher; (b) restart-safe runtime checkpoint & subject-binding recovery across reopened SQLite DB files and rejection of non-primitive state; (c) durable VC revocation persistence + offline `IssuerTrustRegistry` enforcement; (d) RLS SQL emission & auditor read-only write rejection; (e) Alembic `0002` DDL structural checks.
- [ ] **Step 2:** Run pytest and confirm failure.
- [ ] **Step 3:** Implement ORM models, Alembic `0002`, and `durable_persistence.py` without weakening `reference_runtime_guard`.
- [ ] **Step 4:** Re-run pytest across `services/api/tests/` and confirm pass.

---

### Task 4 (Phase 4): Truthful Ops Console Workbench, Living Docs & Full Consistency Verification

**Files:**
- Modify: `packages/ui/ops-console.js`
- Modify: `tests/browser/staff-console.spec.ts`
- Modify: `tools/verify_frontend_budgets_and_a11y.py`
- Create: `docs/adr/0037-fde-dec2026-ssra-resilience-offline-vc-and-interoperability.md`
- Modify: `docs/adr/README.md`
- Create: `docs/runbooks/fde-border-offline-verification-and-reconciliation.md`
- Modify: `docs/runbooks/README.md`
- Modify: `docs/open-questions.md`
- Modify: `docs/architecture/overview.md`
- Modify: `docs/security/threat-model.md`
- Modify: `docs/security/controls-and-pentest-matrix.md`
- Modify: `docs/PROGRESS.md`
- Regenerate: `infra/observability/cyclonedx-sbom.json`, `infra/observability/slsa-provenance-v1.0.json` (if generated by `generate_sbom.py`), `infra/observability/sast-dast-sarif-v2.1.0.json`

- [ ] **Step 1:** Enhance `/admin/connectors` in `packages/ui/ops-console.js` with the truthful FDE Go-Live Readiness Matrix (`OQ-001..OQ-025`), Border/Reconciliation/Tax Admin 3.0 connector cards, and interactive Offline W3C VC 2.0 QR Payload Structure Inspector (always honestly reporting `TRUST_ROOT_UNCONFIGURED` in preview mode).
- [ ] **Step 2:** Add Playwright E2E assertions in `tests/browser/staff-console.spec.ts` and static invariants in `tools/verify_frontend_budgets_and_a11y.py`.
- [ ] **Step 3:** Author ADR-037, runbook, `OQ-023..025`, and update all living docs per `living-docs-adr-runbooks-traceability`.
- [ ] **Step 4:** Regenerate SBOM + SARIF, run full verification (`pytest`, `check_coverage_gate.py`, `basedpyright`, `ruff`, `lint-imports`, `biome`, `vm.Script` parse, `verify_frontend_budgets_and_a11y.py`, `verify_supply_chain_and_signatures.py`, `run_sast_dast_sec_pipeline.py --ci-sast-dast`, `evals`), push feature branch, open PR, wait for 100% green CI & CodeRabbit resolution, and merge.
