"""A grant lets exactly one call pass, and for a few seconds only (ADR-062, ADR-067)."""

from __future__ import annotations

import json
import time
from typing import Any

import pytest
from pydantic import ValidationError
from ssra_core import IntentName, RiskTier
from ssra_security import (
    ArgumentSource,
    GrantFault,
    GrantRefusedError,
    PlannedCall,
    StepGrants,
    step_grants,
)
from ssra_security.base64url import b64url_decode_strict, b64url_encode

SOURCES = (
    ArgumentSource(name="tax_type", origin="person", data_class="PUBLIC"),
    ArgumentSource(name="year", origin="tool:ledger.list_payments", data_class="INTERNAL"),
)
CALL = PlannedCall("a" * 64, "s2", IntentName.GET_BALANCE, SOURCES)
THE_CALL: dict[str, Any] = {
    "tool": "ledger.get_balance",
    "tier": RiskTier.T1,
    "arguments": {"tax_type": "PAYE", "year": 2026},
    "subject_ref": "sub_owner",
}


@pytest.fixture
def grants() -> StepGrants:
    return StepGrants("t" * 32)


def fault_of(grants: StepGrants, signed: object, **other: Any) -> GrantFault:
    with pytest.raises(GrantRefusedError) as refused:
        grants.check(signed, **{**THE_CALL, **other})
    return refused.value.fault


def test_a_grant_passes_for_its_call_in_any_order_of_the_arguments(grants: StepGrants) -> None:
    signed = grants.sign(CALL, **THE_CALL)
    other_order: dict[str, Any] = {
        **THE_CALL,
        "arguments": {"year": 2026, "tax_type": "PAYE"},
    }
    grant = StepGrants("t" * 32).check(signed, **other_order)
    assert (grant.plan_digest, grant.step_id, grant.intent, grant.arguments) == CALL
    assert grants.sign(CALL, **THE_CALL) != signed, "each grant has its own id"


@pytest.mark.parametrize(
    "other",
    [
        {"tool": "ledger.get_filing_status"},
        {"tier": RiskTier.T2},
        {"arguments": {"tax_type": "VAT", "year": 2026}},
        {"arguments": {}},
        {"subject_ref": "sub_somebody_else"},
        {"subject_ref": None},
    ],
)
def test_a_grant_passes_for_no_other_call(grants: StepGrants, other: dict[str, Any]) -> None:
    assert fault_of(grants, grants.sign(CALL, **THE_CALL), **other) is GrantFault.OTHER_CALL


def test_a_public_tool_is_not_bound_to_a_taxpayer(grants: StepGrants) -> None:
    public: dict[str, Any] = {**THE_CALL, "tool": "knowledge.search_knowledge", "tier": RiskTier.T0}
    signed = grants.sign(CALL, **public)
    public["subject_ref"] = None
    assert grants.check(signed, **public).tool == public["tool"]


def test_a_grant_from_another_key_or_with_another_text_is_not_genuine(grants: StepGrants) -> None:
    signed = grants.sign(CALL, **THE_CALL)
    body, mac = signed.split(".")
    changed = b64url_encode(b64url_decode_strict(body).replace(b"s2", b"s3"))
    forged = [StepGrants("u" * 32).sign(CALL, **THE_CALL), f"{changed}.{mac}", body, f"{signed}.x"]
    for bad in [*forged, "", "a.b", 7, {"grant": signed}, "é.é"]:
        assert fault_of(grants, bad) is GrantFault.NOT_GENUINE
    assert fault_of(grants, None) is GrantFault.MISSING


def test_a_grant_ends_and_may_not_come_from_the_future(
    grants: StepGrants, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = time.time()
    signed = grants.sign(CALL, **THE_CALL)
    for seconds, is_good in ((0, True), (14, True), (21, False), (-4, True), (-7, False)):
        monkeypatch.setattr(time, "time", lambda later=seconds: now + later)
        if is_good:
            assert grants.check(signed, **THE_CALL)
        else:
            assert fault_of(grants, signed) is GrantFault.EXPIRED


def test_a_grant_shows_neither_the_taxpayer_nor_the_arguments(grants: StepGrants) -> None:
    body = b64url_decode_strict(grants.sign(CALL, **THE_CALL).split(".")[0]).decode()
    assert "sub_owner" not in body
    assert "PAYE" not in body
    first, other = (StepGrants(key * 32).sign(CALL, **THE_CALL) for key in "tu")
    digests = {
        b64url_decode_strict(s.split(".")[0]).split(b"call_digest")[1][:70] for s in (first, other)
    }
    assert len(digests) == 2, "without the key, nobody can find the arguments by trying"


def test_without_a_token_there_is_no_key() -> None:
    with pytest.raises(ValueError, match="token"):
        StepGrants("")


def test_a_call_without_a_plan_counts_by_itself() -> None:
    intent = IntentName.KNOWLEDGE_QA
    assert PlannedCall.alone(intent, ()) != PlannedCall.alone(intent, ())


@pytest.mark.parametrize("origin", ["", "PERSON", "tool:", "tool:ledger", "somebody", "person "])
def test_an_origin_that_nobody_knows_cannot_be_stated(origin: str) -> None:
    with pytest.raises(ValidationError):
        ArgumentSource(name="year", origin=origin, data_class="PUBLIC")


def test_a_grant_that_leaves_out_the_intent_or_the_origins_is_not_genuine(
    grants: StepGrants, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A runtime that is older than the gateway signs such a grant, also with the right key."""
    body = json.loads(b64url_decode_strict(grants.sign(CALL, **THE_CALL).split(".")[0]))
    sign = grants._mac  # pyright: ignore[reportPrivateUsage]
    for field in ("intent", "arguments"):
        less = json.dumps({k: v for k, v in body.items() if k != field}).encode()
        signed = f"{b64url_encode(less)}.{b64url_encode(sign(less))}"
        assert fault_of(grants, signed) is GrantFault.NOT_GENUINE
    monkeypatch.setattr(step_grants, "_KEY_CONTEXT", b"ssra step grant v1")
    assert fault_of(grants, StepGrants("t" * 32).sign(CALL, **THE_CALL)) is GrantFault.NOT_GENUINE
