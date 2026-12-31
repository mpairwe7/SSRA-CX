# Runbook: FDE Border Offline Verification, Exemption Triage, Bank Reconciliation & Durable Outbox Operations

**Status:** v1.0 (Reference & Pre-Production NCA Readiness — ADR-037)
**Date:** 2026-12-18
**References:** [`ADR-037`](../adr/0037-fde-dec2026-ssra-resilience-offline-vc-and-interoperability.md), [`docs/open-questions.md`](../open-questions.md) (`OQ-015`, `OQ-019`, `OQ-023`, `OQ-024`, `OQ-025`)

---

> **The HTTP route is closed.** `POST /v1/field-officer/assist` answers 403 in reference mode and 503 in production until staff sessions are verified by the server (OQ-014). The steps below describe the function, which tests call directly.

## 1. Disconnected Border Station Offline QR Verification (`OQ-019`)

When border stations (e.g., Nimule, Kaya, Renk, Wau) experience internet or power outages, officers verify presented certificates (`TCC`, `E_PERMIT`, `LETTER_OF_NO_OBJECTION`, `PAYMENT_RECEIPT`) offline using `ssra_security.verify_vc_qr_payload` via `execute_field_officer_assist(task_type="VERIFY_OFFLINE_VC")`:

1. **Production Trust-Root Gate:** Until SSRA SecOps and Legal complete the key ceremony under `OQ-019`, production deployments hold an empty `IssuerTrustRegistry()` and return `TRUST_ROOT_UNCONFIGURED`. Do **not** inject synthetic test keys into production containers.
2. **Revocation Sync:** Before offline shift deployment, refresh revoked credential IDs from PostgreSQL `vc_revocations` (`SqlAlchemyVcRevocationStore.list_revoked_ids()`). Any credential whose ID is revoked returns `REVOKED` even if its Ed25519 signature is mathematically valid.
3. **3-Month Letter of No Objection Cap:** Any `LETTER_OF_NO_OBJECTION` whose validity window exceeds 90 days fails closed with `EXCEEDS_MAX_VALIDITY_WINDOW`; direct the importer/NGO to submit a fresh exemption request via `https://eservices.gov.ss/`.
4. **Incident Escalation:** Any `INVALID_SIGNATURE` or `REVOKED` verdict at a border post must be escalated to SSRA Customs Compliance & SecOps with the WORM `audit_event_hash`.

---

## 2. Nimule E-Permit, MoFP Exemptions & Manual-Cash Roadblock Incidents (`OQ-023`, `OQ-024`)

1. **E-Permit Failures / Upstream Circuit Breaker Open:** `MockEBorderAndExemptionAdapter` (and future live adapters implementing `EBorderAndExemptionPort`) trip `UpstreamCircuitBreaker` after 3 consecutive failures, returning HTTP `503`. Do not waive E-Permit verification informally; fall back to offline `VERIFY_OFFLINE_VC` when an approved trust root is active, or escalate to Customs Supervisor.
2. **Prohibited Manual Cash Receipts:** Under Presidential Order No. 35/2025 and the March 2026 cash-free directive, `RECONCILE_BANK_RECEIPT` flags `MANUAL_CASH_PROHIBITED` receipts as `REJECTED_PROHIBITED_CASH`. Taxpayers on 2G/feature phones can dial USSD option `7` (`Report Cash/Roadblock`) -> `0` to receive the office-hours officer callback queue confirmation (`Mon-Fri 08:00-17:00 EAT`). Note: `/v1/ussd/session` is currently a stateless reference menu screen without a live callback intake/dispatch store (`OQ-010`/`OQ-024`); SSRA must wire an approved contact-centre intake system before relying on USSD callback queuing in production.
3. **State vs. National Double-Taxation Complaints:** Direct callers via USSD option `7` or public assistant human handoff to SSRA Compliance & State Liaison desk; never advise taxpayers to ignore lawful state notices or make unverified informal settlements.

---

## 3. Durable PostgreSQL 18 Outbox, Checkpoints & Alembic `0002` Operations (`OQ-015`)

1. **Schema Rollout:** Apply `services/api/alembic/versions/0002_durable_fde_state_and_outbox.py` after `0001_initial_core_entities.py` on PostgreSQL 18 via Docker Compose (`docker compose -f infra/compose/docker-compose.yml -f infra/compose/docker-compose.prod.yml`).
2. **Outbox Dead-Letter Triage:** Inspect `SqlAlchemyDurableOutboxStore.list_dead_lettered()` whenever NATS JetStream delivery exceeds `max_attempts`. Confirm broker health before re-queuing with original `idempotency_key` semantics.
3. **Auditor Separation of Duties:** Verify `execute_in_rls_transaction` runs with `allow_writes=False` for `staff_role="auditor"` so `SET LOCAL transaction_read_only = on;` and the SQLAlchemy `before_flush` guard block any mutation attempt with HTTP `403`.
4. **Verification Command:** Run `task lint && task test` to confirm `>= 98%` Python coverage, strict typing, `import-linter`, and frontend budget gates.
