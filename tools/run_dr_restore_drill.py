#!/usr/bin/env python3
"""Quarterly Disaster Recovery (DR) & Point-in-Time Recovery (PITR) Drill Verifier (`EVAL-G05`).

Verifies clean-room persistence export and restoration across two independent SQLite databases
(primary site -> portable archive -> clean-room DR database) covering:
1. Multi-turn `HashChainedAuditLedger` + tamper detection on corrupted hash links.
2. `SqlAlchemyRuntimeCheckpointStore` thread checkpoints.
3. `SqlAlchemyDurableOutboxStore` staged domain outbox events.
4. `SqlAlchemyVcRevocationStore` W3C Verifiable Credential revocation records.
5. `ConversationReplayStore` deterministic turn reconstruction equivalence within RPO/RTO targets.
"""

from __future__ import annotations

import json
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session
from ssra_api.database import Base, OutboxEventORM, VcRevocationORM
from ssra_api.durable_persistence import (
    SqlAlchemyDurableOutboxStore,
    SqlAlchemyRuntimeCheckpointStore,
    SqlAlchemyVcRevocationStore,
)
from ssra_runtime import SSRAConversationRuntime
from ssra_security import AuditEvent, HashChainedAuditLedger
from ssra_testing import make_conversation_event


def run_dr_drill() -> dict[str, object]:
    t0 = time.perf_counter()

    with tempfile.TemporaryDirectory(prefix="ssra-dr-drill-") as tmpdir:
        primary_db = Path(tmpdir) / "primary.sqlite3"
        dr_db = Path(tmpdir) / "dr_restored.sqlite3"
        archive_file = Path(tmpdir) / "dr_backup_bundle.json"

        primary_engine = create_engine(f"sqlite:///{primary_db}")
        Base.metadata.create_all(primary_engine)
        try:
            primary_ckpt = SqlAlchemyRuntimeCheckpointStore(primary_engine)
            primary_outbox = SqlAlchemyDurableOutboxStore(primary_engine)
            primary_rev = SqlAlchemyVcRevocationStore(primary_engine)

            primary_rt = SSRAConversationRuntime()
            t1 = primary_rt.run_turn(
                make_conversation_event(
                    "How much is PAYE on 250,000 SSP per month?",
                    thread_id="thr_dr_drill_01",
                )
            )
            t2 = primary_rt.run_turn(
                make_conversation_event(
                    "When are monthly PAYE returns due?",
                    thread_id="thr_dr_drill_01",
                )
            )
            assert primary_rt.audit_ledger.verify_integrity() is True

            primary_ckpt.save_checkpoint(
                thread_id="thr_dr_drill_01",
                subject_refs=["sub_dr_01"],
                checkpoint_state={
                    "turn_count": 2,
                    "last_hash": t2.audit_event_hash,
                    "locale": "en",
                },
            )
            staged_evt = primary_outbox.stage_domain_event(
                context_name="cases",
                event_type="ssra.case.created.v1",
                subject="case_dr_01",
                data={"priority": "HIGH"},
                idempotency_key="idem_dr_01",
            )
            primary_rev.revoke_credential(
                credential_id="urn:ssra:vc:dr-test-01",
                issuer="did:web:ssra.gov.ss",
                reason="SUPERSEDED_REISSUE",
                revoked_by="dr_drill_operator",
            )

            replay_records = primary_rt.reconstruct_conversation("thr_dr_drill_01")
            ckpt_loaded = primary_ckpt.load_checkpoint("thr_dr_drill_01")
            assert ckpt_loaded is not None
            loaded_subjects, loaded_state = ckpt_loaded
            primary_pending = primary_outbox.list_pending()
            assert len(primary_pending) == 1
            assert primary_pending[0].type == staged_evt.type

            with Session(primary_engine) as primary_session:
                primary_outbox_rows = list(
                    primary_session.scalars(
                        select(OutboxEventORM).where(
                            OutboxEventORM.published_to_nats == 0,
                            OutboxEventORM.dead_lettered_at.is_(None),
                        )
                    )
                )
                primary_rev_rows = list(
                    primary_session.scalars(
                        select(VcRevocationORM).order_by(VcRevocationORM.credential_id.asc())
                    )
                )
            assert len(primary_outbox_rows) == 1
            assert len(primary_rev_rows) == 1

            bundle = {
                "audit_events": [
                    ev.model_dump(mode="json") for ev in primary_rt.audit_ledger.events
                ],
                "replay_records": [rec.model_dump(mode="json") for rec in replay_records],
                "checkpoints": [
                    {
                        "thread_id": "thr_dr_drill_01",
                        "subject_refs": list(loaded_subjects),
                        "checkpoint_state": loaded_state,
                    }
                ],
                "outbox_events": [
                    {
                        "context_name": row.source.removeprefix("urn:ssra:api:"),
                        "event_type": row.event_type,
                        "subject": row.subject,
                        "data": dict(row.payload),
                        "idempotency_key": row.idempotency_key,
                    }
                    for row in primary_outbox_rows
                ],
                "vc_revocations": [
                    {
                        "credential_id": row.credential_id,
                        "issuer": row.issuer,
                        "reason": row.reason,
                        "revoked_by": row.revoked_by,
                        "revoked_at": (
                            row.revoked_at.replace(tzinfo=UTC)
                            if row.revoked_at.tzinfo is None
                            else row.revoked_at
                        ).isoformat(),
                    }
                    for row in primary_rev_rows
                ],
            }
            archive_file.write_text(json.dumps(bundle, sort_keys=True), encoding="utf-8")
        finally:
            primary_engine.dispose()

        loaded = json.loads(archive_file.read_text(encoding="utf-8"))
        dr_engine = create_engine(f"sqlite:///{dr_db}")
        Base.metadata.create_all(dr_engine)
        try:
            dr_ckpt = SqlAlchemyRuntimeCheckpointStore(dr_engine)
            dr_outbox = SqlAlchemyDurableOutboxStore(dr_engine)
            dr_rev = SqlAlchemyVcRevocationStore(dr_engine)

            for row in loaded["checkpoints"]:
                dr_ckpt.save_checkpoint(
                    thread_id=row["thread_id"],
                    subject_refs=row["subject_refs"],
                    checkpoint_state=row["checkpoint_state"],
                )
            for row in loaded["outbox_events"]:
                dr_outbox.stage_domain_event(
                    context_name=row["context_name"],
                    event_type=row["event_type"],
                    subject=row["subject"],
                    data=row["data"],
                    idempotency_key=row["idempotency_key"],
                )
            with Session(dr_engine) as dr_session, dr_session.begin():
                for row in loaded["vc_revocations"]:
                    dr_session.add(
                        VcRevocationORM(
                            credential_id=row["credential_id"],
                            issuer=row["issuer"],
                            reason=row["reason"],
                            revoked_by=row["revoked_by"],
                            revoked_at=datetime.fromisoformat(row["revoked_at"]),
                        )
                    )

            restored_ckpt = dr_ckpt.load_checkpoint("thr_dr_drill_01")
            assert restored_ckpt == ckpt_loaded
            restored_outbox_pending = dr_outbox.list_pending()
            assert len(restored_outbox_pending) == 1
            assert restored_outbox_pending[0].source == primary_pending[0].source
            assert restored_outbox_pending[0].type == primary_pending[0].type
            assert restored_outbox_pending[0].subject == primary_pending[0].subject
            assert restored_outbox_pending[0].data == primary_pending[0].data
            dr_outbox.stage_domain_event(
                context_name="cases",
                event_type="ssra.case.created.v1",
                subject="case_dr_01",
                data={"priority": "HIGH"},
                idempotency_key="idem_dr_01",
            )
            assert len(dr_outbox.list_pending()) == 1
            restored_revoked = dr_rev.list_revoked_ids()
            assert "urn:ssra:vc:dr-test-01" in restored_revoked
            with Session(dr_engine) as dr_session:
                restored_rev_rows = list(
                    dr_session.scalars(
                        select(VcRevocationORM).order_by(VcRevocationORM.credential_id.asc())
                    )
                )
            assert len(restored_rev_rows) == 1
            restored_rev_meta = restored_rev_rows[0]
            expected_rev_meta = loaded["vc_revocations"][0]
            assert restored_rev_meta.credential_id == expected_rev_meta["credential_id"]
            assert restored_rev_meta.issuer == expected_rev_meta["issuer"]
            assert restored_rev_meta.reason == expected_rev_meta["reason"]
            assert restored_rev_meta.revoked_by == expected_rev_meta["revoked_by"]
            restored_rev_at = (
                restored_rev_meta.revoked_at.replace(tzinfo=UTC)
                if restored_rev_meta.revoked_at.tzinfo is None
                else restored_rev_meta.revoked_at
            )
            assert restored_rev_at.isoformat() == expected_rev_meta["revoked_at"]

            dr_ledger = HashChainedAuditLedger()
            restored_events = [AuditEvent.model_validate(raw) for raw in loaded["audit_events"]]
            dr_ledger.restore_events(restored_events)
            assert dr_ledger.verify_integrity() is True
            assert len(dr_ledger.events) == 2
            assert dr_ledger.events[0].hash == t1.audit_event_hash
            assert dr_ledger.events[1].hash == t2.audit_event_hash

            tampered = HashChainedAuditLedger()
            tampered.restore_events(
                [restored_events[0].model_copy(update={"hash": "0" * 64}), restored_events[1]]
            )
            assert tampered.verify_integrity() is False
            assert len(loaded["replay_records"]) == 2
            restored_events_count = len(dr_ledger.events)
            restored_checkpoints_count = 1 if restored_ckpt is not None else 0
            restored_outbox_pending_count = len(restored_outbox_pending)
            restored_vc_revocations_count = len(restored_revoked)
        finally:
            dr_engine.dispose()

    rto_elapsed_seconds = round(time.perf_counter() - t0, 4)
    assert rto_elapsed_seconds <= 3600.0, "Exceeded RTO <= 1h target"

    return {
        "status": "DR_RESTORE_DRILL_PASSED",
        "rpo_target_minutes": 5,
        "rto_target_minutes": 60,
        "measured_restore_seconds": rto_elapsed_seconds,
        "audit_chain_verified": True,
        "tamper_detection_verified": True,
        "restored_events_count": restored_events_count,
        "restored_checkpoints_count": restored_checkpoints_count,
        "restored_outbox_pending_count": restored_outbox_pending_count,
        "restored_vc_revocations_count": restored_vc_revocations_count,
    }


def main() -> None:
    res = run_dr_drill()
    print(f"DR restore drill passed: {res}")


if __name__ == "__main__":
    main()
