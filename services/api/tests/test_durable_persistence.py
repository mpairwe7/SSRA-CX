"""Tests for Phase 3 durable SQLAlchemy 2.x persistence, outbox, checkpoints, VC revocations & RLS (OQ-015)."""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from ssra_api.database import Base
from ssra_api.durable_persistence import (
    SqlAlchemyDurableOutboxStore,
    SqlAlchemyRuntimeCheckpointStore,
    SqlAlchemyVcRevocationStore,
    execute_in_rls_transaction,
)
from ssra_api.outbox import OutboxCloudEvent
from ssra_api.repositories import PostgresRlsSessionContext
from ssra_core import McpErrorCode, SSRAError
from ssra_security import (
    IssuerTrustRegistry,
    VcCredentialType,
    VcVerificationStatus,
    generate_ed25519_issuer_keypair,
    issue_verifiable_credential,
    verify_verifiable_credential,
)


class _RecordingPublisher:
    def __init__(self, *, fail_times: int = 0) -> None:
        self.fail_times = fail_times
        self.attempts = 0
        self.published: list[OutboxCloudEvent] = []

    def publish(self, event: OutboxCloudEvent) -> None:
        self.attempts += 1
        if self.attempts <= self.fail_times:
            raise RuntimeError("NATS JetStream temporarily unreachable")
        self.published.append(event)


def test_durable_outbox_redacts_pii_deduplicates_publishes_and_dead_letters(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "ssra_outbox.sqlite3"
    engine = create_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(engine)
    store = SqlAlchemyDurableOutboxStore(engine)

    # 1. Stage with PII redaction + idempotency deduplication
    ev1 = store.stage_domain_event(
        context_name="cases",
        event_type="ssra.case.created.v1",
        subject="case_01",
        data={"note": "Call +211912345678 for TIN 1002001234"},
        idempotency_key="idem-case-01",
    )
    ev1_dup = store.stage_domain_event(
        context_name="cases",
        event_type="ssra.case.created.v1",
        subject="case_01",
        data={"note": "Different body ignored on duplicate key"},
        idempotency_key="idem-case-01",
    )
    assert ev1_dup.id == ev1.id
    assert "+211912345678" not in ev1.data["note"]
    assert "1002001234" not in ev1.data["note"]
    assert len(store.list_pending()) == 1

    # 2. Fail closed without broker publisher (503)
    with pytest.raises(SSRAError) as exc_no_pub:
        store.flush_to_broker(publisher=None)
    assert exc_no_pub.value.status_code == 503
    assert exc_no_pub.value.code == McpErrorCode.UPSTREAM_UNAVAILABLE

    # 3. Transient failure followed by successful publish across restarts
    flaky = _RecordingPublisher(fail_times=1)
    pub_1, dlq_1 = store.flush_to_broker(publisher=flaky, max_attempts=2)
    assert (pub_1, dlq_1) == (0, 0)
    assert len(store.list_pending()) == 1

    # Reopen engine to verify durability on disk before flushing
    engine.dispose()
    engine2 = create_engine(f"sqlite:///{db_file}")
    store2 = SqlAlchemyDurableOutboxStore(engine2)
    pub_2, dlq_2 = store2.flush_to_broker(publisher=flaky, max_attempts=2)
    assert (pub_2, dlq_2) == (1, 0)
    assert len(flaky.published) == 1
    assert len(store2.list_pending()) == 0

    # 4. Persistent failure transitions event to dead-letter queue after max_attempts
    store2.stage_domain_event(
        context_name="notifications",
        event_type="ssra.notification.queued.v1",
        subject="notif_99",
        data={"channel": "sms"},
        idempotency_key="idem-dlq-99",
    )
    always_fail = _RecordingPublisher(fail_times=99)
    p_a, d_a = store2.flush_to_broker(publisher=always_fail, max_attempts=2)
    assert (p_a, d_a) == (0, 0)
    p_b, d_b = store2.flush_to_broker(publisher=always_fail, max_attempts=2)
    assert (p_b, d_b) == (0, 1)
    assert len(store2.list_dead_lettered()) == 1
    assert len(store2.list_pending()) == 0
    engine2.dispose()


def test_durable_runtime_checkpoints_recover_across_restart_and_reject_non_primitives(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "ssra_checkpoints.sqlite3"
    engine1 = create_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(engine1)
    cp1 = SqlAlchemyRuntimeCheckpointStore(engine1)

    cp1.save_checkpoint(
        thread_id="thr_juba_001",
        subject_refs=("sub_taxpayer_amina_01",),
        checkpoint_state={
            "prior_intent": "guided_tcc",
            "turn_count": 3,
            "flags": ["t0_verified", True, None],
        },
    )
    # Upsert updates existing thread cleanly
    cp1.save_checkpoint(
        thread_id="thr_juba_001",
        subject_refs=("sub_taxpayer_amina_01",),
        checkpoint_state={"prior_intent": "get_tcc_status", "turn_count": 4},
    )

    # Non-primitive object in checkpoint state is rejected (400 VALIDATION_FAILED)
    bad_payload: dict[str, Any] = {"obj": object()}
    with pytest.raises(SSRAError) as exc_bad:
        cp1.save_checkpoint(
            thread_id="thr_bad",
            subject_refs=(),
            checkpoint_state=bad_payload,
        )
    assert exc_bad.value.status_code == 400
    engine1.dispose()

    # Reopen from disk in a fresh store instance (simulates container/replica restart)
    engine2 = create_engine(f"sqlite:///{db_file}")
    cp2 = SqlAlchemyRuntimeCheckpointStore(engine2)
    loaded = cp2.load_checkpoint("thr_juba_001")
    assert loaded is not None
    subjects, state = loaded
    assert subjects == ("sub_taxpayer_amina_01",)
    assert state["prior_intent"] == "get_tcc_status"
    assert state["turn_count"] == 4
    assert cp2.load_checkpoint("thr_nonexistent") is None
    engine2.dispose()


def test_durable_vc_revocation_registry_integrates_with_offline_vc_verifier(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "ssra_vc_rev.sqlite3"
    engine = create_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(engine)
    rev_store = SqlAlchemyVcRevocationStore(engine)

    kp = generate_ed25519_issuer_keypair(
        issuer="did:web:reference.ssra.local",
        key_id="did:web:reference.ssra.local#k-rev",
    )
    now = datetime(2026, 12, 18, 12, 0, tzinfo=UTC)
    vc = issue_verifiable_credential(
        credential_id="urn:ssra:vc:rev-check-01",
        credential_type=VcCredentialType.TCC,
        issuer=kp.issuer,
        key_id=kp.key_id,
        private_key_bytes=kp.private_key_bytes,
        valid_from=now - timedelta(days=1),
        valid_until=now + timedelta(days=30),
        credential_subject={"tin_masked": "••••••1234", "tcc_status": "VALID"},
    )

    # Idempotent durable revocation
    rev_store.revoke_credential(
        credential_id="urn:ssra:vc:rev-check-01",
        issuer=kp.issuer,
        reason="Taxpayer arrears detected during e-Audit",
        revoked_by="secops_01",
    )
    rev_store.revoke_credential(
        credential_id="urn:ssra:vc:rev-check-01",
        issuer=kp.issuer,
        reason="Duplicate revoke call ignored",
        revoked_by="secops_01",
    )

    revoked_ids = rev_store.list_revoked_ids()
    assert "urn:ssra:vc:rev-check-01" in revoked_ids
    reg = IssuerTrustRegistry.from_public_keys(
        {(kp.issuer, kp.key_id): kp.public_key_bytes},
        revoked_ids=revoked_ids,
        is_reference_trust_root=True,
    )
    res = verify_verifiable_credential(vc, trust_registry=reg, now=now)
    assert res.valid is False
    assert res.status == VcVerificationStatus.REVOKED
    engine.dispose()


def test_rls_transaction_scope_blocks_auditor_writes_and_validates_migration_0002(
    tmp_path: Path,
) -> None:
    db_file = tmp_path / "ssra_rls.sqlite3"
    engine = create_engine(f"sqlite:///{db_file}")
    Base.metadata.create_all(engine)

    # Staff agent can execute scoped transaction
    agent_ctx = PostgresRlsSessionContext(
        staff_id="staff_juba_01", office_code="JUBA_HQ", staff_role="agent"
    )

    def _read_office(sess: Session) -> str:
        ctx_val = sess.info["ssra_rls_context"]
        assert isinstance(ctx_val, PostgresRlsSessionContext)
        return ctx_val.office_code

    def _read_role(sess: Session) -> str:
        ctx_val = sess.info["ssra_rls_context"]
        assert isinstance(ctx_val, PostgresRlsSessionContext)
        return ctx_val.staff_role

    def _never(_sess: Session) -> str:
        return "never"

    res_agent = execute_in_rls_transaction(engine, agent_ctx, _read_office)
    assert res_agent == "JUBA_HQ"

    # Auditor read-only succeeds when allow_writes=False
    auditor_ctx = PostgresRlsSessionContext(
        staff_id="auditor_01", office_code="JUBA_HQ", staff_role="auditor"
    )
    res_aud = execute_in_rls_transaction(engine, auditor_ctx, _read_role, allow_writes=False)
    assert res_aud == "auditor"

    # Auditor attempting write transaction is blocked (403 NOT_AUTHORIZED)
    with pytest.raises(SSRAError) as exc_aud:
        execute_in_rls_transaction(engine, auditor_ctx, _never, allow_writes=True)
    assert exc_aud.value.status_code == 403

    # Auditor attempting ORM mutation inside read-only session is blocked by before_flush guard
    from ssra_api.database import VcRevocationORM

    def _illegal_auditor_insert(sess: Session) -> None:
        sess.add(
            VcRevocationORM(
                credential_id="urn:ssra:vc:illegal",
                issuer="did:web:ssra.gov.ss",
                reason="attempt",
                revoked_by="auditor_01",
                revoked_at=datetime.now(UTC),
            )
        )
        sess.flush()

    with pytest.raises(SSRAError) as exc_flush:
        execute_in_rls_transaction(
            engine,
            auditor_ctx,
            _illegal_auditor_insert,
            allow_writes=False,
        )
    assert exc_flush.value.status_code == 403
    engine.dispose()

    from ssra_api.durable_persistence import apply_rls_statements_to_session

    executed_sql: list[str] = []

    class _FakePgSession:
        def execute(self, statement: Any) -> None:
            executed_sql.append(str(statement))

    apply_rls_statements_to_session(_FakePgSession(), auditor_ctx.to_set_local_sql())
    assert any("transaction_read_only = on" in s for s in executed_sql)
    assert any("statement_timeout = '5000ms'" in s for s in executed_sql)

    # Verify Alembic 0002 migration chains cleanly from 0001 and declares expected durable tables
    mig_path = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "0002_durable_fde_state_and_outbox.py"
    )
    spec = importlib.util.spec_from_file_location("mig_0002", mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.revision == "0002_durable_fde_state_and_outbox"
    assert mod.down_revision == "0001_initial_core_entities"
    joined_sql = "\n".join(mod.UPGRADE_SQL)
    assert "runtime_checkpoints" in joined_sql
    assert "vc_revocations" in joined_sql
    assert "idempotency_key" in joined_sql
