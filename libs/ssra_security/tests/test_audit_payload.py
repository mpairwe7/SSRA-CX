"""The audit log keeps what was decided, provably unchanged, and never what a person wrote."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from enum import Enum, StrEnum
from pathlib import Path
from typing import Any

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from ssra_security import (
    AUDIT_OMITTED_MARK,
    GENESIS_HASH,
    AuditChainIntegrityError,
    AuditEvent,
    ConfirmationTokenManager,
    HashChainedAuditLedger,
    compute_audit_event_hash,
    compute_canonical_digest,
)

# An invented token in parts, because the secret scan takes a whole one for a real one.
_JWT = ".".join(("eyJhbGciOiJIUzI1NiJ9", "eyJzdWIiOiJzdWJfMSJ9", "c2lnbmF0dXJlMTIz"))


class _Colour(Enum):
    RED = 7


class _Route(StrEnum):
    FAST = "fast"


def _append(ledger: HashChainedAuditLedger, payload: dict[str, Any]) -> AuditEvent:
    return ledger.append(actor="a", action="x", resource="thread://t1", payload=payload)


def _stored(payload: dict[str, Any]) -> dict[str, Any]:
    event = _append(HashChainedAuditLedger(), payload)
    assert event.payload is not None
    return event.payload


def _old_line(**changes: Any) -> str:
    """Build a line as the ledger wrote it when events had no payload field."""
    fields: dict[str, Any] = {
        "id": "aud_old_1",
        "actor": "ssra-agent-runtime",
        "on_behalf_of": None,
        "action": "conversation.turn.egress",
        "resource": "thread://thr_old",
        "digest": compute_canonical_digest({"tier": "T0"}),
        "prev_hash": GENESIS_HASH,
    }
    at = "2026-12-01T08:30:00.123456"
    event_hash = compute_audit_event_hash(
        prev_hash=fields["prev_hash"],
        event_id=fields["id"],
        actor=fields["actor"],
        on_behalf_of=None,
        action=fields["action"],
        resource=fields["resource"],
        digest=fields["digest"],
        at_iso=f"{at}+00:00",
    )
    return json.dumps({**fields, "hash": event_hash, "at": f"{at}Z", **changes})


def test_the_payload_is_stored_redacted_and_the_digest_proves_it() -> None:
    ledger = HashChainedAuditLedger()
    event = _append(ledger, {"reason": "TIN 123-456-789 of John", "token": "eyJ...", "tier": "T1"})

    assert event.payload == {
        "reason": "TIN ••••6789 of John",
        "token": AUDIT_OMITTED_MARK,
        "tier": "T1",
    }
    assert compute_canonical_digest(event.payload or {}) == event.digest
    assert ledger.verify_integrity()


def test_strings_are_redacted_at_any_depth() -> None:
    dump = json.dumps(
        _stored(
            {
                "a": [{"b": ("call +211912345678", {"c": f"used {_JWT}"})}],
                "d": {"e": "mail deng@example.org", "f": "my name is Deng Garang"},
                "tin": "100 234 567",
                "tins": [1002001234],
                "1002001234": "filed",
            }
        ),
        ensure_ascii=False,
    )
    for secret in (
        "912345678",
        "eyJ",
        "deng@example.org",
        "Deng",
        "Garang",
        "100 234 567",
        "1002001234",
    ):
        assert secret not in dump


def test_a_confirmation_token_is_masked_under_any_key() -> None:
    record = ConfirmationTokenManager().issue_token(
        conversation_id="thr_1", tool_name="book", arguments={}, subject_ref=None
    )
    stored = _stored({"ref": f"used {record.token} today"})
    assert "eyJ" not in str(stored)
    assert record.token.rsplit(".", 1)[1] not in str(stored)


@pytest.mark.parametrize(
    "key",
    [
        "text",
        "message",
        "messages",
        "user_text",
        "userText",
        "raw_user_text",
        "output_text",
        "content",
        "query",
        "decomposed_subqueries",
        "summary",
        "note",
        "Authorization",
        "confirmation_token",
        "session-token",
        "full_name",
        "account_or_portal",
        "sender_id_or_url",
        "suspected_identifier",
    ],
)
def test_a_free_text_key_is_marked_and_the_event_is_kept(key: str) -> None:
    ledger = HashChainedAuditLedger()
    event = _append(ledger, {"tier": "T0", "args": {key: "I sell goats in the market"}})
    assert event.payload == {"tier": "T0", "args": {key: AUDIT_OMITTED_MARK}}
    assert ledger.verify_integrity()


def test_ids_codes_and_measurements_stay_readable() -> None:
    payload: dict[str, Any] = {
        "artifact_ids": ["art_01940000-1234-7890-8123-123456789012"],
        "content_digest": "ab" * 32,
        "input_tokens": 120,
        "score": 0.123456789,
        "tool_name": "get_balance",
        "message": None,
        "abstained": False,
    }
    assert _stored(payload) == payload


def test_other_types_become_json_values_deterministically() -> None:
    stored = _stored(
        {
            "at": datetime(2026, 12, 31, 9, 0, tzinfo=UTC),
            "on": date(2026, 12, 31),
            "colour": _Colour.RED,
            "route": _Route.FAST,
            "pair": (1, 2),
            "set": {"b", "a", "c"},
            "rate": Decimal("7.50"),
            "nan": float("nan"),
            "object": object(),
            _Route.FAST: 1,
        }
    )
    assert stored == {
        "at": "2026-12-31T09:00:00+00:00",
        "on": "2026-12-31",
        "colour": 7,
        "route": "fast",
        "pair": [1, 2],
        "set": ["a", "b", "c"],
        "rate": "7.50",
        "nan": "nan",
        "object": "<object>",
        "fast": 1,
    }


def test_keys_that_become_equal_keep_both_values() -> None:
    assert _stored({1: "a", "1": "b"}) == {"1": "a", "1#2": "b"}  # type: ignore[dict-item]


def test_a_payload_that_contains_itself_is_cut_off() -> None:
    loop: dict[str, Any] = {"tier": "T0"}
    loop["self"] = loop
    ledger = HashChainedAuditLedger()
    assert _append(ledger, loop).payload is not None
    assert ledger.verify_integrity()


def test_a_later_change_to_the_callers_dict_does_not_reach_the_log() -> None:
    payload = {"ids": ["a"]}
    ledger = HashChainedAuditLedger()
    event = _append(ledger, payload)
    payload["ids"].append("b")
    assert event.payload == {"ids": ["a"]}
    assert ledger.verify_integrity()


_JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | st.text(st.characters()),
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(st.text(), inner, max_size=4),
    max_leaves=12,
)


# A busy computer draws the payloads slowly. That says nothing about the ledger.
@settings(deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(payload=st.dictionaries(st.text(st.characters()), _JSON, max_size=5))
def test_any_payload_keeps_its_digest_through_the_file(
    tmp_path_factory: pytest.TempPathFactory, payload: dict[str, Any]
) -> None:
    path = tmp_path_factory.mktemp("ledger") / "audit.jsonl"
    event = _append(HashChainedAuditLedger(path), payload)
    (loaded,) = HashChainedAuditLedger(path).events
    assert loaded == event
    assert loaded.payload is not None
    assert compute_canonical_digest(loaded.payload) == loaded.digest


def test_types_and_non_ascii_text_survive_the_file(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    event = _append(
        HashChainedAuditLedger(path),
        {"z": "ضريبة", "a": datetime(2026, 1, 1, tzinfo=UTC), "f": 1e16, "g": 1.0, "s": "\ud800"},
    )
    assert HashChainedAuditLedger(path).events == (event,)


def test_a_changed_payload_fails_verification() -> None:
    ledger = HashChainedAuditLedger()
    event = _append(ledger, {"policy_decision": "DENY"})
    ledger.replace_event_for_testing(
        0, event.model_copy(update={"payload": {"policy_decision": "ALLOW"}})
    )
    assert not ledger.verify_integrity()


def test_a_file_with_a_changed_payload_does_not_load(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    _append(HashChainedAuditLedger(path), {"policy_decision": "DENY"})
    path.write_text(path.read_text("utf-8").replace("DENY", "ALLOW"), "utf-8")
    with pytest.raises(AuditChainIntegrityError):
        HashChainedAuditLedger(path)


@pytest.mark.parametrize("stripped", [0, 1])
@pytest.mark.parametrize("as_null", [False, True])
def test_a_file_with_a_removed_payload_does_not_load(
    tmp_path: Path, stripped: int, as_null: bool
) -> None:
    path = tmp_path / "audit.jsonl"
    ledger = HashChainedAuditLedger(path)
    _append(ledger, {"policy_decision": "DENY"})
    _append(ledger, {})
    lines = [json.loads(line) for line in path.read_text("utf-8").splitlines()]
    del lines[stripped]["payload"]
    if as_null:
        lines[stripped]["payload"] = None
    path.write_text("".join(json.dumps(line) + "\n" for line in lines), "utf-8")
    with pytest.raises(AuditChainIntegrityError):
        HashChainedAuditLedger(path)


def test_an_old_line_with_an_added_payload_does_not_load(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    path.write_text(_old_line(payload={"tier": "T0"}) + "\n", "utf-8")
    with pytest.raises(AuditChainIntegrityError):
        HashChainedAuditLedger(path)


def test_a_log_from_before_payloads_loads_and_continues(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    path.write_text(_old_line() + "\n", "utf-8")
    ledger = HashChainedAuditLedger(path)
    assert ledger.events[0].payload is None
    _append(ledger, {"tier": "T0"})

    reloaded = HashChainedAuditLedger(path)
    assert [event.payload for event in reloaded.events] == [None, {"tier": "T0"}]
    assert reloaded.verify_integrity()


def test_an_old_line_with_a_changed_field_does_not_load(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    path.write_text(_old_line(action="something.else") + "\n", "utf-8")
    with pytest.raises(AuditChainIntegrityError):
        HashChainedAuditLedger(path)


def test_the_forensic_bundle_holds_the_payload() -> None:
    ledger = HashChainedAuditLedger()
    _append(ledger, {"tier": "T0", "message": "hello"})
    bundle = json.loads(json.dumps(ledger.export_forensic_bundle()))
    assert bundle["chain_valid"] is True
    (event,) = bundle["events"]
    assert event["payload"] == {"tier": "T0", "message": AUDIT_OMITTED_MARK}
    assert compute_canonical_digest(event["payload"]) == event["digest"]


@pytest.mark.parametrize(
    "thread_id",
    ("thr_in_sms__211912345678", "thr_100200918", "x_100200918_y", "thr_in_whatsapp_+211912345678"),
)
def test_a_number_inside_an_id_is_masked(thread_id: str) -> None:
    ledger = HashChainedAuditLedger()
    event = ledger.append(
        actor="ssra-agent-runtime",
        action="tool.write.intent",
        resource=f"thread://{thread_id}",
        payload={"thread_id": thread_id},
    )
    assert "912345678" not in repr(event)
    assert "100200918" not in repr(event)
    assert ledger.verify_integrity()


@pytest.mark.parametrize(
    "thread_id", ("thr_web_0b1f7c52", "thr_tied", "thr_2026_12_31", "b_1234567")
)
def test_an_ordinary_id_stays_readable(thread_id: str) -> None:
    event = HashChainedAuditLedger().append(
        actor="a", action="b", resource=f"thread://{thread_id}", payload={"thread_id": thread_id}
    )
    assert event.resource == f"thread://{thread_id}"
    assert event.payload == {"thread_id": thread_id}
