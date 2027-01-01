"""What a turn does with the text of the last helper of a stalled form, sent as a user message.

The helper is a plain string with no action of its own. Its earlier text asked for a person, which is
a handoff. The text of today asks how to contact SSRA, and that question has an answer.
"""

from __future__ import annotations

from ssra_core import HandoffTicket
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.graphs.guided_journey import build_journey_stall_scaffolding
from ssra_runtime.schemas import RuntimeTurnResponse
from ssra_testing import make_conversation_event


def _turn(text: str) -> RuntimeTurnResponse:
    event = make_conversation_event(text=text, thread_id="thr_stalled")
    return SSRAConversationRuntime().run_turn(event)


def _ticket(turn: RuntimeTurnResponse) -> tuple[str, str] | None:
    ticket: HandoffTicket | None = turn.handoff_ticket
    return (ticket.reason, ticket.queue) if ticket is not None else None


def _label() -> str:
    stall = build_journey_stall_scaffolding("s1", "taxpayer_type", 2)
    assert stall is not None
    return stall["helper_actions"][-1]


def test_only_the_earlier_label_asks_for_a_person() -> None:
    now, earlier = _turn(_label()), _turn("Talk to an SSRA officer")
    assert (now.policy_decision, _ticket(now)) == ("ALLOW", None)
    assert (earlier.policy_decision, _ticket(earlier)) == (
        "HANDOFF",
        ("USER_REQUEST", "DOMESTIC_TAX"),
    )


def test_the_label_gets_a_cited_answer_on_how_to_contact_ssra() -> None:
    turn = _turn(_label())
    assert not turn.answer.abstained
    assert turn.citations
    assert "https://etax.nra.gov.ss/" in " ".join(s.text for s in turn.answer.segments)


def test_the_agent_keyword_raises_the_handoff() -> None:
    turn = _turn("AGENT")
    assert turn.policy_decision == "HANDOFF"
    assert _ticket(turn) == ("USER_REQUEST", "DOMESTIC_TAX")
