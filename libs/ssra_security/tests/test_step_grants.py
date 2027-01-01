"""A grant lets exactly one call pass, and for a few seconds only (ADR-062)."""

from __future__ import annotations

import time
from typing import Any

import pytest
from ssra_core import RiskTier
from ssra_security import GrantFault, GrantRefusedError, PlannedCall, StepGrants
from ssra_security.base64url import b64url_decode_strict, b64url_encode

CALL = PlannedCall("a" * 64, "s2")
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
    assert (grant.plan_digest, grant.step_id) == CALL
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
    assert PlannedCall.alone() != PlannedCall.alone()
