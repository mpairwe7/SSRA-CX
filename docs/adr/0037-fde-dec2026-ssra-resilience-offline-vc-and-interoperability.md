# ADR-037: December 2026 FDE Operational Resilience Suite — Offline W3C VC 2.0 Verification, Border/Exemption/Reconciliation & Tax Administration 3.0 Ports, USSD Reach, and Durable Persistence Foundation

- **Status:** Accepted (repository safety & FDE baseline; live upstream APIs and production trust roots remain gated by `OQ-015`, `OQ-019`, `OQ-023`, `OQ-024`, `OQ-025`)
- **Date:** 2026-12-18
- **Deciders:** SSRA Forward Deployed Engineering, SecOps, Architecture & ICT
- **Tags:** `fde`, `w3c-vc-2.0`, `ed25519`, `offline-verification`, `border-customs`, `tax-admin-3.0`, `ussd`, `postgresql-18`, `rls`, `outbox`

---

## Context and Problem Statement

Field analysis of 2025–2026 South Sudan Revenue Authority (SSRA) operations (Nimule border E-Permit enforcement, Presidential Order No. 35/2025 & March 2026 ban on manual cash collection, Ministry of Finance and Planning exemption -> SSRA 3-month Letter of No Objection workflow, unauthorized checkpoints and State vs. National double-taxation friction, intermittent connectivity outside Juba, B2B e-Invoicing, and the late-2026 electronic tax-audit module) alongside December 2026 international Digital Public Infrastructure (DPI) and OECD *Tax Administration 2026* (Tax Administration 3.0) standards exposed four operational gaps:

1. **No offline cryptographic verification for certificates or statutory snapshots (`OQ-019`):** Disconnected field/border stations cannot cryptographically verify Tax Compliance Certificates (TCCs), E-Permits, Letters of No Objection, or bank payment receipts without live portal connectivity.
2. **Missing frontline border, exemption, bank reconciliation & Tax Admin 3.0 interoperability ports (`OQ-023`, `OQ-024`, `OQ-025`):** `libs/ssra_adapters` and `services/agent-runtime/src/ssra_runtime/field_officer.py` covered basic HS tariff checks and channel verification, but lacked typed anti-corruption ports, circuit breakers, and USSD menu options for Nimule E-Permits, MoFP 3-month Letters of No Objection, BoSS/TSA bank receipt reconciliation (with manual-cash rejection), B2B e-Invoice arithmetic/exemption pre-validation, and subject-bound e-Audit status checks.
3. **Process-local outbox, runtime checkpoints & VC revocation state (`OQ-015`):** While `0001_initial_core_entities.py` declared initial core tables, durable retry/idempotency/DLQ outbox semantics, restart-safe primitives-only conversation checkpoints, VC revocation storage, and a reusable RLS transaction helper with read-only Auditor SoD enforcement were not yet implemented.
4. **Ops Console connector readiness honesty:** `/admin/connectors` lacked a unified FDE Go-Live Readiness Matrix across open questions and displayed static `"Healthy"` badges rather than fail-closed production status and an offline VC structure inspector.

---

## Decision Drivers

- **Zero invented law or unconfirmed endpoints (`AGENTS.md` Invariant #2):** Every unconfirmed upstream integration must be modeled as a typed port with synthetic reference fixtures, fail-closed `503` production defaults, and explicit `OQ-###` tracking.
- **No risk-tier drift:** Preserve `ai/policies/risk-tiers.yaml` unchanged.
- **Zero new dependencies:** Reuse already-pinned `cryptography` (Ed25519) and `SQLAlchemy 2.x` to maintain the 7-day supply-chain cooldown and minimal attack surface.
- **Truthful interface state (`AGENTS.md` Invariant #10 & #11):** Never fabricate verified cryptographic badges or live upstream connectivity in preview/reference mode.

---

## Decision Outcome

Adopted a 4-phase modular resilience suite:

1. **Phase 1 — W3C Verifiable Credentials 2.0 Offline Ed25519 Engine (`libs/ssra_security/src/ssra_security/verifiable_credentials.py`):**
   - Implements W3C Data Integrity `eddsa-jcs-2022` (`SHA256(proofConfig) || SHA256(document)`) Ed25519 signing/verification carried in SSRA's compact `SSRAVC2:<base64url(zlib(json))>` QR transport (bounded to 4,096 encoded chars and 16 KiB serialized/decompressed on both encode and decode to prevent zip-bomb DoS), `IssuerTrustRegistry` fail-closed lookup (`TRUST_ROOT_UNCONFIGURED` / `UNTRUSTED_ISSUER`), revocation checks, `Africa/Juba` validity windows with safe timestamp overflow handling, and the strict 90-day / 3-month maximum validity cap on `LETTER_OF_NO_OBJECTION` credentials.
2. **Phase 2 — Border, Exemption, Reconciliation & Tax Administration 3.0 Ports + Field-Officer Assist + USSD:**
   - Added `EBorderAndExemptionPort` (`OQ-023`), `BankPaymentReconciliationPort` (`OQ-024`), `TaxAdmin30InteroperabilityPort` (`OQ-025`), and `evaluate_fde_deployment_readiness(...)` in `libs/ssra_adapters/src/ssra_adapters/fde_ports.py`, each protected by `UpstreamCircuitBreaker` and failing closed (`503`) outside `SSRA_RUNTIME_MODE=reference`.
   - Extended `services/agent-runtime/src/ssra_runtime/field_officer.py` with `VERIFY_OFFLINE_VC`, `CHECK_EPERMIT`, `CHECK_EXEMPTION_NO_OBJECTION`, and `RECONCILE_BANK_RECEIPT` under `STAFF_PASSKEY` authentication and WORM hash-chained auditing.
   - Extended `services/channel-gateway/src/ssra_channel_gateway/ussd.py` with deterministic `<= 182`-char options `6` (E-Permit & MoFP 3-month Exemption) and `7` (Manual Cash / Illegal Roadblock / Double Taxation Escalation) in `en` and `pga`.
3. **Phase 3 — Durable Core Persistence Foundation (`services/api`, `OQ-015`):**
   - Added `OutboxEventORM` retry/idempotency/DLQ columns, `RuntimeCheckpointORM`, and `VcRevocationORM` in `services/api/src/ssra_api/database.py` plus PostgreSQL 18 Alembic migration `0002_durable_fde_state_and_outbox.py`.
   - Added `SqlAlchemyDurableOutboxStore`, `SqlAlchemyRuntimeCheckpointStore`, `SqlAlchemyVcRevocationStore`, and `execute_in_rls_transaction` (enforcing `PostgresRlsSessionContext` + read-only Auditor SoD across dialects) in `services/api/src/ssra_api/durable_persistence.py`, while preserving `reference_runtime_guard` fail-closed behavior in `services/api/src/ssra_api/main.py`.
4. **Phase 4 — Truthful Ops Console FDE Workbench (`packages/ui/ops-console.js`):**
   - Updated `/admin/connectors` with truthful `Reference / Preview Only` & `Fail-Closed` MCP status chips, the FDE Go-Live Readiness Matrix (`OQ-015`, `OQ-019`, `OQ-023..025`), and an offline `SSRAVC2:` structure inspector that strictly reports `TRUST_ROOT_UNCONFIGURED (OQ-019)` in browser preview mode.

---

## Consequences

- **Positive:** Disconnected border stations gain a cryptographically sound, standards-compliant W3C VC 2.0 verification engine; frontline workflows cover SSRA's top 2025–2026 pain points; durable persistence primitives are proven restart-safe and ready for NCA PostgreSQL 18 / NATS JetStream wiring; zero new third-party dependencies were introduced.
- **Negative / Residual Gates:** Production go-live remains intentionally fail-closed until SSRA closes `OQ-015` (live PostgreSQL/NATS cutover), `OQ-019` (official SSRA Ed25519 root public key ceremony & revocation distribution), and `OQ-023..025` (live inter-agency E-Permit, MoFP e-Services, BoSS TSA, B2B e-Invoice, and e-Audit endpoints).
- **Reversal Cost:** Low–Medium — every subsystem is isolated behind typed ports, additive Alembic migration `0002` includes `DOWNGRADE_SQL`, and existing `T0`–`T4` risk tiers remain untouched.
