"""A2A v1.0 Agent Card RFC 7515 EdDSA JWS signing/verification and task-lifecycle contract (`FLOW-G12`, ADR-014).

The `/a2a/v1` runtime endpoint stays disabled in MVP (`enabled: false`); this module enforces
pre-activation cryptographic and state-machine invariants ahead of National eServices integration.
"""

from __future__ import annotations

import base64
import binascii
import json
import math
import re
from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from pydantic import BaseModel, ConfigDict

A2A_PROTOCOL_VERSION = "1.0.0"
A2A_JWS_ALG = "EdDSA"
A2A_JWS_TYP = "a2a-agent-card+jws"
_MAX_JWS_TOKEN_CHARS = 65_536
_ED25519_KEY_BYTES = 32
_ED25519_SIG_BYTES = 64
_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_ALLOWED_PROTECTED_HEADERS = frozenset({"alg", "kid", "typ"})
_PROHIBITED_KEY_HEADERS = frozenset({"jwk", "jku", "x5u", "x5c", "x5t", "x5t#S256"})


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(encoded: str) -> bytes:
    if not _B64URL_RE.fullmatch(encoded) or len(encoded) % 4 == 1:
        raise ValueError("Non-canonical base64url segment")
    padding = "=" * ((4 - len(encoded) % 4) % 4)
    raw = base64.urlsafe_b64decode((encoded + padding).encode("ascii"))
    if _b64url_encode(raw) != encoded:
        raise ValueError("Non-canonical trailing bits in base64url segment")
    return raw


def _reject_duplicate_json_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj: dict[str, Any] = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f"Duplicate JSON key: {key!r}")
        obj[key] = value
    return obj


def _reject_non_finite_json_constant(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant prohibited: {token!r}")


def _parse_finite_float(raw: str) -> float:
    val = float(raw)
    if not math.isfinite(val):
        raise ValueError(f"Non-finite JSON float prohibited: {raw!r}")
    return val


def _loads_strict_json_object(raw: bytes) -> dict[str, Any]:
    parsed: Any = json.loads(
        raw.decode("utf-8"),
        object_pairs_hook=_reject_duplicate_json_keys,
        parse_constant=_reject_non_finite_json_constant,
        parse_float=_parse_finite_float,
    )
    if not isinstance(parsed, dict):
        raise ValueError("JSON segment must deserialize to an object")
    return parsed


class A2AAgentCardVerificationResult(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    valid: bool
    reason: str
    key_id: str | None = None
    protocol_version: str | None = None
    name: str | None = None
    enabled: bool | None = None


def sign_a2a_agent_card_jws(
    card: Mapping[str, Any],
    private_key_bytes: bytes,
    *,
    key_id: str,
) -> str:
    """Sign an A2A v1.0 Agent Card dictionary as an RFC 7515 compact EdDSA JWS."""
    if not key_id or key_id.strip() != key_id:
        raise ValueError("key_id must be non-empty without surrounding whitespace")
    if len(private_key_bytes) != _ED25519_KEY_BYTES:
        raise ValueError("Ed25519 private_key_bytes must be 32 bytes")
    if card.get("protocolVersion") != A2A_PROTOCOL_VERSION:
        raise ValueError(
            f"A2A Agent Card protocolVersion must be {A2A_PROTOCOL_VERSION!r}, got {card.get('protocolVersion')!r}"
        )
    if not isinstance(card.get("name"), str) or not str(card["name"]).strip():
        raise ValueError("A2A Agent Card must declare a non-empty string 'name'")
    if not isinstance(card.get("enabled"), bool):
        raise ValueError("A2A Agent Card must declare a boolean 'enabled' field")

    header_json = json.dumps(
        {"alg": A2A_JWS_ALG, "kid": key_id, "typ": A2A_JWS_TYP},
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    payload_json = json.dumps(
        dict(card),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")
    signing_input = f"{_b64url_encode(header_json)}.{_b64url_encode(payload_json)}"
    encoded_sig_len = len(_b64url_encode(b"\x00" * _ED25519_SIG_BYTES))
    if len(signing_input) + 1 + encoded_sig_len > _MAX_JWS_TOKEN_CHARS:
        raise ValueError("Encoded A2A Agent Card JWS exceeds maximum allowed token length")
    private_key = Ed25519PrivateKey.from_private_bytes(private_key_bytes)
    signature = private_key.sign(signing_input.encode("ascii"))
    return f"{signing_input}.{_b64url_encode(signature)}"


def verify_a2a_agent_card_jws(
    jws_token: str,
    public_keys_by_kid: Mapping[str, bytes],
    *,
    require_disabled_in_mvp: bool = True,
) -> A2AAgentCardVerificationResult:
    """Verify an RFC 7515 compact EdDSA JWS Agent Card against a trusted key-ID map."""
    if len(jws_token) > _MAX_JWS_TOKEN_CHARS:
        return A2AAgentCardVerificationResult(
            valid=False, reason="Compact JWS exceeds maximum allowed token length"
        )
    parts = jws_token.split(".")
    if len(parts) != 3:
        return A2AAgentCardVerificationResult(
            valid=False, reason="Compact JWS must contain exactly three dot-separated segments"
        )
    header_b64, payload_b64, sig_b64 = parts
    try:
        header = _loads_strict_json_object(_b64url_decode(header_b64))
        payload = _loads_strict_json_object(_b64url_decode(payload_b64))
        signature = _b64url_decode(sig_b64)
    except (ValueError, UnicodeDecodeError, binascii.Error, json.JSONDecodeError, RecursionError):
        return A2AAgentCardVerificationResult(valid=False, reason="Malformed base64url or JSON")

    if "crit" in header:
        return A2AAgentCardVerificationResult(
            valid=False, reason="Unsupported RFC 7515 'crit' header extensions"
        )
    if _PROHIBITED_KEY_HEADERS.intersection(header):
        return A2AAgentCardVerificationResult(
            valid=False, reason="Embedded or remote JWS key headers are prohibited"
        )
    if frozenset(header) != _ALLOWED_PROTECTED_HEADERS:
        return A2AAgentCardVerificationResult(
            valid=False, reason="Unexpected or missing JWS protected header parameters"
        )
    if header.get("alg") != A2A_JWS_ALG:
        return A2AAgentCardVerificationResult(
            valid=False, reason=f"Unsupported JWS alg: {header.get('alg')!r}"
        )
    if header.get("typ") != A2A_JWS_TYP:
        return A2AAgentCardVerificationResult(
            valid=False, reason=f"Unexpected JWS typ: {header.get('typ')!r}"
        )
    if len(signature) != _ED25519_SIG_BYTES:
        return A2AAgentCardVerificationResult(
            valid=False, reason="Ed25519 signature must be exactly 64 bytes"
        )

    kid = header.get("kid")
    if not isinstance(kid, str) or not kid or kid.strip() != kid:
        return A2AAgentCardVerificationResult(
            valid=False, reason="Missing or malformed trusted JWS key ID"
        )
    pub_bytes = public_keys_by_kid.get(kid)
    if not isinstance(pub_bytes, bytes) or len(pub_bytes) != _ED25519_KEY_BYTES:
        return A2AAgentCardVerificationResult(
            valid=False, reason="Unknown or invalid trusted JWS key ID", key_id=kid
        )

    try:
        public_key = Ed25519PublicKey.from_public_bytes(pub_bytes)
        public_key.verify(signature, f"{header_b64}.{payload_b64}".encode("ascii"))
    except (ValueError, InvalidSignature):
        return A2AAgentCardVerificationResult(
            valid=False, reason="Ed25519 signature verification failed", key_id=kid
        )

    proto = payload.get("protocolVersion")
    name = payload.get("name")
    enabled = payload.get("enabled")
    if proto != A2A_PROTOCOL_VERSION:
        return A2AAgentCardVerificationResult(
            valid=False,
            reason=f"Unsupported A2A protocolVersion: {proto!r}",
            key_id=kid,
            protocol_version=str(proto) if proto is not None else None,
        )
    if not isinstance(name, str) or not name.strip():
        return A2AAgentCardVerificationResult(
            valid=False,
            reason="Missing Agent Card name",
            key_id=kid,
            protocol_version=A2A_PROTOCOL_VERSION,
        )
    if not isinstance(enabled, bool):
        return A2AAgentCardVerificationResult(
            valid=False,
            reason="Agent Card enabled flag must be a boolean",
            key_id=kid,
            protocol_version=A2A_PROTOCOL_VERSION,
            name=name,
        )
    if require_disabled_in_mvp and enabled:
        return A2AAgentCardVerificationResult(
            valid=False,
            reason="A2A Agent Card must remain disabled (enabled=false) in MVP (ADR-014)",
            key_id=kid,
            protocol_version=A2A_PROTOCOL_VERSION,
            name=name,
            enabled=enabled,
        )

    return A2AAgentCardVerificationResult(
        valid=True,
        reason="VERIFIED",
        key_id=kid,
        protocol_version=A2A_PROTOCOL_VERSION,
        name=name,
        enabled=enabled,
    )


class A2ATaskState(StrEnum):
    SUBMITTED = "submitted"
    WORKING = "working"
    INPUT_REQUIRED = "input-required"
    AUTH_REQUIRED = "auth-required"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELED = "canceled"
    REJECTED = "rejected"


_ALLOWED_A2A_TRANSITIONS: dict[A2ATaskState, frozenset[A2ATaskState]] = {
    A2ATaskState.SUBMITTED: frozenset(
        {
            A2ATaskState.WORKING,
            A2ATaskState.FAILED,
            A2ATaskState.CANCELED,
            A2ATaskState.REJECTED,
        }
    ),
    A2ATaskState.WORKING: frozenset(
        {
            A2ATaskState.INPUT_REQUIRED,
            A2ATaskState.AUTH_REQUIRED,
            A2ATaskState.COMPLETED,
            A2ATaskState.FAILED,
            A2ATaskState.CANCELED,
            A2ATaskState.REJECTED,
        }
    ),
    A2ATaskState.INPUT_REQUIRED: frozenset(
        {
            A2ATaskState.WORKING,
            A2ATaskState.AUTH_REQUIRED,
            A2ATaskState.FAILED,
            A2ATaskState.CANCELED,
            A2ATaskState.REJECTED,
        }
    ),
    A2ATaskState.AUTH_REQUIRED: frozenset(
        {
            A2ATaskState.WORKING,
            A2ATaskState.FAILED,
            A2ATaskState.CANCELED,
            A2ATaskState.REJECTED,
        }
    ),
    A2ATaskState.COMPLETED: frozenset(),
    A2ATaskState.FAILED: frozenset(),
    A2ATaskState.CANCELED: frozenset(),
    A2ATaskState.REJECTED: frozenset(),
}


class A2ATaskTransitionRecord(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    task_id: str
    message_id: str
    from_state: A2ATaskState
    to_state: A2ATaskState
    deduplicated: bool


class A2ATaskLifecycleMachine:
    """Deterministic A2A v1.0 task state machine with terminal-state locks and idempotent `message_id` deduplication."""

    def __init__(self, task_id: str) -> None:
        cleaned_task_id = task_id.strip()
        if not cleaned_task_id:
            raise ValueError("task_id must be non-empty")
        self._task_id: str = cleaned_task_id
        self._state: A2ATaskState = A2ATaskState.SUBMITTED
        self._processed_messages: dict[str, A2ATaskTransitionRecord] = {}
        self._history: list[A2ATaskTransitionRecord] = []

    @property
    def task_id(self) -> str:
        return self._task_id

    @property
    def state(self) -> A2ATaskState:
        return self._state

    @property
    def is_terminal(self) -> bool:
        return not _ALLOWED_A2A_TRANSITIONS[self._state]

    @property
    def history(self) -> tuple[A2ATaskTransitionRecord, ...]:
        return tuple(self._history)

    def transition(
        self, target_state: A2ATaskState | str, *, message_id: str
    ) -> A2ATaskTransitionRecord:
        """Apply an idempotent state transition; reject illegal or post-terminal transitions and conflicting message_id replays."""
        target = A2ATaskState(target_state)
        msg_id = message_id.strip()
        if not msg_id:
            raise ValueError("message_id must be non-empty")
        existing = self._processed_messages.get(msg_id)
        if existing is not None:
            if existing.to_state != target:
                raise ValueError(
                    f"Conflicting replay for message_id {msg_id!r}: "
                    f"recorded {existing.to_state.value!r}, got {target.value!r}"
                )
            return existing.model_copy(update={"deduplicated": True})

        allowed = _ALLOWED_A2A_TRANSITIONS[self._state]
        if target not in allowed:
            raise ValueError(
                f"Illegal A2A task transition for {self.task_id}: "
                f"{self._state.value} -> {target.value}"
            )
        rec = A2ATaskTransitionRecord(
            task_id=self.task_id,
            message_id=msg_id,
            from_state=self._state,
            to_state=target,
            deduplicated=False,
        )
        self._state = target
        self._processed_messages[msg_id] = rec
        self._history.append(rec)
        return rec
