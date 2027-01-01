"""Append-only, hash-chained AuditEvent log (Sections 12.3 & 17)."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
from collections.abc import Mapping
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from enum import Enum
from pathlib import Path, PurePath
from typing import Any, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from ssra_core import new_id, utc_now

from ssra_security.redaction import mask_tin, redact_for_logs_and_models, redact_pii

GENESIS_HASH = "0" * 64
AUDIT_OMITTED_MARK = "[OMITTED]"
# Hashed into the chain link of an event that stores its payload.
_PAYLOAD_MARKER = "payload-v1"

# A key whose last word is one of these holds what a person or a model wrote, or a secret.
_OMITTED_LAST_WORDS = frozenset(
    "answer answers authorization body comment comments content contents cookie description detail "
    "details message messages note notes otp passcode password prompt queries query question "
    "questions reply secret subqueries summary text texts token transcript utterance".split()
)
# Keys for a person's or a business's name, and tool arguments that a person fills in freely.
_OMITTED_KEYS = frozenset(
    "name first_name middle_name last_name full_name display_name applicant_name business_name "
    "company_name contact_name customer_name officer_name person_name taxpayer_name "
    "account_or_portal candidate_channel sender_id_or_url suspected_identifier "
    "qr_payload vc_qr_payload".split()
)
_KEY_WORD_RE = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")
_NUMBER_IN_ID_RE = re.compile(r"(?<=_)\+?\d{8,15}(?![A-Za-z0-9])")
# JWTs and signed confirmation tokens: a base64url JSON object, with the parts joined to it by dots
_SIGNED_TOKEN_RE = re.compile(
    r"(?:\bcfm_[0-9a-f-]{1,40}\.)?eyJ[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]+)*"
)
_MAX_PAYLOAD_DEPTH = 16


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


def _mask_numbers_in_ids(text: str) -> str:
    """Mask a TIN or a phone number after an underscore, which `redact_pii` takes for part of a word."""
    return _NUMBER_IN_ID_RE.sub(lambda number: redact_pii(number[0]).redacted_text, text)


def _sanitise_audit_field(raw: str) -> str:
    """Redact PII/secrets, escape pipe delimiters, and strip CR/LF/NUL characters for canonical audit storage."""
    return (
        _mask_numbers_in_ids(redact_pii(raw).redacted_text)
        .replace("\x00", "")
        .replace("\r", " ")
        .replace("\n", " ")
        .replace("\\", "\\\\")
        .replace("|", "\\|")
    )


def _mask_signed_tokens(raw: str) -> str:
    # A lone surrogate has no UTF-8 form, so the log file could not hold it.
    text = raw.encode("utf-8", errors="replace").decode("utf-8")
    return _SIGNED_TOKEN_RE.sub("[REDACTED_SECRET_TOKEN]", text)


def _redact_payload_text(raw: str) -> str:
    return _mask_numbers_in_ids(redact_for_logs_and_models(_mask_signed_tokens(raw)))


def _redact_payload_number(value: int | float) -> int | float | str:
    """Mask a whole number that has the form of a TIN or a phone number."""
    if isinstance(value, float):
        if not math.isfinite(value):
            return str(value)
        if not value.is_integer():
            return value
    digits = str(int(value))
    redacted = redact_pii(digits).redacted_text
    return value if redacted == digits else redacted


def _storable_value(value: object, depth: int) -> Any:
    if isinstance(value, Enum):
        return _storable_value(value.value, depth)
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return _redact_payload_number(value)
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, bytes | bytearray):
        return _redact_payload_text(value.decode("utf-8", errors="replace"))
    if isinstance(value, str | Decimal | UUID | PurePath | timedelta):
        return _redact_payload_text(str(value))
    if depth >= _MAX_PAYLOAD_DEPTH:
        return AUDIT_OMITTED_MARK
    if isinstance(value, BaseModel):
        return _storable_mapping(value.model_dump(), depth + 1)
    if isinstance(value, Mapping):
        return _storable_mapping(cast("Mapping[object, object]", value), depth + 1)
    if isinstance(value, list | tuple):
        items = cast("list[object] | tuple[object, ...]", value)
        return [_storable_value(item, depth + 1) for item in items]
    if isinstance(value, set | frozenset):
        members = cast("set[object] | frozenset[object]", value)
        # Sets have no order of their own, so the stored order comes from the values.
        return sorted((_storable_value(item, depth + 1) for item in members), key=json.dumps)
    return f"<{type(value).__name__}>"


def _storable_mapping(mapping: Mapping[Any, object], depth: int) -> dict[str, Any]:
    stored: dict[str, Any] = {}
    for raw_key, value in mapping.items():
        plain_key = str(raw_key.value if isinstance(raw_key, Enum) else raw_key)
        words = [word.lower() for word in _KEY_WORD_RE.findall(plain_key)]
        last_word = words[-1] if words else ""
        safe: Any
        if value is None or isinstance(value, bool):
            safe = value
        elif last_word in _OMITTED_LAST_WORDS or "_".join(words) in _OMITTED_KEYS:
            safe = AUDIT_OMITTED_MARK
        elif last_word == "tin" and isinstance(value, str | int):
            safe = mask_tin(str(value))
        else:
            safe = _storable_value(value, depth)
        base = redact_pii(_mask_signed_tokens(plain_key)).redacted_text
        key = base
        copy = 2
        while key in stored:
            key = f"{base}#{copy}"
            copy += 1
        stored[key] = safe
    return stored


def redact_audit_payload(payload: Mapping[str, Any]) -> dict[str, Any]:
    """Return *payload* as the audit log stores it: JSON values only, without personal text.

    - A value under a key meant for free text, a person's name or a secret becomes
      `AUDIT_OMITTED_MARK`. That is a key whose last word is in `_OMITTED_LAST_WORDS` (`text`,
      `user_text`, `message`, `content`, `query`, `summary`, `note`, `token`,
      `confirmation_token`, `authorization`, ...) or that is in `_OMITTED_KEYS`. `None`, `True` and
      `False` stay. The value is marked and not refused, because an event is often written after
      its action took place, and an error would lose the record of that action.
    - Every other string, at any depth, goes through the redaction for logs: TINs, phone numbers,
      emails, passports, codes, tokens and introduced names. So do whole numbers and keys that look
      like a TIN or a phone number.
    - Enums become their value, dates ISO 8601 text, tuples and sets lists (sets sorted), and
      other objects the name of their type.

    A name that nothing introduces is not recognised, so callers pass ids and codes, not sentences.
    """
    return _storable_mapping(payload, 0)


def compute_canonical_digest(payload: dict[str, Any]) -> str:
    """Compute deterministic SHA-256 hex digest of any JSON-serialisable dict."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode(
        "utf-8"
    )
    return hashlib.sha256(canonical).hexdigest()


class AuditEvent(BaseModel):
    """One link of the audit chain.

    `payload` holds what was recorded, as `redact_audit_payload` returned it, and `digest` is the
    canonical digest of exactly that. Events written before payloads were stored have none.
    """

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
    payload: dict[str, Any] | None = None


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
    has_payload: bool = False,
) -> str:
    """Compute the SHA-256 hash chain link over an unambiguous JSON-array encoding of the stored audit fields.

    With `has_payload` the link also covers that the event stores its payload, so the payload
    cannot be removed later. Events written before payloads were stored have no such mark.
    """
    fields = [
        prev_hash,
        event_id,
        actor,
        on_behalf_of or "",
        action,
        resource,
        digest,
        at_iso,
    ]
    if has_payload:
        fields.append(_PAYLOAD_MARKER)
    material = json.dumps(fields, separators=(",", ":"), ensure_ascii=False)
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

    @classmethod
    def from_env(cls) -> HashChainedAuditLedger:
        """Return the log in the file `SSRA_AUDIT_LOG_PATH`, or one in memory without that setting.

        A file belongs to one process: two of them would break its chain of hashes.
        """
        path = os.environ.get("SSRA_AUDIT_LOG_PATH", "").strip()
        return cls(Path(path) if path else None)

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
        """Append a new cryptographically hash-chained AuditEvent to the ledger (thread-safe).

        The event stores what `redact_audit_payload` makes of *payload*, and its digest covers
        exactly that. Values under free-text and secret keys are marked as omitted, and the event
        is kept.
        """
        stored_payload = redact_audit_payload(payload)
        digest = compute_canonical_digest(stored_payload)
        with self._lock:
            prev_hash = self._events[-1].hash if self._events else GENESIS_HASH
            event_id = new_id("aud")
            timestamp = at or utc_now()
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
                has_payload=True,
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
                payload=stored_payload,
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
        """Verify the hash chain from GENESIS_HASH to the latest event, and each stored payload.

        The digest is part of the chain hash, so a payload that matches its digest is the one that
        was recorded. The chain hash also covers whether the event has a payload, so an event whose
        payload was removed fails. An event written before payloads were stored is verified by its
        chain hash alone.
        """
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
                    has_payload=ev.payload is not None,
                )
                if ev.hash != recomputed:
                    return False
                if ev.payload is not None and compute_canonical_digest(ev.payload) != ev.digest:
                    return False
                expected_prev = ev.hash
            return True
