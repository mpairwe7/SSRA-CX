"""Durable SQLAlchemy 2.x transactional outbox, runtime checkpoints, VC revocations & RLS scope (ADR-037 / OQ-015).

Works against PostgreSQL 18 in NCA deployments and on-disk SQLite in integration tests while
keeping `SSRA_RUNTIME_MODE=production` fail-closed until SSRA activates approved live providers.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from datetime import UTC
from typing import Any, Protocol

from sqlalchemy import Engine, event, select, text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm import Session, sessionmaker
from ssra_core import McpErrorCode, SSRAError, new_id, utc_now

from ssra_api.database import OutboxEventORM, RuntimeCheckpointORM, VcRevocationORM
from ssra_api.outbox import OutboxCloudEvent, redact_outbox_data
from ssra_api.repositories import PostgresRlsSessionContext


class OutboxBrokerPublisher(Protocol):
    def publish(self, event: OutboxCloudEvent) -> None: ...


def _is_primitive_json(value: Any) -> bool:
    if value is None or isinstance(value, (bool, int, float, str)):
        return True
    if isinstance(value, list):
        return all(_is_primitive_json(item) for item in value)
    if isinstance(value, dict):
        return all(isinstance(k, str) and _is_primitive_json(v) for k, v in value.items())
    return False


def _orm_to_cloud_event(row: OutboxEventORM) -> OutboxCloudEvent:
    created = row.created_at
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    return OutboxCloudEvent(
        id=row.id,
        source=row.source,
        type=row.event_type,
        subject=row.subject,
        time=created,
        data=dict(row.payload),
        published_to_nats=bool(row.published_to_nats),
    )


class SqlAlchemyDurableOutboxStore:
    """Transactional CloudEvents 1.0 outbox backed by SQLAlchemy 2.x with idempotency & DLQ."""

    def __init__(self, engine: Engine) -> None:
        self._session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    def stage_domain_event(
        self,
        *,
        context_name: str,
        event_type: str,
        subject: str,
        data: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> OutboxCloudEvent:
        """Persist a PII-redacted CloudEvents 1.0 outbox row transactionally, deduplicating on idempotency_key."""
        redacted = redact_outbox_data(data)
        try:
            with self._session_factory() as session, session.begin():
                if idempotency_key is not None:
                    existing = session.scalar(
                        select(OutboxEventORM).where(
                            OutboxEventORM.idempotency_key == idempotency_key
                        )
                    )
                    if existing is not None:
                        return _orm_to_cloud_event(existing)
                row = OutboxEventORM(
                    id=new_id("outbox"),
                    source=f"urn:ssra:api:{context_name}",
                    event_type=event_type,
                    subject=subject,
                    idempotency_key=idempotency_key,
                    payload=redacted,
                    published_to_nats=0,
                    attempt_count=0,
                    created_at=utc_now(),
                )
                session.add(row)
                session.flush()
                return _orm_to_cloud_event(row)
        except IntegrityError:
            if idempotency_key is None:
                raise
            with self._session_factory() as session:
                concurrent = session.scalar(
                    select(OutboxEventORM).where(OutboxEventORM.idempotency_key == idempotency_key)
                )
                if concurrent is None:
                    raise
                return _orm_to_cloud_event(concurrent)

    def flush_to_broker(
        self,
        *,
        publisher: OutboxBrokerPublisher | None,
        batch_size: int = 100,
        max_attempts: int = 3,
    ) -> tuple[int, int]:
        """Publish pending outbox rows via `publisher`, failing closed (`503`) if no publisher is configured."""
        if publisher is None:
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                "NATS JetStream publisher is not configured; pending outbox rows remain safely persisted.",
                status_code=503,
            )
        published_count = 0
        dead_lettered_count = 0
        with self._session_factory() as session, session.begin():
            stmt = (
                select(OutboxEventORM)
                .where(
                    OutboxEventORM.published_to_nats == 0,
                    OutboxEventORM.dead_lettered_at.is_(None),
                )
                .order_by(OutboxEventORM.created_at.asc())
                .limit(batch_size)
            )
            if session.bind is not None and session.bind.dialect.name == "postgresql":
                stmt = stmt.with_for_update(skip_locked=True)
            rows = list(session.scalars(stmt))
            for row in rows:
                evt = _orm_to_cloud_event(row)
                try:
                    publisher.publish(evt)
                except Exception as exc:
                    row.attempt_count += 1
                    row.last_error = str(exc)[:512]
                    if row.attempt_count >= max_attempts:
                        row.dead_lettered_at = utc_now()
                        dead_lettered_count += 1
                else:
                    row.published_to_nats = 1
                    row.published_at = utc_now()
                    row.last_error = None
                    published_count += 1
        return published_count, dead_lettered_count

    def list_pending(self) -> tuple[OutboxCloudEvent, ...]:
        """Return currently unpublished, non-dead-lettered outbox events."""
        with self._session_factory() as session:
            rows = list(
                session.scalars(
                    select(OutboxEventORM).where(
                        OutboxEventORM.published_to_nats == 0,
                        OutboxEventORM.dead_lettered_at.is_(None),
                    )
                )
            )
            return tuple(_orm_to_cloud_event(r) for r in rows)

    def list_dead_lettered(self) -> tuple[OutboxCloudEvent, ...]:
        """Return dead-lettered outbox events requiring operator intervention."""
        with self._session_factory() as session:
            rows = list(
                session.scalars(
                    select(OutboxEventORM).where(OutboxEventORM.dead_lettered_at.is_not(None))
                )
            )
            return tuple(_orm_to_cloud_event(r) for r in rows)


class SqlAlchemyRuntimeCheckpointStore:
    """Restart-safe durable thread checkpoint & subject-binding store (primitives-only JSON)."""

    def __init__(self, engine: Engine) -> None:
        self._session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    def save_checkpoint(
        self,
        *,
        thread_id: str,
        subject_refs: Iterable[str],
        checkpoint_state: dict[str, Any],
    ) -> None:
        """Persist validated primitive-only checkpoint state and bound subjects for `thread_id`."""
        if not _is_primitive_json(checkpoint_state):
            raise SSRAError(
                McpErrorCode.VALIDATION_FAILED,
                "Checkpoint state must contain JSON-serializable primitives only.",
                status_code=400,
            )
        subjects = sorted({str(s) for s in subject_refs if str(s).strip()})
        with self._session_factory() as session, session.begin():
            existing = session.get(RuntimeCheckpointORM, thread_id)
            now = utc_now()
            if existing is None:
                session.add(
                    RuntimeCheckpointORM(
                        thread_id=thread_id,
                        subject_refs=subjects,
                        checkpoint_state=dict(checkpoint_state),
                        updated_at=now,
                    )
                )
            else:
                existing.subject_refs = subjects
                existing.checkpoint_state = dict(checkpoint_state)
                existing.updated_at = now

    def load_checkpoint(self, thread_id: str) -> tuple[tuple[str, ...], dict[str, Any]] | None:
        """Recover persisted bound subjects and checkpoint state for `thread_id`, or `None`."""
        with self._session_factory() as session:
            row = session.get(RuntimeCheckpointORM, thread_id)
            if row is None:
                return None
            return tuple(row.subject_refs), dict(row.checkpoint_state)


class SqlAlchemyVcRevocationStore:
    """Durable store of revoked W3C Verifiable Credentials 2.0 IDs feeding offline trust registries."""

    def __init__(self, engine: Engine) -> None:
        self._session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    def revoke_credential(
        self,
        *,
        credential_id: str,
        issuer: str,
        reason: str,
        revoked_by: str,
    ) -> None:
        """Idempotently record a revoked credential ID (safe under concurrent duplicate calls)."""
        try:
            with self._session_factory() as session, session.begin():
                if session.get(VcRevocationORM, credential_id) is not None:
                    return
                session.add(
                    VcRevocationORM(
                        credential_id=credential_id,
                        issuer=issuer,
                        reason=reason,
                        revoked_by=revoked_by,
                        revoked_at=utc_now(),
                    )
                )
                session.flush()
        except IntegrityError:
            with self._session_factory() as session:
                if session.get(VcRevocationORM, credential_id) is None:
                    raise

    def list_revoked_ids(self) -> frozenset[str]:
        """Return all persisted revoked credential IDs for offline `IssuerTrustRegistry` snapshots."""
        with self._session_factory() as session:
            rows = list(session.scalars(select(VcRevocationORM.credential_id)))
            return frozenset(rows)


class _SqlExecutor(Protocol):
    def execute(self, statement: Any) -> Any: ...


def apply_rls_statements_to_session(session: _SqlExecutor, rls_sql: tuple[str, ...]) -> None:
    """Execute validated PostgreSQL `SET LOCAL` RLS statements inside an active transaction."""
    for stmt in rls_sql:
        session.execute(text(stmt))


def execute_in_rls_transaction[T](
    engine: Engine,
    rls_ctx: PostgresRlsSessionContext,
    fn: Callable[[Session], T],
    *,
    allow_writes: bool = True,
) -> T:
    """Run `fn(session)` inside a validated RLS-scoped transaction enforcing read-only Auditor SoD."""
    rls_sql = rls_ctx.to_set_local_sql()
    if rls_ctx.staff_role == "auditor" and allow_writes:
        raise SSRAError(
            McpErrorCode.NOT_AUTHORIZED,
            "Auditor role is strictly read-only (Separation of Duties); write transaction denied.",
            status_code=403,
        )

    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    with session_factory() as session:
        session.info["ssra_rls_context"] = rls_ctx
        session.info["ssra_rls_sql"] = rls_sql

        def _guard_auditor_flush(sess: Session, _flush_context: Any, _instances: Any) -> None:
            if rls_ctx.staff_role == "auditor" and (sess.new or sess.dirty or sess.deleted):
                raise SSRAError(
                    McpErrorCode.NOT_AUTHORIZED,
                    "Auditor read-only SoD violated: ORM mutation blocked before flush.",
                    status_code=403,
                )

        event.listen(session, "before_flush", _guard_auditor_flush)
        sqlite_readonly_applied = False
        try:
            with session.begin():
                if engine.dialect.name == "postgresql":
                    apply_rls_statements_to_session(session, rls_sql)
                elif engine.dialect.name == "sqlite" and rls_ctx.staff_role == "auditor":
                    session.execute(text("PRAGMA query_only = ON"))
                    sqlite_readonly_applied = True
                try:
                    return fn(session)
                except OperationalError as exc:
                    if sqlite_readonly_applied:
                        raise SSRAError(
                            McpErrorCode.NOT_AUTHORIZED,
                            "Auditor read-only SoD violated: direct SQL write blocked.",
                            status_code=403,
                        ) from exc
                    raise
        finally:
            event.remove(session, "before_flush", _guard_auditor_flush)
            if sqlite_readonly_applied:
                with session.begin():
                    session.execute(text("PRAGMA query_only = OFF"))
