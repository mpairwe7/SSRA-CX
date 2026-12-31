"""Deleting a chat deletes what the server keeps to continue or replay it."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import nullcontext
from typing import Any

import pytest
import ssra_runtime.graphs.conversation as conversation
import ssra_runtime.replay as replay
from ssra_core import AuthLevel, IntentName, SSRAError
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
    record_turn = runtime._record_turn  # pyright: ignore[reportPrivateUsage]

    def act_then_record(**record: Any) -> None:
        action()
        record_turn(**record)

    monkeypatch.setattr(runtime, "_record_turn", act_then_record)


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


def test_a_deleted_conversation_cannot_be_replayed_before_its_last_answer_ends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = SSRAConversationRuntime()
    client = AsgiTestClient(create_runtime_app(runtime))
    record_turn = runtime._record_turn  # pyright: ignore[reportPrivateUsage]
    replays: list[list[dict[str, Any]]] = []

    def delete_record_then_replay(**record: Any) -> None:
        assert _forget(client, "thr_in_flight") == 200
        record_turn(**record)
        replays.append(_replay(client, "thr_in_flight"))

    monkeypatch.setattr(runtime, "_record_turn", delete_record_then_replay)
    runtime.run_turn(make_conversation_event(_QUESTION, thread_id="thr_in_flight"))
    assert replays == [[]]


def _with_room_for_two_conversations(monkeypatch: pytest.MonkeyPatch) -> SSRAConversationRuntime:
    monkeypatch.setattr(conversation, "MAX_TRACKED_RUNTIME_THREADS", 2)
    monkeypatch.setattr(replay, "MAX_REPLAY_THREADS", 2)
    return SSRAConversationRuntime()


def _ask_as_taxpayer(runtime: SSRAConversationRuntime, thread_id: str, message: str) -> None:
    runtime.run_turn(
        make_conversation_event(message, thread_id=thread_id),
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref=f"sub_synthetic_{thread_id}",
    )


def test_a_stranger_does_not_find_the_booking_of_a_taxpayer_whose_tie_was_dropped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _with_room_for_two_conversations(monkeypatch)
    _ask_as_taxpayer(runtime, "thr_booking", "Book an appointment at Juba HQ")
    for number in range(3):
        _ask_as_taxpayer(runtime, f"thr_newer_{number}", "Hello")
    turn = runtime.run_turn(
        make_conversation_event("Hello", thread_id="thr_booking"),
        confirmation_token="cnf_made_up_token_0000000000",
        idempotency_key="idem_made_up_0001",
    )
    assert turn.intent is not None
    assert turn.intent.intent != IntentName.BOOK_APPOINTMENT
    assert turn.pending_confirmation is None


def test_a_taxpayer_who_keeps_asking_stays_tied(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = _with_room_for_two_conversations(monkeypatch)
    for thread_id in ("thr_active", "thr_a", "thr_active", "thr_b"):
        _ask_as_taxpayer(runtime, thread_id, "Hello")
    with pytest.raises(SSRAError, match="tied to a taxpayer"):
        runtime.forget_threads(["thr_active"])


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
    recorded = runtime.audit_ledger.events
    assert recorded
    runtime.forget_threads(["thr_a"])
    *kept, deletion = runtime.audit_ledger.events
    assert tuple(kept) == recorded
    assert deletion.action == "conversation.thread.forgotten"
    assert deletion.resource == "thread://thr_a"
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
