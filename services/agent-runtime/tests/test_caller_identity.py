"""A request may act for a taxpayer only with a signed identity token (ADR-051).

Reference mode without a key file keeps trusting the request, because the demo, the tests and the
evaluations have no identity provider. As soon as a key file is set, or outside reference mode, the
request itself proves nothing.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from identity_issuer import ISSUER, SyntheticIssuer, write_jwks
from ssra_core import AuthLevel, IntentName, McpErrorCode, RiskTier, SSRAError, utc_now
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.caller_identity import CallerIdentityPolicy
from ssra_runtime.main import create_runtime_app
from ssra_runtime.nodes.confirm import PendingConfirmation, confirm_or_execute_write_node
from ssra_runtime.plan import Goal, Plan, PlanRun, ToolStep
from ssra_runtime.skill_policy import SkillPolicy
from ssra_security import ApprovedStep, ArgumentSource, IdentityRefusedError
from ssra_testing import AsgiTestClient

THREAD = "thr_owner_1"
OWNER = "sub_taxpayer_amina_01"  # The mock ledger has records for this one
QUESTION = "What is my balance?"
CLAIM = {"auth_level": "T1_TIN_BOUND", "subject_ref": OWNER}


@pytest.fixture
def issuer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> SyntheticIssuer:
    issuer = SyntheticIssuer()
    monkeypatch.setenv(
        "SSRA_IDENTITY_JWKS_FILE", str(write_jwks(tmp_path / "jwks.json", issuer.jwk()))
    )
    monkeypatch.setenv("SSRA_IDENTITY_ISSUER", ISSUER)
    return issuer


@pytest.fixture
def runtime() -> SSRAConversationRuntime:
    return SSRAConversationRuntime()


@pytest.fixture
def client(issuer: SyntheticIssuer, runtime: SSRAConversationRuntime) -> AsgiTestClient:
    return AsgiTestClient(create_runtime_app(runtime))


def signed(issuer: SyntheticIssuer, **claims: Any) -> str:
    return issuer.token(sub=claims.pop("sub", OWNER), **claims)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def turn(**extra: Any) -> dict[str, Any]:
    return {"message": QUESTION, "thread_id": THREAD, **extra}


def refusals(runtime: SSRAConversationRuntime) -> list[dict[str, Any]]:
    payloads = [event.payload or {} for event in runtime.audit_ledger.events]
    return [payload for payload in payloads if payload.get("stage") == "identity_check"]


@pytest.mark.parametrize("path", ("/v1/turns", "/v1/agui/stream", "/v1/turns/batch"))
def test_the_request_itself_proves_no_taxpayer(
    client: AsgiTestClient, runtime: SSRAConversationRuntime, path: str
) -> None:
    body = turn(**CLAIM)
    refused = client.post(
        path,
        json={"items": [body]} if path.endswith("batch") else body,
        headers={"X-SSRA-Subject-Ref": OWNER},
    )
    assert refused.status_code == 401
    assert refused.json()["detail"] == "Sign in again to continue."
    assert [event["reason_code"] for event in refusals(runtime)] == ["NO_TOKEN"]
    assert not runtime.get_thread_bound_subjects(THREAD)


def test_a_claim_in_the_header_alone_is_refused_too(client: AsgiTestClient) -> None:
    headers = {"X-SSRA-Subject-Ref": OWNER}
    assert client.post("/v1/turns", json=turn(), headers=headers).status_code == 401


def test_a_signed_token_opens_the_own_records(
    client: AsgiTestClient, runtime: SSRAConversationRuntime, issuer: SyntheticIssuer
) -> None:
    """The body needs no claim. One that says the same as the token is allowed."""
    for claim in ({}, CLAIM):
        answer = client.post("/v1/turns", json=turn(**claim), headers=bearer(signed(issuer)))
        assert answer.status_code == 200
        assert [artifact["server"] for artifact in answer.json()["artifacts"]] == ["ledger"]
    assert runtime.get_thread_bound_subjects(THREAD) == {OWNER}


@pytest.mark.parametrize(
    "claim",
    (
        {"auth_level": "T1_TIN_BOUND", "subject_ref": "sub_victim"},
        {"auth_level": "T3_STEP_UP", "subject_ref": OWNER},
        {"auth_level": "STAFF_PASSKEY", "subject_ref": OWNER},
        {"auth_level": "T1_TIN_BOUND"},
    ),
)
def test_the_body_cannot_ask_for_more_than_the_token_proves(
    client: AsgiTestClient,
    runtime: SSRAConversationRuntime,
    issuer: SyntheticIssuer,
    claim: dict[str, Any],
) -> None:
    refused = client.post("/v1/turns", json=turn(**claim), headers=bearer(signed(issuer)))
    assert refused.status_code == 401
    assert [event["reason_code"] for event in refusals(runtime)] == ["CLAIM_MISMATCH"]


def test_the_header_cannot_name_another_taxpayer_than_the_token(
    client: AsgiTestClient, runtime: SSRAConversationRuntime, issuer: SyntheticIssuer
) -> None:
    headers = {**bearer(signed(issuer)), "X-SSRA-Subject-Ref": "sub_victim"}
    assert client.post("/v1/turns", json=turn(), headers=headers).status_code == 401
    assert [event["reason_code"] for event in refusals(runtime)] == ["CLAIM_MISMATCH"]


def test_a_token_counts_for_its_own_conversation_only(
    client: AsgiTestClient, runtime: SSRAConversationRuntime, issuer: SyntheticIssuer
) -> None:
    headers = bearer(signed(issuer))
    for thread_id in ("thr_other", None):
        body = turn(thread_id=thread_id)
        assert client.post("/v1/turns", json=body, headers=headers).status_code == 401
    batch = {"items": [turn(), turn(thread_id="thr_other")]}
    assert client.post("/v1/turns/batch", json=batch, headers=headers).status_code == 401
    assert {event["reason_code"] for event in refusals(runtime)} == {"THREAD"}
    assert not runtime.get_thread_bound_subjects(THREAD), "nothing of a refused batch may run"


@pytest.mark.parametrize("scheme", ("", "Basic ", "DPoP ", "bearer"))
def test_a_header_that_is_no_bearer_token_is_refused(
    client: AsgiTestClient, issuer: SyntheticIssuer, scheme: str
) -> None:
    headers = {"Authorization": f"{scheme}{signed(issuer)}"}
    assert client.post("/v1/turns", json=turn(), headers=headers).status_code == 401


def test_an_expired_token_does_not_turn_into_an_anonymous_question(
    client: AsgiTestClient, issuer: SyntheticIssuer
) -> None:
    now = int(time.time())
    expired = bearer(signed(issuer, iat=now - 400, exp=now - 100))
    assert client.post("/v1/turns", json=turn(), headers=expired).status_code == 401


def test_a_question_without_a_token_stays_anonymous(client: AsgiTestClient) -> None:
    answer = client.post(
        "/v1/turns", json={"message": "What is the VAT rate?", "thread_id": "thr_public"}
    )
    assert answer.status_code == 200
    assert answer.json()["auth_level"] == "ANONYMOUS"


def test_the_memory_routes_need_the_token_of_their_taxpayer(
    client: AsgiTestClient, runtime: SSRAConversationRuntime, issuer: SyntheticIssuer
) -> None:
    owner = bearer(signed(issuer))
    path = f"/v1/memory/{OWNER}"
    calls = (
        ("POST", f"{path}/consent", {"json": {"consented": True}}),
        ("GET", path, {}),
        ("DELETE", path, {}),
    )
    for method, url, body in calls:

        def status(
            headers: dict[str, str],
            method: str = method,
            url: str = url,
            body: dict[str, Any] = body,
        ) -> int:
            return client.request(method, url, headers=headers, **body).status_code

        assert status({"X-SSRA-Subject-Ref": OWNER}) == 401
        assert status({}) == 401
        assert status(bearer(signed(issuer, sub="sub_other"))) == 403
        assert status(owner | {"X-SSRA-Subject-Ref": "sub_other"}) == 401
        assert status(owner) == 200
    codes = [event["reason_code"] for event in refusals(runtime)]
    assert codes == ["NO_TOKEN", "NO_TOKEN", "SUBJECT", "CLAIM_MISMATCH"] * 3


def test_the_record_of_a_conversation_needs_the_token_of_its_taxpayer(
    client: AsgiTestClient, issuer: SyntheticIssuer
) -> None:
    client.post("/v1/turns", json=turn(), headers=bearer(signed(issuer)))
    path = f"/v1/turns/{THREAD}/replay"
    assert client.get(path, headers={"X-SSRA-Subject-Ref": OWNER}).status_code == 401
    assert client.get(path).status_code == 403
    assert client.get(path, headers=bearer(signed(issuer, sub="sub_other"))).status_code == 403
    assert client.get(path, headers=bearer(signed(issuer, thread_id="thr_x"))).status_code == 401
    answer = client.get(path, headers=bearer(signed(issuer)))
    assert answer.status_code == 200
    assert len(answer.json()) == 1


def test_outside_reference_mode_nobody_is_known_without_a_key_file() -> None:
    policy = CallerIdentityPolicy(None, trusts_request=False)
    anonymous = policy.identify(
        authorization=None,
        thread_id=THREAD,
        auth_level=AuthLevel.ANONYMOUS,
        subject_ref=None,
        header_subject=None,
    )
    assert (anonymous.auth_level, anonymous.subject_ref) == (AuthLevel.ANONYMOUS, None)
    for authorization, subject in ((None, OWNER), ("Bearer a.b.c", None)):
        with pytest.raises(IdentityRefusedError) as refused:
            policy.identify(
                authorization=authorization,
                thread_id=THREAD,
                auth_level=AuthLevel.T1_TIN_BOUND if subject else AuthLevel.ANONYMOUS,
                subject_ref=subject,
                header_subject=None,
            )
        assert refused.value.reason_code == ("NO_TOKEN" if subject else "NO_VERIFIER")


def test_only_reference_mode_without_a_key_file_trusts_the_request(
    issuer: SyntheticIssuer, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert not CallerIdentityPolicy.from_env().trusts_request
    monkeypatch.delenv("SSRA_IDENTITY_JWKS_FILE")
    monkeypatch.delenv("SSRA_IDENTITY_ISSUER")
    assert CallerIdentityPolicy.from_env().trusts_request
    monkeypatch.setenv("SSRA_ENV", "production")
    assert not CallerIdentityPolicy.from_env().trusts_request
    for mode in ("production", "", "Reference stack"):
        monkeypatch.setenv("SSRA_RUNTIME_MODE", mode)
        assert not CallerIdentityPolicy.from_env().trusts_request


def _request_payment_slip(step_up_verified_at: datetime | None) -> SSRAError:
    """Confirm a step-up action. No sentence leads to one yet, so the write node gets it directly."""

    def nothing_to_refuse(*_: object) -> frozenset[str]:
        return frozenset()

    def is_open(*_: object) -> bool:
        return True

    with pytest.MonkeyPatch.context() as patch:
        # No skill has a tool that needs a step-up, so the skill policy would refuse before.
        patch.setattr(SkillPolicy, "refusals", nothing_to_refuse)
        patch.setattr(SkillPolicy, "is_open", is_open)
        return _confirm_payment_slip(step_up_verified_at)


def _confirm_payment_slip(step_up_verified_at: datetime | None) -> SSRAError:
    runtime = SSRAConversationRuntime()
    arguments = {"tax_type": "PAYE", "amount_ssp": "5000.00"}
    token = runtime.gateway.confirmation_manager.issue_token(
        conversation_id="thr_pay",
        tool_name="generate_payment_reference",
        arguments=arguments,
        subject_ref=OWNER,
        approved_step=ApprovedStep(plan_digest="b" * 64, step_id="s1", policy_version="a" * 64),
    )
    pending = PendingConfirmation(
        token=token.token,
        idempotency_key=token.idempotency_key,
        server="payments-info",
        tool="generate_payment_reference",
        arguments=arguments,
        sources=tuple(
            ArgumentSource(name=name, origin="person", data_class="CONFIDENTIAL_TAXPAYER")
            for name in arguments
        ),
        action_digest=token.action_digest,
        summary_text="Payment slip",
    )
    plan = Plan(
        plan_id="pln_pay",
        policy_version="a" * 64,
        goals=(Goal(goal_id="g1", intent=IntentName.GUIDED_FILING_AND_PAYMENT, tier=RiskTier.T3),),
        steps=(
            ToolStep(
                step_id="s1",
                goal_id="g1",
                tool="payments-info.generate_payment_reference",
                tier=RiskTier.T3,
                effect="write",
            ),
        ),
    )
    with pytest.raises(SSRAError) as answer:
        confirm_or_execute_write_node(
            {
                "thread_id": "thr_pay",
                "tier": RiskTier.T3,
                "auth_level": AuthLevel.T3_STEP_UP,
                "subject_ref": OWNER,
                "step_up_verified_at": (
                    step_up_verified_at.timestamp() if step_up_verified_at else None
                ),
                "pending_confirmation": pending,
                "confirmation_token_in": token.token,
                "idempotency_key_in": token.idempotency_key,
                "plan_run": PlanRun(plan),
                "goal_ids": ("g1",),
            },
            runtime.gateway,
            runtime.audit_ledger,
        )
    return answer.value


@pytest.mark.parametrize("age_seconds", (None, 301, -600))
def test_a_step_up_action_needs_a_recent_step_up(age_seconds: int | None) -> None:
    at = None if age_seconds is None else utc_now() - timedelta(seconds=age_seconds)
    assert _request_payment_slip(at).code == McpErrorCode.STEP_UP_REQUIRED


def test_a_recent_step_up_reaches_the_tool() -> None:
    """The tool itself stays closed until SSRA confirms the payment system, so that is the answer."""
    answer = _request_payment_slip(utc_now() - timedelta(seconds=200))
    assert "disabled until SSRA confirms" in answer.message


@pytest.mark.parametrize("path", ("/v1/turns", "/v1/agui/stream", "/v1/turns/batch"))
def test_the_time_of_the_step_up_comes_from_the_token(
    client: AsgiTestClient,
    runtime: SSRAConversationRuntime,
    issuer: SyntheticIssuer,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
) -> None:
    seen: list[Any] = []
    run_turn = runtime.run_turn

    def spy(event: Any, **identity: Any) -> Any:
        seen.append(identity["step_up_verified_at"])
        return run_turn(event, **identity)

    monkeypatch.setattr(runtime, "run_turn", spy)
    signed_in = int(time.time()) - 250
    headers = bearer(signed(issuer, acr="T3_STEP_UP", auth_time=signed_in))
    body = {"items": [turn()]} if path.endswith("batch") else turn()
    assert client.post(path, json=body, headers=headers).status_code == 200
    assert seen == [datetime.fromtimestamp(signed_in, UTC)]
