# FDE December 2026 SSRA Operational Resilience Suite — Design Spec

**Date:** 2026-12-18
**Branch:** `feat/fde-dec2026-ssra-resilience-suite`
**ADR:** `docs/adr/0037-fde-dec2026-ssra-resilience-offline-vc-and-interoperability.md`

## Intent & Problem Statement

Field research across 2025–2026 South Sudan Revenue Authority (SSRA) operations (Eye Radio, Radio Tamazuj, Sudan's Post, AfDB NORMA II, ATAF, IMF, World Bank) and December 2026 global revenue standards (OECD *Tax Administration 2026* / Tax Administration 3.0, W3C Verifiable Credentials 2.0) identifies five high-impact systemic gaps in SSRA digital administration:

1. **Offline certificate fraud & disconnected border posts (`OQ-019`):** Outside Juba (Nimule, Kaya, Wau, Malakal, Renk), unreliable connectivity and power break real-time verification of Tax Compliance Certificates (TCCs), E-Permits, Letters of No Objection, and payment receipts, while offline statutory snapshots lack a signed, expiring, revocable trust format.
2. **Nimule / border E-Permit & MoFP exemption bottlenecks (`OQ-023`):** Mandatory upfront E-Permits and the two-agency exemption flow (Ministry of Finance and Planning issues exemption certificates on `eservices.gov.ss`; SSRA validates them and issues a 3-month *Letter of No Objection*) cause cargo delays and clearing-agent confusion.
3. **Cash vs. bank payment reconciliation & illegal checkpoints (`OQ-024`):** Enforcement of Presidential Order No. 35/2025 and the March 2026 cash-free bank-only directive collides with unauthorized roadblocks, manual cash demands, State vs. National double-taxation friction, and bank settlement reconciliation gaps.
4. **Tax Administration 3.0 B2B e-Invoice & e-Audit interoperability (`OQ-025`):** SSRA's B2B e-Invoice manual and late-2026 electronic tax-audit module require typed, deterministic pre-validation (syntax + arithmetic cross-check) and subject-bound audit status connectors without relying on opaque vendor portals.
5. **Durable core state & fail-closed FDE readiness (`OQ-015`):** Production NCA deployment requires durable SQLAlchemy 2.x / PostgreSQL 18 transactional outbox, RLS-scoped transactions, restart-safe runtime checkpointing, and a truthful Ops Console readiness + offline verification workbench.

## Non-Negotiable Constraints (AGENTS.md)

- Never invent South Sudan tax law, statutory rates, deadlines, penalties, fees, exchange rates, or unconfirmed live upstream endpoints.
- Never modify risk-tier assignments in `ai/policies/risk-tiers.yaml`.
- Never weaken fail-closed `SSRA_RUNTIME_MODE=production` guards (`OQ-014`, `OQ-015`, `OQ-018`, `OQ-019`).
- Zero new third-party dependencies (reuse installed `cryptography 50.0.2`, `sqlalchemy 2.1.4`, `pydantic`).
- Maintain `>= 98.0%` overall and domain Python coverage (`tools/check_coverage_gate.py`), strict `basedpyright`, `ruff`, `import-linter`, `biome`, `FE-G1..FE-G8`, zero `fetch(`/inline `style=`/HTML-tag regexes in `packages/ui/ops-console.js`, and complete same-PR living documentation.

## Phased Architecture

### Phase 1 — W3C Verifiable Credentials 2.0 Offline Verification Engine (`libs/ssra_security`)
- `verifiable_credentials.py`: W3C VC 2.0 (`https://www.w3.org/ns/credentials/v2`) envelope + Ed25519 signing/verification over canonical JSON-SHA256 digest (`SSRAVC2:<base64url>` compact QR format).
- Credential types: `TCC`, `E_PERMIT`, `LETTER_OF_NO_OBJECTION`, `PAYMENT_RECEIPT`, `OFFLINE_STATUTORY_SNAPSHOT`.
- `IssuerTrustRegistry` fails closed (`TRUST_ROOT_UNCONFIGURED` / `UNTRUSTED_ISSUER`), enforces `Africa/Juba` validity windows (including the strict 90-day / 3-month max validity window for `LETTER_OF_NO_OBJECTION`), supports revocation sets, and never trusts unsigned or tampered payloads.

### Phase 2 — Frontline Border, Exemption, Bank Reconciliation & Tax Admin 3.0 Ports + Field-Officer Assist + USSD
- `libs/ssra_adapters/src/ssra_adapters/fde_ports.py`:
  - `EBorderAndExemptionPort` (`MockEBorderAndExemptionAdapter`, `OQ-023`): E-Permit verification & MoFP Exemption / SSRA 3-month Letter of No Objection validation wrapped with `UpstreamCircuitBreaker` and explicit provenance (`is_reference_fixture`, `as_of`).
  - `BankPaymentReconciliationPort` (`MockBankPaymentReconciliationAdapter`, `OQ-024`): BoSS/commercial-bank TSA block-account receipt reconciliation with explicit detection of prohibited manual-cash receipts.
  - `TaxAdmin30InteroperabilityPort` (`MockTaxAdmin30Adapter`, `OQ-025`): Deterministic B2B e-Invoice syntax + arithmetic cross-check (`subtotal + tax == total` using `Decimal`) and `subject_ref`-bound e-Audit case status lookup.
  - `evaluate_fde_deployment_readiness(...)`: Machine-verifiable FDE readiness matrix combining sovereign/production safety checks, database/outbox readiness, VC trust-root status, and `OQ-001..OQ-025`.
- `services/agent-runtime/src/ssra_runtime/field_officer.py`:
  - Add `VERIFY_OFFLINE_VC`, `CHECK_EPERMIT`, `CHECK_EXEMPTION_NO_OBJECTION`, and `RECONCILE_BANK_RECEIPT` tasks under strict `STAFF_PASSKEY` auth and hash-chained audit logging.
- `services/channel-gateway/src/ssra_channel_gateway/ussd.py`:
  - Add deterministic `<= 182`-char options `6` (E-Permit & MoFP Exemption / 3-month Letter of No Objection) and `7` (Report Illegal Roadblock / Manual Cash / Double Taxation) in `en` and `pga`, preserving full backward compatibility for `1`–`5`, `9`, and `0`.

### Phase 3 — Durable Persistence Foundation (`services/api`, `OQ-015`)
- `services/api/src/ssra_api/database.py` + `services/api/alembic/versions/0002_durable_fde_state_and_outbox.py`:
  - Add `OutboxEventORM` (idempotency key, retry attempt counter, dead-letter state), `RuntimeCheckpointORM` (primitives-only restart-safe conversation & subject-binding recovery), and `VcRevocationORM` (revoked W3C VC 2.0 credential IDs).
- `services/api/src/ssra_api/durable_persistence.py`:
  - `SqlAlchemyDurableOutboxStore` (transactional PII-redacted CloudEvents 1.0 staging, idempotency deduplication, pluggable `OutboxBrokerPublisher`, dead-lettering after `max_attempts`, fail-closed `503` when unconfigured).
  - `execute_in_rls_transaction` (applies `PostgresRlsSessionContext.to_set_local_sql()` on PostgreSQL and enforces read-only auditor guards on SQLite/test engines).
  - `SqlAlchemyRuntimeCheckpointStore` (restart-safe thread state & subject-binding persistence enforcing `verify_checkpoint_primitives_only`).
  - `SqlAlchemyVcRevocationStore` (durable revocation persistence feeding `IssuerTrustRegistry` offline checks).

### Phase 4 — Truthful Ops Console Workbench, E2E Tests & Living Documentation
- `packages/ui/ops-console.js`: Enhance `/admin/connectors` with:
  - Honest **FDE Go-Live Readiness Matrix** (`OQ-001..OQ-025`, fail-closed production gates, zero fabricated live telemetry).
  - **Border, Reconciliation & Tax Admin 3.0 Connector Cards** (E-Permit, MoFP Exemptions / Letter of No Objection, BoSS Bank Reconciliation, B2B e-Invoice CTC, e-Audit Module — explicitly tagged `REFERENCE_ONLY` / `FAIL_CLOSED_PROD`).
  - **Offline W3C VC 2.0 QR Payload Inspector** (`#ops-vc-input`, `#ops-vc-inspect-btn`, `#ops-vc-result`): parses `SSRAVC2:<base64url>` envelope structure safely in-browser using DOM text nodes while truthfully reporting `TRUST_ROOT_UNCONFIGURED` (never claiming verified cryptographic authenticity in browser preview mode under `OQ-019`).
- Tests & Gates: Playwright E2E coverage in `tests/browser/staff-console.spec.ts`, static invariants in `tools/verify_frontend_budgets_and_a11y.py`, full `pytest`, `check_coverage_gate.py >= 98%`, `basedpyright`, `ruff`, `lint-imports`, `biome`, `generate_sbom.py`, `run_sast_dast_sec_pipeline.py --emit-sarif`, `verify_supply_chain_and_signatures.py`.
- Living Docs: `ADR-037`, `docs/adr/README.md`, `docs/open-questions.md` (`OQ-023..025`), `docs/runbooks/fde-border-offline-verification-and-reconciliation.md`, `docs/runbooks/README.md`, `docs/architecture/overview.md`, `docs/security/threat-model.md`, `docs/security/controls-and-pentest-matrix.md`, `docs/PROGRESS.md`.
