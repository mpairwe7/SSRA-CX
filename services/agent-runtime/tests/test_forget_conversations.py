"""Deleting a chat deletes what the server keeps to continue or replay it."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from typing import Any

import pytest
from ssra_core import AuthLevel, SSRAError
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.main import create_runtime_app
from ssra_testing import AsgiTestClient, make_conversation_event

_QUESTION = "Calculate PAYE on salary 500000 SSP"


def _ask(client: AsgiTestClient, thread_id: str, message: str = _QUESTION) -> dict[str, Any]:
    response = client.post("/v1/turns", json={"message": message, "thread_id": thread_id})
    assert response.status_code == 200
    return response.json()


def _forget(client: AsgiTestClient, *thread_ids: str) -> int:
    return client.post(
        "/v1/conversations/forget", json={"thread_ids": list(thread_ids)}
    ).status_code


def _replay(client: AsgiTestClient, thread_id: str) -> list[dict[str, Any]]:
    return client.get(f"/v1/turns/{thread_id}/replay").json()


def test_a_deleted_conversation_is_gone_and_the_others_stay() -> None:
    client = AsgiTestClient(create_runtime_app(SSRAConversationRuntime()))
    for thread_id in ("thr_deleted", "thr_kept"):
        _ask(client, thread_id)
    assert _replay(client, "thr_deleted")

    assert _forget(client, "thr_deleted") == 200
    assert _forget(client, "thr_deleted", "thr_never_seen") == 200

    assert _replay(client, "thr_deleted") == []
    assert _replay(client, "thr_kept")
    follow_up = "And for 800,000?"
    assert _ask(client, "thr_kept", follow_up)["answer"]["is_estimate"]
    assert not _ask(client, "thr_deleted", follow_up)["answer"]["is_estimate"]


def _just_before_the_turn_is_recorded(
    monkeypatch: pytest.MonkeyPatch, runtime: SSRAConversationRuntime, action: Callable[[], None]
) -> None:
    record_turn = runtime.replay_store.record_turn

    def act_then_record(*args: Any, **kwargs: Any) -> Any:
        action()
        return record_turn(*args, **kwargs)

    monkeypatch.setattr(runtime.replay_store, "record_turn", act_then_record)


def test_an_answer_still_being_written_does_not_bring_the_conversation_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = SSRAConversationRuntime()
    with monkeypatch.context() as during_the_turn:
        _just_before_the_turn_is_recorded(
            during_the_turn, runtime, lambda: runtime.forget_threads(["thr_in_flight"])
        )
        turn = runtime.run_turn(make_conversation_event(_QUESTION, thread_id="thr_in_flight"))
    assert turn.answer.is_estimate

    assert runtime.reconstruct_conversation("thr_in_flight") == []
    follow_up = make_conversation_event("And for 800,000?", thread_id="thr_in_flight")
    assert not runtime.run_turn(follow_up).answer.is_estimate


def test_a_question_that_arrives_after_the_deletion_leaves_nothing() -> None:
    client = AsgiTestClient(create_runtime_app(SSRAConversationRuntime()))
    assert _forget(client, "thr_late") == 200
    assert _ask(client, "thr_late")["answer"]["is_estimate"]
    assert _replay(client, "thr_late") == []


def test_the_audit_log_keeps_its_records_and_holds_no_message() -> None:
    runtime = SSRAConversationRuntime()
    runtime.run_turn(
        make_conversation_event("How is VAT on zanzibar plums paid?", thread_id="thr_a")
    )
    recorded = len(runtime.audit_ledger.events)
    runtime.forget_threads(["thr_a"])
    assert len(runtime.audit_ledger.events) == recorded
    assert runtime.audit_ledger.verify_integrity()
    assert "zanzibar" not in str(runtime.audit_ledger.events)


def test_a_conversation_tied_to_a_taxpayer_is_not_deleted_by_its_id() -> None:
    runtime = SSRAConversationRuntime()
    client = AsgiTestClient(create_runtime_app(runtime))
    _ask(client, "thr_anonymous")
    runtime.run_turn(
        make_conversation_event("Hello", thread_id="thr_bound"),
        auth_level=AuthLevel.OTP_PHONE,
        subject_ref="sub_synthetic_1",
    )
    assert _forget(client, "thr_anonymous", "thr_bound") == 403
    assert _replay(client, "thr_anonymous")


def test_a_taxpayer_tied_to_a_deleted_conversation_stays_tied_to_it() -> None:
    runtime = SSRAConversationRuntime()
    runtime.run_turn(make_conversation_event("Hello", thread_id="thr_reused"))
    runtime.forget_threads(["thr_reused"])
    for subject, allowed in (("sub_synthetic_1", True), ("sub_synthetic_2", False)):
        event = make_conversation_event("Hello", thread_id="thr_reused")
        with nullcontext() if allowed else pytest.raises(SSRAError, match="hijacking"):
            runtime.run_turn(event, auth_level=AuthLevel.OTP_PHONE, subject_ref=subject)


def test_a_conversation_tied_to_a_taxpayer_while_it_is_answered_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = SSRAConversationRuntime()

    def try_to_delete() -> None:
        with pytest.raises(SSRAError, match="tied to a taxpayer"):
            runtime.forget_threads(["thr_bound"])

    _just_before_the_turn_is_recorded(monkeypatch, runtime, try_to_delete)
    runtime.run_turn(
        make_conversation_event("Hello", thread_id="thr_bound"),
        auth_level=AuthLevel.OTP_PHONE,
        subject_ref="sub_synthetic_1",
    )
    assert runtime.get_thread_bound_subjects("thr_bound") == {"sub_synthetic_1"}


@pytest.mark.parametrize(
    "body",
    [
        {"thread_ids": []},
        {"thread_ids": ["x"] * 51},
        {"thread_ids": ["../etc"]},
        {"thread_ids": "thr"},
        {},
    ],
)
def test_a_malformed_request_is_refused(body: dict[str, Any]) -> None:
    client = AsgiTestClient(create_runtime_app(SSRAConversationRuntime()))
    assert 400 <= client.post("/v1/conversations/forget", json=body).status_code < 500
