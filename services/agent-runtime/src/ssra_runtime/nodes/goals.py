"""Find every different thing that one message asks for.

The message is cut at sentence ends and before a further request, and the classifier reads each part.
A part is a goal of its own only when that is sure. Every other part stays with the goal beside it,
because a request that nobody made is worse than one that is missed.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any, NamedTuple

from ssra_core import Intent, IntentName, LocaleCode, RiskTier
from ssra_mcp_knowledge.adapters import decompose_compound_legal_query
from ssra_mcp_knowledge.ontology import load_tax_ontology
from ssra_security import validate_inter_model_handoff

from ssra_runtime.nodes.amounts import fold_amount_text
from ssra_runtime.nodes.channel_candidates import find_channel_candidates
from ssra_runtime.nodes.language_state import build_english_router_envelope
from ssra_runtime.nodes.person_requests import person_request_spans, sentence_spans
from ssra_runtime.nodes.planner import build_execution_plan
from ssra_runtime.nodes.scam_reports import reports_a_suspicious_contact, scam_signs
from ssra_runtime.plan import Request

# A message has few requests. This bounds the work for a hostile one.
_MAX_PARTS = 40

# --- Where a further request begins ----------------------------------------------------------------
_THEN = (
    r"(?:then|also|after\s+that|afterwards?|next|additionally|finally|lastly|secondly|plus|besides)"
)
# These words speak to the assistant or ask a question, so a new request begins with them.
_NEW_REQUEST = (
    r"(?:(?:please|pls|plz|kindly)\b|(?:tell|show|give|help|let|connect|transfer|call|guide)\s+(?:me|us)\b"
    r"|explain\b|i\s+(?:also\s+)?(?:want|need|wish|would\s+like)\b|i['’]d\s+like\b"
    r"|(?:how|what|when|where|which|who|why)\b|(?:can|could|will|would)\s+(?:you|i|we)\b"
    r"|(?:do|does|is|are)\s+(?:i|we|you|the|a|an|there|my|our)\b|my\s+(?:\w+\s+)?(?:balance|status)\b"
    r"|(?:book|schedule|arrange|open|create|make|get|find|send)\s+(?:me|us)\b)"
)
# In "how do I register and then check my status" these words go on with the question.
_ORDER = (
    r"(?:check|show|calculate|compute|estimate|verify|book|schedule|open|create|report|waive|cancel|describe"
    r"|define|list|summari[sz]e)\b"
)
_ENGLISH_BREAK_RE = re.compile(
    rf"(?:(?<![\s,])\s*,\s*(?:(?:and|but)\s+)?(?:{_THEN}[\s,]+){{0,2}}"
    rf"|(?<![\s,])\s+(?:(?:and|but)\s+)?(?:{_THEN}[\s,]+){{1,2}}|(?<![\s,])\s+(?:and|but)\s+)"
    rf"(?={_NEW_REQUEST}|(?P<order>{_ORDER}))",
    re.IGNORECASE,
)
_ASKS_HOW_TO_DO_IT_RE = re.compile(
    r"\b(?:how|where|when|who)\s+(?:do|does|can|could|should|would|to|must)\b"
    r"|\b(?:can|could|may|should|must|do|shall)\s+(?:i|we)\b(?!\s+(?:still\s+)?owe\b)"
    r"|\b(?:possible|allowed|necessary|required)\s+to\b",
    re.IGNORECASE,
)
# Only connectors that are sure. Arabic needs a word of request after them.
_ARABIC_BREAK_RE = re.compile(
    r"(?<![\s،,])[\s،,]+و?(?:ثم|بعدها|بعد\s+ذلك|بعدين|كمان|[اأ]يض(?:ا|اً|ًا))[\s،,]+"
    r"(?=(?:[اأ]ريد|نريد|عايز|عاوز|داير|[اأ]رجو|ممكن|هل|ما|ماذا|كيف|كم|مت[ىي]|[اأ]ين|وين|شنو|[اأ]حسب"
    r"|[اأ]شرح|وضح|[اأ]خبر|وصل|حول|[اأ]تصل|كلم|[اأ]فحص|[اأ]فتح|[اأ]حجز))"
)
_JUBA_BREAK_RE = re.compile(
    r"(?<![\s,])[\s,]+(?:wa\s+)?(?:ba+dein|ba['’]dein|kaman)[\s,]+", re.IGNORECASE
)
_LEADING_RE = re.compile(
    r"[\s,،;]*(?:(?:and|but|then|also|so|wa|ba+dein|kaman|و?(?:ثم|كمان))(?:[\s,،]+|$)){0,3}",
    re.IGNORECASE,
)
_TRAILING_RE = re.compile(
    r"(?<![\s,،;])[\s,،;]+(?:(?:and|but|then|also|so|wa|و?ثم)[\s,،;]*)?$", re.IGNORECASE
)

# --- Whether a part asks for something --------------------------------------------------------------
_OPENING = (
    r"^\W*(?:(?:hi|hello|hey|good\s+(?:morning|afternoon|evening)|ok|okay|yes|no|so|and|then|also|but|now"
    r"|first(?:ly)?|next|finally|lastly|second(?:ly)?|plus|after\s+that|sorry|please|\d{1,2})\W+)*"
)
_ASKS_RE = re.compile(
    r"[?؟]\W*$|\b(?:please|pls|plz|kindly|let\s+me\s+know|tell\s+me|show\s+me|give\s+me|explain)\b"
    r"|\b(?:how\s+(?:much|many|do|can|to|does)|what\s+(?:is|are))\b"
    rf"|{_OPENING}(?:how|what|whats|when|where|which|who|why|is|are|do|does|did|can|could|will|would|should"
    r"|must|may|has|show|describe|define|list|outline|summari[sz]e|clarify|guide|walk|help|calculate|compute"
    r"|estimate|verify|confirm|check)\b"
    r"|\b(?:want|need|like|wish)\s+to\s+(?:know|understand|learn|ask|find\s+out|hear)\b"
    # Arabic, folded
    r"|^\W*(?:و?(?:ثم|كمان|ايضا)\s+)?و?(?:ما|ماذا|ماهي|ماهو|كيف|متي|اين|وين|لماذا|ليه|كم|هل|شنو|ايه|منو|اشرح\w*|وضح\w*"
    r"|اخبر\w*|احسب\w*|اعطني|ادوني|قل\s+لي|راجع\w*|افحص\w*|تحقق\w*)(?!\w)"
    r"|(?<!\w)(?:معرفه|اعرف|افهم|كيف|كم|شنو)(?!\w)"
    # Juba Arabic
    r"|\b(?:kif|kef|kefin|sh?unu|kam|wen|weyn|mata|miten|hal|munu|le+h|warrini|ashrah|sharah|hisib|arifu)\b"
)
# "I need a TCC" asks for it. "I need to pay PAYE" only tells why a question follows.
_WANTS_RE = re.compile(
    r"(?:\b(?:i|we)\s+(?:\w+\s+){0,2}(?:want|need|wish|would\s+like)|\b(?:i|we)['’]?d\s+like)\b"
    r"(?!\s+to\s+(?:discuss|talk|speak|complain|come|visit)\b)"
    rf"|{_OPENING}(?:book|schedule|open|create|report|register|get|want|need|waive|cancel|remove|forgive"
    r"|reduce|refund)\b"
    rf"|{_OPENING}my\s+(?:\w+\s+){{0,2}}(?:balance|status)\W*$"
    r"|(?<!\w)و?(?:اريد|نريد|عايز\w*|عاوز\w*|داير\w*|ارجو|ممكن|ابغي|محتاج\w*|احجز\w*|افتح\w*)(?!\w)"
    r"|\b(?:ana|nina)\s+(?:aju|a[wy]i?z\w*|der\w*)\b|\bmumkin\b"
)
_ASKS_US_TO_RE = re.compile(
    rf"{_WANTS_RE.pattern}|\b(?:please|pls|plz|kindly)\b|\b(?:can|could|will|would)\s+you\b"
)
# "Do I need a TIN for it?" goes on with the sentence before.
_LEANS_BACK_RE = re.compile(
    r"\b(?:for|of|with|about|on|to|do|get|pay|file|need|does|is|will|can)\s+(?:it|them|one|(?:this|that)(?=\W*$))\b"
    r"(?!\s+(?:true|possible|ok|okay|allowed|legal|necessary)\b)"
)
_NEEDS_A_SUBJECT_RE = re.compile(
    rf"{_LEANS_BACK_RE.pattern}|\b(?:deadlines?|rates?|fees?|penalt(?:y|ies)|forms?|costs?|documents?|papers"
    r"|requirements?|steps|procedures?)\b"
)
# "What royalty applies to gold mining?" has a subject, although the list of tax topics does not know it.
# "What happens next?" has none.
_WORD_RE = re.compile(r"[a-z][a-z'’-]{3,}")
_NO_SUBJECT = frozenset(
    "about after again also answer anything apply applies assist because been before being call called can't"
    " cannot come correct could does doing done don't else ever everything explain first from give going good"
    " digits each happen happens have having hear hello help here itself just keep know last later like long make many mean"
    " means message more morning much must need next only open other please possible problem question really"
    " right said same send should since some someone something soon speak still sure take talk tell than thank"
    " thanks that that's them then there these they thing things think this those time today tomorrow true"
    " understand until using very want week well were what what's when where which while will wish with"
    " without work works would wrong year years yesterday your yours".split()
)
_ABOUT_THE_OFFICE_RE = re.compile(
    r"\byour\s+(?:\w+\s+)?(?:offices?|branch(?:es)?|phone|numbers?|e-?mail|address|website|opening\s+hours)\b"
)
# "Is 0920000001 an SSRA number?" after a question about an account asks for the same check.
_IS_IT_RE = re.compile(rf"{_OPENING}(?:is|are|was|were|hal|هل)\b")
# A word such as "officer?" alone is a request for a person, but not in the middle of a message.
_NEVER_A_GOAL = frozenset({IntentName.OUT_OF_SCOPE, IntentName.HUMAN_HANDOFF})
GUIDES = frozenset(
    {
        IntentName.GUIDED_TIN_REGISTRATION,
        IntentName.GUIDED_FILING_AND_PAYMENT,
        IntentName.GUIDED_TCC,
    }
)
# The list of topics has no Arabic name for it.
_LATE_PENALTY_RE = re.compile(
    r"(?<!\w)(?:ال)?غرام\w*\s+(?:ال)?تاخير|\bgh?arama\s+ta\s+ta['’]?khir\b"
)
# "Book an appointment. I need help with my TIN." says what the appointment is for.
_HAS_A_REASON = frozenset({IntentName.BOOK_APPOINTMENT, IntentName.CREATE_CASE})
_LOCALES_WITH_QUESTION_WORDS = frozenset({LocaleCode.EN, LocaleCode.AR, LocaleCode.PGA})
_NO_TAX_TOPICS = frozenset({"ssra:vehicle-registration", "ssra:identity-documents"})
# "What about 600,000?" belongs to the turn before.
_FOLLOWS_UP_RE = re.compile(r"\d.*[?؟]\W*$")


@dataclass(frozen=True)
class FoundGoal:
    intent: Intent
    text: str
    """The person's own words for this goal."""


class FoundGoals(NamedTuple):
    goals: tuple[FoundGoal, ...]
    is_cut: bool = False
    """The message is so long that its end was not read request by request."""


@dataclass(frozen=True)
class _Part:
    start: int
    end: int
    sentence: tuple[int, int]
    asks_for_a_person: bool
    holds_the_rest: bool = False


def _span(part: _Part) -> tuple[int, int]:
    return part.start, part.end


@dataclass(frozen=True)
class _Reading:
    """What one part says. Only a part with `is_goal` asks for something of its own for sure."""

    intent: Intent
    is_goal: bool
    is_question: bool = False
    topics: frozenset[str] | None = None
    """The tax topics of a knowledge question, or None when it does not seem to be about tax."""
    details: Mapping[str, Any] = field(default_factory=dict[str, Any])
    """The office, the time, the code or the amount that the part itself names."""


@dataclass
class _Goal:
    intent: Intent
    topics: frozenset[str] = frozenset()
    parts: list[int] = field(default_factory=list[int])
    details: dict[str, Any] = field(default_factory=dict[str, Any])

    def add(self, index: int, reading: _Reading) -> None:
        self.parts.append(index)
        self.topics |= reading.topics or frozenset()
        self.details |= reading.details


def may_ask(words: str, *, locale: LocaleCode) -> bool:
    """Tell whether *words* ask for something, or are in a language whose question words are unknown."""
    folded = fold_amount_text(words)
    return (
        locale not in _LOCALES_WITH_QUESTION_WORDS
        or _ASKS_RE.search(folded) is not None
        or _WANTS_RE.search(folded) is not None
    )


def _routed(words: str, locale: LocaleCode) -> str:
    return build_english_router_envelope(words, source_locale=locale).canonical_en_query


def _classify(words: str, locale: LocaleCode) -> Intent:
    # The classifier uses `asks_only_for_a_person`, so it is imported when it is needed.
    from ssra_runtime.nodes.understand import (
        classify_intent_deterministic,
        collapse_spaced_tax_acronyms,
    )

    routed = _routed(collapse_spaced_tax_acronyms(words), locale)
    return validate_inter_model_handoff(
        classify_intent_deterministic(routed, locale, own_words=words)
    )


def _details(intent: Intent, words: str) -> dict[str, Any]:
    found: dict[str, Any] = {
        key: intent.slots[key]
        for key in ("hs_code", "amount_ssp", "cif_value_usd")
        if key in intent.slots
    }
    if intent.intent == IntentName.BOOK_APPOINTMENT:
        from ssra_runtime.nodes.understand import DEFAULT_OFFICE_CODE, default_appointment_slot_id

        # Juba and the next free morning are filled in when the words name no office and no time.
        office, slot = intent.slots.get("office_code"), intent.slots.get("slot_id")
        if office != DEFAULT_OFFICE_CODE or "juba" in words.lower():
            found["office_code"] = office
        if slot != default_appointment_slot_id():
            found["slot_id"] = slot
    return found


def _is_another(reading: _Reading, known: Intent, details: Mapping[str, Any]) -> bool:
    """Tell whether the same is asked for again, for example at another office or with another amount."""
    return reading.intent.intent == known.intent and any(
        key in details and details[key] != value for key, value in reading.details.items()
    )


# --- Cutting the message ----------------------------------------------------------------------------
def _breaks(text: str, start: int, end: int) -> Iterator[tuple[int, int]]:
    """Yield the words between two requests of one sentence."""
    asks_how = None
    for found in _ENGLISH_BREAK_RE.finditer(text, start, end):
        if found.group("order") is not None:
            if asks_how is None:
                asks_how = _ASKS_HOW_TO_DO_IT_RE.search(text, start, end)
            if asks_how is not None and asks_how.start() < found.start():
                continue
        yield found.span()
    for pattern in (_ARABIC_BREAK_RE, _JUBA_BREAK_RE):
        for found in pattern.finditer(text, start, end):
            yield found.span()


def _split(text: str) -> list[_Part]:
    people = person_request_spans(text)
    parts: list[_Part] = []
    for start, end in sentence_spans(text):
        if len(parts) > _MAX_PARTS:
            break
        own = [span for span in people if span[0] < end and span[1] > start]
        cuts = [
            (cut_start, cut_end, False)
            for cut_start, cut_end in _breaks(text, start, end)
            if not any(s < cut_end and cut_start < e for s, e in own)
        ]
        at = start
        for mark_start, mark_end, is_person in sorted(
            [*cuts, *((max(s, start), min(e, end), True) for s, e in own), (end, end, False)]
        ):
            parts.extend(_part(text, at, mark_start, (start, end), asks_for_a_person=False))
            if is_person:
                parts.extend(
                    _part(text, mark_start, mark_end, (start, end), asks_for_a_person=True)
                )
            at = max(at, mark_end)
    if len(parts) > _MAX_PARTS:
        last = parts[_MAX_PARTS - 1]
        asks_later = any(start >= last.start for start, _ in people)
        parts[_MAX_PARTS - 1 :] = [
            _Part(last.start, len(text), last.sentence, asks_later, holds_the_rest=True)
        ]
    return parts


def _part(
    text: str, start: int, end: int, sentence: tuple[int, int], *, asks_for_a_person: bool
) -> Iterator[_Part]:
    """Yield the part without the connectors around it, or nothing when no word is left."""
    if start < end and (lead := _LEADING_RE.match(text, start, end)) is not None:
        start = lead.end()
    if (trail := _TRAILING_RE.search(text, start, end)) is not None:
        end = trail.start()
    if any(char.isalnum() for char in text[start:end]):
        yield _Part(start, end, sentence, asks_for_a_person)


# --- Reading the parts ------------------------------------------------------------------------------
def _topics(words: str, intent: Intent, locale: LocaleCode) -> frozenset[str] | None:
    """Return the tax topics that *words* name, or None when nothing shows that they are about tax."""
    if code := intent.slots.get("hs_code"):
        return frozenset({f"hs:{code}"})
    folded = fold_amount_text(words)
    if _LATE_PENALTY_RE.search(folded):
        return frozenset({"ssra:penalties-extensions"})
    ontology = load_tax_ontology()
    routed = _routed(words, locale)
    concepts = ontology.link(routed).concepts
    topics = frozenset(
        topic
        for concept in concepts
        if concept.concept_id not in _NO_TAX_TOPICS
        for topic in (concept.concept_id, concept.broader)
        if topic is not None
    )
    is_about_tax = (
        topics
        or _ABOUT_THE_OFFICE_RE.search(folded)
        # The list of tax words holds the words of three languages, and "en" looks for all of them.
        or not (concepts or ontology.is_subject_unclear(routed, language="en"))
    )
    return topics if is_about_tax else None


def _has_a_subject(folded: str) -> bool:
    return (
        len(set(_WORD_RE.findall(folded)) - _NO_SUBJECT) > 1
        and _NEEDS_A_SUBJECT_RE.search(folded) is None
    )


def _somebody_wants_money(words: str) -> bool:
    """Tell whether *words* report a demand that the rule about cash answers, also without a question."""
    signs = scam_signs(words)
    return "payment" in signs and not signs.keys().isdisjoint({"stranger", "claims_an_office"})


def _read(text: str, part: _Part, locale: LocaleCode, *, is_first: bool) -> _Reading:
    words = text[part.start : part.end]
    intent = _classify(words, locale)
    name = intent.intent
    folded = fold_amount_text(words)
    is_question = _ASKS_RE.search(folded) is not None
    asks = is_question or _WANTS_RE.search(folded) is not None
    if name == IntentName.REQUEST_WAIVER_OR_DISPUTE_T4:
        # Cut off from its question, "waive my penalty" looks like a request, so the sentence decides
        # when the part asks nobody. And in a report of a scam, "you get a tax refund" are the words of
        # the scammer.
        sentence = text[slice(*part.sentence)]
        is_scam = reports_a_suspicious_contact(text)
        return _Reading(
            intent,
            is_goal=(_ASKS_US_TO_RE.search(folded) is not None and not is_scam)
            or (_classify(sentence, locale).intent == name and (asks or not is_scam)),
        )
    if part.asks_for_a_person:
        return _Reading(
            intent.model_copy(update={"intent": IntentName.HUMAN_HANDOFF, "slots": {}}),
            is_goal=True,
        )
    has_topics = name == IntentName.KNOWLEDGE_QA or name in GUIDES
    topics = _topics(words, intent, locale) if has_topics else None
    if (
        topics is None
        and name == IntentName.KNOWLEDGE_QA
        and locale == LocaleCode.EN  # The words without a subject are English.
        and _has_a_subject(folded)
        and not reports_a_suspicious_contact(text)
    ):
        topics = frozenset()
    if name in _NEVER_A_GOAL or (not is_first and _LEANS_BACK_RE.search(folded)):
        is_goal = False
    elif reports_a_suspicious_contact(words) or _somebody_wants_money(words):
        is_goal = True
    elif name == IntentName.KNOWLEDGE_QA:
        is_goal = is_question and topics is not None
    else:
        is_goal = asks
    return _Reading(intent, is_goal, is_question, topics, _details(intent, words))


def _read_all(text: str, parts: list[_Part], locale: LocaleCode) -> list[_Reading]:
    readings: list[_Reading] = []
    for index, part in enumerate(parts):
        reading = _read(text, part, locale, is_first=index == 0)
        # In "I want to pay my PAYE. When is the deadline?" the first sentence names the subject.
        if (
            index > 0
            and reading.is_question
            and not reading.is_goal
            and not (readings[-1].is_goal or readings[-1].is_question)
            and _NEEDS_A_SUBJECT_RE.search(text[part.start : part.end].lower())
        ):
            both = (parts[index - 1].start, part.end)
            reading = _read(text, _Part(*both, both, False), locale, is_first=True)
        readings.append(reading)
    return readings


def asks_only_for_a_person(text: str, *, locale: LocaleCode) -> bool:
    """Tell whether *text* asks for a person and holds no other request."""
    parts = _split(text)
    others = [part for part in parts if not part.asks_for_a_person]
    if len(others) == len(parts) or any(
        _FOLLOWS_UP_RE.search(text[part.start : part.end]) for part in others
    ):
        return False
    readings = _read_all(text, others, locale)
    if locale not in _LOCALES_WITH_QUESTION_WORDS and any(map(_may_ask, readings)):
        return False
    return not any(reading.is_goal for reading in readings)


def _may_ask(reading: _Reading) -> bool:
    """Tell whether a part names tax or a service, which can be a request in a language without rules."""
    if reading.intent.intent == IntentName.KNOWLEDGE_QA:
        return reading.topics is not None
    return reading.intent.intent not in _NEVER_A_GOAL


# --- Putting the goals together ---------------------------------------------------------------------
def _own_part(primary: Intent, readings: list[_Reading]) -> int | None:
    """Return the part that the primary intent comes from, or None when it comes from no single one."""
    goals = [index for index, reading in enumerate(readings) if reading.is_goal]
    same = [i for i, reading in enumerate(readings) if reading.intent.intent == primary.intent]
    own = [i for i in same if i in goals]
    if primary.intent != IntentName.KNOWLEDGE_QA:
        own += same
    # In "What is PAYE? My salary is 500,000 SSP." the calculation answers the question. And a message
    # is a knowledge question when nothing else fits it, so a guide can fit its one request better.
    answers = {
        IntentName.KNOWLEDGE_QA: GUIDES,
        IntentName.CALCULATE_PAYE: {IntentName.KNOWLEDGE_QA},
        IntentName.CALCULATE_WITHHOLDING: {IntentName.KNOWLEDGE_QA},
    }.get(primary.intent, frozenset[IntentName]())
    own += [i for i in goals if readings[i].intent.intent in answers]
    if primary.intent == IntentName.VERIFY_OFFICIAL_CHANNEL:
        # "An officer asked me for cash" tells what the warning is about. A question does not.
        own += [
            i
            for i in goals
            if readings[i].intent.intent == IntentName.KNOWLEDGE_QA and not readings[i].is_question
        ]
    return own[0] if own else None


def _steps(intent: Intent, words: str, locale: LocaleCode) -> frozenset[Request]:
    plan = build_execution_plan(
        intent=intent, canonical_query=_routed(words, locale), tier=RiskTier.T0
    )
    return frozenset(plan.steps)


def _same_request(
    text: str, part: _Part, reading: _Reading, goal: _Goal, parts: list[_Part]
) -> bool:
    if _is_another(reading, goal.intent, goal.details):
        return False
    words = text[part.start : part.end]
    if (
        goal.intent.intent == IntentName.VERIFY_OFFICIAL_CHANNEL
        and _IS_IT_RE.search(fold_amount_text(words))
        and find_channel_candidates(words).is_named
    ):
        return True
    if reading.intent.intent != goal.intent.intent:
        return False
    if reading.intent.intent != IntentName.KNOWLEDGE_QA:
        return True
    if any(parts[i].sentence == part.sentence for i in goal.parts) and (
        len(decompose_compound_legal_query(text[slice(*part.sentence)])) > 1
    ):
        # The knowledge search answers both questions of such a sentence.
        return True
    if reading.topics and goal.topics:
        return not reading.topics.isdisjoint(goal.topics)
    # "When is the deadline?" goes on with the question beside it. "What royalty applies to gold?" does
    # not, although the list of topics does not know it.
    without_topic = (
        [text[slice(*_span(parts[i]))] for i in goal.parts] if reading.topics else [words]
    )
    return any(_NEEDS_A_SUBJECT_RE.search(some.lower()) for some in without_topic)


def _words_of(text: str, indexes: list[int], parts: list[_Part]) -> str:
    """Return the words of these parts, with everything between two that stand side by side."""
    pieces: list[str] = []
    for index in indexes:
        if index - 1 in indexes:
            pieces[-1] += text[parts[index - 1].end : parts[index].end]
        else:
            pieces.append(text[parts[index].start : parts[index].end])
    return " ".join(pieces)


def asks_for_more(text: str, done: Intent, *, locale: LocaleCode) -> bool:
    """Tell whether *text*, which confirms the action *done*, asks for anything else."""
    parts = _split(text)
    same = {done.intent}
    if done.intent == IntentName.REPORT_SCAM:
        same.add(IntentName.VERIFY_OFFICIAL_CHANNEL)
    return any(
        reading.is_goal
        and (reading.intent.intent not in same or _is_another(reading, done, done.slots))
        # "Yes, please open the support case" confirms in words that no rule knows.
        and (
            reading.intent.intent != IntentName.KNOWLEDGE_QA
            or bool(reading.topics)
            or text[part.start : part.end].rstrip().endswith(("?", "؟"))
        )
        for part, reading in zip(parts, _read_all(text, parts, locale), strict=True)
    )


def find_goals(text: str, primary: Intent, *, locale: LocaleCode) -> FoundGoals:
    """Every different thing that the message asks for, the primary one first."""
    parts = _split(text)
    only_the_primary = FoundGoals((FoundGoal(primary, text.strip()),))
    if len(parts) < 2:
        return only_the_primary
    readings = _read_all(text, parts, locale)
    own = _own_part(primary, readings)
    first = _Goal(primary)
    if own is not None:
        first.add(own, readings[own])
    goals = [first]
    planned = _steps(primary, text, locale)
    gives_a_reason = any(r.is_goal and r.intent.intent in _HAS_A_REASON for r in readings)
    for index, reading in enumerate(readings):
        if index == own or not reading.is_goal:
            continue
        name = reading.intent.intent
        if gives_a_reason and name in GUIDES and not reading.is_question:
            continue
        is_planned = (
            (name != IntentName.KNOWLEDGE_QA or "hs_code" in reading.intent.slots)
            and primary.intent != IntentName.KNOWLEDGE_QA
            and not _is_another(reading, primary, first.details)
            and _steps(reading.intent, text[parts[index].start : parts[index].end], locale)
            <= planned
        )
        goal = (
            first
            if is_planned
            else next(
                (g for g in goals if _same_request(text, parts[index], reading, g, parts)), None
            )
        )
        if goal is None:
            goal = _Goal(reading.intent)
            goals.append(goal)
        goal.add(index, reading)
    if primary.intent == IntentName.OUT_OF_SCOPE:
        # "I want to open a shop in Konyo Konyo" asks nothing that the answer has to turn down.
        asks_nothing = not any(
            r.is_question for r in readings if r.intent.intent == IntentName.OUT_OF_SCOPE
        )
    else:
        # "Next step" names no subject of its own, and the turn before says which guide goes on.
        asks_nothing = (
            primary.intent in {*GUIDES, IntentName.KNOWLEDGE_QA}
            and (own is None or not readings[own].is_goal)
            and "guided_step_number" not in primary.slots
        )
    if (
        locale in _LOCALES_WITH_QUESTION_WORDS
        and asks_nothing
        and not any(
            _FOLLOWS_UP_RE.search(text[slice(*_span(part))])
            for part, reading in zip(parts, readings, strict=True)
            if not reading.is_goal
        )
    ):
        # "I registered for a TIN last year" tells something, and only the next sentence asks.
        goals.remove(first)
    is_cut = parts[-1].holds_the_rest
    # Whether a message tells of a fraud shows only the whole of it.
    if not goals or (
        len(goals) == 1
        and goals[0].intent.intent in {primary.intent, IntentName.VERIFY_OFFICIAL_CHANNEL}
    ):
        return only_the_primary._replace(is_cut=is_cut)
    if own is not None and primary.intent == IntentName.KNOWLEDGE_QA:
        # The guide fits this request better, now that the other requests have goals of their own.
        kinds = {readings[index].intent.intent for index in first.parts}
        if len(kinds) == 1 and not kinds.isdisjoint(GUIDES):
            first.intent = readings[own].intent
    _give_the_rest(goals, readings)
    tells_of_a_fraud = first.intent.intent in {
        IntentName.VERIFY_OFFICIAL_CHANNEL,
        IntentName.REPORT_SCAM,
    }
    if (
        first.parts
        and not tells_of_a_fraud
        and any(goal.details for goal in goals if goal is not first)
    ):
        # The classifier read the whole message, so the first request may hold a detail of another one.
        alone = _classify(_words_of(text, sorted(first.parts), parts), locale)
        if alone.intent == first.intent.intent:
            first.intent = alone
    goals.sort(key=lambda goal: goal.intent.intent != IntentName.REQUEST_WAIVER_OR_DISPUTE_T4)
    return FoundGoals(
        tuple(
            FoundGoal(goal.intent, _words_of(text, sorted(goal.parts), parts) or text.strip())
            for goal in goals
        ),
        is_cut,
    )


def _give_the_rest(goals: list[_Goal], readings: list[_Reading]) -> None:
    """Give each part without a goal to the one it belongs to.

    "My salary is 500,000 SSP" tells something for the request after it. "What documents do I need?"
    goes on with the one before it.
    """
    owners = {index: goal for goal in goals for index in goal.parts}
    first = goals[0]
    first_has_no_part = not first.parts
    for index, reading in enumerate(readings):
        if index in owners or reading.intent.intent == IntentName.OUT_OF_SCOPE:
            continue
        before = [owners[i] for i in range(index - 1, -1, -1) if i in owners]
        after = [owners[i] for i in range(index + 1, len(readings)) if i in owners]
        nearest = [*before, *after] if reading.is_question else [*after, *before]
        owner = first if first_has_no_part else nearest[0]
        owner.parts.append(index)
