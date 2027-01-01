"""Only the taxpayer that a conversation is tied to can continue it."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
import ssra_runtime.graphs.conversation as conversation
from ssra_core import AuthLevel, McpErrorCode, SSRAError
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.main import create_runtime_app
from ssra_runtime.schemas import RuntimeTurnResponse
from ssra_testing import AsgiTestClient, make_conversation_event

_BOOKING = "Book an appointment at Juba HQ"
_THREAD = "thr_tied"


def _ask(
    runtime: SSRAConversationRuntime,
    message: str = "Hello",
    *,
    subject_ref: str | None = None,
    thread_id: str = _THREAD,
    auth_level: AuthLevel | None = None,
    **kwargs: Any,
) -> RuntimeTurnResponse:
    usual_level = AuthLevel.ANONYMOUS if subject_ref is None else AuthLevel.T1_TIN_BOUND
    return runtime.run_turn(
        make_conversation_event(message, thread_id=thread_id),
        auth_level=auth_level or usual_level,
        subject_ref=subject_ref,
        **kwargs,
    )


def _refusals(runtime: SSRAConversationRuntime) -> list[dict[str, Any]]:
    return [
        event.payload or {}
        for event in runtime.audit_ledger.events
        if event.action == "conversation.turn.refused"
    ]


def _working_state(runtime: SSRAConversationRuntime) -> str:
    return repr(
        (
            runtime._pending_by_thread,  # pyright: ignore[reportPrivateUsage]
            runtime._workflow_stack_by_thread,  # pyright: ignore[reportPrivateUsage]
            runtime._checkpoint_state_by_thread,  # pyright: ignore[reportPrivateUsage]
            runtime._thread_subject_binding,  # pyright: ignore[reportPrivateUsage]
        )
    )


@pytest.mark.parametrize("auth_level", (AuthLevel.ANONYMOUS, AuthLevel.T1_TIN_BOUND))
@pytest.mark.parametrize("token", (None, "made-up"))
def test_a_caller_without_a_subject_does_not_get_the_pending_confirmation(
    token: str | None, auth_level: AuthLevel
) -> None:
    runtime = SSRAConversationRuntime()
    assert _ask(runtime, _BOOKING, subject_ref="sub_a").pending_confirmation is not None
    before = _working_state(runtime)

    with pytest.raises(SSRAError, match="tied to a taxpayer") as refusal:
        _ask(runtime, auth_level=auth_level, confirmation_token=token, idempotency_key=token)

    assert refusal.value.status_code == 403
    assert "sub_a" not in refusal.value.message
    assert _working_state(runtime) == before
    assert [r["reason_code"] for r in _refusals(runtime)] == ["SUBJECT_MISSING"]


def test_the_refusal_over_http_holds_no_confirmation() -> None:
    runtime = SSRAConversationRuntime()
    pending = _ask(runtime, _BOOKING, subject_ref="sub_a").pending_confirmation
    assert pending is not None
    response = AsgiTestClient(create_runtime_app(runtime)).post(
        "/v1/turns",
        json={"message": "Hello", "thread_id": _THREAD, "confirmation_token": "made-up"},
    )
    assert response.status_code == 403
    assert "pending_confirmation" not in response.json()
    assert pending.token not in str(response.json())


def test_the_taxpayer_can_confirm_after_a_refused_caller() -> None:
    runtime = SSRAConversationRuntime()
    pending = _ask(runtime, _BOOKING, subject_ref="sub_a").pending_confirmation
    assert pending is not None
    with pytest.raises(SSRAError):
        _ask(runtime, confirmation_token="made-up")
    turn = _ask(
        runtime,
        _BOOKING,
        subject_ref="sub_a",
        confirmation_token=pending.token,
        idempotency_key=pending.idempotency_key,
    )
    assert [artifact.tool for artifact in turn.artifacts] == ["book_appointment"]


@pytest.fixture
def evicted_tie(monkeypatch: pytest.MonkeyPatch) -> SSRAConversationRuntime:
    """A runtime where only the replay records still tie the conversation to sub_a."""
    monkeypatch.setattr(conversation, "MAX_TRACKED_RUNTIME_THREADS", 1)
    runtime = SSRAConversationRuntime()
    _ask(runtime, subject_ref="sub_a")
    _ask(runtime, subject_ref="sub_b", thread_id="thr_newer")
    assert _THREAD not in runtime._thread_subject_binding  # pyright: ignore[reportPrivateUsage]
    return runtime


def test_a_conversation_that_the_replay_records_tie_to_a_taxpayer_is_refused_too(
    evicted_tie: SSRAConversationRuntime,
) -> None:
    with pytest.raises(SSRAError, match="tied to a taxpayer"):
        _ask(evicted_tie)


def test_another_taxpayer_does_not_enter_a_conversation_that_the_replay_records_tie(
    evicted_tie: SSRAConversationRuntime,
) -> None:
    with pytest.raises(SSRAError, match="hijacking") as refusal:
        _ask(evicted_tie, subject_ref="sub_c")

    assert refusal.value.code == McpErrorCode.NOT_AUTHORIZED
    assert refusal.value.status_code == 403
    assert "sub_a" not in refusal.value.message
    assert evicted_tie.get_thread_bound_subjects(_THREAD) == {"sub_a"}
    assert [r["reason_code"] for r in _refusals(evicted_tie)] == ["SUBJECT_MISMATCH"]
    event = evicted_tie.audit_ledger.events[-1]
    assert event.action == "conversation.turn.refused"
    assert "sub_a" not in event.model_dump_json()
    assert "sub_c" not in event.model_dump_json()


def test_the_taxpayer_continues_and_replays_a_conversation_that_the_replay_records_tie(
    evicted_tie: SSRAConversationRuntime,
) -> None:
    with pytest.raises(SSRAError):
        _ask(evicted_tie, subject_ref="sub_c")
    assert _ask(evicted_tie, subject_ref="sub_a").answer.segments
    assert evicted_tie._thread_subject_binding == {_THREAD: "sub_a"}  # pyright: ignore[reportPrivateUsage]
    replay = AsgiTestClient(create_runtime_app(evicted_tie)).get(
        f"/v1/turns/{_THREAD}/replay", headers={"X-SSRA-Subject-Ref": "sub_a"}
    )
    assert replay.status_code == 200
    assert [turn["subject_ref"] for turn in replay.json()] == ["sub_a", "sub_a"]


def _once_before(call: Callable[..., Any], action: Callable[[], None]) -> Callable[..., Any]:
    """Wrap *call*, so that *action* happens just before it, the first time only."""
    actions = [action]

    def act_then_call(*args: Any, **kwargs: Any) -> Any:
        while actions:
            actions.pop()()
        return call(*args, **kwargs)

    return act_then_call


def test_a_conversation_keeps_its_tie_while_its_turn_is_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(conversation, "MAX_TRACKED_RUNTIME_THREADS", 1)
    runtime = SSRAConversationRuntime()

    def others_ask() -> None:
        _ask(runtime, subject_ref="sub_b", thread_id="thr_newer")
        with pytest.raises(SSRAError, match="hijacking"):
            _ask(runtime, subject_ref="sub_c")

    record_turn = runtime._record_turn  # pyright: ignore[reportPrivateUsage]
    monkeypatch.setattr(runtime, "_record_turn", _once_before(record_turn, others_ask))
    _ask(runtime, subject_ref="sub_a")
    assert runtime.get_thread_bound_subjects(_THREAD) == {"sub_a"}
    assert len(runtime._thread_subject_binding) == 1  # pyright: ignore[reportPrivateUsage]


def test_an_anonymous_turn_sees_nothing_of_a_taxpayer_who_ties_the_conversation_meanwhile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = SSRAConversationRuntime()

    def the_taxpayer_asks() -> None:
        _ask(runtime, "Calculate PAYE on salary 500000 SSP", subject_ref="sub_a")

    bulkhead = runtime.channel_bulkhead
    monkeypatch.setattr(bulkhead, "acquire", _once_before(bulkhead.acquire, the_taxpayer_asks))
    with pytest.raises(SSRAError, match="tied to a taxpayer") as refusal:
        _ask(runtime, "And for 800,000?")
    assert refusal.value.status_code == 403
    assert [r["reason_code"] for r in _refusals(runtime)] == ["SUBJECT_MISSING"]


def test_safe_mode_does_not_open_a_tied_conversation() -> None:
    runtime = SSRAConversationRuntime()
    _ask(runtime, subject_ref="sub_a")
    runtime.gateway.stop_switches.set_service_level(5, reason="test", by="test")
    with pytest.raises(SSRAError, match="tied to a taxpayer"):
        _ask(runtime)


def test_an_anonymous_conversation_continues_and_can_be_tied_later() -> None:
    runtime = SSRAConversationRuntime()
    for _ in range(2):
        assert _ask(runtime).answer.segments
    assert _ask(runtime, subject_ref="sub_a").answer.segments
    assert _refusals(runtime) == []


def test_a_made_up_token_writes_nothing_in_an_anonymous_conversation() -> None:
    runtime = SSRAConversationRuntime()
    for _ in range(2):
        turn = _ask(
            runtime, _BOOKING, confirmation_token="made-up", idempotency_key="idem_made_up_01"
        )
        assert turn.policy_decision == "STEP_UP"
        assert turn.pending_confirmation is None
        assert turn.artifacts == []


def _tie_during(
    runtime: SSRAConversationRuntime,
    monkeypatch: pytest.MonkeyPatch,
    place: str,
    message: str,
) -> None:
    """Let `sub_a` ask `message` once, while another turn has just reached `place`."""

    def the_taxpayer_asks() -> None:
        _ask(runtime, message, subject_ref="sub_a")

    bulkhead = runtime.channel_bulkhead
    if place == "end of the graph":
        original = conversation.egress_node
        monkeypatch.setattr(conversation, "egress_node", _once_before(original, the_taxpayer_asks))
    elif place == "before the pending confirmation":
        monkeypatch.setattr(bulkhead, "release", _once_before(bulkhead.release, the_taxpayer_asks))
    else:
        # The route for the replay record is chosen after the graph, whose end is the release.
        router = runtime.model_router
        choose = _once_before(router.select_route, the_taxpayer_asks)

        def wait_for_the_next_choice() -> None:
            monkeypatch.setattr(router, "select_route", choose)

        monkeypatch.setattr(
            bulkhead, "release", _once_before(bulkhead.release, wait_for_the_next_choice)
        )


@pytest.mark.parametrize(
    "place", ("end of the graph", "before the pending confirmation", "before the replay record")
)
def test_an_anonymous_turn_changes_nothing_once_a_taxpayer_has_tied_its_conversation(
    monkeypatch: pytest.MonkeyPatch, place: str
) -> None:
    runtime = SSRAConversationRuntime()
    _tie_during(runtime, monkeypatch, place, _BOOKING)

    with pytest.raises(SSRAError, match="tied to a taxpayer") as refusal:
        _ask(runtime, "Calculate withholding tax on a contract of 900000 SSP")

    assert refusal.value.status_code == 403
    assert _refusals(runtime)[-1]["reason_code"] == "SUBJECT_MISSING"
    assert {r.subject_ref for r in runtime.reconstruct_conversation(_THREAD)} == {"sub_a"}
    # The booking still waits for the taxpayer's confirmation.
    assert _THREAD in runtime._pending_by_thread  # pyright: ignore[reportPrivateUsage]


def test_a_taxpayers_follow_up_uses_their_own_calculation(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = SSRAConversationRuntime()
    _tie_during(runtime, monkeypatch, "end of the graph", "Calculate PAYE on salary 500000 SSP")
    with pytest.raises(SSRAError):
        _ask(runtime, "Calculate withholding tax on a contract of 900000 SSP")

    follow_up = _ask(runtime, "And for 800,000?", subject_ref="sub_a")

    undisturbed = SSRAConversationRuntime()
    _ask(undisturbed, "Calculate PAYE on salary 500000 SSP", subject_ref="sub_a")
    expected = _ask(undisturbed, "And for 800,000?", subject_ref="sub_a")
    assert follow_up.answer.numbers == expected.answer.numbers != []


@pytest.mark.parametrize("route", ("/v1/turns", "/v1/turns/batch", "/v1/agui/stream"))
@pytest.mark.parametrize(
    ("body_subject", "header", "status", "reason"),
    [
        ("sub_owner", "sub_other", 403, "SUBJECT_HEADER_MISMATCH"),
        (None, "sub_other", 403, "SUBJECT_HEADER_MISMATCH"),
        ("sub owner|x", "sub owner|x", 400, None),
    ],
)
def test_a_request_that_the_route_refuses_leaves_an_event(
    route: str, body_subject: str | None, header: str, status: int, reason: str | None
) -> None:
    runtime = SSRAConversationRuntime()
    client = AsgiTestClient(create_runtime_app(runtime))
    item = {
        "message": "What is VAT?",
        "thread_id": _THREAD,
        "subject_ref": body_subject,
        "auth_level": "ANONYMOUS" if body_subject is None else "T1_TIN_BOUND",
    }
    body = {"items": [item]} if route.endswith("batch") else item

    response = client.post(route, json=body, headers={"X-SSRA-Subject-Ref": header})

    assert response.status_code == status
    (event,) = [e for e in runtime.audit_ledger.events if e.action == "conversation.turn.refused"]
    assert event.resource == f"thread://{_THREAD}"
    assert event.payload is not None
    assert (event.payload["stage"], event.payload["status_code"]) == ("subject_check", status)
    assert event.payload.get("reason_code") == reason
    assert "sub_o" not in repr(event)
