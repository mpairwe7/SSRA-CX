"""Append-only, hash-chained AuditEvent log (Sections 12.3 & 17)."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict
from ssra_core import new_id, utc_now

from ssra_security.redaction import redact_pii

GENESIS_HASH = "0" * 64


class AuditChainIntegrityError(RuntimeError):
    """Raised when a persisted WORM audit ledger fails cryptographic hash-chain verification."""


def compute_merkle_root(hashes: list[str]) -> str:
    """Compute a deterministic SHA-256 Merkle root over an ordered list of event hashes."""
    if not hashes:
        return GENESIS_HASH
    level = list(hashes)
    while len(level) > 1:
        next_level: list[str] = []
        for idx in range(0, len(level), 2):
            left = level[idx]
            right = level[idx + 1] if idx + 1 < len(level) else left
            combined = f"{left}:{right}".encode()
            next_level.append(hashlib.sha256(combined).hexdigest())
        level = next_level
    return level[0]


def _sanitise_audit_field(raw: str) -> str:
    """Redact PII/secrets, escape pipe delimiters, and strip CR/LF/NUL characters for canonical audit storage."""
    return (
        redact_pii(raw)
        .redacted_text.replace("\x00", "")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("\\", "\\\\")
        .replace("|", "\\|")
    )


def compute_canonical_digest(payload: dict[str, Any]) -> str:
    """Compute deterministic SHA-256 hex digest of any JSON-serialisable dict."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    return hashlib.sha256(canonical).hexdigest()


class AuditEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: str
    actor: str
    on_behalf_of: str | None
    action: str
    resource: str
    digest: str
    prev_hash: str
    hash: str
    at: datetime


def compute_audit_event_hash(
    *,
    prev_hash: str,
    event_id: str,
    actor: str,
    on_behalf_of: str | None,
    action: str,
    resource: str,
    digest: str,
    at_iso: str,
) -> str:
    """Compute the SHA-256 hash chain link over an unambiguous JSON-array encoding of the stored audit fields."""
    material = json.dumps(
        [
            prev_hash,
            event_id,
            actor,
            on_behalf_of or "",
            action,
            resource,
            digest,
            at_iso,
        ],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _fsync_directory(directory: Path) -> None:
    """Fsync a directory descriptor on POSIX systems so newly created entries survive crashes."""
    dir_fd = os.open(directory, os.O_RDONLY)
    try:
        os.fsync(dir_fd)
    finally:
        os.close(dir_fd)


class HashChainedAuditLedger:
    """Append-only, hash-chained audit ledger with optional durable JSONL WORM persistence & Merkle sealing."""

    def __init__(self, storage_path: Path | None = None) -> None:
        """Initialise an append-only hash-chained audit ledger, reloading and verifying persisted WORM lines."""
        self._lock = threading.RLock()
        self._storage_path = storage_path
        self._events: list[AuditEvent] = []
        self._write_poisoned = False
        self._needs_dir_sync = False
        if self._storage_path is not None:
            self._load_persisted_events()

    def _load_persisted_events(self) -> None:
        if self._storage_path is None or not self._storage_path.exists():
            return
        loaded: list[AuditEvent] = []
        with self._storage_path.open("r", encoding="utf-8") as fh:
            for line_num, raw_line in enumerate(fh, start=1):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    loaded.append(AuditEvent.model_validate_json(line))
                except Exception as exc:
                    raise AuditChainIntegrityError(
                        f"Malformed WORM audit entry at line {line_num}"
                    ) from exc
        self._events = loaded
        if not self.verify_integrity():
            self._events = []
            raise AuditChainIntegrityError(
                "Persisted WORM audit ledger failed SHA-256 hash-chain verification on load"
            )

    def _persist_event(self, event: AuditEvent) -> None:
        if self._storage_path is None:
            return
        if self._write_poisoned:
            raise AuditChainIntegrityError(
                "WORM audit ledger is halted after an unrecovered storage write failure"
            )
        parent = self._storage_path.parent
        if not self._storage_path.exists():
            self._needs_dir_sync = True
        missing_dirs: list[Path] = []
        cursor = parent
        while not cursor.exists():
            missing_dirs.append(cursor)
            if cursor.parent == cursor:
                break
            cursor = cursor.parent
        parent.mkdir(parents=True, exist_ok=True)
        for created_dir in reversed(missing_dirs):
            _fsync_directory(created_dir.parent)
            _fsync_directory(created_dir)

        payload_bytes = (event.model_dump_json() + "\n").encode()
        fd = os.open(
            self._storage_path,
            os.O_RDWR | os.O_CREAT,
            0o600,
        )
        prior_size = os.fstat(fd).st_size
        try:
            os.lseek(fd, 0, os.SEEK_END)
            view = memoryview(payload_bytes)
            written = 0
            while written < len(payload_bytes):
                written += os.write(fd, view[written:])
            os.fsync(fd)
        except Exception:
            try:
                os.ftruncate(fd, prior_size)
                os.fsync(fd)
            except Exception:
                self._write_poisoned = True
            raise
        finally:
            os.close(fd)
        if self._needs_dir_sync:
            try:
                _fsync_directory(parent)
                self._needs_dir_sync = False
            except Exception:
                self._write_poisoned = True
                raise

    @property
    def events(self) -> tuple[AuditEvent, ...]:
        """Return an immutable tuple of recorded audit events."""
        with self._lock:
            return tuple(self._events)

    def replace_event_for_testing(self, index: int, event: AuditEvent) -> None:
        """Replace an event at index strictly for tamper-detection unit tests."""
        with self._lock:
            self._events[index] = event

    def restore_events(self, events: list[AuditEvent]) -> None:
        """Restore a list of audit events during DR restore drills."""
        with self._lock:
            if self._storage_path is not None:
                raise AuditChainIntegrityError(
                    "Cannot mutate an active file-backed WORM audit ledger via restore_events; "
                    "restore into a fresh ledger file and reload for chain verification"
                )
            self._events = list(events)

    def append(
        self,
        *,
        actor: str,
        action: str,
        resource: str,
        payload: dict[str, Any],
        on_behalf_of: str | None = None,
        at: datetime | None = None,
    ) -> AuditEvent:
        """Append a new cryptographically hash-chained AuditEvent to the ledger (thread-safe)."""
        with self._lock:
            prev_hash = self._events[-1].hash if self._events else GENESIS_HASH
            event_id = new_id("aud")
            timestamp = at or utc_now()
            digest = compute_canonical_digest(payload)
            safe_actor = _sanitise_audit_field(actor)
            safe_obo = _sanitise_audit_field(on_behalf_of) if on_behalf_of is not None else None
            safe_action = _sanitise_audit_field(action)
            safe_resource = _sanitise_audit_field(resource)
            event_hash = compute_audit_event_hash(
                prev_hash=prev_hash,
                event_id=event_id,
                actor=safe_actor,
                on_behalf_of=safe_obo,
                action=safe_action,
                resource=safe_resource,
                digest=digest,
                at_iso=timestamp.isoformat(),
            )
            event = AuditEvent(
                id=event_id,
                actor=safe_actor,
                on_behalf_of=safe_obo,
                action=safe_action,
                resource=safe_resource,
                digest=digest,
                prev_hash=prev_hash,
                hash=event_hash,
                at=timestamp,
            )
            self._persist_event(event)
            self._events.append(event)
            return event

    def compute_merkle_root(self) -> str:
        """Return the deterministic SHA-256 Merkle root over all recorded audit event hashes."""
        with self._lock:
            return compute_merkle_root([ev.hash for ev in self._events])

    def export_forensic_bundle(self) -> dict[str, Any]:
        """Export a self-contained cryptographic audit bundle for regulatory cross-examination."""
        with self._lock:
            chain_valid = self.verify_integrity()
            return {
                "genesis_hash": GENESIS_HASH,
                "latest_hash": self._events[-1].hash if self._events else GENESIS_HASH,
                "merkle_root": self.compute_merkle_root(),
                "event_count": len(self._events),
                "chain_valid": chain_valid,
                "durable_storage": self._storage_path is not None,
                "events": [ev.model_dump(mode="json") for ev in self._events],
            }

    def verify_integrity(self) -> bool:
        """Verify the unbroken SHA-256 hash chain from GENESIS_HASH through the latest event."""
        with self._lock:
            expected_prev = GENESIS_HASH
            for ev in self._events:
                if ev.prev_hash != expected_prev:
                    return False
                recomputed = compute_audit_event_hash(
                    prev_hash=ev.prev_hash,
                    event_id=ev.id,
                    actor=ev.actor,
                    on_behalf_of=ev.on_behalf_of,
                    action=ev.action,
                    resource=ev.resource,
                    digest=ev.digest,
                    at_iso=ev.at.isoformat(),
                )
                if ev.hash != recomputed:
                    return False
                expected_prev = ev.hash
            return True
