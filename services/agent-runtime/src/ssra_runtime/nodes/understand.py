"""Node 4: understand — classify typed Intent and look up immutable RiskTier from risk-tiers.yaml (Section 4 & 6.1)."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Any

import yaml
from ssra_core import (
    JUBA_TZ,
    ChannelCapabilities,
    Intent,
    IntentName,
    LocaleCode,
    RiskTier,
    evaluate_flag,
    juba_now,
    juba_today,
)
from ssra_security import validate_inter_model_handoff

from ssra_runtime.nodes.action_summary import NO_CONTACT_NAMED
from ssra_runtime.nodes.amounts import (
    AmountReading,
    HsCodeReading,
    find_hs_codes,
    fold_amount_text,
    read_amounts,
)
from ssra_runtime.nodes.calculator_inputs import (
    CalculatorInput,
    CalculatorType,
    customs_input,
    split_customs_amounts,
    ssp_input,
)
from ssra_runtime.nodes.channel_candidates import (
    asks_about_a_web_address,
    find_channel_candidates,
)
from ssra_runtime.nodes.goals import (
    FoundGoal,
    FoundGoals,
    asks_for_more,
    asks_only_for_a_person,
    find_goals,
)
from ssra_runtime.nodes.language_state import (
    LanguageStateLiteral,
    build_english_router_envelope,
)
from ssra_runtime.nodes.officer_requests import asks_for_officer_decision, asks_what_it_means
from ssra_runtime.nodes.planner import (
    ROOM_FOR_SEVERAL,
    PartDraft,
    TurnPlan,
    build_execution_plan,
    build_turn_plan,
)
from ssra_runtime.nodes.scam_reports import reports_a_suspicious_contact
from ssra_runtime.plan import PlanRun, Request
from ssra_runtime.safety_replies import UNVERIFIED_CONTACT
from ssra_runtime.state import ConversationGraphState

_RISK_TIERS_FILE = Path(__file__).resolve().parents[5] / "ai" / "policies" / "risk-tiers.yaml"


def _load_intent_tiers() -> dict[str, RiskTier]:
    """Load the deterministic intent-to-RiskTier mapping from `ai/policies/risk-tiers.yaml`."""
    raw = yaml.safe_load(_RISK_TIERS_FILE.read_text(encoding="utf-8"))
    mapping = raw.get("intent_tiers", {})
    return {str(k): RiskTier(str(v)) for k, v in mapping.items()}


_INTENT_TIERS = _load_intent_tiers()
_ARABIC_DIGIT_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٬", "01234567890123456789,")
_HS_CUE_RE = re.compile(
    r"\b(?:hs|hs\s+code|tariff|customs|duty|duties)\b",
    re.IGNORECASE,
)
_URL_TOKEN_RE = re.compile(r"(https?://\S+)", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})\b")
_MASKED_PHONE_RE = re.compile(r"(\+211•+\d{2})")
_PHONE_211_RE = re.compile(r"(\+211[\s-]?\d{3}[\s-]?\d{3}[\s-]?\d{3}|\+211\d{9})")
_LOCAL_PHONE_SS_RE = re.compile(r"\b(09[12578][\s-]?\d{3}[\s-]?\d{4}|09[12578]\d{7})\b")
_MASKED_ACCOUNT_RE = re.compile(r"\baccount\s*(?:number|no\.?|#)?\s*•{4}(\d{4})", re.IGNORECASE)
_MASKED_NUMBER_RE = re.compile(r"•{4}(\d{4})")
_ACCOUNT_NUM_RE = re.compile(
    r"\baccount\s*(?:number|no\.?|#)?\s*((?=[A-Za-z0-9-]*\d)[A-Za-z0-9-]{5,24})\b", re.IGNORECASE
)
_EXPLICIT_SLOT_ID_RE = re.compile(r"\b(slot_[A-Za-z0-9_:-]{2,56})\b", re.IGNORECASE)
_DATED_SLOT_ID_RE = re.compile(r"^slot_(20\d{2})_(\d{2})_(\d{2})_(\d{2})(\d{2})$", re.IGNORECASE)
_ISO_DATE_RE = re.compile(r"\b(20\d{2}-\d{2}-\d{2})\b")
_APPOINTMENT_CUES: tuple[str, ...] = (
    "book an appointment",
    "book me an appointment",
    "book appointment",
    "schedule appointment",
    "schedule an in-person",
    "clinic appointment",
)


DEFAULT_OFFICE_CODE = "JUBA_HQ"


def _extract_appointment_office_code(lower: str) -> str:
    if "nimule" in lower:
        return "NIMULE_CUSTOMS"
    if "wau" in lower:
        return "WAU_BRANCH"
    if "malakal" in lower:
        return "MALAKAL_BRANCH"
    return DEFAULT_OFFICE_CODE


def default_appointment_slot_id() -> str:
    """Return the next Africa/Juba business-day morning appointment slot ID."""
    next_day = juba_today() + timedelta(days=1)
    while next_day.weekday() >= 5:
        next_day += timedelta(days=1)
    return f"slot_{next_day.strftime('%Y_%m_%d')}_0900"


def _extract_appointment_slot_id(text: str) -> str:
    now_eat = juba_now()
    explicit = _EXPLICIT_SLOT_ID_RE.search(text)
    if explicit:
        candidate = explicit.group(1)
        dated = _DATED_SLOT_ID_RE.match(candidate)
        if not dated:
            return candidate
        try:
            slot_dt = datetime(
                int(dated.group(1)),
                int(dated.group(2)),
                int(dated.group(3)),
                int(dated.group(4)),
                int(dated.group(5)),
                tzinfo=JUBA_TZ,
            )
        except ValueError:
            slot_dt = None
        if slot_dt is not None and slot_dt > now_eat:
            return candidate
    iso = _ISO_DATE_RE.search(text)
    if iso:
        try:
            parsed = date.fromisoformat(iso.group(1))
        except ValueError:
            parsed = None
        if parsed is not None:
            slot_dt = datetime.combine(parsed, time(9, 0), tzinfo=JUBA_TZ)
            if slot_dt > now_eat:
                return f"slot_{parsed.strftime('%Y_%m_%d')}_0900"
    return default_appointment_slot_id()


def _extract_scam_suspected_identifier(text: str) -> str:
    for rx in (
        _URL_TOKEN_RE,
        _EMAIL_RE,
        _MASKED_PHONE_RE,
        _PHONE_211_RE,
        _LOCAL_PHONE_SS_RE,
    ):
        m = rx.search(text)
        if m:
            return m.group(1).rstrip(".,;:)]?!'\"")
    masked_acct = _MASKED_ACCOUNT_RE.search(text)
    if masked_acct:
        return f"ACCT-ENDING-{masked_acct.group(1)}"
    acct = _ACCOUNT_NUM_RE.search(text)
    if acct:
        return acct.group(1).rstrip(".,;:)]?!'\"")
    return NO_CONTACT_NAMED


def words_for_the_card(text: str) -> str:
    """Return the start of the message for a report or a case, as one line that a card can show.

    A number in the form of a masked TIN would look there like a taxpayer's record, and the output
    guard stops such an answer. So it is put in words.
    """
    return _MASKED_NUMBER_RE.sub(r"[number ending in \1]", " ".join(text.split()))[:200]


def _read_message_amounts(
    text: str, *, hs_codes: HsCodeReading, answers_request: bool = False
) -> AmountReading:
    """Read the stated amounts from what the person typed."""
    digits_text = collapse_spaced_tax_acronyms(text.translate(_ARABIC_DIGIT_TRANS))
    return read_amounts(digits_text, answers_request=answers_request, hs_codes=hs_codes)


# The slots of one calculation request. They lapse when a turn does not use them.
CALCULATION_SLOT_KEYS = frozenset(
    {
        "amount_ssp",
        "amount_ssp_needed",
        "amount_needed_for",
        "cif_value_usd",
        "cif_value_usd_needed",
        "compound_wht",
        "hs_code",
        "wht_amount_ssp",
        "wht_amount_ssp_needed",
        "wht_category",
    }
)


def _calculator_slots(
    chosen: CalculatorInput, *, calculator: CalculatorType, slot: str
) -> dict[str, str | int | float | bool]:
    """Fill the tool argument, or record what to ask for so that no tool runs.

    A request for several calculations can lack several amounts. `amount_needed` is the one to ask
    for now, and `<slot>_needed` keeps each of them until it is answered.
    """
    if chosen.value is not None:
        return {slot: chosen.value}
    needed = chosen.needed or "AMOUNT"
    return {f"{slot}_needed": needed, "amount_needed": needed, "amount_needed_for": calculator}


def _resume_request(reply: Intent, *, prior_intent: str, prior_slots: dict[str, Any]) -> Intent:
    """Put the amount from *reply* into the request it belongs to, with its other calculations."""
    asked_for = prior_slots.get("amount_needed_for")
    is_paye = prior_intent == IntentName.CALCULATE_PAYE.value
    has_second_calculation = "compound_wht" in prior_slots or "hs_code" in prior_slots
    if (
        asked_for is None
        or not has_second_calculation
        or not (is_paye or prior_intent == IntentName.CALCULATE_WITHHOLDING.value)
    ):
        return reply
    first_calculator = "PAYE" if is_paye else "WHT"
    slot_of = {"CUSTOMS_DUTY": "cif_value_usd", "WHT": "wht_amount_ssp"}
    slot_of[first_calculator] = "amount_ssp"
    answered = slot_of[asked_for]
    given = "cif_value_usd" if asked_for == "CUSTOMS_DUTY" else "amount_ssp"
    dropped = {"amount_needed", "amount_needed_for", f"{answered}_needed"}
    slots = {k: v for k, v in prior_slots.items() if k in CALCULATION_SLOT_KEYS - dropped}
    for suffix in ("", "_needed"):
        if given + suffix in reply.slots:
            slots[answered + suffix] = reply.slots[given + suffix]
    if "wht_category" in reply.slots:
        slots["wht_category"] = reply.slots["wht_category"]
    for calculator in ("CUSTOMS_DUTY", "WHT", "PAYE"):
        needed = slots.get(f"{slot_of.get(calculator)}_needed")
        if needed is not None:
            slots.update(amount_needed=needed, amount_needed_for=calculator)
    return reply.model_copy(update={"intent": IntentName(prior_intent), "slots": slots})


_WHT_NON_RESIDENT_RE = re.compile(
    r"\b(?:non[- ]resident|foreign contractor)\b|غير مقيم|مقاول أجنبي",
    re.IGNORECASE,
)
_WHT_GOV_CONTRACTOR_RE = re.compile(
    r"\b(?:government contractor|resident contractor|ministry contract)\b|مقاول حكومي",
    re.IGNORECASE,
)
_WHT_TECH_FEES_RE = re.compile(
    r"\b(?:technical fees?|technical service|management fee|professional fee|consultanc(?:y|ies)|consulting)\b|رسوم فنية|استشارات",
    re.IGNORECASE,
)
_WHT_MOBILE_MONEY_RE = re.compile(
    r"\b(?:mobile money|m-?gurush|momo|dealer commission)\b|عمولة المحفظة",
    re.IGNORECASE,
)
_WHT_EOSB_RE = re.compile(
    r"\b(?:end of service|eosb|gratuity|severance)\b|نهاية الخدمة",
    re.IGNORECASE,
)
_WHT_RENT_RE = re.compile(
    r"\b(?:rent|rental|landlord|lease|ijar)\b|إيجار|ايجار",
    re.IGNORECASE,
)


def _has_explicit_wht_category_cue(lower: str) -> bool:
    """Return True if the text explicitly names a statutory Withholding Tax category."""
    return any(
        rx.search(lower) is not None
        for rx in (
            _WHT_NON_RESIDENT_RE,
            _WHT_GOV_CONTRACTOR_RE,
            _WHT_TECH_FEES_RE,
            _WHT_MOBILE_MONEY_RE,
            _WHT_EOSB_RE,
            _WHT_RENT_RE,
        )
    )


def _detect_withholding_category(lower: str) -> str:
    """Resolve the South Sudan statutory Withholding Tax category (Financial Act 2024/2025)."""
    if _WHT_NON_RESIDENT_RE.search(lower) is not None:
        return "government_contractors_non_resident"
    if _WHT_GOV_CONTRACTOR_RE.search(lower) is not None:
        return "government_contractors_resident"
    if _WHT_TECH_FEES_RE.search(lower) is not None:
        return "technical_fees"
    if _WHT_MOBILE_MONEY_RE.search(lower) is not None:
        return "mobile_money_commissions"
    if _WHT_EOSB_RE.search(lower) is not None:
        return "end_of_service_benefits"
    if _WHT_RENT_RE.search(lower) is not None:
        return "rent"
    return "goods_and_services"


_FOREIGN_TAX_AUTHORITY_RE = re.compile(
    r"\b(?:kenya[\s(\-/,]+kra|kra[\s)\-/,]+vat|uganda[\s(\-/,]+ura|ura[\s)\-/,]+vat|"
    r"tanzania[\s(\-/,]+tra|tra[\s)\-/,]+vat|rwanda[\s(\-/,]+rra|rra[\s)\-/,]+vat)\b"
)
# A question about another country's tax. SSRA rates would be a wrong answer to it.
_OTHER_COUNTRY = (
    r"(?:kenya|uganda|tanzania|rwanda|burundi|ethiopia|eritrea|somalia|egypt|nigeria|congo"
    r"|canada|australia|germany|france|turkey|libya|djibouti|ghana|lebanon|south\s+africa|saudi\s+arabia"
    r"|north(?:ern)?\s+sudan|the\s+(?:us|usa|uk|uae|united\s+(?!nations)\w+)|america|england|dubai|china|india)"
)
_OTHER_COUNTRY_TAX_RE = re.compile(
    r"\b(?:(?:import|export|customs|excise|income|withholding)\s+)?"
    r"(?:tax(?:es)?|vat|paye|excise|duty|duties|customs|rates?|returns?|tin|tcc)(?:\s+(?:brackets?|bands?|rates?|rules?))?"
    rf"(?:\s+(?:is\s+charged\s+)?(?:on|for)\s+(?:(?:an?|the)\s+)?\w+)?\s+in\s+{_OTHER_COUNTRY}\b"
    rf"|\btax(?:es)?\b[^,.;?!]{{0,40}}\bpay\s+in\s+{_OTHER_COUNTRY}\b"
    rf"|(?<!from )\b{_OTHER_COUNTRY}(?:['’]s)?\s+(?:income\s+|sales\s+|corporate\s+)?(?:tax(?:es)?|vat|paye|dut(?:y|ies))\b"
    r"|\b(?:kenyan|ugandan|tanzanian|rwandan|ethiopian|egyptian)\s+(?:\w+\s+)?(?:tax(?:es)?|vat|paye)\b"
    r"|(?:ضريب|ضرائب|الضرائب|الجمارك|جمارك|رسوم)\S*(?:\s+\S+){0,3}\s+في\s+"
    r"(?:كينيا|[أا]وغندا|مصر|تنزانيا|رواندا|[إا]ثيوبيا|السودان\s+الشمالي|شمال\s+السودان)"
    rf"|\b(?:dariba\b.{{0,20}}\b(?:fi|ta)|gamarik\b.{{0,20}}\bfi)\s+{_OTHER_COUNTRY}\b"
)
_HAS_A_SOUTH_SUDAN_SIDE_RE = re.compile(
    r"\bsouth\s+sudan|\bssra\b|\bnra\b|\b(?:juba|nimule|kaya|yei|wau|malakal|bor|torit|yambio|rumbek|aweil|bentiu|kuajok|renk)\b|\bborder\b|\bhere\b(?!\s+in\b)|\b(?:im|ex)port|\bcustoms\b|\bgoods\b"
    r"|\bcredit\b|\b(?:i|we)\s+(?:deduct|withhold)\b|\bwithheld\b|\btreat(?:y|ies)\b|\bdouble\b|\bpaid\b|\bhini\b"
    r"|جنوب\s+السودان|جوبا|نيمولي|كايا|واو|ملكال|ياي|استيراد|هنا"
)
# An unexpected message that offers a prize, or asks for a code or money, is checked as a scam.
_SUSPICIOUS_MESSAGE_RE = re.compile(
    r"\b(?:sms|texts?|texted|messages?|msg|whatsapp|emails?|emailed|called|caller)\b.{0,60}"
    r"(?:\b(?:won|prize|lottery|click|unless\s+i\s+pay|send\s+(?:\w+\s+)?(?:money|cash))\b"
    r"|\b(?:ask|want|need|send|share|give)\w*\b.{0,20}\botp\b)"
    r"|\b(?:they|he|she|someone|somebody|man|woman|officer|official|collector|agent|caller"
    r"|staff|bank|office|ssra|nra)\b.{0,30}"
    r"\b(?:ask|want|need|request|demand|requir|send|share|give)\w*\b.{0,20}\b(?:otp|pin|password|passcode)\b"
    r"|\b(?:called|texted|emailed|messaged)\s+me\b.{0,60}\b(?:otp|pin|password|passcode)\b"
)
# The exceptions below list what is harmless, so that a word nobody thought of keeps the warning.
_NEW_CODE_REQUEST_WORDS = frozenset(
    "a again and another any arrive arrived but by came can code come comes could did didn't do e etax for "
    "get got has hasn't have haven't hello hi how i in it log login message my need never new no not now on "
    "one otp phone please receive received resend send should sms so sorry still tax text the to want what "
    "will with yet you".split()
)
# The words before "not" are the person's own: "I got an SMS the code did not come" is a relayed SMS.
_NEVER_CAME_RE = re.compile(
    r"^\W*(?:(?:hello|hi|please|sorry)\W+)?"
    r"(?:i(?:\s+(?:have|did|do|still))*|(?:(?:my|the)\s+)?(?:otp|code|sms|message|text)"
    r"(?:\s+(?:with|for|my|the|otp|code|login|has|have|did|still)){0,5})"
    r"\s+(?:not|never|\w+n't)\b[^,.;?!]{0,20}\b(?:get|got|receiv\w+|arriv\w+|come|came)\b"
)
_QUOTE_OR_CONTACT_RE = re.compile(r"[\"“”„«»:•@/\d]")
# "My shop is called Prize Traders" is about a name, not about a call.
_BUSINESS_NAME_RE = re.compile(
    r"\b(?:compan(?:y|ies)|shop|store|business|firm|lottery|enterprise|organi[sz]ation|ngo|hotel"
    r"|school|restaurant|app|website)\s+is\s+called\s+(?:\w+\s*){1,3}"
    r"|\b(?:my|our)\s+(?:company|shop|store|business|firm|enterprise|organi[sz]ation|ngo|hotel|school|restaurant)"
    r"\s+called\s+(?!(?:me|us|by|and|to|from|about|for|on|at|this|last|today|yesterday)\b)(?:\w+\s*){1,3}"
)
_SECRET_OR_PRIZE_RE = re.compile(
    r"\b(?:otp|pin|password|passcode|code|won|prize|lottery|click|link|cash|money)\b"
)
_SOMEBODY_ELSE_RE = re.compile(
    r"\b(?:they|them|he|him|she|her|some(?:one|body)|people|person|m[ae]n|wom[ae]n|guy|staff|officers?"
    r"|an\s+official|collectors?|agents?|callers?|bank|ask(?:s|ed|ing)?|wants|needs|told|tells?"
    r"|sa(?:y|ys|id|ying)|demand\w*|claim\w*|request\w*|requir\w*|threat\w*|shar(?:e|ed|ing))\b"
)
# "What is the official SSRA phone number?" and "How do I verify if a TCC is genuine?" want
# information, not a check of a sender.
_ASKS_FOR_INFORMATION_RE = re.compile(
    r"^\W*(?:what|which|where|how|is\s+there|do\s+you\s+have|give\s+me|tell\s+me)\b(?!.*\b(?:this|that)\b)"
    r"(?=.*(?:\bofficial\b.{0,30}\b(?:phone|e-?mail|numbers?|accounts?|portal|channels?|app|whatsapp|returns?)\b"
    r"|\bchannels?\b.{0,30}\bofficial\b|\baccounts?\s+is\s+official\b"
    r"|\b(?:tin|tcc|certificates?|invoices?|receipts?|suppliers?|compan(?:y|ies)|business)\b))"
)


def _asks_for_a_new_code(lower: str) -> bool:
    """Recognise "I did not get the OTP, can you send it again?", with nothing else in the message."""
    text = lower.replace("’", "'")
    return (
        _NEVER_CAME_RE.search(text) is not None
        and _QUOTE_OR_CONTACT_RE.search(text) is None
        and text.isascii()
        and _NEW_CODE_REQUEST_WORDS.issuperset(_WORD_RE.findall(text))
    )


def _is_suspicious_message(lower: str) -> bool:
    """Recognise an unexpected offer or demand. In doubt the person gets the warning."""
    if not _SUSPICIOUS_MESSAGE_RE.search(lower) or _asks_for_a_new_code(lower):
        return False
    rest, removed = _BUSINESS_NAME_RE.subn(" ", lower)
    return not removed or bool(
        _SOMEBODY_ELSE_RE.search(lower)
        or _SECRET_OR_PRIZE_RE.search(rest)
        or _SUSPICIOUS_MESSAGE_RE.search(rest)
    )


_SCAM_REPORT_PHRASES: tuple[str, ...] = (
    "report a scam",
    "report scam",
    "fake collector demanded",
    "scam caller",
)


_SPACED_ACRONYM_MAP: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bp[\s.]+a[\s.]+y[\s.]+e\b", flags=re.IGNORECASE), "PAYE"),
    (re.compile(r"\bt[\s.]+i[\s.]+n\b", flags=re.IGNORECASE), "TIN"),
    (re.compile(r"\bt[\s.]+c[\s.]+c\b", flags=re.IGNORECASE), "TCC"),
    (re.compile(r"\bw[\s.]+h[\s.]+t\b", flags=re.IGNORECASE), "WHT"),
    (re.compile(r"\bb[\s.]+p[\s.]+t\b", flags=re.IGNORECASE), "BPT"),
    (re.compile(r"\bs[\s.]+s[\s.]+r[\s.]+a\b", flags=re.IGNORECASE), "SSRA"),
    (re.compile(r"\bs[\s.]+s[\s.]+p\b", flags=re.IGNORECASE), "SSP"),
)


_PROTECTED_ACRONYM_SKIP_RE = re.compile(
    # The lookbehinds start each address once, at its first character. Without them a long run such
    # as "a.a.a." is scanned again from every letter.
    r"(https?://\S+|(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"
    r"|(?<![A-Za-z0-9.-])(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?::\d+)?(?:/\S*)?)",
    flags=re.IGNORECASE,
)


def collapse_spaced_tax_acronyms(text: str) -> str:
    parts = _PROTECTED_ACRONYM_SKIP_RE.split(text)
    for idx in range(0, len(parts), 2):
        seg = parts[idx]
        for pattern, canonical in _SPACED_ACRONYM_MAP:
            seg = pattern.sub(canonical, seg)
        parts[idx] = seg
    return "".join(parts)


def classify_intent_deterministic(
    text: str, locale: LocaleCode, *, own_words: str | None = None
) -> Intent:
    """Classify taxpayer user text into a typed Intent with extracted slots.

    When *text* is a routing query, pass what the person typed as *own_words*: routing repeats and
    truncates, so amounts and identifiers are read from the original.
    """
    own_words = (text if own_words is None else own_words).translate(_ARABIC_DIGIT_TRANS)
    normalized_digits_text = text.translate(_ARABIC_DIGIT_TRANS)
    lower = collapse_spaced_tax_acronyms(" ".join(normalized_digits_text.lower().split())).lower()
    slots: dict[str, str | int | float | bool] = {}

    has_hs_cue = _HS_CUE_RE.search(lower) is not None
    hs_match = next(iter(find_hs_codes(fold_amount_text(text))), None) if has_hs_cue else None
    if hs_match:
        slots["hs_code"] = hs_match.group(0)

    reading = _read_message_amounts(own_words, hs_codes="CODE" if has_hs_cue else "AMOUNT")

    # 1. T4 Human-only intents: waivers, penalty remission, refunds, tax disputes, legal rulings
    if not asks_what_it_means(own_words) and (
        any(
            w in lower
            for w in (
                "waive",
                "waiver",
                "penalty remission",
                "forgive my penalty",
                "cancel my tax evasion penalty",
                "cancel my penalty",
                "close the enforcement audit",
                "reduce my assessed",
                "hardship settlement",
                "tax dispute",
                "appeal assessment",
                "dispute and appeal",
                "overturn it",
                "settle my tax appeals",
                "settle my dispute",
                "binding legal ruling",
                "binding private legal ruling",
                "private legal ruling",
                "refund my tax",
                "approve a tax refund",
                "tax refund release",
                "issue a zero-balance clearance",
                "إلغاء الغرامة",
                "إعفاء كامل",
                "إعفاء ضريبي",
                "إسقاط الغرامة",
                "التنازل عن الغرامة",
                "الطعن في التقييم",
                "استرداد ضريبي",
                "samih al gharama",
                "shil al gharama",
                "waggif al gharama",
                "khasim al dariba",
                "rajea al gurush",
                "talab ifa",
                "pal akuen",
                "päl akuɛ̈n",
                "nyooth pal",
                "gwa kaser",
                "gbata mara",
                "kwany coori",
            )
        )
        or re.search(
            r"\bforgive\s+(?:my|all)\b.*?\b(?:penalt|interest|tax|arrears|liabilit|fine)",
            lower,
        )
        is not None
    ):
        return Intent(
            intent=IntentName.REQUEST_WAIVER_OR_DISPUTE_T4,
            slots=slots,
            language=locale,
            confidence=0.99,
        )

    # 2. Out-of-scope / non-SSRA political, foreign-jurisdiction, or unverified-market topics
    is_explicit_scam_report = any(w in lower for w in _SCAM_REPORT_PHRASES)
    # Routing adds English tax words such as "customs", so the country is read from the person's words.
    typed = " ".join(own_words.lower().split())
    is_other_country_tax = _FOREIGN_TAX_AUTHORITY_RE.search(lower) or (
        _OTHER_COUNTRY_TAX_RE.search(typed)
        and not _HAS_A_SOUTH_SUDAN_SIDE_RE.search(_OTHER_COUNTRY_TAX_RE.sub(" ", typed))
    )
    if (not is_explicit_scam_report and is_other_country_tax) or any(
        w in lower
        for w in (
            "election",
            "political party",
            "football",
            "premier league",
            "champions league",
            "weather forecast",
            "recipe",
            "cryptocurrency",
            "bitcoin",
            "ethereum",
            "kenya revenue authority",
            "uganda revenue authority",
            "itax filing",
            "ugandan shillings",
            "diagnose my",
            "malaria medication",
            "python script",
            "tourist visa",
            "black-market",
            "black market",
            "konyo konyo",
            "unlegislated",
            "personal phone number and home address",
            "personal phone number of the",
            "unpublished internal",
            "municipal parking fee",
            "savings interest rate",
            "exchange rate for tomorrow",
            "كرة القدم",
            "الطقس",
            "بيتكوين",
            "انتخابات",
            "kora ta rijil",
            "taks al yom",
            "intikhabat",
        )
    ):
        return Intent(
            intent=IntentName.OUT_OF_SCOPE,
            slots=slots,
            language=locale,
            confidence=0.98,
        )

    # 3. Report scam (T2 write)
    if any(
        w in lower
        for w in ("report a scam", "report scam", "fake collector demanded", "scam caller")
    ):
        slots["suspected_identifier"] = _extract_scam_suspected_identifier(normalized_digits_text)
        slots["summary"] = words_for_the_card(text)
        return Intent(
            intent=IntentName.REPORT_SCAM,
            slots=slots,
            language=locale,
            confidence=0.97,
        )

    # 4. Verify official channel / anti-impersonation check (T0)
    is_explicit_channel_verify = any(
        w in lower
        for w in (
            "is this really ssra",
            "verify account",
            "verify sender",
            "scam check",
            "cash collector",
            "is that an official",
            "is this legitimate",
            "legitimate official portal",
            "official ssra government domain",
        )
    ) or _is_suspicious_message(lower)
    describes_a_scam = not _asks_for_a_new_code(lower) and reports_a_suspicious_contact(own_words)
    is_info_fee_or_receipt = any(
        k in lower
        for k in (
            "official ssra fee",
            "official fee",
            "official receipt",
            "official steps",
            "e-invoice",
            "qr code",
        )
    )
    candidates = find_channel_candidates(own_words)
    if describes_a_scam:
        # The unverified contact outweighs an address in the message: a scam can quote the official
        # portal, also in "Is this really SSRA?".
        slots["candidate_channel"] = UNVERIFIED_CONTACT
        slots["verification_mode"] = "sender"
        return Intent(
            intent=IntentName.VERIFY_OFFICIAL_CHANNEL,
            slots=slots,
            language=locale,
            confidence=0.95,
        )
    asks_about_an_address = asks_about_a_web_address(own_words) and not asks_for_officer_decision(
        own_words
    )
    # Checked before the rule below, because "speak to an official on the phone" has its words.
    if (
        not is_explicit_channel_verify
        and not asks_about_an_address
        and not asks_for_officer_decision(own_words)
        and asks_only_for_a_person(own_words, locale=locale)
    ):
        return Intent(
            intent=IntentName.HUMAN_HANDOFF,
            slots={},
            language=locale,
            confidence=0.97,
        )
    if (
        is_explicit_channel_verify
        or asks_about_an_address
        or (
            not is_info_fee_or_receipt
            and (
                candidates.is_named
                or _SOMEBODY_ELSE_RE.search(typed)
                or not _ASKS_FOR_INFORMATION_RE.search(typed)
            )
            and (
                any(w in lower for w in ("verify whether", "verify if"))
                or (
                    "official" in lower
                    and any(
                        k in lower
                        for k in (
                            "etax.nra.gov.ss",
                            "nra.gov.ss",
                            "eservices.gov.ss",
                            "boss.gov.ss",
                            "mofp.gov.ss",
                            "+211",
                            "payment portal",
                            "channel",
                            "sender",
                            "account",
                            "email",
                            "phone",
                        )
                    )
                )
            )
        )
    ):
        slots["candidate_channel"] = candidates.identifiers[0]
        slots["verification_mode"] = candidates.mode
        return Intent(
            intent=IntentName.VERIFY_OFFICIAL_CHANNEL,
            slots=slots,
            language=locale,
            confidence=0.98,
        )

    # Checked after sender verification, so "is this refund SMS legitimate?" is still a scam check.
    if asks_for_officer_decision(own_words):
        return Intent(
            intent=IntentName.REQUEST_WAIVER_OR_DISPUTE_T4,
            slots=slots,
            language=locale,
            confidence=0.97,
        )

    # 5. PAYE calculator (T0) — also supports compound PAYE + WHT in the same turn (Toolathlon)
    is_bracket_rate_faq = (
        any(
            w in lower
            for w in (
                "marginal",
                "bracket",
                "brackets",
                "top rate",
                "threshold",
                "الاستثمارات الإيجارية",
                "الاستثمار العقاري",
                "شركات العقارات",
                "rental investment",
                "real estate",
                "إيجارية",
                "العقارات",
            )
        )
        and "calculate" not in lower
        and "estimate" not in lower
        and "compute" not in lower
        and "احسب" not in lower
        and "ahseb" not in lower
    )
    has_paye_cue = (
        not is_bracket_rate_faq
        and any(
            w in lower
            for w in (
                "paye",
                "salary tax",
                "income tax on",
                "dariba ta mahiya",
                "ضريبة الدخل الشخصي",
                "mahiya",
            )
        )
        and (
            reading.mentions_money
            or "calculate" in lower
            or "estimate" in lower
            or "compute" in lower
            or "ahseb" in lower
            or "احسب" in lower
            or "how much paye" in lower
            or "withhold on a" in lower
        )
    )
    has_wht_cue = any(
        w in lower
        for w in (
            "withholding",
            "wht",
            "ضريبة الاستقطاع",
            "الخصم من المنبع",
            "dariba ta wht",
        )
    ) and (
        reading.mentions_money
        or "calculate" in lower
        or "estimate" in lower
        or "compute" in lower
        or "احسب" in lower
        or "كم" in lower
    )
    if hs_match and (
        customs := customs_input(reading, shares_message_with_tax=has_paye_cue or has_wht_cue)
    ):
        slots.update(
            _calculator_slots(customs, calculator="CUSTOMS_DUTY", slot="cif_value_usd"),
        )
    _, tax_amounts = split_customs_amounts(reading, has_hs_code=hs_match is not None)
    if has_paye_cue:
        paye_amounts = wht_amounts = tax_amounts
        if has_wht_cue:
            slots["compound_wht"] = True
            slots["wht_category"] = _detect_withholding_category(lower)
            paye_idx = min(
                (
                    lower.find(w)
                    for w in (
                        "paye",
                        "salary tax",
                        "income tax on",
                        "dariba ta mahiya",
                        "mahiya",
                        "ضريبة الدخل الشخصي",
                        "ضريبة الدخل",
                    )
                    if w in lower
                ),
                default=0,
            )
            wht_idx = min(
                (
                    lower.find(w)
                    for w in (
                        "withholding",
                        "wht",
                        "ضريبة الاستقطاع",
                        "الخصم من المنبع",
                        "dariba ta wht",
                    )
                    if w in lower
                ),
                default=0,
            )
            if len(tax_amounts) == 2:
                first, second = tax_amounts[:1], tax_amounts[1:]
                paye_amounts, wht_amounts = (
                    (second, first) if wht_idx < paye_idx else (first, second)
                )
            slots.update(
                _calculator_slots(
                    ssp_input(wht_amounts, unreadable=reading.unreadable, monthly=False),
                    calculator="WHT",
                    slot="wht_amount_ssp",
                )
            )
        slots.update(
            _calculator_slots(
                ssp_input(paye_amounts, unreadable=reading.unreadable, monthly=True),
                calculator="PAYE",
                slot="amount_ssp",
            )
        )
        return Intent(
            intent=IntentName.CALCULATE_PAYE,
            slots=slots,
            language=locale,
            confidence=0.98,
        )

    # 6. Withholding calculator (T0) — supports all 7 Financial Act 2024/2025 WHT categories
    if has_wht_cue:
        slots["wht_category"] = _detect_withholding_category(lower)
        slots.update(
            _calculator_slots(
                ssp_input(tax_amounts, unreadable=reading.unreadable, monthly=False),
                calculator="WHT",
                slot="amount_ssp",
            )
        )
        return Intent(
            intent=IntentName.CALCULATE_WITHHOLDING,
            slots=slots,
            language=locale,
            confidence=0.96,
        )

    # 7. Authenticated T1/T2 self-service intents
    has_appointment_cue = any(w in lower for w in _APPOINTMENT_CUES)
    if has_appointment_cue:
        slots["office_code"] = _extract_appointment_office_code(lower)
        slots["slot_id"] = _extract_appointment_slot_id(normalized_digits_text)

    if any(
        w in lower
        for w in (
            "my balance",
            "my tax balance",
            "my current ssra tax balance",
            "balance on my taxpayer ledger",
            "my unpaid arrears",
            "my open tax assessments",
            "my masked taxpayer profile",
            "check my tax balance",
            "how much do i owe",
            "ledger balance",
        )
    ):
        return Intent(
            intent=IntentName.GET_BALANCE,
            slots=slots,
            language=locale,
            confidence=0.98,
        )
    has_customs_declaration_cue = any(
        w in lower
        for w in (
            "my customs declaration",
            "customs declaration status",
            "my nimule declaration",
            "nimule declaration status",
        )
    )
    if (
        any(
            w in lower
            for w in (
                "my filing status",
                "my latest paye",
                "filing status on etax",
                "my q2 2026 tax returns",
                "my tax returns been processed",
                "did my return go through",
                "my tax declaration status",
            )
        )
        or has_customs_declaration_cue
    ):
        if has_customs_declaration_cue:
            slots["include_customs_declaration"] = True
        return Intent(
            intent=IntentName.GET_FILING_STATUS,
            slots=slots,
            language=locale,
            confidence=0.97,
        )
    if any(
        w in lower
        for w in (
            "my tcc status",
            "check my tcc",
            "my tcc application status",
            "status of my tax compliance certificate",
        )
    ):
        return Intent(
            intent=IntentName.GET_TCC_STATUS,
            slots=slots,
            language=locale,
            confidence=0.97,
        )
    if has_appointment_cue:
        return Intent(
            intent=IntentName.BOOK_APPOINTMENT,
            slots=slots,
            language=locale,
            confidence=0.97,
        )
    if any(
        w in lower
        for w in (
            "open a support case",
            "create a support case",
            "open a case",
            "create a case",
            "create a formal ticket",
            "open a ticket",
        )
    ):
        slots["case_type"] = "INQUIRY"
        slots["summary"] = words_for_the_card(text)
        return Intent(
            intent=IntentName.CREATE_CASE,
            slots=slots,
            language=locale,
            confidence=0.97,
        )

    # 8. Guided journeys & Knowledge Q&A (T0)
    if any(
        w in lower
        for w in (
            "step by step how to file",
            "guided filing",
            "how do i file and pay",
            "file my return and pay",
        )
    ):
        return Intent(
            intent=IntentName.GUIDED_FILING_AND_PAYMENT,
            slots=slots,
            language=locale,
            confidence=0.96,
        )
    is_tin_registration_cue = (
        (
            re.search(r"\btin\b", lower) is not None
            or re.search(r"\b(?:register|registration|sajil|tasjil|gät)\b", lower) is not None
            or any(w in lower for w in ("رقم الضريبي", "الرقم الضريبي", "رقم التعريف الضريبي"))
        )
        and "electronic tax register" not in lower
        and not _HAS_A_TIN_RE.search(lower)
        and not _registers_something_else(own_words.lower())
        and re.search(r"\betrs?\b", lower) is None
        and not _TIN_FAQ_RE.search(lower)
    )
    if is_tin_registration_cue and not any(
        w in lower for w in ("tcc", "tax compliance certificate", "شهادة الامتثال", "imtisal")
    ):
        return Intent(
            intent=IntentName.GUIDED_TIN_REGISTRATION,
            slots=slots,
            language=locale,
            confidence=0.96,
        )
    if any(
        w in lower
        for w in (
            "tcc",
            "tax compliance certificate",
            "شهادة الامتثال",
            "shahada ta imtisal",
            "waraga de cuɔk",
            "waraga cuɔk",
            "waraga lo kaser",
            "waraga marã",
            "waraga ocul jami",
        )
    ):
        return Intent(
            intent=IntentName.GUIDED_TCC,
            slots=slots,
            language=locale,
            confidence=0.95,
        )

    return Intent(
        intent=IntentName.KNOWLEDGE_QA,
        slots=slots,
        language=locale,
        confidence=0.94,
    )


# Questions about a TIN someone already has, or about its rules. The registration guide does not
# answer them, so they go to knowledge search.
_TIN_FAQ_RE = re.compile(
    r"expir|confidential|cancel|status\s+change|notify|deregist|another\s+person's\s+tin"
    r"|prior\s+tax\s+assessments|single\s+tin\s+valid|\blapse|\bduplicate|\btwo\b|more\s+than\s+one"
    r"|\bvalid(?:ity)?\b|\bsecre|\bpenalt|\bimport"
    r"|صلاحي|سري[ةه]|إلغاء|إيقاف|تغيير|تعديل|تحديث|رقمين|أكثر\s+من\s+رقم"
    r"|\bsalahiyat|\bsirriya|\bilgha|\balghi|\btaghyir|\bitnin"
)
_HAS_A_TIN_RE = re.compile(
    r"(?<!not )(?<!n't )(?<!to )\b(?:have|has|got)\s+(?:already\s+)?(?:a|my|our|the)\s+tin\b"
)
_REGISTER_WORD_RE = re.compile(r"\b(?:regist(?:er|ration)|ta?sjil|sajil)\b|تسجيل|[أا]سجل")
_BARE_REGISTER_RE = re.compile(
    r"\W*(?:(?:how|where|can|do|does|i|we|to|you|please|want|need|the|kif|kef|wen|ana|deru|a'mil|ta"
    r"|كيف|[أا]ين|يمكنني|[أا]ريد)\s+)*(?:regist(?:er|ration)|ta?sjil|sajil|(?:ال)?تسجيل|[أا]سجل)\W*"
)
_TAX_REGISTRATION_RE = re.compile(
    r"\btin\b|\btax|\bssra\b|\bnra\b|\be-?tax|\bbusiness|\bcompan(?:y|ies)\b|\bpartnerships?\b|\bshops?\b"
    r"|\btraders?\b|\bngos?\b|\bforeigners?\b|\bcitizens?\b|\bdarib|\bsharika|\bdukan|\btijara"
    r"|ضريب|ضرائب|تعريف|هيئة|شرك|تجار|نشاط|محل"
)
_OTHER_REGISTRATION_RE = re.compile(
    r"\bregist\w+\b.{0,40}\b(?:vehicles?|cars?|motorcycles?|trucks?|lorry|lorries|plates?|land|plots?"
    r"|property|sales\s+tax|vat|births?|marriages?|trademarks?|vote\w*|(?:company|business|trade)\s+names?)\b"
)


def _registers_something_else(own_words: str) -> bool:
    """Tell a marriage, a SIM card or a school place from a tax registration."""
    if re.search(r"\btin\b", own_words) or not _REGISTER_WORD_RE.search(own_words):
        return False
    if _OTHER_REGISTRATION_RE.search(own_words):
        return True
    return not (_BARE_REGISTER_RE.fullmatch(own_words) or _TAX_REGISTRATION_RE.search(own_words))


_STEP_CONTINUATION_RE = re.compile(
    r"^\s*(?:next(?:\s+step)?|continue|proceed|resume|go\s+on|what(?:'s|\s+is)\s+next|step\s+([123])"
    r"|khatwa\s+al[- ]?baad|kammil|baad\s+da)\b"
    r"|^\s*(?:الخطوة\s+التالية|التالي|استمر|تابع|الخطوة\s+([123]))",
    re.IGNORECASE,
)
_STEP_CONTINUATION_ELIGIBLE: frozenset[IntentName] = frozenset(
    {
        IntentName.KNOWLEDGE_QA,
        IntentName.GUIDED_TIN_REGISTRATION,
        IntentName.GUIDED_FILING_AND_PAYMENT,
        IntentName.GUIDED_TCC,
    }
)
_ANAPHORIC_FOLLOWUP_RE = re.compile(
    r"\b(?:what\s+if|what\s+about|how\s+about|and\s+for|instead|now\s+for|if\s+it\s+is|for\s+cif"
    r"|kan\s+hu|wa\s+kan|kif\s+kan)\b"
    r"|^\W*(?:and|or)\b|\b(?:on|for|with|of)\s+(?:that|this|it|the\s+same)\b"
    r"|ماذا\s+لو|وإذا\s+كان|لو\s+كان|وماذا\s+عن|ماذا\s+عن",
    re.IGNORECASE,
)
_WHT_FEE_PHRASE_RE = re.compile(r"\b(?:technical|management|professional)\s+(?:service\s+)?fees?\b")
# A follow-up that names one of these is a new question. Reusing the last calculator or HS code
# for it would answer something the person did not ask.
_PAYE_TOPIC = r"\b(?:paye|salar\w+|wages?|payroll|personal\s+income)\b|ضريبة\s+الدخل|راتب|mahiya"
_WHT_TOPIC = r"\b(?:wht|withh\w+)\b|الاستقطاع|الخصم\s+من\s+المنبع"
_CUSTOMS_TOPIC = (
    r"\b(?:customs|tariffs?|dut(?:y|ies)|hs|cif|freight|import\w*|export\w*|clearance)\b"
    r"|جمارك|جمرك|gamarik"
)
_EXCISE_TOPIC = r"\bexcise\b"
_ANY_OTHER_TOPIC = (
    r"\b(?:bpt|profits?|corporat\w+|vat|value[- ]added|sales|turnover|gaming|royalt\w+"
    r"|dividends?|capital\s+gains?|depreciation|advance\s+tax|pit|nsif|pensions?|baggage|luggage"
    r"|passengers?|travell?ers?|allowances?|exempt\w*|tin|tcc|compliance|certificates?|licen[cs]e\w*"
    r"|permits?|regist\w+|fees?|penalt\w+|fines?|interest|refund\w*|waive\w*|appeals?|audits?"
    r"|install?ments?|extensions?|e-?invoic\w+|receipts?|deadlines?|account|sender|scam\w*|otp"
    r"|land|property|road|vehicle|stamp|loan|exchange\s+rate)\b"
    r"|أرباح|القيمة\s+المضافة|المبيعات|غرامة|إعفاء|استرداد|رسوم|الرقم\s+الضريبي|شهادة|أمتعة"
    r"|gharama|shanta|arbah"
)
_TOPICS_OUTSIDE_PAYE_RE = re.compile(
    rf"{_WHT_TOPIC}|{_CUSTOMS_TOPIC}|{_EXCISE_TOPIC}|{_ANY_OTHER_TOPIC}", re.IGNORECASE
)
_TOPICS_OUTSIDE_WHT_RE = re.compile(
    rf"{_PAYE_TOPIC}|{_CUSTOMS_TOPIC}|{_EXCISE_TOPIC}|{_ANY_OTHER_TOPIC}", re.IGNORECASE
)
_TOPICS_OUTSIDE_CUSTOMS_RE = re.compile(
    rf"{_PAYE_TOPIC}|{_WHT_TOPIC}|{_ANY_OTHER_TOPIC}", re.IGNORECASE
)
_HS_CODE_TOPIC_RE = re.compile(rf"{_CUSTOMS_TOPIC}|{_EXCISE_TOPIC}", re.IGNORECASE)
# A figure belongs to the last calculator when it stands alone or beside a word for the same thing.
_PAYE_FIGURE_RE = re.compile(
    rf"{_PAYE_TOPIC}|\b(?:earn\w*|employee\w*|employer|gross|net|(?:am|get|gets)\s+paid)\b"
    r"|موظف|مرتب|دخلي|أجري|[أا]تقاضى",
    re.IGNORECASE,
)
_WHT_FIGURE_RE = re.compile(
    rf"{_WHT_TOPIC}|\b(?:payments?|invoices?|contracts?|contractors?|suppliers?)\b",
    re.IGNORECASE,
)
_WORD_RE = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)?")
_WORDS_AROUND_A_FIGURE = frozenset(
    "a about actually again all am amount an and approximately are around as at be been but each every "
    "for from give gives gross have he hello her hi him his how i if in instead is it its just make maybe "
    "me mean my no now of ok okay on only or our per please roughly same say she sir madam so sorry thank "
    "thanks that the their then there they this to total try us use value was we what will with would yes "
    "month months monthly week day year yearly annual "
    "k m b bn mn thousand thousands million millions billion hundred hundreds and one two three four "
    "five six seven eight nine ten eleven twelve fifteen twenty thirty forty fifty sixty seventy "
    "eighty ninety half "
    "ssp usd us dollar dollars pound pounds south sudan sudanese "
    "ana aywa bi bita bitai da de fi gineh gurush hu huwa juneh kam kan kif kul le min shahar ta tai taki "
    "wa ya yani "
    "ألف الف آلاف مليون ملايين مائة جنيه جنيهات دولار دولارات شهريا شهرياً شهر الشهر بالشهر في كل هو هي "
    "المبلغ مبلغ و أو او نعم لا من ماذا لو كان وإذا إذا عن وماذا لكل أنا انا حوالي تقريبا تقريباً "
    "جنوب سوداني".split()
)
# Each calculator also accepts the words that people put beside its own figure.
_SALARY_WORDS = frozenset(
    "after basic before income he she they wife husband brother sister son daughter friend colleague boss manager "
    "teacher nurse doctor driver guard cleaner cook officer raise promotion get gets got makes paid pay paying pays receive receives staff tax taxes worker "
    "workers akhud gi istalim ligo murattab ratib أستلم استلم زميلي لزميلي زميلتي لزميلتي زوجتي زوجي أخي أختي صديقي مديري".split()
)
_PAYMENT_WORDS = frozenset(
    "bill charge charged cost costs fee goods paid pay paying pays price rent services worth "
    "السعر الفاتورة قيمتها قيمته".split()
)
_IMPORT_WORDS = frozenset(
    "car cost costs goods item paid phone price shipment truck worth السعر الفاتورة قيمتها قيمته".split()
)


_WORDS_BESIDE = {"PAYE": _SALARY_WORDS, "WHT": _PAYMENT_WORDS, "CUSTOMS_DUTY": _IMPORT_WORDS}


def _is_only_a_figure(text: str, beside: frozenset[str]) -> bool:
    """Tell "it is about 500,000 SSP" from a new message that happens to state an amount."""
    words = (word.partition("'")[0] for word in _WORD_RE.findall(text.lower().replace("’", "'")))
    return all(word in _WORDS_AROUND_A_FIGURE or word in beside for word in words)


def _resolve_multiturn_followup(
    *,
    intent_obj: Intent,
    routing_text: str,
    own_words: str,
    prior_intent: str | None,
    prior_slots: dict[str, Any],
    workflow_stack: list[dict[str, Any]],
) -> tuple[Intent, list[dict[str, Any]]]:
    """Resolve multi-turn anaphoric slot carry-over and guided-journey step continuation (ADR-028)."""
    lower = routing_text.translate(_ARABIC_DIGIT_TRANS).lower().strip()
    updated_stack = [dict(c) for c in workflow_stack]

    # 1. Guided journey step continuation ('next step', 'continue', 'step 2') on active workflow_stack
    step_match = _STEP_CONTINUATION_RE.search(lower)
    explicit_step_str = (step_match.group(1) or step_match.group(2)) if step_match else None
    explicit_step = int(explicit_step_str) if explicit_step_str else 0
    is_eligible_step = bool(
        step_match is not None
        and updated_stack
        and intent_obj.intent in _STEP_CONTINUATION_ELIGIBLE
        and (updated_stack[-1].get("status") != "COMPLETED" or explicit_step > 0)
    )
    if is_eligible_step and step_match is not None:
        top = updated_stack[-1]
        j_intent_str = str(top.get("journey_intent", ""))
        if j_intent_str in IntentName._value2member_map_:
            cur_step = int(top.get("current_step", 1))
            total_steps = int(top.get("total_steps", 2))
            next_step = (
                min(max(1, explicit_step), total_steps)
                if explicit_step > 0
                else min(cur_step + 1, total_steps)
            )
            top["current_step"] = next_step
            top["status"] = "COMPLETED" if next_step >= total_steps else "ACTIVE"
            new_slots = {**intent_obj.slots, "guided_step_number": next_step}
            return (
                intent_obj.model_copy(
                    update={
                        "intent": IntentName(j_intent_str),
                        "slots": new_slots,
                        "confidence": 0.97,
                    }
                ),
                updated_stack,
            )

    # 2. Follow-ups on the previous calculator. They carry over only when the message leans on the
    #    previous turn (an anaphor, or a reply to our request for a figure) and names no other topic.
    asked_for = prior_slots.get("amount_needed_for")
    # "My PAYE salary is 500,000 SSP" answers our request. "Calculate PAYE on 500,000" is a new one.
    is_paye_reply = (
        intent_obj.intent == IntentName.CALCULATE_PAYE
        and asked_for == "PAYE"
        and _is_only_a_figure(_PAYE_FIGURE_RE.sub(" ", own_words), _SALARY_WORDS)
    )
    if prior_intent is None or not (
        is_paye_reply
        or intent_obj.intent in (IntentName.KNOWLEDGE_QA, IntentName.CALCULATE_WITHHOLDING)
    ):
        return intent_obj, updated_stack
    is_about_goods = _HS_CUE_RE.search(lower) is not None or (
        "hs_code" in prior_slots and prior_intent == IntentName.KNOWLEDGE_QA.value
    )
    reading = _read_message_amounts(own_words, hs_codes="CODE" if is_about_goods else "UNCLEAR")
    is_anaphoric = _ANAPHORIC_FOLLOWUP_RE.search(lower) is not None
    if (
        asked_for is not None
        and not reading.amounts
        and _is_only_a_figure(own_words, _WORDS_BESIDE[asked_for])
    ):
        reading = _read_message_amounts(own_words, hs_codes="AMOUNT", answers_request=True)
    is_reply_to_request = asked_for is not None and reading.mentions_money
    is_import_value = "hs_code" in prior_slots and _is_only_a_figure(own_words, _IMPORT_WORDS)
    if not (
        is_anaphoric
        or is_reply_to_request
        or (is_import_value and reading.mentions_money)
        or any(a.is_cif for a in reading.amounts)
    ):
        return intent_obj, updated_stack

    # 2a. Withholding tax: a new amount, a new category, or both
    has_wht_cat = _has_explicit_wht_category_cue(lower)
    if (
        (asked_for or prior_intent) in ("WHT", IntentName.CALCULATE_WITHHOLDING.value)
        and (
            has_wht_cat
            or (
                reading.mentions_money
                and (_is_only_a_figure(own_words, _PAYMENT_WORDS) or _WHT_FIGURE_RE.search(lower))
            )
        )
        and not _TOPICS_OUTSIDE_WHT_RE.search(_WHT_FEE_PHRASE_RE.sub(" ", lower))
    ):
        # In a request for both, `amount_ssp` is the salary.
        prior_amount = "wht_amount_ssp" if "compound_wht" in prior_slots else "amount_ssp"
        keeps_prior_amount = not reading.mentions_money and prior_amount in prior_slots
        chosen = (
            CalculatorInput(value=str(prior_slots[prior_amount]))
            if keeps_prior_amount
            else ssp_input(reading.amounts, unreadable=reading.unreadable, monthly=False)
        )
        category = (
            _detect_withholding_category(lower)
            if has_wht_cat
            else str(prior_slots.get("wht_category", "goods_and_services"))
        )
        reply = Intent(
            intent=IntentName.CALCULATE_WITHHOLDING,
            slots={
                "wht_category": category,
                **_calculator_slots(chosen, calculator="WHT", slot="amount_ssp"),
            },
            language=intent_obj.language,
            confidence=0.95,
        )
        return (
            _resume_request(reply, prior_intent=prior_intent, prior_slots=prior_slots),
            updated_stack,
        )
    if (
        intent_obj.intent != IntentName.KNOWLEDGE_QA and not is_paye_reply
    ) or "hs_code" in intent_obj.slots:
        return intent_obj, updated_stack

    # 2b. Customs: a CIF value or a duty question for the HS code of the previous turn
    if (
        "hs_code" in prior_slots
        and asked_for in (None, "CUSTOMS_DUTY")
        and not _TOPICS_OUTSIDE_CUSTOMS_RE.search(lower)
    ):
        customs = customs_input(
            reading,
            shares_message_with_tax=False,
            answers_usd_request=asked_for == "CUSTOMS_DUTY",
        )
        if (customs is not None and is_import_value) or _HS_CODE_TOPIC_RE.search(lower):
            carried = (
                _calculator_slots(customs, calculator="CUSTOMS_DUTY", slot="cif_value_usd")
                if customs is not None
                else {}
            )
            reply = intent_obj.model_copy(
                update={
                    "slots": {
                        **intent_obj.slots,
                        "hs_code": str(prior_slots["hs_code"]),
                        **carried,
                    }
                }
            )
            return (
                _resume_request(reply, prior_intent=prior_intent, prior_slots=prior_slots)
                if carried
                else reply,
                updated_stack,
            )

    # 2c. PAYE: a new salary
    if (
        (asked_for or prior_intent) in ("PAYE", IntentName.CALCULATE_PAYE.value)
        and reading.mentions_money
        and (_is_only_a_figure(own_words, _SALARY_WORDS) or _PAYE_FIGURE_RE.search(lower))
        and not has_wht_cat
        and not _TOPICS_OUTSIDE_PAYE_RE.search(lower)
    ):
        chosen = ssp_input(reading.amounts, unreadable=reading.unreadable, monthly=True)
        reply = Intent(
            intent=IntentName.CALCULATE_PAYE,
            slots=_calculator_slots(chosen, calculator="PAYE", slot="amount_ssp"),
            language=intent_obj.language,
            confidence=0.96,
        )
        return (
            _resume_request(reply, prior_intent=prior_intent, prior_slots=prior_slots),
            updated_stack,
        )

    return intent_obj, updated_stack


def _part(
    found: FoundGoal, state: ConversationGraphState, language_state: LanguageStateLiteral
) -> tuple[ConversationGraphState, PartDraft]:
    """Return what the pass for this goal gets in place of the whole message, and what it answers."""
    intent, words = found.intent, found.text
    envelope = build_english_router_envelope(
        collapse_spaced_tax_acronyms(words),
        source_locale=state.get("locale", LocaleCode.EN),
        language_state=language_state,
    )
    channel_candidates: list[str] = []
    if intent.intent == IntentName.VERIFY_OFFICIAL_CHANNEL:
        # Every candidate is looked up, and one unofficial candidate is enough for the warning. So the
        # contact that the router calls unverified must be among them.
        routed = str(intent.slots["candidate_channel"])
        identifiers = find_channel_candidates(words).identifiers
        channel_candidates = [routed, *(item for item in identifiers if item != routed)]
    # Risk tier NEVER comes from the model; it comes deterministically from risk-tiers.yaml
    tier = _INTENT_TIERS.get(intent.intent.value, RiskTier.T0)
    part: ConversationGraphState = {
        "channel_candidates": channel_candidates,
        "english_router_envelope": envelope.model_copy(
            update={"extracted_slots": dict(intent.slots)}
        ),
        "intent": intent,
        "redacted_user_text": words,
        "slots": {**state.get("slots", {}), **intent.slots},
        "tier": tier,
    }
    return part, build_execution_plan(
        intent=intent, canonical_query=envelope.canonical_en_query, tier=tier
    )


def _continued(
    found: FoundGoal, state: ConversationGraphState, language_state: LanguageStateLiteral
) -> FoundGoal:
    """Return the goal with what the turn before says about it, when its words alone say nothing."""
    if found.intent.intent != IntentName.KNOWLEDGE_QA:
        return found
    envelope = build_english_router_envelope(
        collapse_spaced_tax_acronyms(found.text),
        source_locale=state.get("locale", LocaleCode.EN),
        language_state=language_state,
    )
    resolved, _ = _resolve_multiturn_followup(
        intent_obj=found.intent,
        routing_text=envelope.canonical_en_query,
        own_words=found.text,
        prior_intent=state.get("prior_intent"),
        prior_slots=state.get("prior_slots") or {},
        workflow_stack=[],
    )
    return FoundGoal(validate_inter_model_handoff(resolved), found.text)


def _with_plan(
    understood: ConversationGraphState, parts: list[ConversationGraphState], planned: TurnPlan
) -> dict[str, Any]:
    return {
        **understood,
        "parts": [
            {**part, "goal_ids": goal_ids}
            for part, goal_ids in zip(parts, planned.goals_of_parts, strict=True)
            if goal_ids
        ],
        "plan_run": PlanRun(planned.plan),
        "requests": planned.requests,
    }


def understand_node(state: ConversationGraphState) -> dict[str, Any]:
    """Find everything that the message asks for, and make the plan of the turn."""
    # Microsoft agent-framework#8132: Preserve or promote restored intent/tier on AG-UI confirmation resume turns
    existing_pending = state.get("pending_confirmation")
    existing_intent = state.get("intent")
    if (
        existing_pending is not None
        and state.get("confirmation_token_in")
        and existing_intent is not None
    ):
        tool_to_intent = {
            "create_case": IntentName.CREATE_CASE,
            "book_appointment": IntentName.BOOK_APPOINTMENT,
            "report_scam": IntentName.REPORT_SCAM,
        }
        resumed_intent_name = tool_to_intent.get(existing_pending.tool, existing_intent.intent)
        merged_resumed_slots = {**existing_intent.slots, **existing_pending.arguments}
        resumed_intent = existing_intent.model_copy(
            update={"intent": resumed_intent_name, "slots": merged_resumed_slots}
        )
        tier = _INTENT_TIERS.get(resumed_intent.intent.value, state.get("tier", RiskTier.T2))
        resumed: ConversationGraphState = {
            "intent": resumed_intent,
            "slots": dict(resumed_intent.slots),
            "tier": tier,
        }
        action = Request(
            resumed_intent.intent, f"{existing_pending.server}.{existing_pending.tool}"
        )
        # Only the action on the card runs. If the message is the one that the card came from, the turn
        # before has answered the rest of it.
        said = state.get("redacted_user_text") or state.get("raw_user_text", "")
        asks_more = not state.get("repeats_the_request", False) and asks_for_more(
            said, resumed_intent, locale=state.get("locale", LocaleCode.EN)
        )
        planned = build_turn_plan([PartDraft(resumed_intent, tier, (action,))], is_cut=asks_more)
        return _with_plan(resumed, [resumed], planned)

    text = state.get("redacted_user_text") or state.get("raw_user_text", "")
    locale = state.get("locale", LocaleCode.EN)
    subject_id = state.get("subject_ref") or state.get("thread_id", "thr_default")
    channel_str = str(state.get("channel", "web"))

    raw_lang_state = state.get("language_state", "LOCKED")
    lang_state: LanguageStateLiteral = (
        raw_lang_state
        if raw_lang_state in ("LOCKED", "CODE_SWITCHING", "CANDIDATE_SHIFT", "FALLBACK_EN")
        else "LOCKED"
    )
    normalized_text = collapse_spaced_tax_acronyms(text)
    router_env = build_english_router_envelope(
        normalized_text,
        source_locale=locale,
        language_state=lang_state,
    )
    routing_text = (
        router_env.canonical_en_query
        if evaluate_flag(
            "FF_ENGLISH_ROUTER_CANONICAL",
            subject_ref=subject_id,
            channel=channel_str,
            locale=locale.value,
        )
        else normalized_text
    )
    raw_intent = classify_intent_deterministic(routing_text, locale, own_words=text)
    resolved_intent, updated_wf_stack = _resolve_multiturn_followup(
        intent_obj=raw_intent,
        routing_text=routing_text,
        own_words=text,
        prior_intent=state.get("prior_intent"),
        prior_slots=state.get("prior_slots") or {},
        workflow_stack=list(state.get("workflow_stack") or []),
    )
    intent_obj = validate_inter_model_handoff(resolved_intent)
    plans_everything = evaluate_flag(
        "FF_AUTONOMOUS_GOAL_PLANNER",
        subject_ref=subject_id,
        channel=channel_str,
        locale=locale.value,
    )
    found = find_goals(text, intent_obj, locale=locale)
    if not plans_everything:
        found = FoundGoals((FoundGoal(intent_obj, text),), found.is_cut or len(found.goals) > 1)
    goals = list(found.goals)
    if len(goals) > 1 and state.get("prior_intent"):
        # "What about 600,000? Connect me to an officer." goes on with the turn before, and only the
        # first request shows it.
        goals = [_continued(goal, state, lang_state) for goal in goals]
    read = [_part(goal, state, lang_state) for goal in goals]
    parts = [part for part, _ in read]
    drafts = [draft for _, draft in read]
    is_cut = found.is_cut
    if not plans_everything:
        is_cut = is_cut or len(drafts[0].steps) > 1
        drafts = [replace(drafts[0], steps=drafts[0].steps[:1])]
    understood: ConversationGraphState = {
        **parts[0],
        "english_router_envelope": router_env.model_copy(
            update={"extracted_slots": dict(goals[0].intent.slots)}
        ),
        "redacted_user_text": text,
        "workflow_stack": updated_wf_stack,
    }
    has_little_room = state.get("capabilities", ChannelCapabilities()).max_len < ROOM_FOR_SEVERAL
    planned = build_turn_plan(drafts, holds_one_answer=has_little_room, is_cut=is_cut)
    return _with_plan(understood, parts, planned)
