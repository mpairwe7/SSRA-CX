"""The sentences for requests that stay open pass the same checks as every answer."""

from __future__ import annotations

import re

import pytest
from ssra_core import IntentName, LocaleCode, RiskTier
from ssra_runtime.guardrails.neutrality import validate_neutrality_and_promises
from ssra_runtime.guardrails.pii import verify_no_cross_subject_or_unmasked_pii
from ssra_runtime.nodes import open_goals
from ssra_runtime.nodes.open_goals import say_more_was_asked, say_open_goals
from ssra_runtime.plan import GoalState, Refusal, Request, StepOutcome

REVIEWED = (LocaleCode.EN, LocaleCode.AR, LocaleCode.PGA)
BALANCE = Request(IntentName.GET_BALANCE, "ledger.get_balance")
FILING = Request(IntentName.GET_FILING_STATUS, "ledger.get_filing_status")
CASE = Request(IntentName.CREATE_CASE, "cases.create_case")
QUESTION = Request(IntentName.KNOWLEDGE_QA, "knowledge.search_knowledge")
TIERS = {BALANCE: RiskTier.T1, FILING: RiskTier.T1, CASE: RiskTier.T2, QUESTION: RiskTier.T0}


def say(
    *stopped: tuple[Request, StepOutcome | Refusal],
    locale: LocaleCode = LocaleCode.EN,
    is_signed_in: bool = False,
) -> str:
    goals = [
        GoalState(
            goal_id=f"g{number}",
            intent=request.intent,
            tier=TIERS[request],
            open_because=reason,
        )
        for number, (request, reason) in enumerate(stopped, 1)
    ]
    requests = {f"g{number}": request for number, (request, _) in enumerate(stopped, 1)}
    return say_open_goals(goals, requests, locale=locale, is_signed_in=is_signed_in)


@pytest.mark.parametrize(
    ("stopped", "sentence"),
    [
        (
            [(BALANCE, StepOutcome.FAILED)],
            "I could not check your balance now. Please ask for it in a new message.",
        ),
        (
            [(BALANCE, StepOutcome.FAILED), (FILING, StepOutcome.FAILED)],
            "I could not check your balance and your filing status now. "
            "Please ask for them in a new message.",
        ),
        ([(BALANCE, StepOutcome.NOT_ALLOWED)], "Sign in first to see your balance."),
        (
            [(CASE, StepOutcome.NOT_ALLOWED)],
            "Sign in first, then ask again for the support case.",
        ),
        (
            [(CASE, StepOutcome.NOT_RUN)],
            "I could not prepare the support case now. Please ask for it in a new message.",
        ),
        (
            [(QUESTION, StepOutcome.NO_EVIDENCE)] * 2,
            "I found no approved SSRA source for some of your questions, "
            "so I did not guess an answer.",
        ),
    ],
)
def test_the_reason_names_the_request(
    stopped: list[tuple[Request, StepOutcome | Refusal]], sentence: str
) -> None:
    assert say(*stopped) == sentence


def test_a_person_who_signed_in_is_not_asked_to_sign_in() -> None:
    assert "Sign in" not in say((BALANCE, StepOutcome.NOT_ALLOWED), is_signed_in=True)


@pytest.mark.parametrize("locale", list(LocaleCode))
@pytest.mark.parametrize("is_signed_in", (True, False))
def test_every_sentence_passes_the_checks_of_an_answer(
    locale: LocaleCode, is_signed_in: bool
) -> None:
    reasons = [*Refusal, *(end for end in StepOutcome if end is not StepOutcome.DONE)]
    texts = [
        say((request, reason), locale=locale, is_signed_in=is_signed_in)
        for request in TIERS
        for reason in reasons
    ]
    for text in [*texts, say_more_was_asked(locale)]:
        assert text
        assert "{" not in text
        assert re.search(r"\d", text) is None
        assert validate_neutrality_and_promises(text).passed
        assert verify_no_cross_subject_or_unmasked_pii(text).passed


def test_the_languages_name_the_same_requests() -> None:
    wordings = open_goals._WORDINGS  # pyright: ignore[reportPrivateUsage]
    assert set(wordings) == set(REVIEWED)
    for wording in wordings.values():
        assert wording.things.keys() == wordings[LocaleCode.EN].things.keys()
        assert wording.reasons.keys() == wordings[LocaleCode.EN].reasons.keys()
