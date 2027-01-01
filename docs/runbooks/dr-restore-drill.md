# SSRA Assist — Quarterly Disaster Recovery (DR) & PITR Restore Drill Runbook (`docs/runbooks/dr-restore-drill.md`)

**Status:** v2.0 (Docker Compose 2026 Standardization)  
**Date:** 2026-10-17  
**Targets (Section 13):** RPO ≤ 5 minutes | RTO ≤ 1 hour  
**References:** [`docs/00-master-prompt.md`](../00-master-prompt.md) Sections 13, 15, 16

---

## 1. Automated DR Restore Drill Verification

Run the automated DR restore and WORM audit-chain verification drill at any time via:

```bash
SSRA_RUNTIME_MODE=reference uv run python tools/run_dr_restore_drill.py
```

---

## 2. Production NCA Quarterly Docker Compose Restore Procedure

1. **Pre-Restore Secrets, PKI, Firewall & OpenTofu Prerequisites (`PT-06`, `PT-09`):**
   - Start OpenBao Agent (`infra/openbao/openbao-agent.hcl`) via SPIFFE JWT auth to render the file secrets under `/run/ssra-secrets` (`postgres_password`, `keycloak_admin_password`, `openbao_transit_key`, `openbao_token`, `valkey_password`, `valkey_acl`, and the start-up secrets of the runtime services: `gateway_internal_token`, `confirm_hmac_secret`, `flag_hmac_secret`, `token_exchange_secret`, `channel_webhook_secret`, `metrics_token`, `oidc_signing_private_key_pem`, all read from `secret/data/ssra/prod/runtime`) and short-lived 24 h TLS 1.3 leaf certs + keys under `${SSRA_PKI_DIR:-/run/ssra-pki}/{postgres,wal-archiver,valkey,nats,api,agent-runtime,agentgateway,keycloak,otel-collector,loki,tempo,prometheus,switches}`. Make the folder for the secrets first, and see [who may read the files](./configuration.md#who-may-read-the-files).
   - Put the certificate of the entrance and its key into the folder of `SSRA_EDGE_TLS_DIR` ([how](./configuration.md#let-visitors-in)). OpenBao does not make them, and nginx does not start without them.
   - Each start-up secret needs at least 32 characters. When one is missing or too short, `agentgateway` and `agent-runtime` refuse to start and name it in the log ([full list](./reference-mode-readiness.md#start-up-secrets)).
   - Confirm `api` and `agent-runtime` use `https://otel-collector:4318` with their mounted `OTEL_EXPORTER_OTLP_*` CA/client identity files. Collector receiver/exporter and Tempo receiver TLS blocks reload certificates hourly; verify both renewed files and collector ingestion after restore.
   - Start the TLS collector, Loki, and Tempo with the `prod` or `dr` profile; their production overlay keeps all three active without separately enabling the reference `observability` profile.
   - Validate and load the host micro-segmentation policy (`nft -c -f infra/edge/nftables-sovereign.conf && nft -f infra/edge/nftables-sovereign.conf`) matching the pinned Compose bridge interfaces (`br-edge`, `br-auth`, `br-app`, `br-ai`, `br-data`, `br-ops`).
   - Supply an HSM/OpenBao-managed `TF_VAR_state_encryption_passphrase` (minimum 32 characters) before running OpenTofu 1.8+ `plan`/`apply` against `infra/tofu/main.tf` (AES-GCM `state` & `plan` encryption enforced).
   - Ensure `valkey_data` mounts at `/var/lib/valkey` (matching `--dir /var/lib/valkey --appendonly yes` in `docker-compose.prod.yml`) and isolated `frontend_revocation_state` / `console_revocation_state` volumes mount at `/var/run/ssra-revocations` (pre-created `10001:10001` `0700` in the BFF Dockerfiles) so replay and logout revocation state survive container restarts.
   - Back up the audit log volumes with the database: `agent_runtime_audit_log` and `agentgateway_audit_log` (GPU stack: `ssra_agent_runtime_audit_log`). Each holds its own hash chain in `/var/lib/ssra-audit` (`SSRA_AUDIT_LOG_PATH`). At each backup, note the number of events and the Merkle root of each file (command in step 4).
   - Run `task stack:drill` on the standby host. It shows with synthetic data that the data services start there ([ADR-054](../adr/0054-production-data-services-that-start.md)). It does not restore anything.
2. **Provision Secondary NCA Host & Verify Signed Container Images (`infra/compose/docker-compose.prod.yml`):**
   - Verify Cosign image digests and the CycloneDX 1.6 Software + AI/ML-BOM (`infra/observability/cyclonedx-sbom.json`), then start the standby Docker Compose stack on the secondary NCA host:
     ```bash
     docker compose -f infra/compose/docker-compose.yml -f infra/compose/docker-compose.prod.yml --profile dr up -d --wait
     ```
3. **PostgreSQL 18 Point-in-Time Recovery (`postgres` + `postgres-wal-archiver`):**
   - Restore the latest base backup and replay WAL segments from `s3://ssra-nca-backups/postgres18-wal` up to `recovery_target_time` inside the `postgres` Docker Compose service (`RPO <= 5 min`, `RTO <= 1 h`).
4. **Verify Hash-Chained Audit & Knowledge Snapshot Integrity:**
   - Restore each audit log volume before its service starts, or stop the service first. Keep the owner and mode of the file. Never merge two files.
   - Verify each restored file. Loading it checks the hash chain and each stored payload, and a broken file raises `AuditChainIntegrityError`. A missing file loads as an empty log, so the command checks first that the file exists:
     ```bash
     uv run python -c 'import sys; from pathlib import Path; from ssra_security import HashChainedAuditLedger; p = Path(sys.argv[1]); assert p.is_file(), "no file"; ledger = HashChainedAuditLedger(p); print(len(ledger.events), ledger.compute_merkle_root())' /path/to/restored/audit.jsonl
     ```
   - Compare the number of events and the Merkle root with the values from the backup.
   - Admin and knowledge-release API routes currently return `403 NOT_AUTHORIZED`; they do not verify restored operational state. Use SSRA-approved database/backup integrity procedures and authenticated audit tooling for these checks.
   - Run `task eval` on the reference build to verify software behavior. Do not switch DNS/edge traffic based on a reference-mode test; production API/runtime remain unavailable until approved providers, staff authorization, and durable state are implemented.
