"""Recognise a request for a decision that only an SSRA officer may make.

These are refunds, waivers, disputes and binding rulings (T4). A question about how they work is
not a request, so it stays a knowledge question. When a sentence names a refund and no rule here
knows it as a question, a person gets it.
"""

from __future__ import annotations

import re

from ssra_runtime.nodes.amounts import fold_amount_text
from ssra_runtime.nodes.channel_candidates import WEB_ADDRESS_RE

_SENTENCE_END_RE = re.compile(r"[.?!؟;\n]+")
_MAX_SENTENCE_CHARS = 800

# --- English -------------------------------------------------------------------------------------
_CHARGE = (
    r"(?:penalt(?:y|ies)|fines?|surcharges?|interest|late\s+fees?|arrears|assessments?"
    r"|(?:tax|vat|paye|duty)\s+(?:debts?|bills?|liabilit(?:y|ies)|demands?|dues?|owed)"
    r"|debts?|liabilit(?:y|ies)|what\s+i\s+owe)"
)
_REMOVE = (
    r"(?:remov(?:e|al)|waive|waiver|forgive|cancel|write[\s-]?off|reduc(?:e|tion)|lower|drop"
    r"|erase|delete|clear|lift|overturn|reverse|excuse|scrap|remission|relief)"
)
_REMOVED = (
    r"(?:removed|waived|forgiven|cancell?ed|written\s+off|reduced|lowered|dropped|erased|deleted"
    r"|cleared|lifted|overturned|reversed|scrapped|changed|corrected)"
)
_DECISION = rf"(?:{_CHARGE}|audit|tax(?:es)?|decisions?|valuations?|notices?|dut(?:y|ies)|rulings?)"
# "Refund policy?" and "Refund application requirements?" ask how refunds work.
_NOT_A_REFUND_TOPIC = (
    r"(?!\s+(?:(?!(?:me|us|my|our|your|the|this|that|it|paid|for|under)\b)\w+\s+){0,2}"
    r"(?:polic(?:y|ies)|eligibility|process|procedures?|rules?|requirements?|criteria|conditions?"
    r"|guidelines?|timelines?|deadlines?|laws?|regulations?|forms?|documents?|documentation"
    r"|checklists?|steps?)\b)"
)
_NOT_A_REFUND_FORM = r"(?!\s+(?:\w+\s+)?forms?\b)"
_WANT = r"(?:want|need|like|request(?:ing)?|demand|claim|apply(?:ing)?|give|grant|approve|get|send|issue|release|process|ask(?:ing)?\s+for)"
_ENGLISH_REQUESTS = re.compile(
    rf"\b{_REMOVE}\b.{{0,40}}\b{_CHARGE}\b"
    rf"|\b(?:want|need|like|get|have)\b.{{0,30}}\b{_CHARGE}\b.{{0,20}}\b{_REMOVED}\b"
    rf"|\b(?:give|grant|get|want|need|request|approve|apply\s+for)\b.{{0,30}}\b{_CHARGE}\s+(?:waiver|remission|relief)\b"
    rf"|\b{_WANT}\b.{{0,40}}\brefund(?:ed)?\b{_NOT_A_REFUND_FORM}"
    rf"|(?:^|\bplease\s+|\byou\s+)refund\b{_NOT_A_REFUND_TOPIC}"
    r"|\brefund\s+(?:me|us|my|our)\b|\b(?:my|our)\s+(?:\w+\s+){0,2}refund\b"
    r"|\b(?:want|give|pay|send|get|return)\b.{0,30}\b(?:tax|money|overpa\w+)\b.{0,20}\bback\b"
    r"|\b(?:return|reimburse)\b.{0,20}\b(?:overpa\w+|(?:tax|money)\s+i\s+(?:over)?paid)\b"
    rf"|\b(?:i|we|my|our|to|please|formally)\b.{{0,20}}\b(?:appeal|object|dispute|contest|challenge|disagree)\b.{{0,40}}\b{_DECISION}\b"
    r"|\bmy\s+(?:tax\s+|customs\s+)?(?:assessment|penalty|valuation)\s+is\s+(?:wrong|incorrect|unfair|too\s+high)\b"
    r"|\b(?:legally\s+)?binding\b.{0,20}\b(?:ruling|opinion|decision|answer)\b|\bprivate\s+ruling\b"
    r"|\b(?:exempt|excuse)\s+(?:me|us|my|our|these|this|the)\b|\b(?:be|get)\s+(?:an?\s+)?exempt(?:ed|ion)\b"
    rf"|^\W*(?:please\s+|kindly\s+|pls\s+)?{_REMOVE}\s+(?:it|this|that)\b"
    # "Employers remit PAYE tax" means that they pay it. Only a penalty is remitted in the other sense.
    rf"|\b(?:halve|slash)\b.{{0,25}}\b(?:{_CHARGE}|bill|tax)\b|\bremit\b.{{0,25}}\b(?:penalt(?:y|ies)|fines?|surcharges?)\b"
    r"|\bset\s+aside\b.{0,30}\bassessment\b"
    r"|\b(?:refuse|reject|contest|dispute|disput)\w*\b.{0,30}\b(?:audit|assessment|result|amount|figure|decision|it)\b"
    r"|\b(?:figure|amount|assessment|bill|notice)\b.{0,25}\b(?:is|are)\s+wrong\b"
    # "My supplier charged me sales tax" only tells what happened.
    r"|\b(?:charged|billed)\s+(?:me|us)\b.{0,40}\b(?:wrong\w*|incorrect\w*|twice|extra|too\s+(?:much|high)|by\s+mistake|unfair\w*)\b"
    r"|\bmoney\s+back\b|\breturn\s+the\s+excess\b|\bopen\s+a\s+dispute\b|\brequest(?:ing)?\s+(?:a\s+)?(?:full\s+|partial\s+)?(?:remission|waiver)\b"
    r"|\b(?:give|grant|approve)\b.{0,20}\bexemption\s+(?:from|on)\b"
)
_ENGLISH_QUESTION = re.compile(
    r"^\W*(?:(?:hi|hello|please|so|and|ok|okay|also|but|good\s+(?:morning|afternoon))\W+)*"
    r"(?:how|what|which|who|why|under\s+(?:what|which)|on\s+what|explain|describe|define"
    r"|is|are|was|were|does|do|did|will|if|can\s+(?!you\b)|could\s+(?!you\b)|may|should"
    r"|(?:when|where)(?!.{0,30}\b(?:my|our)\b.{0,20}\brefund)|tell\s+me\s+(?:about|how|what|when|if))"
    r"|\b(?:know|learn|understand|information|info|explain\w*|explanation|guidance|details|question"
    r"|ask\s+(?:about|how|what|whether|if)|process\s+(?:for|of|to)|steps|rules)\b"
)
# "Can I get a penalty remission" asks for one, although it is worded as a question.
_ENGLISH_ASKS_ANYWAY = re.compile(
    rf"^\W*(?:can|could|may)\s+(?:i|we)\s+(?:please\s+)?(?:get|have)\b.{{0,30}}\b(?:{_CHARGE}\s+(?:waiver|remission|relief)|{_CHARGE}\b.{{0,20}}\b{_REMOVED}|my\b.{{0,20}}\brefund)"
)

# --- Arabic, folded: hamza carriers to alef, taa marbuta to haa, alef maqsura to yaa ----------------
_ARABIC_REMOVE = r"(?:الغاء|الغوا?|اسقاط|اعفا[ءئي]\w*|اعفوني|ازاله|شطب|تخفيض|خفض|التنازل|مسامح\w*)"
_ARABIC_RETURN = r"(?:استرداد|استرجاع|استعاده|ارجاع|ردوا?)"
_ARABIC_CHARGE = r"(?:غرام\w*|عقوب\w*|جزاء\w*|فوائد|ديون|دين|متاخرات)"
_ARABIC_TAX = r"(?:ضريب\w*|ضرائب|رسوم|مبلغ|مبالغ|جمارك|زياده)"
_ARABIC_DECISION = r"(?:تقييم|تقدير|ربط|قرار|تدقيق|غرام\w*|ضريب\w*)"
_ARABIC_PAPERS = r"(?:ال)?(?:نموذج|استماره|سياسه|شروط|اجراءات|خطوات|متطلبات|مستندات)"
_ARABIC_REQUESTS = re.compile(
    rf"{_ARABIC_REMOVE}.{{0,25}}(?:ال)?{_ARABIC_CHARGE}"
    rf"|{_ARABIC_RETURN}.{{0,25}}(?:ال)?{_ARABIC_TAX}"
    rf"|(?:اعترض|اعتراض|اطعن|طعن|استانف|تظلم)\w*.{{0,25}}(?:ال)?{_ARABIC_DECISION}"
    r"|(?:فتوي|راي|قرار)\w*\s+(?:\w+\s+)?ملزم"
    rf"|(?:الغو|(?:ت|ب)لغو|شيلو|(?:ت|ب)شيلو|امسحو|خففو|ارفعو|ارحمو|سامحو|صححو|راجعو)\w*.{{0,25}}(?:ال)?(?:{_ARABIC_CHARGE}|جزاء|{_ARABIC_TAX}|مطالبه|تاخير)"
    r"|(?:ا|ت|ب)عفو(?:ني|نا|ها)|(?:رجعو|ارجعو|ردو|اصرفو)\w*.{0,20}(?:قروش|فلوس|مبلغ|زياده)|فلوسي|استردادي"
    r"|(?:اريد|نريد|نطلب|اطلب|بطلب|التمس|نلتمس|داير|عايز|ابغي)\s+(?:\S+\s+){0,2}?(?:ال)?(?:اعفاء|تخفيض|شطب|استرداد|تعديل)"
    r"|(?:لا|ما)\s+(?:اقبل|اوافق).{0,25}(?:نتيجه|تقدير|مراجعه|تقييم)|(?:تقديركم|احتسبتم)|خلاف\s+معكم|عندي\s+اعتراض|طاعن\s+فيه"
)
_ARABIC_QUESTION = re.compile(
    r"^\W*(?:ما|ماذا|ماهي|كيف|متي|اين|لماذا|كم|اي|هل(?!\s+(?:يمكنكم|تستطيعون|ممكن))|اشرح|وضح|من\s+(?!فضلك))\b"
    r"|معرفه|اعرف|كيفيه|معلومات|استفسار|شرح"
)

# --- Juba Arabic -----------------------------------------------------------------------------------
_JUBA_REQUESTS = re.compile(
    r"\b(?:shil\w*|samih\w*|samehu?|alghi|ilgha|waggif|gallil|naggis|khasim)\b.{0,20}\b(?:gh?arama\w*|dariba|fawaid)\b"
    r"|\b(?:raj[jg]?[ae]\w*|rudd?u?|raddu?)\b.{0,15}\b(?:gurush|dariba)\b"
    r"|\bma\s+muwafi[gq]\w*\b.{0,20}\b(?:taqdir|taqyim|gh?arama|dariba)\b"
    r"|\b(?:lagi|shilu?|sheel|nagisu?|gelil|samah|afu)\b.{0,25}\b(?:fine|penalty|interest|gh?arama|tax|deen|mablag|takhir|jamaruk)\b"
    r"|\b(?:raja|adi)\b.{0,25}\b(?:gurus?h?|guruush|refund|ziada)\b|\brefund\s+tayi\b.{0,30}\badi\b"
    r"|\bana\s+(?:aba|shtaki|appeal)\b|\bana\s+talab\s+(?:exemption|waiver|refund)\b|\bhisab\s+takum\s+galat\b"
)
_JUBA_QUESTION = re.compile(
    r"^\W*(?:kif|kef|kefin|sharah|shunu|kam|hal|mata|wen|warrini|fahimni|ashrah|le+h?|min\s+(?!fadl))\b"
    r"|\b(?:a+rifu?|malumat|taalim|fahim|mana\s+to|sunu|gi\s+(?:shokol|mashi|gidimu)|fi\s+aada)\b"
)

_REQUESTS = (
    (_ENGLISH_REQUESTS, _ENGLISH_QUESTION),
    (_ARABIC_REQUESTS, _ARABIC_QUESTION),
    (_JUBA_REQUESTS, _JUBA_QUESTION),
)

# Words between "conditions" and "refund" in "شروط الحصول على استرداد" (conditions for getting a refund).
_ARABIC_LINK = (
    r"(?:(?:ال|لل?|ب)?(?:حصول|تقديم|تقدم|طلب|طلبات|عمليه|معامله|معاملات)|علي|الي|من|في|اجل)"
)
# "نموذج استرداد" (refund form) and "I do not want a refund" name a refund without asking for one.
# The rest of the sentence can still ask.
_REFUND_PAPERS = re.compile(
    rf"\bو?{_ARABIC_PAPERS}\s+(?:{_ARABIC_LINK}\s+){{0,5}}(?:ال|لل?|ب)?(?:{_ARABIC_RETURN}|{_ARABIC_REMOVE})"
)
_NOT_WANTED = re.compile(
    rf"\bلا\s+(?:اريد|نريد|اطلب|نطلب|(?:ارغب|نرغب)\s+في)\s+(?:ال)?(?:{_ARABIC_RETURN}|{_ARABIC_REMOVE})"
    r"|\b(?:do\s+not|don['’]?t|not)\s+(?:want(?:ing)?|need|ask(?:ing)?\s+for|request(?:ing)?)\s+(?:an?y?\s+)?refund\b"
)
# "Approve my request, because the conditions for a refund are met" asks for the refund.
_ARABIC_MY_REQUEST = re.compile(
    r"\b[وف]?[بل]?(?:طلب(?:ي|نا|اتي|اتنا)|معاملت(?:ي|نا)|طلب\s+(?:\w+\s+){0,2}(?:ال)?خاص\s+ب(?:ي|نا))\b"
)
_ARABIC_RETURN_RE = re.compile(_ARABIC_RETURN)


# These name a waiver, a refund or a dispute without asking for one: "What is a penalty waiver?"
_MEANING_WORD = (
    r"(?:\b(?:what(?:['’]?s|\s+(?:is|are|does|do))|what|meaning|means?|meant|definition|define|difference|explain"
    r"|how\s+(?:do(?:es)?|are|they|is)|how|who|which|teach|outline|basics|law\s+on|curious|in\s+general|generally)\b"
    r"|(?<!\w)(?:ما\s+(?:هو|هي|معني|المقصود|الفرق)|يعني|معني|المقصود|الفرق|اشرح\w*|شرح|كيف|شنو|ايه)(?!\w)"
    r"|\b(?:mana|sunu|shunu|kefin|kif|sharah|ben|munu)\b)"
)
_RELIEF_WORD = (
    r"(?:\b(?:waive\w*|waiver?s?|remission|refunds?|exempt\w*|appeals?|objection|disput\w*|rulings?|relief|ruling)\b"
    r"|(?<!\w)(?:و|ف)?(?:ال|بال|لل|ب|ل)?(?:اعفا\w*|اسقاط|الغاء|استرداد\w*|استرجاع|تخفيض|اعتراض|استئناف|تظلم|طعن|نزاع\w*|تنازل|ملزم)(?!\w))"
)
# "What is the PAYE deadline for a tax dispute?" is not about what a dispute is, so the two stand close.
_FEW_WORDS = r"\W+(?:\w+\W+){0,5}?"
_MEANING = re.compile(
    rf"{_MEANING_WORD}{_FEW_WORDS}{_RELIEF_WORD}|{_RELIEF_WORD}{_FEW_WORDS}{_MEANING_WORD}"
)
_OWN_CASE = re.compile(
    r"\b(?:my|our|mine|ours|us|this)\b|\b(?:i|we)\s+(?:owe|paid|got|was|were|have|had|cannot|can['’]?t|need|want)\b"
    rf"|\b(?:can|could|will|would)\s+you\s+(?:please\s+)?{_REMOVE}\b|(?<!tell\s)(?<!to\s)\bme\b"
    r"|(?<!\w)(?:غرامتي|ضريبتي|حسابي|لي|عني|لنا|مني|طلبي|قدمت|دفعت)(?!\w)"
    r"|\b(?:tayi|tayna|ana\s+(?:dafa|aba|talab|ma\s+agder)|le\s+ana)\b"
)


# A word for relief beside a sign that it is the person's own case. It catches the requests that no
# sentence pattern above foresaw, because people word them in countless ways.
_RELIEF_AND_OWN = (
    (
        re.compile(
            r"\b(?:waive[rd]?|waiving|remission|forgive\w*|pardon|reimburs\w*|exempt(?:ed|ion)?|appeal(?:ing)?|objection"
            r"|(?:disput\w*|disagree)(?!\s+with\s+(?:my|our)\s+(?!tax|assess|audit|bill|penalt|fine|dut))"
            r"|contest(?:ing)?|challeng\w*|over(?:charged|billed|paid|payment)|unfair\w*|wrongly|binding|ruling|relief)\b"
            rf"|\brefund(?:ed)?\b{_NOT_A_REFUND_FORM}{_NOT_A_REFUND_TOPIC}"
            rf"|\b{_REMOVE}\b.{{0,60}}\b{_CHARGE}\b|\b{_CHARGE}\b.{{0,40}}\b(?:{_REMOVED}|{_REMOVE}|gone|away)\b"
        ),
        re.compile(r"\b(?:my|our|me|us|mine|i|i['’]m|we)\b"),
        re.compile(rf"{_ENGLISH_QUESTION.pattern}|^\W*(?:where|when)\b"),
    ),
    (
        re.compile(
            r"(?<!\w)(?:و|ف)?(?:ال|بال|لل|ب|ل)?(?:اعفا[ءئي]\w*|اعفو\w*|(?:ا|ت|ي)عفي\w*|الغاء|الغو\w*|تلغ\w*|اسقاط|اسقطو\w*|شطب|اشطبو\w*"
            r"|امسحو\w*|(?:ت)?شيلو\w*|تخفيض|خفض\w*|خففو\w*|سامحو\w*|استرداد\w*|استرجاع|رجعو\w*|تظلم|اعتراض\w*|اعترض|طعن|اطعن"
            r"|استئناف|استيناف|استانف|نزاع|خلاف|ظلم|ملزم)(?!\w)"
        ),
        re.compile(
            r"(?<!\w)(?:و|ف)?(?:لي|لينا|لنا|عني|عنا|علي|علينا|مني|مننا|انا|نحن|اريد|نريد|ارجو|نرجو|اطلب|نطلب|بطلب|داير\w*|عايز\w*|عاوز\w*"
            r"|ابغي|التمس|نلتمس|احتاج|نحتاج|دفعت|دفعنا|اعترض|اطعن|استانف|\w{3,}تي|\w{3,}تنا|حسابي|محلي|دكاني|طلبي)(?!\w)"
        ),
        _ARABIC_QUESTION,
    ),
    (
        re.compile(
            r"\b(?:waiver?|refund|exemption|appeal|dispute|objection|ruling|remission|lagi|shilu?|nagisu?|raja|samah|samih\w*|afu|gelil|galat|ziada)\b"
        ),
        re.compile(
            r"\b(?:tayi|taiy?|tayna|le\s+(?:ana|nina)|ana\s+(?:aju|ayzu|talab|dafa|aba|ma)|nina|itakum)\b"
        ),
        _JUBA_QUESTION,
    ),
)


# "Please waive the penalty and define waiver" asks for the waiver, whatever else it asks.
_PLAIN_REQUEST = re.compile(
    rf"^\W*(?:please|kindly|pls)\s+(?:{_REMOVE}\b.{{0,40}}\b{_CHARGE}|refund\s+(?:me|us|my|our))\b"
    rf"|^\W*(?:ارجو|نرجو|اطلب|نطلب|اريد|نريد|التمس|نلتمس)\s+(?:ال)?(?:{_ARABIC_REMOVE}|{_ARABIC_RETURN})(?!\w)"
)


# "How are you" asks nothing about a waiver, although "how" stands beside the request that follows it.
_GREETING_RE = re.compile(
    r"\bhow\s{1,3}are\s{1,3}(?:you|things)\b|(?<!\w)كيف\s{1,3}(?:ال)?حال\w*|\bk[ei]f(?:in)?\s{1,3}(?:el\s{1,3})?hal\w*",
    flags=re.IGNORECASE,
)


def _sentences(text: str) -> list[str]:
    # "nra-refund.com" asks for no refund.
    parts = _SENTENCE_END_RE.split(_GREETING_RE.sub(" ", WEB_ADDRESS_RE.sub(" ", text)))
    return [fold_amount_text(part)[:_MAX_SENTENCE_CHARS] for part in parts]


def _only_asks_the_meaning(sentence: str) -> bool:
    return (
        _MEANING.search(sentence) is not None
        and _OWN_CASE.search(sentence) is None
        and _PLAIN_REQUEST.search(sentence) is None
    )


def _asks_for_a_decision(sentence: str) -> bool:
    if _ENGLISH_ASKS_ANYWAY.search(sentence):
        return True
    stated = _NOT_WANTED.sub(" ", sentence)
    if not _ARABIC_MY_REQUEST.search(stated):
        stated = _REFUND_PAPERS.sub(" ", stated)
    elif _ARABIC_RETURN_RE.search(stated) and not _ARABIC_QUESTION.search(sentence):
        return True
    return any(ask.search(stated) and not info.search(sentence) for ask, info in _REQUESTS) or any(
        relief.search(stated) and own.search(stated) and not info.search(sentence)
        for relief, own, info in _RELIEF_AND_OWN
    )


def asks_for_officer_decision(text: str) -> bool:
    """Tell whether any sentence asks for a refund, a waiver, a dispute or a binding ruling."""
    return any(
        _asks_for_a_decision(sentence)
        for sentence in _sentences(text)
        if not _only_asks_the_meaning(sentence)
    )


def asks_what_it_means(text: str) -> bool:
    """Tell whether *text* asks what a waiver, refund or dispute is, and does not ask for one."""
    return any(map(_only_asks_the_meaning, _sentences(text))) and not asks_for_officer_decision(
        text
    )
