"""PostgreSQL 18 durable outbox retry/DLQ, runtime checkpoints, and W3C VC 2.0 revocation registry (ADR-037 / OQ-015 / OQ-019).

Revision ID: 0002_durable_fde_state_and_outbox
Revises: 0001_initial_core_entities
Create Date: 2026-12-18
"""

from __future__ import annotations

revision: str = "0002_durable_fde_state_and_outbox"
down_revision: str | None = "0001_initial_core_entities"
branch_labels: tuple[str, ...] | None = None
depends_on: tuple[str, ...] | None = None

UPGRADE_SQL: tuple[str, ...] = (
    # 1. Extend outbox_events with idempotency, retry & dead-letter telemetry
    """
    ALTER TABLE outbox_events
        ADD COLUMN IF NOT EXISTS idempotency_key VARCHAR(128) UNIQUE,
        ADD COLUMN IF NOT EXISTS attempt_count SMALLINT NOT NULL DEFAULT 0,
        ADD COLUMN IF NOT EXISTS last_error VARCHAR(512),
        ADD COLUMN IF NOT EXISTS published_at TIMESTAMPTZ,
        ADD COLUMN IF NOT EXISTS dead_lettered_at TIMESTAMPTZ;
    """,
    # 2. Durable restart-safe conversation checkpoints (primitives-only JSONB)
    """
    CREATE TABLE IF NOT EXISTS runtime_checkpoints (
        thread_id VARCHAR(128) PRIMARY KEY,
        subject_refs JSONB NOT NULL DEFAULT '[]'::jsonb,
        checkpoint_state JSONB NOT NULL DEFAULT '{}'::jsonb,
        updated_at TIMESTAMPTZ NOT NULL DEFAULT (NOW() AT TIME ZONE 'UTC')
    );
    """,
    # 3. Durable W3C Verifiable Credentials 2.0 revocation registry
    """
    CREATE TABLE IF NOT EXISTS vc_revocations (
        credential_id VARCHAR(256) PRIMARY KEY,
        issuer VARCHAR(256) NOT NULL,
        reason VARCHAR(512) NOT NULL,
        revoked_by VARCHAR(128) NOT NULL,
        revoked_at TIMESTAMPTZ NOT NULL DEFAULT (NOW() AT TIME ZONE 'UTC')
    );
    CREATE INDEX IF NOT EXISTS idx_vc_revocations_issuer ON vc_revocations (issuer);
    """,
    # 4. Enforce read-only Auditor SoD on new FDE tables
    "REVOKE INSERT, UPDATE, DELETE ON runtime_checkpoints, vc_revocations, outbox_events FROM ssra_auditor;",
    "GRANT SELECT ON runtime_checkpoints, vc_revocations, outbox_events TO ssra_auditor;",
)

DOWNGRADE_SQL: tuple[str, ...] = (
    "DROP TABLE IF EXISTS vc_revocations;",
    "DROP TABLE IF EXISTS runtime_checkpoints;",
    """
    ALTER TABLE outbox_events
        DROP COLUMN IF EXISTS dead_lettered_at,
        DROP COLUMN IF EXISTS published_at,
        DROP COLUMN IF EXISTS last_error,
        DROP COLUMN IF EXISTS attempt_count,
        DROP COLUMN IF EXISTS idempotency_key;
    """,
)
