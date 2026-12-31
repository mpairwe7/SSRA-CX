"""Recognise a message about a contact that looks like a scam, in English, Arabic and Juba Arabic.

People describe a scam in countless ways, so no sentence pattern is tried. The rule counts
independent signs instead: a secret that somebody asks for, a lure, a threat, a stranger who claims an
office, a payment, an odd channel, doubt. One sign alone is everyday life ("my bank asked for a tax
certificate"). Enough of them together get the warning.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ssra_runtime.nodes.amounts import fold_amount_text

_MAX_CHARS = 1200
_ENOUGH = 3
_STRANGER_WANTS_MONEY = {"stranger", "payment"}
_DOUBLED_LETTER_RE = re.compile(r"([a-z])\1")

# Arabic patterns are written in folded letters: hamza carriers as alef, taa marbuta as haa, alef
# maqsura as yaa. Juba Arabic patterns are written without doubled letters.
_AR = r"(?<!\w)(?:و|ف)?(?:ال|بال|لل|ب|ل)?"
_AR_PRIVATE = (
    r"(?:رمز|كود|otp|pin|باسوو?رد|رقم\w*\s+(?:ال)?سري|كلم[هت]\s+(?:ال)?(?:مرور|سر)|ارقام\s+(?:ال)?ثلاث\w*"
    r"|بيانات\w*|اسم\s+(?:ال)?مستخدم|دفتر\s+(?:ال)?شيكات|صور[هت]?\s+(?:بطاق\w*|جواز\w*)|رقم\s+محفظ\w*)"
)
_AR_DEMAND = (
    r"(?:طلب(?:و|وا|ت)?|(?:ب|بي|بت|ت|ي)طلب\w*|طالب\w*|ارسل|رسل|ادخل|ابعت|سجل|ادي[هت]\w*|اديتها"
    r"|(?:داير|عايز|عاوز)(?:ه|ين)?\s+مني|(?:اراد\w*|(?:ت|ي)ريد)|كتبت)"
)
_EN_PRIVATE = (
    r"(?:otp|pin|pass\s?(?:words?|codes?)|(?:digit|verification|login|secret|security|sms|one[- ]time)\s+codes?"
    r"|codes?|card\s+(?:number|details)|banking\s+(?:login|details)|log\s?in|(?:photo|picture|scan|copy)\s+of\s+my"
    r"\s+(?:id|passport|card))"
)
_PGA_PRIVATE = (
    r"(?:otp|pin|pasword|code|secret|sira?|num(?:ber)?\s+ta\s+(?:card|account|akaunt)|sura\s+ta\s+(?:pasb?or\w*|id)"
    r"|zol\s+id)"
)


@dataclass(frozen=True)
class _Sign:
    name: str
    weight: int
    pattern: re.Pattern[str]


_SIGNS: tuple[_Sign, ...] = (
    # "How does the directive protect taxpayers from fake collectors?" is a question about a rule,
    # and "How much tax does a man on 500000 pay?" is a calculation.
    _Sign(
        "asks_about_the_rules",
        -2,
        re.compile(
            r"\bhow\s+do(?:es)?\s+(?:the|ssra|nra)\b|\bdirective\b|توجيه"
            r"|\bhow\s+much\b|\b(?:calculate|compute|withh\w+|wht|paye|salar\w+|earn\w*|customs\s+duty\s+on)\b"
            r"|(?<!\w)(?:و)?(?:كم|احسب|حساب\s+ضريبه|راتب\w*|مرتب\w*)(?!\w)|\b(?:kam|mahiya|murat+ab)\b"
        ),
    ),
    _Sign(
        "fraud_named",
        3,
        re.compile(
            r"\b(?:scam\w*|fraud\w*|con\s?m[ae]n|impost[eo]rs?|imperson\w+|posing\s+as|phishing|fake|haramiya?|nasab\w*|muzawar|kazab)\b"
            r"|\bthis\s+a\s+con\b"
            rf"|{_AR}(?:احتيال|نصاب\w*|محتال\w*|مزور\w*|مزيف\w*|وهمي\w*|حرامي\w*|انتحال)(?!\w)(?!\s+(?:ال)?ضريب)"
            r"|ينتحل\w*|(?<!\w)اتخدعت|(?<!\w)خدع\w*"
        ),
    ),
    _Sign(
        "secret_wanted",
        3,
        re.compile(
            rf"\b(?:ask\w*|wants?|need\w*|requir\w*|demand\w*|send|sending|submit|enter|confirm|give|share|read)\b"
            rf"(?!\s+me\s+(?:a\s+)?(?:new|another)).{{0,40}}\b{_EN_PRIVATE}\b"
            rf"|(?<!\w)(?:و|ف|ب)?{_AR_DEMAND}(?!\w).{{0,35}}?{_AR}{_AR_PRIVATE}"
            rf"|\b(?:aju|ayzu|awzu|rasul\w*|adi|lazim|gi\s+talab)\b.{{0,30}}\b{_PGA_PRIVATE}\b"
        ),
    ),
    _Sign(
        "lure",
        2,
        re.compile(
            r"\b(?:won|winner|prizes?|lottery|jackpot|congratulations|selected|giveaway|grant|half\s+price)\b"
            r"|\b(?:wipe|clear|erase)\b.{0,20}\b(?:debts?|arrears)\b|\brefund\b.{0,25}\b(?:approved|waiting|ready)\b"
            rf"|{_AR}(?:ربح\w*|كسبت|فزت|مبروك|تهانينا|جا[ءئي]?ز[هت]\w*|قرع[هت]|مجانا|حوافز)(?!\w)|تم\s+اختيار\w*"
            r"|(?:شطب|(?:ي|ت|بي)مسح|(?:ي|ت|بي)لغي)\s+(?:ال)?(?:متاخرات|دين|ديون|ضريب\w*)|تخفيض\s+\d+|(?:استرداد|استرداد\s+ضريبي)\s+بقيمه"
            r"|مبلغ\s+راجع|تسترد\w*"
            r"|\b(?:kasab|jaiza|balash|won)\b|\b(?:shilu?|nagisu?|dakal)\b.{0,20}\b(?:gharama|tax|dariba|shokol)\b"
        ),
    ),
    _Sign(
        "threat",
        2,
        re.compile(
            r"\b(?:arrest\w*|police|court|jail|seal(?:ed)?|frozen|blocked|suspended|final\s+warning|or\s+(?:we|else|face))\b"
            rf"|{_AR}(?:حجز|قبض|بوليس|شرطه|سجن|محكمه|انذار|قسم)(?!\w)|(?:ح|حت|حي|ي|سي)(?:قفلو\w*|تقفل|وقف|توقف|قيف)(?!\w)"
            rf"|{_AR}(?:موقوف|محظور)\w*|يا\s+تدفع|والا(?!\w)|خلال\s+(?:ساعه|يومين|\d+\s+ساع\w*)"
            r"|\bbi\s+(?:gofulu?|sidu)\b|\bbolis\b|\bgofulu\b"
        ),
    ),
    _Sign(
        "no_papers_or_harm_done",
        2,
        re.compile(
            r"\bwithout\s+(?:a\s+)?(?:receipt|id|papers)\b|\bn['’]?o?t\s+show\b|\bno\s+(?:receipt|id|papers)\b|\bwhat\s+now\b|\bmoving\s+my\s+screen\b"
            r"|\b(?:to\s+(?:his|her)|personal|own)\s+(?:\w+\s+){0,2}(?:account|number|wallet|phone)\b"
            r"|\b(?:never|did\s?n['’]?o?t)\s+(?:ask|request|register)\w*"
            r"|(?:بدون|من\s+غير|ما\s+وراني)\s+(?:\S+\s+)?(?:ايصال|وصل|بطاقه|ورقه|تعريف)|(?:ما|لا)\s+(?:ا|ت)?كلم\s+(?:زول|احد)"
            r"|حسابات?\s+(?:شخصي\w*|وسيط)|رقم\s+شخصي|نص\w*\s+(?:ال)?(?:مبلغ|قيمه)"
            r"|\b(?:bidun|ma\s+indu)\s+(?:risit|warag\w*)\b|\bshak(?:h)?si\b|\bma\s+kelim\s+zol\b|\bma\s+gi\s+rod\b|\bsadu\s+ana\b|\bmin\s+wen\b"
        ),
    ),
    _Sign(
        "stranger",
        1,
        re.compile(
            r"\b(?:some(?:one|body)|stranger|random|unknown|caller|(?:an?|this|some|two|the)\s+(?:\w+\s+)?(?:m[ae]n|wom[ae]n|guys?|lady))\b"
            r"|\bthey\s+(?:knew|said|told|text\w*|call\w*|want\w*|ask\w*)\b"
            rf"|{_AR}(?:شخص|اشخاص|واحده?|وحده|راجل|رجل|رجال|زول|ناس|امراه|سمسار|احداهن|غريب\w*|اتصل(?:ت|و|وا)?|كلمتني)(?!\w)"
            r"|ما\s+(?:ب)?(?:عرفه|اعرفه\w*)|مين\s+ديل|(?<!\w)قالو(?:ا)?(?!\w)"
            r"|\b(?:wahid|zol|ragil|rajil|mara|bint|nas)\b"
        ),
    ),
    _Sign(
        "claims_an_office",
        1,
        re.compile(
            r"\b(?:claim\w*|pretend\w*|saying|says|promis\w*|represent\w*|commissioner)\b|\bofficer?\b.{0,40}\b(?:own|whatsap+|cash)\b"
            r"|(?:زعم\w*|يزعم|(?:ب)?يدعي|بتدعي|بيوعد|بحجه|(?:ب)?يقول\w*|بتقول|قال(?:ت)?\s+(?:هو|هي|ان\w*|لي)|منتحل)|انا\s+(?:ضابط|من|موظف|مفتش)"
            r"|{ar}مفوض|{ar}والي".replace("{ar}", _AR)
            + r"|\bgal\s+(?:huwo|hi|humon|ana)\b|\bana\s+(?:min|commissioner)\b|\bmudir\b|\bofficer\s+wahid\b|\bcommissioner\b"
        ),
    ),
    _Sign(
        "payment",
        1,
        re.compile(
            r"\b(?:pay(?:ing|ment)?|cash|fees?|send(?:ing)?\s+money|transfer\w*|money|airtime|gift\s+cards?|bribe|levy)\b|\d+%\s+cut\b"
            rf"|{_AR}(?:دفع\w*|ادفع|تدفع|سدد|تسدد|رسوم|رسم|تحويل\w*|حول|فلوس|قروش|كاش|نقدا?|رصيد|كروت|عمول[هت]|مبلغ|مبالغ|رشوه|غرامه?)(?!\w)"
            r"|\b(?:dafa|idfa|gurus\w*|kash|cash|airtime|credit|rashwa|rishwa|risit|mobile\s+money)\b"
        ),
    ),
    _Sign(
        "odd_channel",
        1,
        re.compile(
            r"\b(?:sms|text(?:ed)?|whatsap+|telegram|facebook|flyer|poster|links?|click\w*|qr|scan|attachment|app|e-?mail\w*|letter|ad)\b"
            rf"|{_AR}(?:رسال\w*|مسج|sms|واتس\w*|تيليجرام|تلغرام|فيسبوك|بوستر|اعلان|رابط|لينك|qr|تطبيق|ملزوقه|قروبات?|تلفون|خطاب\w*|ايميل)(?!\w)"
            r"|(?<!\w)(?:و)?ضغطت?(?!\w)"
            r"|\b(?:risala|mesa?ge?|voice|video|jawab|bab|group|page|nazil|dus)\b"
        ),
    ),
    _Sign(
        "doubt",
        1,
        re.compile(
            r"\b(?:real|genuine|legit\w*|trust|is\s+(?:this|it)\s+(?:yours|you|normal)|if\s+it['’]?s\s+you|not\s+sure|should\s+i"
            r"|report\s+(?:him|her|them|this|a\s+(?:man|woman|person|number)|some(?:one|body)))\b"
            r"|(?<!\w)(?:صحيح\w*|حقيقي\w*|معتمد\w*|اثق|صاح|طبيعي|رسمي\w*|منكم|صفحتكم|اتاكد|خايف|ابلغ|انتبهو\w*)(?!\w)"
            r"|\b(?:de\s+sah?|amin|kuf|aba|report|arif)\b"
        ),
    ),
)


# "Can someone else pay my tax?" is no demand.
_PAYS_FOR_ME_RE = re.compile(
    r"\bsome(?:one|body)\s+else\s+(?=(?:pay|file|register|collect)\s+(?:my|our|the|it)\b)"
    r"|(?<!\w)ل(?:شخص|زول|واحد)\s+(?:اخر|تاني|غيري)\s+(?=(?:ان\s+)?ي?(?:دفع|سدد|سداد|تسديد)(?!\w))"
)
# A tariff code is no secret.
_TARIFF_CODE_RE = re.compile(
    r"\b(?:hs|tariff|commodity|customs|postal|country)\s+codes?\b"
    r"|(?<!\w)(?:رمز|كود)\s+(?:(?:ال)?نظام\s+(?:ال)?منسق|(?:ال)?تعريفه(?:\s+(?:ال)?جمركي\w*)?|hs|(?:ال)?سلع\w*)(?!\w)"
)
# Nobody can tell who says "I need the OTP", so a code, PIN, password or card number is never excused.
_OWN_NEED_RE = re.compile(
    r"\b(?:i|we)\s+(?:need|want)\s+(?:to\s+log\s?in\b|an?\s+(?:photo|picture|scan|copy)\s+of\s+my\s+(?:id|passport)\b)"
    r"(?!.{0,60}\b(?:your?|ur)\b)"
)


# "Can the police arrest me if I do not pay?" asks what the law says. A pasted threat says "you", or
# it is no question, so the sentence has to begin as one.
_ASKS_THE_LAW_RE = re.compile(
    r"^\W*(?:(?:hi|hello|please|so|and|but|tell\s+me)\W+)*(?:"
    r"what(?:\s+is|\s+are|['’]?s)\s+(?:the\s+)?(?:penalt\w+|fines?|punishments?|sentences?|laws?)\b"
    r"|(?:can|could|will|would|may|what\s+happens)\b.{0,80}?\bif\s+(?:i|some(?:one|body)"
    r"|an?\s+(?:person|trader|taxpayer|company|business|shop|firm|employer|importer))\b"
    r".{0,30}\b(?:not|never|late|fail\w*|refuse\w*|don['’]?t|didn['’]?t|can['’]?t)\b"
    r"|(?:ما|ايه|شنو)\s+(?:هي|هو)?\s*(?:ال)?(?:عقوب\w*|غرام\w*|جزاء)(?!\w)"
    r"|هل\s.{0,80}?(?:اذا|لو)\s+(?:لم\s+(?:ادفع|اسدد|اقدم)|ما\s+(?:دفعت|سددت|قدمت))(?!\w)"
    # Juba Arabic asks with the question mark alone, and "gal" reports what somebody said.
    r"|(?!.*\bgal)(?:(?:bolis|shunu)\b.{0,60}?\b)?(?:kan|law|iza)\s+ana\s+(?:ma|mafi)\s+\w+.*\?$)"
)
_SPEAKS_TO_THE_READER_RE = re.compile(
    r"\b(?:you|yours?|ur|u|ita|taki|itakum|takum)\b|(?<!\w)(?:عليك|انت|حسابك|محلك|دكانك)(?!\w)"
)
_MAY_STAND_IN_A_LAW_QUESTION: tuple[set[str], ...] = ({"fraud_named"}, {"threat", "payment"})
_SENTENCE_END_RE = re.compile(r"(?<=[.!?؟])\s+|[\r\n]+")


def _signs_in(folded: str) -> dict[str, int]:
    both = f"{folded}\n{_DOUBLED_LETTER_RE.sub(r'\1', folded)}"
    return {sign.name: sign.weight for sign in _SIGNS if sign.pattern.search(both)}


def _is_a_law_question(sentence: str) -> bool:
    signs = _signs_in(sentence).keys() - {"asks_about_the_rules"}
    return (
        _ASKS_THE_LAW_RE.search(sentence) is not None
        and _SPEAKS_TO_THE_READER_RE.search(sentence) is None
        and any(signs <= allowed for allowed in _MAY_STAND_IN_A_LAW_QUESTION)
    )


def scam_signs(text: str) -> dict[str, int]:
    """Return the signs found in *text* with their weights."""
    text = text[:_MAX_CHARS]
    sentences = [fold_amount_text(sentence) for sentence in _SENTENCE_END_RE.split(text)]
    others = [sentence for sentence in sentences if not _is_a_law_question(sentence)]
    if len(others) < len(sentences) and not _signs_in(" . ".join(others)):
        return {}
    folded = _PAYS_FOR_ME_RE.sub(" ", fold_amount_text(text))
    signs = _signs_in(folded)
    # Only when nothing else in the message points to a scam may the wording explain the sign away.
    if signs.keys() - {"asks_about_the_rules"} == {"secret_wanted"}:
        return _signs_in(_OWN_NEED_RE.sub(" ", _TARIFF_CODE_RE.sub(" ", folded)))
    return signs


def reports_a_suspicious_contact(text: str) -> bool:
    """Tell whether *text* describes a contact that the person should be warned about."""
    signs = scam_signs(text)
    return sum(signs.values()) >= _ENOUGH or (
        signs.keys() >= _STRANGER_WANTS_MONEY and "asks_about_the_rules" not in signs
    )
