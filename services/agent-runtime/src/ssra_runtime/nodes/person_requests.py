"""Recognise a request for a person instead of this assistant, in English, Arabic and Juba Arabic.

"Connect me to an officer" and "call me back" are such requests. A question about officers, a visit,
an appointment, or a report of what an officer did is none. In doubt the message is no request, so a
question keeps its own answer.
"""

from __future__ import annotations

import re

from ssra_runtime.nodes.amounts import fold_amount_text

# Each run of spaces is read once, from its first space.
SENTENCE_END_RE = re.compile(
    r"(?<=[.!?؟;؛])(?<!e\.g\.)(?<!i\.e\.)(?<!\bno\.)(?<!\bsec\.)(?<!\bart\.)(?<!\bmr\.)(?<!\bmrs\.)(?<!\bdr\.)\s+"
    r"|[\r\n]+",
    re.IGNORECASE,
)
_CLAUSE_BREAK_RE = re.compile(
    r"(?<![\s,،;؛:])[\s]*(?:[،;؛]|,(?!\d)|:(?=\s))[\s,،;؛:]*"
    r"|(?<!\s)\s+(?:and(?!\s+(?:ask|demand))|but|then|so|lakin|wa|badein|baadein|kaman|و?(?:لكن|ثم|بعدها|بعدين)"
    r"|(?:also|plus)(?=\s+(?:speak|talk|chat|connect|transfer|call|contact)\b))(?=\s)\s+"
    r"|(?<!\s)\s+(?=و(?:[اأ]ريد|نريد|عايز|عاوز|داير|[اأ]رجو|ممكن|وصل|حول|[اأ]تصل|كلم))",
    re.IGNORECASE,
)

# --- English -------------------------------------------------------------------------------------
_FILLER = (
    r"(?:hi|hello|hey|good\s+(?:morning|afternoon|evening)|ok|okay|yes|yeah|no(?!\s+need\b)|sorry|stop|please|pls|plz"
    r"|kindly|sir|madam|dear|so|and|then|also|but|or|now|just|well|first|next|finally|after\s+that)"
)
_START = rf"^\W*(?:{_FILLER}\W+)*"
_SOON = r"(?:(?:also|please|pls|just|kindly|maybe|really|then|still|rather|now|directly)\s+){0,2}"
_ARTICLE = r"(?:(?:an?|the|any|some|your|another|one\s+of\s+(?:your|the))\s+)?"
_KIND = (
    r"(?:(?:real|live|actual|living|proper|human|tax|ssra|nra|customs?|customer|service|support|care"
    r"|senior|revenue|right|responsible|physical|other|different)\s+){0,3}"
)
_OFFICER = (
    r"(?:humans?(?:\s+beings?)?|persons?|officers?|officials?|agents?|representatives?|reps?|operators?"
    r"|supervisors?|staff\s+members?|members?\s+of\s+(?:(?:your|the)\s+)?staff)"
)
# "The customer service number" and "human resources" are no person to talk to.
_ALONE = (
    r"\b(?!['’]|\s+(?:resources?|(?:tele)?phones?|numbers?|e-?mails?|contacts?|lines?|ids?|names?"
    r"|licen[cs]es?|commissions?)\b(?!\s+(?:me|us)\b))"
)
_ONE_PERSON = rf"{_ARTICLE}{_KIND}{_OFFICER}{_ALONE}"
_SERVICE = (
    rf"{_ARTICLE}(?:staff|colleagues?|employees?|advis[eo]rs?|managers?|receptionist"
    rf"|(?:customer|client)\s+(?:care|services?|support)){_ALONE}"
)
_SOMEBODY = r"(?:some|any)\s?(?:one|body)\b"
_PERSON = rf"(?:{_SOMEBODY}|{_ONE_PERSON}|{_SERVICE})"
_WANT = (
    r"(?:(?:\b(?:i|we)\s+(?:(?:do|also|just|still|now|only|really|please)\s+){0,2}"
    rf"|{_START})(?:want|wanna|need|wish|prefer|demand|am\s+trying|are\s+trying|(?:would|['’]?d)\s+(?:like|love|prefer|rather))"
    r"|\b(?:i|we)['’]?d\s+(?:\w+\s+)?(?:like|love|prefer|rather))\b"
)
_ASKS_TO = (
    rf"(?:{_WANT}\s+(?:to\s+)?{_SOON}"
    rf"|\b(?:let|allow|help)\s+(?:me|us)\s+(?:to\s+)?{_SOON}"
    rf"|\b(?:(?:can(?:['’]?t|not)?|could|may|might)|how\s+(?:do|can|could|would|might))\s+(?:i|we)\s+{_SOON}(?:get\s+to\s+)?"
    rf"|\b(?:how|possible|(?:way|chance)|trying)\s+(?:for\s+(?:me|us)\s+)?to\s+{_SOON})"
)
_TALK = r"(?:speak|talk|chat|converse)\s+(?:(?:directly|now|live|again)\s+)?(?:to|with)\s+"
_REACH = r"(?:reach|contact|call|get\s+hold\s+of|get\s+in\s+touch\s+with)\s+"
_CALL = (
    rf"{_SOON}(?:call|phone|ring|telephone|contact)\s+(?:me|us)\b"
    # "Call me Achol" gives a name.
    r"(?=\W*$|\s+(?:back|again|now|today|tonight|tomorrow|later|soon|asap|please|pls|in|on|at|when|before"
    r"|after|by|this|next|about|regarding|to|for|if|as|because|urgently|immediately|instead|directly"
    r"|first|any\s?time)\b|\W{0,3}\d)"
)
_WHAT_FOR = (
    r"(?=\W*$|\s*[(–—-]|\s+(?:please|pls|plz|now|right\s+now|today|here|asap|immediately|urgently"
    r"|instead|from|not|about|regarding|because|on\s+the\s+(?:phone|line)|with\s+me"
    r"|to\s+(?:talk|speak|chat|help|assist|answer|reply|call|phone|ring|contact|look|handle|explain)"
    r"|(?:who|that)\s+(?:works?|knows|understands|can\s+(?:help|talk|speak|answer|explain|assist)))\b)"
)
# "I need someone to help me register" asks for the registration, so these words are fewer.
_SOMEBODY_WHO = (
    r"(?=\s+(?:real|human|from|to\s+(?:talk|speak|chat|call|phone|ring|contact)"
    r"|(?:who|that)\s+(?:is\s+(?:real|human)|works?))\b)"
)
_HUMAN = rf"(?:an?\s+)?(?:(?:real|live|actual)\s+{_OFFICER}|humans?(?:\s+beings?)?|person){_ALONE}"
_ROBOT = r"(?:\w+\s+)?(?:robots?|bots?|chatbots?)\b"
_ENGLISH_REQUESTS = tuple(
    re.compile(pattern)
    for pattern in (
        r"\b(?:connect|transfer|forward|redirect|switch|link|escalate)\s+(?:me|us|(?:this|the|my)\s+(?:chat|call|conversation))"
        rf"\s+(?:(?:through|over|back)\s+)?(?:to|with)\s+{_PERSON}",
        r"\b(?:put|pass|direct|hand|take|refer)\s+(?:me|us)"
        rf"\s+(?:(?:through|over|on|back)\s+)?(?:to|with)\s+{_PERSON}",
        rf"{_ASKS_TO}(?:{_TALK}{_PERSON}|{_REACH}{_ONE_PERSON})",
        rf"{_WANT}\s+to\s+{_SOON}(?:see|complain\s+to|be\s+(?:connected|transferred|put\s+through)\s+(?:to|with))\s+{_ONE_PERSON}",
        rf"\b(?:put|get)\s+(?:me|us)\s+in\s+(?:touch|contact)\s+with\s+{_PERSON}",
        rf"{_WANT}\s+(?:some\s+)?human\s+(?:help|assistance|support)\b",
        rf"(?:{_WANT}|\b(?:give|get|find)\s+(?:me|us)|\b(?:can|could|may)\s+(?:i|we)\s+(?:please\s+)?(?:get|have))"
        rf"\s+(?:{_ONE_PERSON}{_WHAT_FOR}|{_SOMEBODY}{_SOMEBODY_WHO})",
        rf"(?:{_WANT}|\b(?:can|could|may)\s+(?:i|we)\s+(?:get|have))\s+(?:\w+\s+)?"
        rf"(?:help|assistance|support|an?\s+answer)\s+(?:of|from|by)\s+{_ONE_PERSON}",
        # Only with "real" or "human": "help me with an officer" is about that officer.
        rf"\bhelp\s+(?:me|us)\s+(?:with|from|by|through)\s+(?:an?\s+)?(?:real|live|actual|human)\s+{_KIND}{_OFFICER}{_ALONE}",
        rf"\b(?:is|are)\s+there\s+{_PERSON}.{{0,25}}?\s(?:(?:i|we)\s+(?:can|could|may)\s+{_SOON}(?:talk|speak|chat)"
        r"|to\s+(?:talk|speak|chat)\s+(?:to|with)|(?:who|that)\s+can\s+(?:help|talk|speak|answer))\b",
        r"\b(?:is|are)\s+(?:some|any)\s?(?:one|body)\s+(?:real\s+)?(?:there|here|available|online)\b",
        rf"(?:{_START}|\bplease\s+|\b(?:can|could|will|would)\s+you\s+){_CALL}",
        rf"(?:{_WANT}|\b(?:have|let|ask|get|tell)|\b(?:can|could))\s+(?:you|ssra|nra|{_PERSON})\s+(?:to\s+)?{_CALL}"
        r"(?!.{0,60}\b(?:ask\w*|demand\w*|pin|otp|passwords?|money|cash)\b)",
        rf"(?:{_WANT}|{_START}(?:schedule|arrange|request)|\b(?:give|get)\s+(?:me|us))\s+(?:to\s+(?:request|schedule|arrange|get)\s+)?"
        rf"(?:an?\s+)?(?:phone\s+)?(?:call\s?-?back\b|call(?:\s+from\s+{_PERSON}|(?=\W*$)))",
        r"\b(?:i|we)\s+(?:do\s+not|don['’]?t)\s+(?:want|like|need)\s+(?:to\s+(?:talk|speak|chat|write)\s+(?:to|with)\s+)?"
        rf"(?:(?:an?|the|this|your|some)\s+)?{_ROBOT}",
        r"\b(?:i|we)\s+(?:do\s+not|don['’]?t)\s+(?:want|like)\s+to\s+(?:talk|speak|chat|write)\s+(?:to|with)\s+"
        r"(?:(?:an?|the|this|your)\s+)?(?:machine|computer)\b",
        # "A customs agent" can also be somebody who works for the importer, so only a human counts here.
        rf"{_WANT}\s+(?:to\s+)?{_SOON}deal\s+with\s+{_HUMAN}",
        rf"{_START}(?:can|could|may)\s+{_HUMAN}\s+(?:please\s+)?(?:help|assist)\s+(?:me|us)\W*$",
        rf"\b(?:get|put)\s+(?:me\s+)?{_SOMEBODY}\s+on\s+the\s+(?:phone|line)\b",
        rf"(?:{_WANT}\s+(?:to\s+)?{_SOON}|{_START})escalate\s+(?:(?:this|it|my)\s+(?:\w+\s+)?)?to\s+{_PERSON}",
    )
)
# "Talk to an officer" asks for one only at the start of a sentence. In "do I have to go there and talk
# to an officer?" the words go on with a question.
_ENGLISH_ORDER_RE = re.compile(
    rf"{_START}(?:(?:{_TALK}|(?:connect|transfer|escalate)\s+(?:to|with)\s+){_PERSON}|{_REACH}{_ONE_PERSON})"
)
_ENGLISH_ONLY_A_PERSON = re.compile(
    rf"{_START}(?:{_ONE_PERSON}|{_SERVICE}|{_SOMEBODY}\s+(?:real|human)|escalate(?:\s+(?:this|it))?)"
    r"(?:\W+(?:please|pls|plz|now|asap|thanks|thank\s+you|only|not\s+(?:an?\s+)?(?:robot|bot|machine)))*\W*$"
)
_NOT_WANTED = (
    r"(?<!why\s)\b(?:do\s+not|don['’]?t|not|never|no\s+need|without|instead\s+of|rather\s+than)\s+"
    r"(?:(?:want|need|wish|like|have|you|anyone|anybody|someone|to|be|ask(?:ing)?|for|really|ever|please)\s+){0,6}"
)
# "Do I need to speak to an officer?" and "where can I see an officer?" have an answer of their own.
# So has "What does 'talk to an officer' mean?", with the words in quotation marks.
_ASKS_ABOUT_IT = r"\b(?:do|does|did|should|if|when|whenever|unless|where|until)\s+[\"'“”‘’«]?"
_ADDS_RE = re.compile(r"\s+(?:also|plus)\s+", re.IGNORECASE)
# "He will look at it and call me" tells what somebody else does.
_SOMEBODY_ELSE_ACTS_RE = re.compile(
    r"\b(?:he|she|they|who|said|says|told|promised|asked|will|would)\b"
)
_GOES_ON_RE = re.compile(r"\s+(?:and|then)\s+", re.IGNORECASE)
_BARE_VERB_RE = re.compile(
    r"^(?:then\s+)?(?:call|phone|ring|contact|connect|transfer|put|pass|refer|take)\b"
)

# --- Arabic, folded: hamza carriers to alef, taa marbuta to haa, alef maqsura to yaa ----------------
_AR_POLITE = r"(?:لو\s+سمحت\w*|من\s+فضلك\w*|رجاء\w*)"
_AR_ONE_PERSON = (
    r"(?:ال)?(?:موظف\w*|مس[ؤو]+ل\w*|شخص\w*|زول|انسان\w*|ضابط\w*|مندوب\w*|ممثل\w*|مدير\w*"
    r"|خدمه\s+(?:ال)?(?:عملاء|زبائن))(?!\w)"
)
_AR_PERSON = rf"(?:{_AR_ONE_PERSON}|(?:احد\w*|حد|واحد)(?!\w))"
_AR_WANT = (
    r"(?<!\w)[وف]?(?:اريد\w*|نريد\w*|عايز\w*|عاوز\w*|داير\w*|ابغي|محتاج\w*|احتاج|نحتاج|ارغب\s+في|نرغب\s+في"
    r"|اود|نود|اطلب|ارجو|نرجو)"
)
_AR_MAY = r"(?<!\w)[وف]?(?:ممكن|يمكن(?:ني|نا|كم)?|[ابن]قدر|استطيع|كيف|خلوني|خليني|دعوني|دعني|اسمحوا?\s+لي)"
_AR_LINK = rf"(?:\s+(?:ايضا|كمان|بس|ان|{_AR_POLITE})){{0,2}}\s+"
_AR_TALK = (
    r"(?:(?:ال)?(?:تحدث|حديث|كلام|تكلم|تواصل|دردشه|محادثه)|[ان](?:تحدث|تكلم|تواصل|كلم|دردش))"
    r"\s+(?:مباشره\s+)?(?:(?:مع|الي)\s+|ل{1,2})?"
)
_AR_CALLS_ME = r"(?:[تي]تصل\w*\s+(?:بي|بنا|علي|علينا)|[تي](?:كلم|هاتف)\w*(?:ني|نا))(?!\w)"
_ARABIC_REQUESTS = tuple(
    re.compile(pattern)
    for pattern in (
        rf"(?:{_AR_WANT}|{_AR_MAY}){_AR_LINK}{_AR_TALK}{_AR_PERSON}",
        rf"(?<!\w)و?(?:وصل|حول|اربط|ودي?)\w*(?:ني|نا)\s+(?:(?:الي|علي|مع)\s+|ب|ل{{1,2}}){_AR_PERSON}",
        rf"(?:{_AR_WANT}|(?<!\w)و?(?:اعطو?ني|ادو?ني|اديني|جيبوا?\s+لي)){_AR_LINK}(?:الي\s+|ل)?{_AR_ONE_PERSON}"
        rf"(?=\W*$|\s+(?:حقيقي\w*|{_AR_POLITE}|الان|ما\s+روبوت|ي(?:ساعد|كلم|رد|شرح|تصل|تكلم|جاوب)\w*"
        r"|من\s+(?:ال)?(?:هيئه|مكتب\w*|ضرائب))(?!\w))",
        rf"(?:{_AR_WANT}|{_AR_MAY}){_AR_LINK}(?:{_AR_PERSON}\s+)?{_AR_CALLS_ME}",
        rf"{_AR_WANT}{_AR_LINK}(?:ال)?مساعده\s+من\s+{_AR_ONE_PERSON}",
        # "اتصلوا بي" also means "they called me", so it has to stand alone or look ahead.
        r"^\W*(?:[وف]?ثم\s+)?(?:اتصلو?ا?\s+(?:بي|بنا|علي)|كلموني|كلمني)"
        rf"(?:\s+(?:{_AR_POLITE}|بكر[اه]|باكر|غدا|اليوم|الان|لاحقا|بعدين|مره\s+(?:تانيه|ثانيه|اخري)))*"
        r"(?:\s+(?:علي|بخصوص|بشان)\b.*|\W*)$",
        r"(?<!\w)(?:لا|ما|مش)\s+(?:اريد|عايز\w*|عاوز\w*|داير\w*|ابغي)\s+(?:\S+\s+){0,3}?(?:ال)?(?:روبوت|بوت)(?!\w)",
    )
)
_ARABIC_ONLY_A_PERSON = re.compile(
    r"^\W*(?:ال)?(?:موظف|مس[ؤو]+ل|انسان|خدمه\s+(?:ال)?عملاء|(?:شخص|زول)\s+حقيقي)"
    rf"(?:\W+(?:{_AR_POLITE}|حقيقي|الان))*\W*$"
)
_AR_NOT_WANTED = r"(?<!\w)[وف]?(?:لا|ما|مش|لم|لن|ليس|متي|اين|وين|اذا)\s+"

# --- Juba Arabic -----------------------------------------------------------------------------------
_PGA_PERSON = (
    r"(?:[ae]l\s+)?(?:mu[wa]+[sz]+[ae]?f\w*|officer|ofisa|zol|insan|wahid|agent|human|person"
    r"|mas['’]?ul\w*|mudir)\b"
)
_PGA_WANT = r"(?:\b(?:ana|nina|nihna)\s+(?:bas\s+|gi\s+)?|^\W*)(?:a[jy]u+z?|a[wy]i?z[ua]?|der[u]?|dai?y?ir)\b"
_PGA_MAY = r"(?:\b(?:mumkin|khali|kalli|khalli)\b(?:\s+ana\b)?|\bkif\s+ana\s+(?:mumkin|b?agdar))"
_JUBA_REQUESTS = tuple(
    re.compile(pattern)
    for pattern in (
        rf"(?:{_PGA_WANT}|{_PGA_MAY})\s+(?:ana\s+)?(?:kell?im|kalim|kalam|wonus[ue]?|wanas[ua]?|[ai]tkalam)"
        rf"\s+(?:(?:ma['’]?a?|le)\s+)?{_PGA_PERSON}",
        r"\b(?:was+il\w*|wosil\w*|wad+[iu]\w*|haw+il\w*|connect)\s+(?:ana|nina)"
        rf"\s+(?:le|li|ma['’]?a?)\s+{_PGA_PERSON}",
        rf"(?:{_PGA_MAY}|{_PGA_WANT})\s+(?:(?:itakum|ita|ssra|{_PGA_PERSON})\s+)?(?:bi\s+|gi\s+)?"
        r"(?:darab\w*|dugu\w*|itasil\w*|call)\s+(?:telefon\s+)?(?:le\s+)?ana\b",
        r"^\W*(?:darabu|dugu|itasil\w*)\s+(?:telefon\s+)?(?:le\s+)?ana\b",
        rf"{_PGA_WANT}\s+{_PGA_PERSON}"
        r"(?=\W*$|\s+(?:sah|hagigi|hasa|please|pliz|ma\s+robot|min\s+(?:ofis|ssra|fadl\w*)|[bg]i\s+(?:kelim|sa+[ai]?d\w*))\b)",
        r"\bma\s+(?:a[jy]u+z?|der[u]?|dai?y?ir)\s+(?:\w+\s+){0,3}?robot\b",
    )
)
_JUBA_ONLY_A_PERSON = re.compile(
    rf"^\W*{_PGA_PERSON}(?:\W+(?:min\s+fadl\w*|pliz|please|hasa|sah|hagigi))*\W*$"
)

_POLITE_RE = re.compile(rf"\b(?:please|pls|plz|pliz|min\s+fadl\w*)\b|{_AR_POLITE}")
_REQUESTS = (*_ENGLISH_REQUESTS, *_ARABIC_REQUESTS, *_JUBA_REQUESTS)
_ONLY_A_PERSON = (_ENGLISH_ONLY_A_PERSON, _ARABIC_ONLY_A_PERSON, _JUBA_ONLY_A_PERSON)
_NO_REQUEST_BEFORE_RE = re.compile(rf"(?:{_NOT_WANTED}|{_ASKS_ABOUT_IT}|{_AR_NOT_WANTED}|\bma\s+)$")
_CHARS_BEFORE = 60
_ONLY_FILLERS_RE = re.compile(rf"\W*(?:{_FILLER}\W+)*(?:{_FILLER})?\W*")


def sentence_spans(text: str) -> list[tuple[int, int]]:
    """Return where each sentence of *text* starts and ends, without the space around it."""
    return _spans_between(SENTENCE_END_RE, text, 0, len(text))


def _spans_between(
    breaks: re.Pattern[str], text: str, start: int, end: int
) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for found in breaks.finditer(text, start, end):
        spans.append((start, found.start()))
        start = found.end()
    spans.append((start, end))
    return [(s, e) for s, e in spans if text[s:e].strip()]


def _is_request(clause: str) -> bool:
    return any(
        not _NO_REQUEST_BEFORE_RE.search(
            clause, max(0, found.start() - _CHARS_BEFORE), found.start()
        )
        for pattern in _REQUESTS
        for found in pattern.finditer(clause)
    )


def person_request_spans(text: str) -> list[tuple[int, int]]:
    """Return the clauses of *text* that ask for a person."""
    if any(pattern.search(fold_amount_text(text)) for pattern in _ONLY_A_PERSON):
        return [(0, len(text))]
    spans: list[tuple[int, int]] = []
    for start, end in sentence_spans(text):
        sentence = fold_amount_text(text[start:end])
        # "An officer?" in the middle of a message can mean anything. "An officer, please" cannot.
        if _POLITE_RE.search(sentence) and any(p.search(sentence) for p in _ONLY_A_PERSON):
            spans.append((start, end))
            continue
        opens, somebody_else_acts, last_end = True, False, start
        for clause_start, clause_end in _spans_between(_CLAUSE_BREAK_RE, text, start, end):
            clause = fold_amount_text(text[clause_start:clause_end])
            adds = _ADDS_RE.fullmatch(
                text, last_end, clause_start
            ) is not None and not sentence.endswith(("?", "؟"))
            is_reported = (
                somebody_else_acts
                and _GOES_ON_RE.fullmatch(text, last_end, clause_start) is not None
                and _BARE_VERB_RE.search(clause) is not None
            )
            if (_is_request(clause) and not is_reported) or (
                (opens or adds) and _ENGLISH_ORDER_RE.search(clause)
            ):
                spans.append((clause_start, clause_end))
            opens = opens and _ONLY_FILLERS_RE.fullmatch(clause) is not None
            if _SOMEBODY_ELSE_ACTS_RE.search(clause):
                somebody_else_acts = True
            last_end = clause_end
    return spans


def asks_for_a_person(text: str) -> bool:
    """Tell whether *text* asks to be put in contact with a person."""
    return bool(person_request_spans(text))
