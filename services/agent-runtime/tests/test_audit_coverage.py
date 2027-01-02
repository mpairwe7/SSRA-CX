"""Refused turns, deletions and tool writes leave audit events that hold codes and ids only."""

from __future__ import annotations

import logging
from typing import Any

import pytest
from ssra_core import AuthLevel, ChannelName, McpErrorCode, SSRAError
from ssra_core.logging_config import redact_log_pii_text
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.nodes import confirm_or_execute_write_node
from ssra_runtime.safety_replies import SafetyReply, safety_reply
from ssra_runtime.schemas import PendingConfirmation, RuntimeTurnResponse, ToolArtifact
from ssra_security import AuditEvent, HashChainedAuditLedger, StopKind
from ssra_testing import make_conversation_event

_BOOKING = "Book an appointment at Juba HQ"
_REFUSED = "conversation.turn.refused"
_INTENT = "tool.write.intent"
_OUTCOME = "tool.write.outcome"


class _FailingLedger(HashChainedAuditLedger):
    """A ledger that cannot store events of one action."""

    def __init__(self, failing_action: str) -> None:
        super().__init__()
        self.failing_action = failing_action

    def append(self, *, action: str, **kwargs: Any) -> AuditEvent:
        if action == self.failing_action:
            raise OSError("synthetic storage failure")
        return super().append(action=action, **kwargs)


def _events(runtime: SSRAConversationRuntime, action: str) -> list[AuditEvent]:
    return [event for event in runtime.audit_ledger.events if event.action == action]


def _ask(
    runtime: SSRAConversationRuntime,
    message: str = "Hello",
    *,
    subject_ref: str | None = None,
    thread_id: str = "thr_audit",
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


# Refused turns


def test_a_subject_mismatch_is_recorded_without_the_foreign_subject() -> None:
    runtime = SSRAConversationRuntime()
    _ask(runtime, subject_ref="sub_owner")
    with pytest.raises(SSRAError, match="hijacking"):
        _ask(runtime, "zanzibar plums", subject_ref="sub_foreign")

    (event,) = _events(runtime, _REFUSED)
    assert event.resource == "thread://thr_audit"
    assert event.on_behalf_of is None
    assert event.payload == {
        "error_code": "NOT_AUTHORIZED",
        "status_code": 403,
        "stage": "thread_access",
        "reason_code": "SUBJECT_MISMATCH",
        "channel": "web",
        "is_spoken": False,
        "auth_level": "T1_TIN_BOUND",
    }
    assert "sub_foreign" not in event.model_dump_json()
    assert "zanzibar" not in event.model_dump_json()
    assert runtime.audit_ledger.verify_integrity()


def test_an_unsafe_thread_id_is_recorded_without_its_value() -> None:
    runtime = SSRAConversationRuntime()
    with pytest.raises(SSRAError, match="malformed thread_id"):
        _ask(runtime, thread_id="../etc/zanzibar")
    (event,) = _events(runtime, _REFUSED)
    assert event.resource == "thread://<unsafe-id>"
    assert event.payload is not None
    assert event.payload["stage"] == "thread_id_check"
    assert event.payload["status_code"] == 400
    assert "zanzibar" not in event.model_dump_json()


@pytest.mark.parametrize(
    ("subject_ref", "auth_level", "status_code"),
    (("../etc/zanzibar", AuthLevel.T1_TIN_BOUND, 400), ("sub_owner", AuthLevel.ANONYMOUS, 401)),
)
def test_a_subject_that_fails_its_check_is_not_recorded(
    subject_ref: str, auth_level: AuthLevel, status_code: int
) -> None:
    runtime = SSRAConversationRuntime()
    _ask(runtime, subject_ref="sub_owner")
    with pytest.raises(SSRAError):
        _ask(runtime, subject_ref=subject_ref, auth_level=auth_level)
    (event,) = _events(runtime, _REFUSED)
    assert event.payload is not None
    assert event.payload["stage"] == "subject_check"
    assert event.payload["status_code"] == status_code
    assert event.on_behalf_of is None
    assert subject_ref not in event.model_dump_json()


def test_an_error_inside_the_turn_names_the_taxpayer_of_the_conversation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = SSRAConversationRuntime()
    error = SSRAError(McpErrorCode.RATE_LIMITED, "about zanzibar", status_code=429)

    def refuse(_channel: ChannelName) -> None:
        raise error

    monkeypatch.setattr(runtime.channel_bulkhead, "acquire", refuse)
    with pytest.raises(SSRAError) as raised:
        _ask(runtime, subject_ref="sub_owner")
    assert raised.value is error
    (event,) = _events(runtime, _REFUSED)
    assert event.on_behalf_of == "sub_owner"
    assert event.payload is not None
    assert event.payload["error_code"] == "RATE_LIMITED"
    assert event.payload["stage"] == "turn"
    assert "zanzibar" not in event.model_dump_json()


def test_an_unexpected_error_is_recorded_by_its_class_name_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = SSRAConversationRuntime()

    def fail(_channel: ChannelName) -> None:
        raise ZeroDivisionError("zanzibar")

    monkeypatch.setattr(runtime.channel_bulkhead, "acquire", fail)
    with pytest.raises(ZeroDivisionError):
        _ask(runtime)
    (event,) = _events(runtime, _REFUSED)
    assert event.payload is not None
    assert event.payload["error_code"] == "INTERNAL_ERROR"
    assert event.payload["exception_class"] == "ZeroDivisionError"
    assert "zanzibar" not in event.model_dump_json()


def _fail(*_args: object, **_kwargs: object) -> None:
    raise OSError("synthetic failure about zanzibar")


@pytest.mark.parametrize("subject_ref", (None, "sub_owner"))
def test_an_access_check_that_breaks_is_not_recorded_as_a_wrong_caller(
    subject_ref: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = SSRAConversationRuntime()
    monkeypatch.setattr(runtime.replay_store, "get_bound_subjects", _fail)
    with pytest.raises(OSError, match="synthetic"):
        _ask(runtime, subject_ref=subject_ref)
    (event,) = _events(runtime, _REFUSED)
    assert event.on_behalf_of is None
    assert event.payload == {
        "error_code": "INTERNAL_ERROR",
        "status_code": 500,
        "stage": "thread_access",
        "channel": "web",
        "is_spoken": False,
        "auth_level": "ANONYMOUS" if subject_ref is None else "T1_TIN_BOUND",
        "exception_class": "OSError",
    }


def test_an_error_after_the_answer_is_recorded_too(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = SSRAConversationRuntime()
    runtime.forget_threads(["thr_audit"])
    monkeypatch.setattr(runtime.checkpointer, "delete_thread", _fail)
    with pytest.raises(OSError, match="synthetic"):
        _ask(runtime)
    (event,) = _events(runtime, _REFUSED)
    assert event.resource == "thread://thr_audit"
    assert event.payload is not None
    assert event.payload["stage"] == "turn"
    assert event.payload["exception_class"] == "OSError"
    assert "zanzibar" not in event.model_dump_json()


def _errors(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [record for record in caplog.records if record.levelno == logging.ERROR]


def test_the_refusal_reaches_the_caller_when_the_ledger_fails(
    caplog: pytest.LogCaptureFixture,
) -> None:
    runtime = SSRAConversationRuntime(audit_ledger=_FailingLedger(_REFUSED))
    with (
        caplog.at_level(logging.ERROR, logger="ssra.audit"),
        pytest.raises(SSRAError, match="malformed thread_id"),
    ):
        _ask(runtime, thread_id="../etc/zanzibar")
    (record,) = _errors(caplog)
    assert _REFUSED in record.getMessage()
    assert "zanzibar" not in record.getMessage()


# Deletions


def test_a_deletion_leaves_its_event_and_the_earlier_ones_but_no_text() -> None:
    runtime = SSRAConversationRuntime()
    _ask(runtime, "How is VAT on zanzibar plums paid?")
    earlier = runtime.audit_ledger.events
    assert earlier

    runtime.forget_threads(["thr_audit", "thr_never_seen", "thr_audit"])

    assert runtime.audit_ledger.events[: len(earlier)] == earlier
    assert [
        (event.resource, event.payload)
        for event in _events(runtime, "conversation.thread.forgotten")
    ] == [
        ("thread://thr_audit", {"replay_record_count": 1}),
        ("thread://thr_never_seen", {"replay_record_count": 0}),
    ]
    assert runtime.replay_store.reconstruct_thread("thr_audit") == []
    for held in (
        runtime._pending_by_thread,  # pyright: ignore[reportPrivateUsage]
        runtime._workflow_stack_by_thread,  # pyright: ignore[reportPrivateUsage]
        runtime._checkpoint_state_by_thread,  # pyright: ignore[reportPrivateUsage]
    ):
        assert "thr_audit" not in held

    _ask(runtime, "Late question about zanzibar plums")
    assert runtime.replay_store.reconstruct_thread("thr_audit") == []
    assert "zanzibar" not in str([event.payload for event in runtime.audit_ledger.events])
    assert runtime.audit_ledger.verify_integrity()


def test_a_refused_deletion_is_recorded_and_deletes_nothing() -> None:
    runtime = SSRAConversationRuntime()
    _ask(runtime, thread_id="thr_anonymous")
    _ask(runtime, thread_id="thr_tied", subject_ref="sub_owner")
    with pytest.raises(SSRAError, match="tied to a taxpayer"):
        runtime.forget_threads(["thr_anonymous", "thr_tied"])
    (event,) = _events(runtime, "conversation.thread.forget_refused")
    assert event.resource == "thread://thr_tied"
    assert event.on_behalf_of is None
    assert event.payload == {"reason_code": "THREAD_TIED_TO_SUBJECT", "count": 2}
    assert _events(runtime, "conversation.thread.forgotten") == []
    assert runtime.replay_store.reconstruct_thread("thr_anonymous")


def test_a_refused_deletion_stays_refused_when_the_ledger_fails() -> None:
    ledger = _FailingLedger("conversation.thread.forget_refused")
    runtime = SSRAConversationRuntime(audit_ledger=ledger)
    _ask(runtime, subject_ref="sub_owner")
    with pytest.raises(SSRAError, match="tied to a taxpayer"):
        runtime.forget_threads(["thr_audit"])


def test_nothing_is_deleted_without_its_event() -> None:
    ledger = _FailingLedger("conversation.thread.forgotten")
    runtime = SSRAConversationRuntime(audit_ledger=ledger)
    _ask(runtime)
    with pytest.raises(OSError, match="synthetic"):
        runtime.forget_threads(["thr_audit"])
    assert runtime.replay_store.reconstruct_thread("thr_audit")
    ledger.failing_action = ""
    runtime.forget_threads(["thr_audit"])
    assert runtime.replay_store.reconstruct_thread("thr_audit") == []


def test_a_deletion_that_fails_half_way_has_an_event_for_each_conversation_that_is_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = SSRAConversationRuntime()
    threads = ["thr_first", "thr_failing", "thr_last"]
    for thread_id in threads:
        _ask(runtime, thread_id=thread_id)
    delete_thread = runtime.checkpointer.delete_thread

    def fail_on_the_second(thread_id: str) -> None:
        if thread_id == "thr_failing":
            _fail()
        delete_thread(thread_id)

    with monkeypatch.context() as during_the_failure:
        during_the_failure.setattr(runtime.checkpointer, "delete_thread", fail_on_the_second)
        with pytest.raises(OSError, match="synthetic"):
            runtime.forget_threads(threads)

    gone = [tid for tid in threads if not runtime.reconstruct_conversation(tid)]
    assert gone == ["thr_first", "thr_failing"]
    assert [event.resource for event in _events(runtime, "conversation.thread.forgotten")] == [
        f"thread://{tid}" for tid in gone
    ]
    runtime.forget_threads(threads)
    assert [tid for tid in threads if runtime.replay_store.reconstruct_thread(tid)] == []


# Tool writes


def _count_calls(
    monkeypatch: pytest.MonkeyPatch, runtime: SSRAConversationRuntime, *, seen: list[int]
) -> None:
    """Note for each gateway call how many intent events the ledger held when it began."""
    invoke_tool = runtime.gateway.invoke_tool

    def counted(**kwargs: Any) -> ToolArtifact:
        seen.append(len(_events(runtime, _INTENT)))
        return invoke_tool(**kwargs)

    monkeypatch.setattr(runtime.gateway, "invoke_tool", counted)


def _stage(runtime: SSRAConversationRuntime, message: str = _BOOKING) -> PendingConfirmation:
    pending = _ask(runtime, message, subject_ref="sub_owner").pending_confirmation
    assert pending is not None
    return pending


def _confirm(
    runtime: SSRAConversationRuntime, pending: PendingConfirmation, message: str = _BOOKING
) -> RuntimeTurnResponse:
    return _ask(
        runtime,
        message,
        subject_ref="sub_owner",
        confirmation_token=pending.token,
        idempotency_key=pending.idempotency_key,
    )


@pytest.mark.parametrize(
    ("message", "server", "tool", "result_status"),
    (
        (_BOOKING, "appointments", "book_appointment", "CONFIRMED"),
        ("Please open a support case for my eTax receipt", "cases", "create_case", "OPEN"),
        (
            "Report a scam caller demanding cash",
            "official-channels",
            "report_scam",
            "NOT_SAVED_NOT_FORWARDED",
        ),
    ),
)
def test_a_write_has_an_intent_before_it_and_an_outcome_after_it(
    message: str, server: str, tool: str, result_status: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = SSRAConversationRuntime()
    pending = _stage(runtime, message)
    assert _events(runtime, _INTENT) == []
    seen: list[int] = []
    _count_calls(monkeypatch, runtime, seen=seen)
    turn = _confirm(runtime, pending, message)

    assert seen == [1]
    (intent,) = _events(runtime, _INTENT)
    (outcome,) = _events(runtime, _OUTCOME)
    assert intent.payload is not None
    assert outcome.payload is not None
    common: dict[str, Any] = {
        "tool": tool,
        "server": server,
        "tier": "T2",
        "thread_id": "thr_audit",
    }
    reference = intent.payload["confirmation_ref"]
    (staged, _) = _events(runtime, "conversation.turn.egress")
    assert staged.payload is not None
    plan = staged.payload["plan_trace"]
    (step,) = plan["plan"]["steps"]
    common["approved_step"] = {
        "plan_digest": plan["digest"],
        "step_id": step["step_id"],
        "policy_version": plan["plan"]["policy_version"],
    }
    assert intent.payload == {**common, "confirmation_ref": reference}
    assert len(reference) == 16
    assert reference not in pending.token
    assert outcome.payload == {
        **common,
        "confirmation_ref": reference,
        "intent_event_id": intent.id,
        "status": "ok",
        "result_status": result_status,
        "record_id": turn.artifacts[0].structured_content["record_id"],
    }
    for event in (intent, outcome):
        assert event.on_behalf_of == "sub_owner"
        assert event.resource == "thread://thr_audit"
        assert pending.token not in event.model_dump_json()


def test_no_write_happens_without_its_intent_event(monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = _FailingLedger(_INTENT)
    runtime = SSRAConversationRuntime(audit_ledger=ledger)
    pending = _stage(runtime)
    seen: list[int] = []
    _count_calls(monkeypatch, runtime, seen=seen)
    with pytest.raises(SSRAError) as raised:
        _confirm(runtime, pending)
    assert raised.value.status_code == 503
    assert raised.value.code == McpErrorCode.UPSTREAM_UNAVAILABLE
    assert seen == []
    assert _events(runtime, _OUTCOME) == []

    ledger.failing_action = ""
    assert _confirm(runtime, pending).artifacts, "the unused confirmation is still valid"


def test_a_node_without_a_ledger_does_not_write() -> None:
    runtime = SSRAConversationRuntime()
    pending = _stage(runtime)
    with pytest.raises(SSRAError) as raised:
        confirm_or_execute_write_node(
            {
                "thread_id": "thr_audit",
                "tier": pending_tier(runtime),
                "auth_level": AuthLevel.T1_TIN_BOUND,
                "subject_ref": "sub_owner",
                "pending_confirmation": pending,
                "confirmation_token_in": pending.token,
                "idempotency_key_in": pending.idempotency_key,
            },
            runtime.gateway,
        )
    assert raised.value.status_code == 503
    record = runtime.gateway.confirmation_manager.get_record(pending.token)
    assert record is not None
    assert record.used_at is None


def pending_tier(runtime: SSRAConversationRuntime) -> Any:
    return runtime._pending_by_thread["thr_audit"][2]  # pyright: ignore[reportPrivateUsage]


def test_a_failed_write_records_its_error_code() -> None:
    runtime = SSRAConversationRuntime()
    pending = _stage(runtime)
    runtime.gateway.stop_switches.stop(
        StopKind.TOOL, "appointments.book_appointment", reason="test", by="test"
    )
    with pytest.raises(SSRAError, match="is stopped"):
        _confirm(runtime, pending)
    (outcome,) = _events(runtime, _OUTCOME)
    assert outcome.payload is not None
    assert outcome.payload["status"] == "UPSTREAM_UNAVAILABLE"
    assert outcome.payload["result_status"] is None
    assert outcome.payload["record_id"] is None
    assert len(_events(runtime, _REFUSED)) == 1


@pytest.mark.parametrize("status", ("Paid by Amina", "x" * 65, "", 7, None, ["OPEN"]))
def test_a_result_that_is_no_code_stays_out_of_the_audit_log(
    status: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = SSRAConversationRuntime()
    pending = _stage(runtime)
    invoke = runtime.gateway.invoke_tool

    def with_other_status(**call: Any) -> Any:
        artifact = invoke(**call)
        artifact.structured_content["status"] = status
        return artifact

    monkeypatch.setattr(runtime.gateway, "invoke_tool", with_other_status)
    _confirm(runtime, pending)
    (outcome,) = _events(runtime, _OUTCOME)
    assert outcome.payload is not None
    assert outcome.payload["status"] == "ok"
    assert outcome.payload["result_status"] is None


def test_a_write_whose_outcome_is_not_stored_is_still_returned(
    caplog: pytest.LogCaptureFixture,
) -> None:
    runtime = SSRAConversationRuntime(audit_ledger=_FailingLedger(_OUTCOME))
    pending = _stage(runtime)
    with caplog.at_level(logging.ERROR, logger="ssra.audit"):
        turn = _confirm(runtime, pending)
    assert [artifact.tool for artifact in turn.artifacts] == ["book_appointment"]
    (intent,) = _events(runtime, _INTENT)
    (record,) = _errors(caplog)
    # The log masks long numbers, and the last group of a random id can look like one.
    assert redact_log_pii_text(intent.id) in record.getMessage()


# Words


@pytest.mark.parametrize("max_len", (160, 4096))
@pytest.mark.parametrize("paused", (True, False))
def test_safe_mode_promises_no_callback(paused: bool, max_len: int) -> None:
    runtime = SSRAConversationRuntime()
    switches = runtime.gateway.stop_switches
    if paused:
        switches.stop(StopKind.CHANNEL, "web", reason="test", by="test")
    else:
        switches.set_service_level(5, reason="test", by="test")
    turn = runtime.run_turn(
        make_conversation_event("Hello", thread_id="thr_audit", max_len=max_len)
    )
    text = turn.answer.segments[0].text
    assert len(text) <= max_len
    assert "queued" not in text
    assert "An SSRA officer has to handle" in text or "an SSRA officer has to handle" in text
    assert text.endswith(safety_reply(SafetyReply.CONTACT_SSRA, turn.locale))
    ticket = turn.handoff_ticket
    assert ticket is not None
    assert (ticket.reason, ticket.queue, ticket.priority) == (
        "GUARD_FALLBACK",
        "DOMESTIC_TAX",
        "HIGH",
    )
    code = turn.safety_flags[0]
    assert ticket.summary == (
        f"Safe-mode fallback ({code}): an SSRA officer has to handle this request."
    )
