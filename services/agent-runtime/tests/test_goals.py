"""A person who asks for a person is understood, and a second request in one message is found."""

from __future__ import annotations

import time
from collections.abc import Callable

import pytest
from ssra_core import IntentName, LocaleCode
from ssra_runtime import SSRAConversationRuntime
from ssra_runtime.nodes.goals import FoundGoal, find_goals
from ssra_runtime.nodes.person_requests import asks_for_a_person
from ssra_runtime.nodes.understand import classify_intent_deterministic, understand_node
from ssra_runtime.safety_replies import SafetyReply, safety_reply
from ssra_testing import make_conversation_event


def _goals(text: str, locale: LocaleCode = LocaleCode.EN) -> tuple[FoundGoal, ...]:
    primary = understand_node({"raw_user_text": text, "locale": locale})["intent"]
    return find_goals(text, primary, locale=locale).goals


def _names(text: str, locale: LocaleCode = LocaleCode.EN) -> list[str]:
    return [goal.intent.intent.value for goal in _goals(text, locale)]


@pytest.mark.parametrize(
    "text",
    [
        "Connect me to a human officer",
        "I want to speak to a person",
        "Can I talk to an officer please",
        "Call me back",
        "I log in and nothing works so please put me through to a human",
        "I do not understand this. Please get me an officer",
        "I don't want to talk to a robot",
        "somebody real please, not a robot",
        "customer service agent",
        "AGENT",
        "Why don't you connect me to an officer?",
        "I want SSRA to call me on 0920000001",
        "They said no, so connect me to an officer",
        "I want to be transferred to a human",
        "human officer, please",
        "please help me with a real person not AI, my tcc was rejected",
        "help me reach a real person",
        "أريد التحدث إلى موظف",
        "ما عايز أتكلم مع روبوت، عايز موظف",
        "اتصلوا بي لو سمحتم",
        "ana aju kelim ma officer",
        "mumkin itakum darab le ana?",
        "I'd rather deal with a human",
        "I want to complain to a human being",
        "I don't want to talk to a machine",
        "Can a person help me?",
        "hand me over to a colleague",
        "get someone on the phone for me",
        "I wish to escalate this to a supervisor",
        "escalate this, please",
        "أحتاج مساعدة من موظف",
        "No, connect me to an officer",
    ],
)
def test_a_request_for_a_person_is_recognised(text: str) -> None:
    assert asks_for_a_person(text)


@pytest.mark.parametrize(
    "text",
    [
        "I do not want to talk to an officer",
        "Please don't connect me to an officer",
        "There is no need to call me back",
        "No need to speak to an officer",
        'What does "connect me to an officer" mean?',
        "How to contact SSRA",
        "Where is your office?",
        "What are the phone numbers of SSRA?",
        "What is the customer service number?",
        "I am an employee, which tax do I pay?",
        "Can an officer visit my shop?",
        "An officer asked me for cash",
        "An officer will call me tomorrow",
        "Somebody called me back and asked for my PIN",
        "Can an officer call me and ask for my PIN?",
        "He will look at it and call me",
        "How do I transfer money to an agent?",
        "Book an appointment with an officer",
        "I want to book an appointment to speak to an officer",
        "Do I need to speak to an officer to get a TIN?",
        "Do I have to go to the office and talk to an officer?",
        "If I want to speak to an officer, where do I go?",
        "I need an agent to clear my goods",
        "I am not a robot",
        "Are you a real person?",
        "My friends call me Junior",
        "Call me Achol",
        "لا أريد التحدث إلى موظف",
        "أنا موظف في شركة",
        "اتصل بي موظف أمس وطلب مني فلوس",
        "ana ma aju kelim ma officer",
        "ana muwazaf ta NGO",
        "ana aju mauid ma officer",
        "Can an agent help me file my return?",
        "I want to complain about an officer",
        "I want to deal with a customs agent for my goods",
        "I don't need a machine to issue receipts",
        "How do I escalate an objection to the appeals board?",
    ],
)
def test_words_about_a_person_are_not_a_request_for_one(text: str) -> None:
    assert not asks_for_a_person(text)


@pytest.mark.parametrize(
    ("text", "locale"),
    [
        ("Connect me to a human officer", LocaleCode.EN),
        (
            "I run a shop in Juba. I need to speak to an officer about my tax balance.",
            LocaleCode.EN,
        ),
        ("I want to speak to an official on the phone", LocaleCode.EN),
        ("أريد التحدث إلى موظف", LocaleCode.AR),
        ("ana aju kelim ma muwazaf", LocaleCode.PGA),
    ],
)
def test_the_person_is_told_how_to_reach_an_officer(text: str, locale: LocaleCode) -> None:
    turn = SSRAConversationRuntime().run_turn(make_conversation_event(text=text, locale=locale))
    assert turn.intent is not None
    assert turn.intent.intent == IntentName.HUMAN_HANDOFF
    assert turn.policy_decision == "HANDOFF"
    assert turn.answer.segments[0].text == safety_reply(SafetyReply.OFFICER_NOTICE, locale)


@pytest.mark.parametrize(
    ("text", "intent"),
    [
        ("Check my balance, then connect me to a human officer", IntentName.GET_BALANCE),
        ("What is the PAYE deadline? I want to speak to a person.", IntentName.KNOWLEDGE_QA),
        (
            "Waive my penalty and connect me to an officer",
            IntentName.REQUEST_WAIVER_OR_DISPUTE_T4,
        ),
        (
            "I want to speak to an officer about a waiver of my penalty",
            IntentName.REQUEST_WAIVER_OR_DISPUTE_T4,
        ),
        (
            "Someone texted me and asked for my PIN. Connect me to an officer.",
            IntentName.VERIFY_OFFICIAL_CHANNEL,
        ),
        ("What about 600,000? And connect me to an officer.", IntentName.KNOWLEDGE_QA),
    ],
)
def test_another_request_beside_it_stays_the_first_one(text: str, intent: IntentName) -> None:
    assert classify_intent_deterministic(text, LocaleCode.EN).intent == intent


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "Check my balance, then connect me to a human officer",
            ["get_balance", "human_handoff"],
        ),
        (
            "Check my balance and connect me to a human officer",
            ["get_balance", "human_handoff"],
        ),
        (
            "What is the excise tax on beer? How do I get a TCC?",
            ["guided_tcc", "knowledge_qa"],
        ),
        (
            "What is the business profit tax rate? What is the customs duty on cars?",
            ["knowledge_qa", "knowledge_qa"],
        ),
        (
            "Tell me the PAYE deadline, then explain the excise tax on beer",
            ["knowledge_qa", "knowledge_qa"],
        ),
        (
            "What is the duty on HS 8703.23? What is the duty on HS 2203.00?",
            ["knowledge_qa", "knowledge_qa"],
        ),
        (
            "What is the weather forecast in Juba? Check my balance.",
            ["out_of_scope", "get_balance"],
        ),
        (
            "I want to pay my tax. Where do I pay it? Call me.",
            ["knowledge_qa", "human_handoff"],
        ),
        (
            "hi i need TCC also my balance also talk to officer",
            ["get_balance", "guided_tcc", "human_handoff"],
        ),
        (
            "Is this really SSRA? Then waive my penalty.",
            ["request_waiver_or_dispute_t4", "verify_official_channel"],
        ),
        (
            "An officer asked me for cash. I want to talk to a real officer.",
            ["verify_official_channel", "human_handoff"],
        ),
        (
            "Is the account 1234567890 official? How do I file PAYE on https://etax.nra.gov.ss/?",
            ["verify_official_channel", "knowledge_qa"],
        ),
        ("Waive my penalty and show my balance", ["request_waiver_or_dispute_t4", "get_balance"]),
        ("What is VAT? Show my balance", ["get_balance", "knowledge_qa"]),
        ("What does the law say and show the steps?", ["knowledge_qa"]),
    ],
)
def test_every_request_is_found(text: str, expected: list[str]) -> None:
    assert _names(text) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Check my balance",
        "Hello. I run a shop in Juba. Which tax do I pay? Thank you.",
        "I have a TCC. Check my balance.",
        "I paid my PAYE last month. Check my balance.",
        "Check my balance, filing status and TCC status, then book an appointment",
        "Calculate PAYE on 500,000 SSP, and calculate withholding tax on 90,000 SSP for rent",
        "Calculate PAYE on 500,000 SSP. What is the customs duty on HS 8703.23?",
        "What is PAYE? My salary is 500,000 SSP.",
        "What is PAYE? When is PAYE due?",
        "What is the PAYE deadline and what is the penalty for late filing?",
        "How do I get a TCC? Do I need a TIN for it?",
        "How do I register for a TIN? I import cars.",
        "How do I register for a TIN and then check my balance?",
        "How do I ask for a refund, then open a case?",
        "Who is the president? What is the excise tax on beer?",
        "I want to speak to an officer about a waiver of my penalty",
        "Book an appointment in Juba. I need help with my TIN registration.",
        "Good morning. I want to import rice. How much is the customs duty, and what papers do I need?",
        "Is the account 1234567890 official? Is 0920000001 an SSRA number?",
    ],
)
def test_one_request_stays_one_goal(text: str) -> None:
    goals = _goals(text)
    assert [goal.text for goal in goals] == [text]


def test_each_goal_carries_the_words_of_the_person_for_it() -> None:
    text = (
        "Hello. My salary is 500,000 SSP. How much PAYE do I pay? I lost my papers. "
        "How do I get a TCC? And please connect me to an officer. It is urgent."
    )
    assert [(goal.intent.intent.value, goal.text) for goal in _goals(text)] == [
        ("calculate_paye", "Hello. My salary is 500,000 SSP. How much PAYE do I pay?"),
        ("guided_tcc", "I lost my papers. How do I get a TCC?"),
        ("human_handoff", "please connect me to an officer. It is urgent."),
    ]


@pytest.mark.parametrize(
    ("text", "locale", "expected"),
    [
        (
            "أريد معرفة ضريبة الأرباح وأريد التحدث مع موظف",
            LocaleCode.AR,
            ["knowledge_qa", "human_handoff"],
        ),
        (
            "kif ana ligo TIN? wa badein ana aju kelim ma officer",
            LocaleCode.PGA,
            ["guided_tin_registration", "human_handoff"],
        ),
        # Nobody wrote down how Dinka asks for something, so its words stay a request in doubt.
        (
            "Gät de Namba de Ajul Wëu (TIN). Connect me to an officer.",
            LocaleCode.DIN,
            ["guided_tin_registration", "human_handoff"],
        ),
    ],
)
def test_a_request_beside_it_is_kept_in_every_language(
    text: str, locale: LocaleCode, expected: list[str]
) -> None:
    assert _names(text, locale) == expected


@pytest.mark.parametrize(
    "text",
    [
        "Somebody asked for my OTP. The refund of my tax was approved he said.",
        "A caller wants my PIN. He can reduce my penalty.",
    ],
)
def test_the_words_of_a_scammer_do_not_displace_the_warning(text: str) -> None:
    assert _names(text) == ["verify_official_channel"]


@pytest.mark.parametrize(
    ("text", "locale", "expected"),
    [
        ("Officer? What is the PAYE rate?", LocaleCode.EN, "knowledge_qa"),
        ("ofisa?? dariba ta dukan kam?", LocaleCode.PGA, "knowledge_qa"),
    ],
)
def test_the_word_officer_alone_is_no_second_request(
    text: str, locale: LocaleCode, expected: str
) -> None:
    assert _names(text, locale) == [expected]


def test_a_goal_has_the_slots_of_its_own_words() -> None:
    goals = _goals("How do I get a TCC? What is the customs duty on HS 8703.23 with CIF 9,000 USD?")
    slots = {goal.intent.intent: goal.intent.slots for goal in goals}
    assert slots[IntentName.KNOWLEDGE_QA] == {"hs_code": "8703.23", "cif_value_usd": "9000"}


def test_the_first_goal_is_the_intent_of_the_turn() -> None:
    """A follow-up gets its intent from the earlier turn, which the message does not show."""
    primary = classify_intent_deterministic("Calculate PAYE on 600,000 SSP", LocaleCode.EN)
    text = "What about 600,000? And connect me to an officer."
    goals = find_goals(text, primary, locale=LocaleCode.EN).goals
    assert goals[0] == FoundGoal(primary, "What about 600,000?")
    assert [goal.intent.intent for goal in goals[1:]] == [IntentName.HUMAN_HANDOFF]


def test_a_request_for_a_decision_is_found_beside_a_question_in_one_sentence() -> None:
    for text in (
        "What is my TCC status and I want to dispute my assessment",
        "What is the PAYE rate, also please remove the penalty",
        "What is the PAYE rate and can you waive my penalty?",
    ):
        assert _names(text)[0] == "request_waiver_or_dispute_t4", text
        assert len(_names(text)) == 2, text
    question = "What happens if I file late and how do I dispute an assessment?"
    assert "request_waiver_or_dispute_t4" not in _names(question)


def test_a_question_with_an_unknown_topic_is_a_request_of_its_own() -> None:
    for first, second in (
        ("How do I register for a TIN?", "When are the quarterly instalments due?"),
        ("What is the PAYE rate?", "What royalty applies to gold mining?"),
        ("What is PAYE?", "Is the office open on Saturday?"),
        ("How do I get a TCC?", "How do I renew my passport?"),
    ):
        assert [goal.text for goal in _goals(f"{first} {second}")] == [first, second]
    for text in (
        "Hello, how are you? What is the PAYE rate?",
        "I lost my job. What do I do now? How do I file my return?",
        "What is the PAYE rate? When is the deadline?",
    ):
        assert len(_goals(text)) == 1, text


def test_a_sentence_about_something_else_is_turned_down_only_if_it_asks() -> None:
    shop = "i want to start a small shop in Konyo Konyo, how do i get a tax number"
    assert _names(shop) == ["knowledge_qa"]
    food = "What is the best food in Konyo Konyo? How do I get a TCC?"
    assert "guided_tcc" in _names(food)
    assert len(_names(food)) == 2


def test_book_me_an_appointment_is_no_part_of_the_question_before_it() -> None:
    text = "How much do I owe and book me an appointment at the Juba office"
    assert _names(text) == ["get_balance", "book_appointment"]
    assert len(_names("How do I register for a TIN and then book an appointment?")) == 1


def test_the_end_of_a_very_long_message_is_known_to_be_unread() -> None:
    primary = classify_intent_deterministic("What is PAYE?", LocaleCode.EN)
    assert find_goals("What is PAYE? " * 30, primary, locale=LocaleCode.EN).is_cut is False
    assert find_goals("What is PAYE? " * 50, primary, locale=LocaleCode.EN).is_cut is True


def test_every_goal_is_returned_and_the_plan_sets_the_limit() -> None:
    text = (
        "Waive my penalty. Check my balance. How do I get a TCC? How do I get a TIN? "
        "What is the excise tax on beer? What is withholding tax? What is the NSIF deduction? "
        "Connect me to an officer."
    )
    names = _names(text)
    assert len(names) == 8
    assert (names[0], names[-1]) == ("request_waiver_or_dispute_t4", "human_handoff")
    run = understand_node({"raw_user_text": text})["plan_run"]
    assert (len(run.plan.goals), run.plan.goals[-1].intent) == (6, IntentName.HUMAN_HANDOFF)
    assert run.plan.is_cut is True


@pytest.mark.parametrize(
    "unit",
    [
        "a",
        " ",
        "a ",
        ". ",
        "? ",
        ", and then ",
        "connect me to ",
        "i want to ",
        "not ",
        "do not want you to ",
        "please ",
        "call me ",
        "connect me to an officer and ",
        "check my balance, then ",
        "What is PAYE? ",
        "How do I get a TCC? ",
        "اريد التحدث ",
        "ثم اريد موظف ",
        "ana aju kelim ma ",
        "a real human ",
    ],
)
def test_a_hostile_message_costs_no_more_than_its_length(unit: str) -> None:
    primary = classify_intent_deterministic("Check my balance", LocaleCode.EN)

    def goals(text: str) -> object:
        return find_goals(text, primary, locale=LocaleCode.EN)

    def seconds(scan: Callable[[str], object], length: int) -> float:
        text = (unit * length)[:length]
        started = time.process_time()
        scan(text)
        return time.process_time() - started

    seconds(goals, 64)  # The first call loads the list of tax topics.
    for scan in (asks_for_a_person, goals):
        # In turns, so that a computer that is slow for a moment is slow for both lengths.
        pairs = [(seconds(scan, 1024), seconds(scan, 4096)) for _ in range(5)]
        short, long = (min(times) for times in zip(*pairs, strict=True))
        # Four times the text takes about 4 times as long. With a quadratic pattern it takes 16.
        assert long < 9 * short + 0.002
        assert long < 1
