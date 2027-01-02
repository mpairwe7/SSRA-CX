"""What a person confirms is what the tool gets, in the conversation where they saw it (ADR-052)."""

from __future__ import annotations

import re
from typing import Any

import pytest
from ssra_core import AuthLevel, ChannelName, GenerativeUIComponentName, SSRAError
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.nodes import action_summary
from ssra_runtime.nodes.action_summary import describe_action
from ssra_runtime.schemas import PendingConfirmation, RuntimeTurnResponse
from ssra_security import compute_action_digest
from ssra_testing import make_conversation_event

OWNER = "sub_owner"
WITH_BALANCE = "sub_taxpayer_amina_01"
REQUESTS = {
    "report_scam": "Report a scam: +211 999 000 111 asked me for cash at the border",
    "book_appointment": "Book an appointment at the Wau office on 2027-02-03 at 10:00",
    "create_case": "Open a support case about my missing withholding certificate of March",
}


def _turn(
    runtime: SSRAConversationRuntime,
    message: str,
    *,
    max_len: int = 4096,
    subject_ref: str = OWNER,
    **more: Any,
) -> RuntimeTurnResponse:
    return runtime.run_turn(
        make_conversation_event(
            message, thread_id="thr_confirm", channel=ChannelName.SMS, max_len=max_len
        ),
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref=subject_ref,
        **more,
    )


def _shown(value: str) -> str:
    """Return the form in which a value is shown."""
    if value == "+211-UNVERIFIED-COLLECTOR":
        return "none named"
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


@pytest.mark.parametrize(
    "message",
    [
        "Report a scam: a man at Nimule told me to pay cash to an officer",
        "Report a scam: they told me to vote for their man",
        "Report a scam: قالوا ادفع نقداً للموظف",
        "Report a scam: I was charged 250000000 SSP twice",
    ],
)
def test_words_that_the_assistant_may_not_say_leave_the_card_in_place(message: str) -> None:
    asked = _turn(SSRAConversationRuntime(), message)
    pending, card = asked.pending_confirmation, asked.answer.ui_component
    assert pending is not None
    assert card is not None
    assert card.name == GenerativeUIComponentName.CONFIRM_ACTION_SHEET
    words = pending.arguments["summary"]
    assert words == message
    assert words not in asked.answer.segments[0].text
    for text in (asked.answer.segments[0].text, card.props["summary"]):
        assert (
            f"Your words: {len(words)} characters from your message that I may not repeat here."
            in text
        )


def test_there_is_no_confirmation_without_its_card(monkeypatch: pytest.MonkeyPatch) -> None:
    def say_it(_text: str) -> bool:
        return True

    monkeypatch.setattr(action_summary, "_may_be_said", say_it)
    runtime = SSRAConversationRuntime()
    asked = _turn(runtime, "Report a scam: a man told me to pay cash to an officer")
    assert "NEUTRALITY_GUARD_FAILED" in " ".join(asked.safety_flags)
    assert asked.pending_confirmation is None
    assert "thr_confirm" not in runtime._pending_by_thread  # pyright: ignore[reportPrivateUsage]


@pytest.mark.parametrize(
    ("message", "shown"),
    [
        ("Open a support case: " + "my slip is lost " * 9, "Type: INQUIRY. Words: "),
        ("Report a scam: my TIN 1002001234 " + "is blocked " * 9, "Contact: none named. Words: "),
        (
            "Report a scam account number ABCDEFGHIJ1234567890XYZW " + "they called " * 9,
            "Contact: ABCDEFGHIJ1234567890XYZW. Words: ",
        ),
    ],
)
def test_an_sms_cuts_only_the_words_of_the_person(message: str, shown: str) -> None:
    text = _turn(SSRAConversationRuntime(), message, max_len=160).answer.segments[0].text
    assert len(text) <= 160
    assert shown in text
    assert text.endswith("... Please confirm to proceed.")


@pytest.mark.parametrize(
    ("message", "tool"),
    [
        ("Check my balance and open a support case about it", "create_case"),
        ("Check my balance and book an appointment in Wau", "book_appointment"),
    ],
)
def test_a_second_step_that_writes_has_its_card_behind_the_answer(message: str, tool: str) -> None:
    runtime = SSRAConversationRuntime()
    asked = _turn(runtime, message, subject_ref=WITH_BALANCE)
    pending, card = asked.pending_confirmation, asked.answer.ui_component
    assert pending is not None
    assert card is not None
    assert pending.tool == tool
    assert card.name == GenerativeUIComponentName.CONFIRM_ACTION_SHEET
    assert [artifact.tool for artifact in asked.artifacts] == ["get_balance"]
    answer, question = (segment.text for segment in asked.answer.segments)
    assert "SSP" in answer
    for value in pending.arguments.values():
        assert _shown(value) in question
    assert pending.arguments.get("summary", message) == message
    assert pending.arguments.get("office_code", "WAU_BRANCH") == "WAU_BRANCH"
    done = _turn(
        runtime,
        message,
        subject_ref=WITH_BALANCE,
        confirmation_token=pending.token,
        idempotency_key=pending.idempotency_key,
    )
    assert tool in [artifact.tool for artifact in done.artifacts]


def test_a_second_step_is_asked_in_full_or_the_answer_says_that_it_is_open() -> None:
    """With any room that is left, the question names the action and its details, or it is not there."""
    request = "Check my balance and book an appointment in Wau"
    alone = _turn(SSRAConversationRuntime(), "Check my balance", subject_ref=WITH_BALANCE)
    said = alone.answer.segments[0].text
    outcomes: set[str] = set()
    for room in range(20, 260, 12):
        asked = _turn(
            SSRAConversationRuntime(),
            request,
            max_len=len(said) + 1 + room,
            subject_ref=WITH_BALANCE,
        )
        text = " ".join(segment.text for segment in asked.answer.segments)
        assert len(text) <= len(said) + 1 + room
        assert "your outstanding e-Tax balance is" in text
        assert [artifact.tool for artifact in asked.artifacts] == ["get_balance"]
        if asked.pending_confirmation is None:
            assert "confirmation_token" not in (
                asked.answer.ui_component.props if asked.answer.ui_component else {}
            )
            assert asked.outcome_verified is False
            is_short = text.endswith("Ask for the rest in a new message.")
            assert is_short or "I could not prepare the appointment now." in text
            outcomes.add("in short" if is_short else "named")
        else:
            assert "Appointment, saved here only" in text
            assert "WAU_BRANCH" in text
            outcomes.add("asked")
    assert outcomes == {"in short", "named", "asked"}


def test_a_figure_of_the_person_does_not_stand_beside_the_balance() -> None:
    message = "Check my balance and open a case about a charge of 987654 SSP"
    asked = _turn(SSRAConversationRuntime(), message, subject_ref=WITH_BALANCE)
    pending, card = asked.pending_confirmation, asked.answer.ui_component
    assert pending is not None
    assert card is not None
    assert "987654" in pending.arguments["summary"]
    assert "987654" in card.props["summary"]
    text = " ".join(segment.text for segment in asked.answer.segments)
    assert "987654" not in text
    assert "characters from your message that I may not repeat here" in text


def test_an_action_that_does_not_fit_is_not_asked() -> None:
    for max_len in (70, 120, 150, 180):
        asked = _turn(SSRAConversationRuntime(), REQUESTS["book_appointment"], max_len=max_len)
        text = asked.answer.segments[0].text
        assert len(text) <= max_len
        if asked.pending_confirmation is None:
            assert text.startswith("Nothing was done.")
        else:
            assert "Office: WAU_BRANCH. Time: 2027-02-03 09:00." in text
    assert asked.pending_confirmation is not None


@pytest.mark.parametrize(
    "hidden", ["\u061c", "\u00ad", "\u2062", "\u2028", "\x1b", "\x08", "\u202e", "\x85", "\n"]
)
def test_the_tool_gets_no_character_that_the_card_cannot_show(hidden: str) -> None:
    pending = _turn(
        SSRAConversationRuntime(), f"Open a support case about my {hidden}lost slip"
    ).pending_confirmation
    assert pending is not None
    assert pending.arguments["summary"] == "Open a support case about my lost slip"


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
    for conversation_id in ("thr_other", None):
        with pytest.raises(SSRAError, match="conversation_id mismatch"):
            _confirm_from(runtime, pending, conversation_id)
    done = _confirm_from(runtime, pending, "thr_confirm")
    assert done["structuredContent"]["record_id"]
    assert _confirm_from(runtime, pending, "thr_confirm") == done, "a repeated call is answered"
    with pytest.raises(SSRAError) as refused:
        _confirm_from(runtime, pending, "thr_other")
    assert refused.value.status_code == 403


def test_two_conversations_never_share_one_earlier_result() -> None:
    """Both ids may hold a colon, so two different pairs read the same when a colon joins them."""
    runtime = SSRAConversationRuntime()
    asked = runtime.run_turn(
        make_conversation_event(REQUESTS["create_case"], thread_id="thr_a:b"),
        auth_level=AuthLevel.T1_TIN_BOUND,
        subject_ref=OWNER,
    )
    pending = asked.pending_confirmation
    assert pending is not None
    assert _confirm_from(runtime, pending, "thr_a:b")["structuredContent"]["record_id"]
    other = pending.model_copy(update={"idempotency_key": f"b:{pending.idempotency_key}"})
    with pytest.raises(SSRAError) as refused:
        _confirm_from(runtime, other, "thr_a")
    assert refused.value.status_code == 403


def test_the_runtime_tells_the_tool_the_conversation(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = SSRAConversationRuntime()
    pending = _turn(runtime, REQUESTS["create_case"]).pending_confirmation
    assert pending is not None

    def no_record(_token: str) -> None:
        return None

    monkeypatch.setattr(runtime.gateway.confirmation_manager, "get_record", no_record)

    def confirmed(*_: object) -> bool:
        return True  # Otherwise the step policy refuses the call before the tool sees it.

    monkeypatch.setattr(runtime.gateway, "is_confirmed", confirmed)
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
