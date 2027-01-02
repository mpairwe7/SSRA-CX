"""Say which requests of a message were not served, and why.

The sentences name the request and never quote the person. The Arabic and the Juba Arabic wait for a
review by a native speaker (OQ-008). Other languages get English.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Mapping
from enum import StrEnum, auto
from typing import NamedTuple

from ssra_core import IntentName, LocaleCode, RiskTier

from ssra_runtime.plan import GoalState, Refusal, Request, StepOutcome
from ssra_runtime.safety_replies import SafetyReply, safety_reply


class _Why(StrEnum):
    SIGN_IN_TO_SEE = auto()
    SIGN_IN_TO_ACT = auto()
    NOT_ALLOWED = auto()
    NOT_CHECKED = auto()
    NOT_PREPARED = auto()
    NO_SOURCE = auto()
    TOO_MUCH = auto()
    TOO_OFTEN = auto()
    OFFICER_FIRST = auto()
    ONE_ACTION = auto()
    ONE_ANSWER = auto()


class _Wording(NamedTuple):
    things: dict[str | IntentName, str]
    """What a request is called, by its tool, or by its intent where one tool serves several."""
    questions: str
    """Two questions or more, which have no name of their own."""
    between: str
    before_last: str
    reasons: dict[_Why, str]
    more_was_asked: str
    rest: str


_WORDINGS: dict[LocaleCode, _Wording] = {
    LocaleCode.EN: _Wording(
        things={
            "ledger.get_balance": "your balance",
            "ledger.get_filing_status": "your filing status",
            "customs.get_declaration_status": "your customs declaration",
            "tcc.get_tcc_status": "your TCC status",
            "tax-facts.calculate_paye_estimate": "the PAYE estimate",
            "tax-facts.calculate_withholding_estimate": "the withholding tax estimate",
            "customs.estimate_duties": "the customs estimate",
            "customs.lookup_tariff": "the customs rate",
            "official-channels.verify_payment_account": "the check of this contact",
            "official-channels.verify_sender": "the check of this contact",
            "official-channels.report_scam": "the scam report",
            "appointments.book_appointment": "the appointment",
            "cases.create_case": "the support case",
            IntentName.GUIDED_TIN_REGISTRATION: "the guide to TIN registration",
            IntentName.GUIDED_FILING_AND_PAYMENT: "the guide to filing and payment",
            IntentName.GUIDED_TCC: "the guide to the TCC",
            IntentName.KNOWLEDGE_QA: "one of your questions",
            IntentName.HUMAN_HANDOFF: "your wish to speak to an officer",
        },
        questions="some of your questions",
        between=", ",
        before_last=" and ",
        reasons={
            _Why.SIGN_IN_TO_SEE: "Sign in first to see {things}.",
            _Why.SIGN_IN_TO_ACT: "Sign in first, then ask again for {things}.",
            _Why.NOT_ALLOWED: "I am not allowed to show {things}.",
            _Why.NOT_CHECKED: (
                "I could not check {things} now. Please ask for {it} in a new message."
            ),
            _Why.NOT_PREPARED: (
                "I could not prepare {things} now. Please ask for {it} in a new message."
            ),
            _Why.NO_SOURCE: (
                "I found no approved SSRA source for {things}, so I did not guess an answer."
            ),
            _Why.TOO_MUCH: (
                "Your message asked for more than I can do at once, so I did not get to {things}. "
                "Please ask for {it} in a new message."
            ),
            # The time is `WAIT_SECONDS` of `personal_totals.py`. It stands in words, because each figure
            # in an answer must come from a tool.
            _Why.TOO_OFTEN: (
                "There were too many requests in a short time, so I did not get to {things}. "
                "Please try again in about fifteen minutes."
            ),
            _Why.OFFICER_FIRST: (
                "An officer has to decide first, so I did not get to {things}. "
                "Please ask for {it} in a new message."
            ),
            _Why.ONE_ACTION: (
                "I can prepare only one action at a time, so I did not prepare {things}. "
                "Please ask for {it} in a new message."
            ),
            _Why.ONE_ANSWER: (
                "I can answer only one thing per message here, so I did not get to {things}. "
                "Please ask for {it} in a new message."
            ),
        },
        more_was_asked="You asked for more than I answered here.",
        rest="Ask for the rest in a new message.",
    ),
    LocaleCode.AR: _Wording(
        things={
            "ledger.get_balance": "رصيدك",
            "ledger.get_filing_status": "حالة إقراراتك",
            "customs.get_declaration_status": "حالة بيانك الجمركي",
            "tcc.get_tcc_status": "حالة شهادة الامتثال الضريبي (TCC)",
            "tax-facts.calculate_paye_estimate": "تقدير ضريبة PAYE",
            "tax-facts.calculate_withholding_estimate": "تقدير ضريبة الاستقطاع",
            "customs.estimate_duties": "التقدير الجمركي",
            "customs.lookup_tariff": "نسبة الجمارك",
            "official-channels.verify_payment_account": "التحقق من جهة الاتصال",
            "official-channels.verify_sender": "التحقق من جهة الاتصال",
            "official-channels.report_scam": "بلاغ الاحتيال",
            "appointments.book_appointment": "الموعد",
            "cases.create_case": "طلب الدعم",
            IntentName.GUIDED_TIN_REGISTRATION: "دليل تسجيل الرقم الضريبي (TIN)",
            IntentName.GUIDED_FILING_AND_PAYMENT: "دليل تقديم الإقرار والدفع",
            IntentName.GUIDED_TCC: "دليل شهادة الامتثال الضريبي (TCC)",
            IntentName.KNOWLEDGE_QA: "أحد أسئلتك",
            IntentName.HUMAN_HANDOFF: "طلبك التحدث إلى موظف",
        },
        questions="بعض أسئلتك",
        between=" و",
        before_last=" و",
        reasons={
            _Why.SIGN_IN_TO_SEE: "سجّل الدخول أولاً لترى {things}.",
            _Why.SIGN_IN_TO_ACT: "سجّل الدخول أولاً، ثم اطلب {things} مرة أخرى.",
            _Why.NOT_ALLOWED: "لا يُسمح لي بعرض {things}.",
            _Why.NOT_CHECKED: "لم أستطع الآن الاطلاع على {things}. اطلب ذلك في رسالة جديدة.",
            _Why.NOT_PREPARED: "لم أستطع الآن إعداد {things}. اطلب ذلك في رسالة جديدة.",
            _Why.NO_SOURCE: (
                "لم أجد مصدراً معتمداً من هيئة الإيرادات (SSRA) عن {things}، لذلك لم أخمّن الإجابة."
            ),
            _Why.TOO_MUCH: (
                "طلبت رسالتك أكثر مما أستطيع فعله مرة واحدة، لذلك لم أصل إلى {things}. "
                "اطلب ذلك في رسالة جديدة."
            ),
            _Why.TOO_OFTEN: (
                "أُرسلت طلبات كثيرة خلال وقت قصير، لذلك لم أصل إلى {things}. "
                "حاول مرة أخرى بعد نحو ربع ساعة."
            ),
            _Why.OFFICER_FIRST: (
                "يجب أن يقرر موظف أولاً، لذلك لم أصل إلى {things}. اطلب ذلك في رسالة جديدة."
            ),
            _Why.ONE_ACTION: (
                "أستطيع إعداد إجراء واحد فقط في كل مرة، لذلك لم أقم بإعداد {things}. "
                "اطلب ذلك في رسالة جديدة."
            ),
            _Why.ONE_ANSWER: (
                "أستطيع هنا الإجابة عن أمر واحد فقط في كل رسالة، لذلك لم أصل إلى {things}. "
                "اطلب ذلك في رسالة جديدة."
            ),
        },
        more_was_asked="طلبت أكثر مما أجبت عنه هنا.",
        rest="اطلب الباقي في رسالة جديدة.",
    ),
    LocaleCode.PGA: _Wording(
        things={
            "ledger.get_balance": "hisab taki",
            "ledger.get_filing_status": "hala ta iqrar taki",
            "customs.get_declaration_status": "hala ta iqrar ta gamarik taki",
            "tcc.get_tcc_status": "hala ta TCC taki",
            "tax-facts.calculate_paye_estimate": "hisab ta PAYE",
            "tax-facts.calculate_withholding_estimate": "hisab ta withholding tax",
            "customs.estimate_duties": "hisab ta gamarik",
            "customs.lookup_tariff": "nisba ta gamarik",
            "official-channels.verify_payment_account": "takid ta nimra de",
            "official-channels.verify_sender": "takid ta nimra de",
            "official-channels.report_scam": "balag ta ihtiyal",
            "appointments.book_appointment": "mauid",
            "cases.create_case": "talab ta musaada",
            IntentName.GUIDED_TIN_REGISTRATION: "tariga ta tasjil ta TIN",
            IntentName.GUIDED_FILING_AND_PAYMENT: "tariga ta iqrar wa dafa",
            IntentName.GUIDED_TCC: "tariga ta TCC",
            IntentName.KNOWLEDGE_QA: "sual wahid min asila taki",
            IntentName.HUMAN_HANDOFF: "talab taki le kelim ma muwazaf",
        },
        questions="bad asila taki",
        between=", ",
        before_last=" wa ",
        reasons={
            _Why.SIGN_IN_TO_SEE: "Lazim ita sajil dukhul awal ashan shuf {things}.",
            _Why.SIGN_IN_TO_ACT: "Lazim ita sajil dukhul awal, badein as'al tani an {things}.",
            _Why.NOT_ALLOWED: "Ma masmuh le ana warri {things}.",
            _Why.NOT_CHECKED: "Ana ma gidir shuf {things} hasa. As'al tani fi risala jedid.",
            _Why.NOT_PREPARED: "Ana ma gidir jahizu {things} hasa. As'al tani fi risala jedid.",
            _Why.NO_SOURCE: (
                "Ana ma ligo masdar rasmi ta SSRA an {things}, ashan kida ana ma khamin ijaba."
            ),
            _Why.TOO_MUCH: (
                "Risala taki talab ketir fi marra wahid, ashan kida ana ma wosil le {things}. "
                "As'al tani fi risala jedid."
            ),
            _Why.TOO_OFTEN: (
                "Talab ketir ja fi wakit gisayir, ashan kida ana ma wosil le {things}. "
                "Jarrib tani bad ruba saa."
            ),
            _Why.OFFICER_FIRST: (
                "Muwazaf lazim garrir awal, ashan kida ana ma wosil le {things}. "
                "As'al tani fi risala jedid."
            ),
            _Why.ONE_ACTION: (
                "Ana bi jahizu haja wahid bes fi marra, ashan kida ana ma jahizu {things}. "
                "As'al tani fi risala jedid."
            ),
            _Why.ONE_ANSWER: (
                "Hini ana bi rudd le haja wahid bes fi risala, ashan kida ana ma wosil le {things}. "
                "As'al tani fi risala jedid."
            ),
        },
        more_was_asked="Ita talab ketir min al-ana rudd hini.",
        rest="As'al an al-bagi fi risala jedid.",
    ),
}
_REFUSALS = {
    Refusal.OFFICER_FIRST: _Why.OFFICER_FIRST,
    Refusal.ONE_WRITE_ONLY: _Why.ONE_ACTION,
    Refusal.ONE_ANSWER_ONLY: _Why.ONE_ANSWER,
    StepOutcome.OVER_BUDGET: _Why.TOO_MUCH,
    StepOutcome.OVER_TOTAL: _Why.TOO_OFTEN,
}


def _why(goal: GoalState, request: Request, *, is_signed_in: bool) -> _Why:
    reason = goal.open_because
    if reason is not None and reason in _REFUSALS:
        return _REFUSALS[reason]
    is_personal = goal.tier != RiskTier.T0
    if reason is StepOutcome.NOT_ALLOWED and is_personal:
        if is_signed_in:
            return _Why.NOT_ALLOWED
        return _Why.SIGN_IN_TO_SEE if goal.tier == RiskTier.T1 else _Why.SIGN_IN_TO_ACT
    if reason is StepOutcome.NO_EVIDENCE and request.intent not in {
        IntentName.CALCULATE_PAYE,
        IntentName.CALCULATE_WITHHOLDING,
    }:
        return _Why.NOT_CHECKED if is_personal else _Why.NO_SOURCE
    return _Why.NOT_CHECKED if goal.tier == RiskTier.T1 else _Why.NOT_PREPARED


def _name(request: Request, wording: _Wording) -> str:
    return wording.things.get(request.tool or "") or wording.things[request.intent]


def _listed(names: list[str], wording: _Wording) -> str:
    asked = Counter(names)
    question = wording.things[IntentName.KNOWLEDGE_QA]
    unique = [wording.questions if n == question and asked[n] > 1 else n for n in asked]
    if len(unique) == 1:
        return unique[0]
    return f"{wording.between.join(unique[:-1])}{wording.before_last}{unique[-1]}"


def say_open_goals(
    goals: Iterable[GoalState],
    requests: Mapping[str, Request],
    *,
    locale: LocaleCode,
    is_signed_in: bool,
) -> str:
    """Return one sentence or two for each reason, with the names of all requests that it stopped."""
    wording = _WORDINGS.get(locale, _WORDINGS[LocaleCode.EN])
    sentences: list[str] = []
    by_reason: dict[_Why, list[str]] = {}
    for goal in goals:
        if goal.open_because is Refusal.OUT_OF_SCOPE:
            sentences.append(safety_reply(SafetyReply.OUT_OF_SCOPE_SHORT, locale))
            continue
        request = requests[goal.goal_id]
        why = _why(goal, request, is_signed_in=is_signed_in)
        # Without a source, nothing confirms that the question is about the guide that it was filed under.
        name = (
            wording.things[IntentName.KNOWLEDGE_QA]
            if why is _Why.NO_SOURCE
            else _name(request, wording)
        )
        by_reason.setdefault(why, []).append(name)
    sentences.extend(
        wording.reasons[why].format(
            things=_listed(names, wording), it="it" if len(names) == 1 else "them"
        )
        for why, names in by_reason.items()
    )
    return " ".join(sentences)


def say_ask_for_the_rest(locale: LocaleCode) -> str:
    """Return the one sentence that a message with little room has space for."""
    return _WORDINGS.get(locale, _WORDINGS[LocaleCode.EN]).rest


def say_more_was_asked(locale: LocaleCode) -> str:
    """Say that something stays open which has no goal, and so no name."""
    wording = _WORDINGS.get(locale, _WORDINGS[LocaleCode.EN])
    return f"{wording.more_was_asked} {wording.rest}"
