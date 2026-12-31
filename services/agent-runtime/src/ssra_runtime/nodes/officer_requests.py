"""Recognise a request for a decision that only an SSRA officer may make.

These are refunds, waivers, disputes and binding rulings (T4). A question about how they work is
not a request, so it stays a knowledge question. When a sentence names a refund and no rule here
knows it as a question, a person gets it.
"""

from __future__ import annotations

import re

from ssra_runtime.nodes.amounts import fold_amount_text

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
    r"|\b(?:exempt|excuse)\s+(?:me|us|my|our)\b"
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
)
_JUBA_QUESTION = re.compile(
    r"^\W*(?:kif|kef|shunu|kam|hal|mata|wen|warrini|fahimni|ashrah|le+h?|min\s+(?!fadl))\b"
    r"|\b(?:a+rif|malumat)\b"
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


def asks_for_officer_decision(text: str) -> bool:
    """Tell whether any sentence asks for a refund, a waiver, a dispute or a binding ruling."""
    for raw_sentence in _SENTENCE_END_RE.split(text):
        sentence = fold_amount_text(raw_sentence)[:_MAX_SENTENCE_CHARS]
        if _ENGLISH_ASKS_ANYWAY.search(sentence):
            return True
        stated = _NOT_WANTED.sub(" ", sentence)
        if not _ARABIC_MY_REQUEST.search(stated):
            stated = _REFUND_PAPERS.sub(" ", stated)
        elif _ARABIC_RETURN_RE.search(stated) and not _ARABIC_QUESTION.search(sentence):
            return True
        if any(ask.search(stated) and not info.search(sentence) for ask, info in _REQUESTS):
            return True
    return False
