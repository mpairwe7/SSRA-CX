"""Tests for A2A v1.0 Agent Card EdDSA JWS verification and task-lifecycle state machine (`FLOW-G12`)."""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from ssra_security import (
    A2ATaskLifecycleMachine,
    A2ATaskState,
    generate_ed25519_issuer_keypair,
    sign_a2a_agent_card_jws,
    verify_a2a_agent_card_jws,
)

ROOT = Path(__file__).resolve().parents[3]
STUB_CARD_PATH = ROOT / "infra" / "gateway" / "a2a-agent-card.stub.json"
_B64URL_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _raw_sign_bytes(header_bytes: bytes, payload_bytes: bytes, priv_bytes: bytes) -> str:
    hdr = _b64url_encode(header_bytes)
    pld = _b64url_encode(payload_bytes)
    sig = Ed25519PrivateKey.from_private_bytes(priv_bytes).sign(f"{hdr}.{pld}".encode("ascii"))
    return f"{hdr}.{pld}.{_b64url_encode(sig)}"


def test_a2a_agent_card_stub_jws_signing_and_tamper_rejection() -> None:
    card = json.loads(STUB_CARD_PATH.read_text(encoding="utf-8"))
    assert card["protocolVersion"] == "1.0.0"
    assert card["enabled"] is False

    kp = generate_ed25519_issuer_keypair(issuer="did:web:ssra.gov.ss", key_id="ssra-a2a-ed25519-1")
    other_kp = generate_ed25519_issuer_keypair(
        issuer="did:web:ssra.gov.ss", key_id="ssra-a2a-ed25519-2"
    )
    trust_map = {kp.key_id: kp.public_key_bytes}

    jws = sign_a2a_agent_card_jws(card, kp.private_key_bytes, key_id=kp.key_id)
    verified = verify_a2a_agent_card_jws(jws, trust_map)
    assert verified.valid is True
    assert verified.key_id == kp.key_id
    assert verified.protocol_version == "1.0.0"
    assert verified.name == "ssra-assist"
    assert verified.enabled is False

    h_b64, p_b64, s_b64 = jws.split(".")
    tampered_payload = _b64url_encode(
        json.dumps({**card, "name": "evil-agent"}, sort_keys=True).encode("utf-8")
    )
    res_tampered = verify_a2a_agent_card_jws(f"{h_b64}.{tampered_payload}.{s_b64}", trust_map)
    assert res_tampered.valid is False
    assert "signature" in res_tampered.reason.lower()

    assert verify_a2a_agent_card_jws(f"{h_b64}.{p_b64}.{s_b64}==", trust_map).valid is False
    assert verify_a2a_agent_card_jws(f"{h_b64}.{p_b64}.{s_b64}!!!!", trust_map).valid is False
    alt_last = _B64URL_ALPHABET[_B64URL_ALPHABET.index(s_b64[-1]) ^ 1]
    assert (
        verify_a2a_agent_card_jws(f"{h_b64}.{p_b64}.{s_b64[:-1]}{alt_last}", trust_map).valid
        is False
    )
    assert (
        verify_a2a_agent_card_jws(f"{h_b64}.{p_b64}.{_b64url_encode(b'short')}", trust_map).valid
        is False
    )
    assert verify_a2a_agent_card_jws("a" * 70_000, trust_map).valid is False

    assert verify_a2a_agent_card_jws(jws, {kp.key_id: other_kp.public_key_bytes}).valid is False
    assert verify_a2a_agent_card_jws(jws, {kp.key_id: b"too-short"}).valid is False
    assert verify_a2a_agent_card_jws(jws, {"other-kid": kp.public_key_bytes}).valid is False

    std_hdr = json.dumps(
        {"alg": "EdDSA", "kid": kp.key_id, "typ": "a2a-agent-card+jws"},
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    card_bytes = json.dumps(card, sort_keys=True, separators=(",", ":")).encode("utf-8")

    for bad_hdr_obj in (
        {"alg": "none", "kid": kp.key_id, "typ": "a2a-agent-card+jws"},
        {"alg": "EdDSA", "kid": kp.key_id, "typ": "JWT"},
        {"alg": "EdDSA", "kid": " ", "typ": "a2a-agent-card+jws"},
        {"alg": "EdDSA", "kid": kp.key_id, "typ": "a2a-agent-card+jws", "jwk": {"kty": "OKP"}},
        {"alg": "EdDSA", "kid": kp.key_id, "typ": "a2a-agent-card+jws", "x5c": ["MIIB"]},
        {"alg": "EdDSA", "kid": kp.key_id, "typ": "a2a-agent-card+jws", "crit": ["b64"]},
        {"alg": "EdDSA", "kid": kp.key_id, "typ": "a2a-agent-card+jws", "b64": False},
    ):
        tok = _raw_sign_bytes(
            json.dumps(bad_hdr_obj, separators=(",", ":")).encode("utf-8"),
            card_bytes,
            kp.private_key_bytes,
        )
        assert verify_a2a_agent_card_jws(tok, trust_map).valid is False

    dup_payload = b'{"protocolVersion":"1.0.0","name":"ssra-assist","enabled":true,"enabled":false}'
    assert (
        verify_a2a_agent_card_jws(
            _raw_sign_bytes(std_hdr, dup_payload, kp.private_key_bytes), trust_map
        ).valid
        is False
    )
    nan_payload = b'{"protocolVersion":"1.0.0","name":"ssra-assist","enabled":false,"x":NaN}'
    assert (
        verify_a2a_agent_card_jws(
            _raw_sign_bytes(std_hdr, nan_payload, kp.private_key_bytes), trust_map
        ).valid
        is False
    )
    inf_overflow_payload = (
        b'{"protocolVersion":"1.0.0","name":"ssra-assist","enabled":false,"x":1e309}'
    )
    assert (
        verify_a2a_agent_card_jws(
            _raw_sign_bytes(std_hdr, inf_overflow_payload, kp.private_key_bytes), trust_map
        ).valid
        is False
    )
    finite_float_jws = sign_a2a_agent_card_jws(
        {**card, "timeoutSeconds": 12.5}, kp.private_key_bytes, key_id=kp.key_id
    )
    assert verify_a2a_agent_card_jws(finite_float_jws, trust_map).valid is True

    assert verify_a2a_agent_card_jws("only.two", trust_map).valid is False
    assert verify_a2a_agent_card_jws("bad!b64.bad!b64.bad!b64", trust_map).valid is False
    assert verify_a2a_agent_card_jws(" .a.b", trust_map).valid is False
    nested_payload = _b64url_encode((b'{"a":' * 1500) + b"1" + (b"}" * 1500))
    assert verify_a2a_agent_card_jws(f"{h_b64}.{nested_payload}.{s_b64}", trust_map).valid is False
    assert (
        verify_a2a_agent_card_jws(
            f"{_b64url_encode(b'[]')}.{_b64url_encode(b'{}')}.{s_b64}", trust_map
        ).valid
        is False
    )

    for bad_card in (
        {**card, "protocolVersion": "0.9"},
        {**card, "name": ""},
        {**card, "enabled": "false"},
    ):
        tok = _raw_sign_bytes(
            std_hdr,
            json.dumps(bad_card, sort_keys=True, separators=(",", ":")).encode("utf-8"),
            kp.private_key_bytes,
        )
        assert verify_a2a_agent_card_jws(tok, trust_map).valid is False

    enabled_jws = sign_a2a_agent_card_jws(
        {**card, "enabled": True}, kp.private_key_bytes, key_id=kp.key_id
    )
    assert (
        verify_a2a_agent_card_jws(enabled_jws, trust_map, require_disabled_in_mvp=True).valid
        is False
    )
    assert (
        verify_a2a_agent_card_jws(enabled_jws, trust_map, require_disabled_in_mvp=False).valid
        is True
    )

    with pytest.raises(ValueError, match="key_id"):
        sign_a2a_agent_card_jws(card, kp.private_key_bytes, key_id=" ")
    with pytest.raises(ValueError, match="32 bytes"):
        sign_a2a_agent_card_jws(card, b"short", key_id="k1")
    with pytest.raises(ValueError, match="protocolVersion"):
        sign_a2a_agent_card_jws(
            {**card, "protocolVersion": "0.9"}, kp.private_key_bytes, key_id="k"
        )
    with pytest.raises(ValueError, match="name"):
        sign_a2a_agent_card_jws({**card, "name": ""}, kp.private_key_bytes, key_id="k")
    with pytest.raises(ValueError, match="enabled"):
        sign_a2a_agent_card_jws({**card, "enabled": "false"}, kp.private_key_bytes, key_id="k")
    with pytest.raises(ValueError, match="maximum allowed token length"):
        sign_a2a_agent_card_jws(
            {**card, "note": "x" * 50_000}, kp.private_key_bytes, key_id=kp.key_id
        )


def test_a2a_task_lifecycle_transitions_terminal_locks_and_idempotency() -> None:
    machine = A2ATaskLifecycleMachine(" a2a_task_001 ")
    assert machine.task_id == "a2a_task_001"
    assert machine.state == A2ATaskState.SUBMITTED
    assert machine.is_terminal is False

    with pytest.raises(ValueError, match="Illegal A2A task transition"):
        machine.transition(A2ATaskState.COMPLETED, message_id="msg_skip")
    with pytest.raises(ValueError):
        machine.transition("bogus", message_id="msg_bogus")

    rec1 = machine.transition("working", message_id="msg_1")
    assert rec1.from_state == A2ATaskState.SUBMITTED
    assert rec1.to_state == A2ATaskState.WORKING
    assert rec1.deduplicated is False

    rec1_dup = machine.transition(A2ATaskState.WORKING, message_id="msg_1")
    assert rec1_dup.deduplicated is True
    assert len(machine.history) == 1

    with pytest.raises(ValueError, match="Conflicting replay"):
        machine.transition(A2ATaskState.CANCELED, message_id="msg_1")

    machine.transition(A2ATaskState.INPUT_REQUIRED, message_id="msg_2")
    machine.transition(A2ATaskState.AUTH_REQUIRED, message_id="msg_2b")
    machine.transition(A2ATaskState.WORKING, message_id="msg_3")
    machine.transition(A2ATaskState.COMPLETED, message_id="msg_4")
    assert machine.is_terminal is True
    assert len(machine.history) == 5

    rejected_machine = A2ATaskLifecycleMachine("a2a_task_rejected")
    rejected_machine.transition(A2ATaskState.REJECTED, message_id="msg_rej")
    assert rejected_machine.is_terminal is True
    with pytest.raises(ValueError, match="Illegal A2A task transition"):
        rejected_machine.transition(A2ATaskState.WORKING, message_id="msg_rej_2")

    for readonly_attr in ("task_id", "state"):
        with pytest.raises(AttributeError):
            setattr(machine, readonly_attr, "other")

    with pytest.raises(ValueError, match="Illegal A2A task transition"):
        machine.transition(A2ATaskState.WORKING, message_id="msg_5")
    with pytest.raises(ValueError, match="Illegal A2A task transition"):
        machine.transition(A2ATaskState.CANCELED, message_id="msg_6")

    with pytest.raises(ValueError, match="task_id"):
        A2ATaskLifecycleMachine("  ")
    with pytest.raises(ValueError, match="message_id"):
        machine.transition(A2ATaskState.WORKING, message_id="  ")
