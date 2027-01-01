"""What a person confirms is what the tool gets, in the conversation where they saw it (ADR-051)."""

from __future__ import annotations

import re
from typing import Any

import pytest
from ssra_core import AuthLevel, ChannelName, GenerativeUIComponentName, SSRAError
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.nodes.action_summary import describe_action
from ssra_runtime.schemas import PendingConfirmation, RuntimeTurnResponse
from ssra_security import compute_action_digest
from ssra_testing import make_conversation_event

OWNER = "sub_owner"
REQUESTS = {
    "report_scam": "Report a scam: +211 999 000 111 asked me for cash at the border",
    "book_appointment": "Book an appointment at the Wau office on 2027-02-03 at 10:00",
    "create_case": "Open a support case about my missing withholding certificate of March",
}


def _turn(
    runtime: SSRAConversationRuntime, message: str, *, max_len: int = 4096, **more: Any
) -> RuntimeTurnResponse:
    return runtime.run_turn(
        make_conversation_event(
            message, thread_id="thr_confirm", channel=ChannelName.SMS, max_len=max_len
        ),
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref=OWNER,
        **more,
    )


def _shown(value: str) -> str:
    """Return the form in which a value is shown. Only the time of an appointment has another one."""
    if not value.startswith("slot_"):
        return value
    year, month, day, clock = value.removeprefix("slot_").split("_")
    return f"{year}-{month}-{day} {clock[:2]}:{clock[2:]}"


@pytest.mark.parametrize("tool", REQUESTS)
def test_the_card_shows_everything_that_is_sent(tool: str, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = SSRAConversationRuntime()
    asked = _turn(runtime, REQUESTS[tool])
    pending = asked.pending_confirmation
    assert pending is not None
    assert pending.tool == tool
    card = asked.answer.ui_component
    assert card is not None
    for value in pending.arguments.values():
        assert _shown(value) in card.props["summary"]
        assert _shown(value) in asked.answer.segments[0].text

    sent: list[dict[str, Any]] = []
    server = runtime.gateway.servers[pending.server]
    call = server.handle_call_tool

    def spy(**request: Any) -> dict[str, Any]:
        sent.append(request["arguments"])
        return call(**request)

    monkeypatch.setattr(server, "handle_call_tool", spy)
    done = _turn(
        runtime,
        REQUESTS[tool],
        confirmation_token=pending.token,
        idempotency_key=pending.idempotency_key,
    )
    assert [artifact.tool for artifact in done.artifacts] == [tool]
    controls = {"confirmation_token", "idempotency_key"}
    [arguments] = [{k: v for k, v in call.items() if k not in controls} for call in sent]
    assert arguments == pending.arguments
    assert card.props["action_digest"] == compute_action_digest(
        tool_name=tool, arguments=arguments, subject_ref=OWNER
    )


@pytest.mark.parametrize(
    "message",
    [
        "Report a scam account number 123456789 demanding cash",
        "Report a scam: they said my TIN 1002001234 is blocked",
        "Open a support case about my TIN 1002001234",
    ],
)
def test_a_number_in_the_message_does_not_hide_the_card(message: str) -> None:
    asked = _turn(SSRAConversationRuntime(), message)
    assert asked.pending_confirmation is not None
    card = asked.answer.ui_component
    assert card is not None
    assert card.name == GenerativeUIComponentName.CONFIRM_ACTION_SHEET
    sent = asked.pending_confirmation.arguments["summary"]
    assert re.search(r"\[number ending in \d{4}\]", sent)
    assert sent in card.props["summary"]
    assert not re.search(r"\d{5}", asked.answer.segments[0].text)


def test_an_argument_without_a_label_is_shown_too() -> None:
    text = describe_action("create_case", {"case_type": "INQUIRY", "iban": "SS00 1234"})
    assert "iban: SS00 1234" in text
    assert describe_action("new_tool", {"amount": 5}).endswith("new_tool. amount: 5.")


def test_an_sms_cuts_only_the_words_of_the_person() -> None:
    pending = _turn(
        SSRAConversationRuntime(), "Open a support case: " + "my slip is lost " * 9, max_len=160
    )
    text = pending.answer.segments[0].text
    assert "Type: INQUIRY." in text
    assert text.endswith("... Please confirm to proceed.")


def _confirm_from(
    runtime: SSRAConversationRuntime, pending: PendingConfirmation, conversation_id: str | None
) -> dict[str, Any]:
    server = runtime.gateway.servers[pending.server]
    token = runtime.gateway.token_service.mint_exchanged_token(
        audience=server.audience,
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref=OWNER,
        conversation_id=conversation_id,
    )
    return server.handle_call_tool(
        tool_name=pending.tool,
        arguments={
            **pending.arguments,
            "confirmation_token": pending.token,
            "idempotency_key": pending.idempotency_key,
        },
        bearer_token=f"Bearer {token}",
    )


def test_the_tool_itself_refuses_a_confirmation_of_another_conversation() -> None:
    """The runtime checks this as well, but the tool must not depend on it."""
    runtime = SSRAConversationRuntime()
    pending = _turn(runtime, REQUESTS["create_case"]).pending_confirmation
    assert pending is not None
    with pytest.raises(SSRAError, match="conversation_id mismatch"):
        _confirm_from(runtime, pending, "thr_other")
    assert _confirm_from(runtime, pending, "thr_confirm")["structuredContent"]["record_id"]


def test_the_runtime_tells_the_tool_the_conversation(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = SSRAConversationRuntime()
    pending = _turn(runtime, REQUESTS["create_case"]).pending_confirmation
    assert pending is not None

    def no_record(_token: str) -> None:
        return None

    monkeypatch.setattr(runtime.gateway.confirmation_manager, "get_record", no_record)
    other = runtime.gateway.confirmation_manager.issue_token(
        conversation_id="thr_other",
        tool_name=pending.tool,
        arguments=pending.arguments,
        subject_ref=OWNER,
    )
    with pytest.raises(SSRAError, match="conversation_id mismatch"):
        _turn(
            runtime,
            REQUESTS["create_case"],
            confirmation_token=other.token,
            idempotency_key=other.idempotency_key,
        )
