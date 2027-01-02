"""Finds out what a question about a paper wants: a date, the whole paper, or a rule of SSRA (ADR-061,
ADR-063).

English, Arabic and Juba Arabic are looked for together, because people mix them. Every check is a look
into a set of words, so the time grows with the length of the question and with nothing else.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum

from ssra_documents.words import meanings_of, stem, words_in

MAX_QUESTION = 4_096
WORDS_OF_A_PHRASE = 5
# Who writes more than this tells a story first, and only its questions count.
_WORDS_OF_A_STORY = 60
_SENTENCE_END_RE = re.compile(r"(?<=[.!?؟\n])")
_MOST_TERMS = 24


class PaperName(StrEnum):
    RECEIPT = "receipt"
    INVOICE = "invoice"
    ASSESSMENT_NOTICE = "assessment_notice"
    PAYMENT_SLIP = "payment_slip"
    TAX_RETURN = "tax_return"
    CERTIFICATE = "certificate"
    CUSTOMS_DECLARATION = "customs_declaration"
    BANK_STATEMENT = "bank_statement"
    PAYSLIP = "payslip"
    CONTRACT = "contract"
    LETTER = "letter"


def word_set(text: str) -> frozenset[str]:
    return frozenset(words_in(text))


def phrases(*texts: str) -> frozenset[str]:
    """Return phrases in the one spelling of `words_in`. A bar stands between two phrases."""
    split = [words_in(part) for text in texts for part in text.split("|")]
    if any(len(words) > WORDS_OF_A_PHRASE for words in split):
        raise ValueError("a phrase is longer than what `runs_of` finds")
    return frozenset(map(" ".join, split))


def runs_of(words: Sequence[str]) -> frozenset[str]:
    """Return every run of words as long as a phrase, so that looking for one is a look into a set."""
    return frozenset(
        " ".join(words[i : i + n])
        for n in range(1, WORDS_OF_A_PHRASE + 1)
        for i in range(len(words) - n + 1)
    )


class Ask(StrEnum):
    """What kind of value or row a question wants."""

    AMOUNT = "amount"
    COUNT = "count"
    DATE = "date"
    RATE = "rate"
    TIN = "tin"
    ACCOUNT = "account"
    PHONE = "phone"
    REFERENCE = "reference"
    PAYMENT = "payment"
    ACTION = "action"
    ISSUER = "issuer"


_ASKS: dict[Ask, frozenset[str]] = {
    Ask.AMOUNT: phrases(
        "how much|amount|amounts|price|cost|worth|total|totals",
        "كم|بكم|المبلغ|مبلغ|المبالغ|مبالغ|قيمة|القيمة|سعر|السعر|ثمن|تكلفة",
        "kam|bikam|mablag|siir|total",
    ),
    Ask.COUNT: phrases("how many|quantity|كم عدد|عدد|الكمية|kam adad"),
    Ask.DATE: phrases(
        "when|date|dates|deadline|what day|which day|what time|how long|what month|which month",
        "what year|which year",
        "متى|تاريخ|التاريخ|تواريخ|التواريخ|موعد|الموعد|أي يوم",
        "mita|tarikh|tarik|tawarikh|yom shunu",
    ),
    Ask.RATE: phrases("rate|rates|percent|percentage|نسبة|النسبة|معدل|nisba"),
    Ask.ACTION: phrases(
        "want from me|wants from me|they want|have to do|must i do|should i do|need to do|what to do",
        "is required|asking me|ask me to|do i need to",
        "ماذا أفعل|ماذا يريدون|ماذا يريد|ما المطلوب|المطلوب مني|ماذا علي",
        "dair shunu|aju shunu|amil shunu|lazim amil",
    ),
    Ask.PAYMENT: phrases(
        "how do i pay|how do we pay|how can i pay|how to pay|how should i pay|where do i pay",
        "where can i pay|where to pay|pay this|كيف أدفع|كيف ندفع|أين أدفع|كيف يمكنني الدفع",
        "kif adfa|kif dafa|adfa kif|dafa kif|adfa wen|dafa wen",
    ),
    Ask.ISSUER: phrases(
        "who sent|who wrote|who issued|who made|is it from|this from|from whom|who gave",
        "من أرسل|من أصدر|من كتب|ممن|min munu|min wen|munu rasul|munu katab|munu adi",
    ),
}
_IDENTITIES = {
    "=tin": Ask.TIN,
    "=account": Ask.ACCOUNT,
    "=phone": Ask.PHONE,
    "=reference": Ask.REFERENCE,
}

_NOTHING_SAID = word_set(
    "a an the of on in at to for from by with without about into over under between and or as is are "
    "was were be been being am do does did done have has had will would can could should must may might "
    "i me my mine we our us you your u he she his her they them their it its this that these those who "
    "whom whose which what when where why how there here any some all every each both other one ones only "
    "just also still now then than so if but not no yes ok okay thanks thank hello hi hey good morning "
    "afternoon evening dear sir madam please show give find see look looks read say says said tell "
    "write written mention mentions mentioned list lists listed contain contains include includes "
    "included state stated want wants wanted need needs ask asks asked asking got get use used know "
    "much many kind type sort thing something anything everything really actually exactly again help "
    "check year month day time long juba ssra nra south sudan sudanese attached attachment first second third last next page pages "
    "file files document documents doc paper papers photo picture image scan pdf text mean means "
    "meaning understand explain describe summary summarise summarize summarised overview detail details "
    "short briefly kindly word memo proposal essay docx csv "
    "translate translated arabic english yet too very up out per "
    "في من لمن إلى على عن مع ما ماذا كيف متى أين هل هو هي هم أن إن أو و لا لم لن قد كان هذا هذه هذي ذلك تلك "
    "دا دي ده التي الذي كل بعض بين عند بعد قبل حول أنا نحن أنت لك لكم لنا لي كم بكم أي أية فيه فيها عليه "
    "عليها به بها منه منها لو إذا يجب يوجد توجد يوجب مذكور مذكورة المذكور المذكورة مكتوب مكتوبة يقول تقول "
    "شكرا مرحبا سلام السلام عليكم من فضلك لخص ملخص اشرح شرح فسر وضح معنى يعني تعني أريد أعرف أخبرني "
    "أعطني أعطيني "
    "ورقة الورقة ورقتين الورقتين ملف الملف ملفين الملفين مستند المستند وثيقة الوثيقة صورة الصورة صفحة "
    "الصفحة الأول الأولى الثاني الثانية الثالث هيئة إيرادات جنوب السودان جدا "
    "ta fi min wa bi al de da di dol ya kif kef keif shunu sunu wen ween mita ana ita inta hu huwo hi "
    "anina nina intu ashan kan bikun bita bitau bitai tai taki tana to ma la le ila munu kam bikam wala "
    "lazim kalam gul bigul gal katib maktub dair aju arif fahimni lakhis sharih hasil hasa waraga waragat "
    "warag feil malaf yatu sura safha shukran salam itnin aw kul fogo indu adini "
)

# How long or simple a summary should be. In another question, such as one about the full licence, these
# are words to look for.
_OF_A_SUMMARY = word_set(
    "brief quick simple simply plain language term terms bullet bullets detailed full complete whole "
    "entire provide make paragraph paragraphs sentence sentences line lines words "
    "قصير قصيرا قصيرة سريع سريعا سريعة بسيط بسيطة مبسط مختصر مختصرا اكتب اعمل الأساسية bisura deru gusair gusayir "
)

# Words that stand in most papers and questions. They help to choose a row, and never choose alone.
_COMMON = {"=tax", "=customs", "=amount", "=pay", "=number", "=name", "=owner", "=date", "=rate"}
_COMMON_WEIGHT = 0.25
# With nothing but these, "how much do I pay?" asks for the totals of the paper.
_OF_A_BARE_QUESTION = {"=amount", "=pay", "=number", "=date", "=rate"}
# Sharing one of these with a file does not make a general question one about the file.
SAYS_NOTHING_SHARED = (_COMMON - {"=customs"}) | {"=total", "=company", "=office"}
_ABOUT_TAX = {"=tax", "=customs", "=penalty", "=interest", "=deadline", "=refund"}
_OF_SSRA = phrases(
    "ssra|nra|revenue authority|south sudan|الهيئة|للهيئة|هيئة الإيرادات|هيئة إيرادات|جنوب السودان|janub sudan"
)
TAX_NAMES = {stem(word) for word in word_set("paye vat wht bpt pit excise withholding")}

_GROUPS_OF_PAPERS: dict[str, frozenset[PaperName]] = {
    "=receipt": frozenset({PaperName.RECEIPT}),
    "=invoice": frozenset({PaperName.INVOICE}),
    "=certificate": frozenset({PaperName.CERTIFICATE}),
    "=declaration": frozenset({PaperName.CUSTOMS_DECLARATION, PaperName.TAX_RETURN}),
    "=notice": frozenset({PaperName.ASSESSMENT_NOTICE}),
    "=letter": frozenset({PaperName.LETTER}),
    "=contract": frozenset({PaperName.CONTRACT}),
    "=statement": frozenset({PaperName.BANK_STATEMENT}),
    "=slip": frozenset({PaperName.PAYMENT_SLIP, PaperName.PAYSLIP}),
}

_ENGLISH_PAPERS = word_set(
    "letter letters paper papers document documents doc docs file files receipt receipts invoice "
    "invoices bill notice certificate slip payslip photo picture image scan pdf page statement contract "
    "agreement lease declaration attachment attachments"
)
# These are a file only after "this", "the" or "my", and only if the question is about nothing else.
# "How do I report a trader" has no file, and "when is the VAT report due" means another one.
_MAYBE_PAPERS = word_set("report reports note notes memo proposal essay docx csv")
# "What does the report say about VAT" and "how much is in the report" ask what is written there.
_WRITTEN_IN = word_set("in on from")
_IT_SAYS = word_set(
    "say says said mention mentions state states show shows contain contains include includes tell tells"
)
_SOMEBODY_MADE = word_set("signed wrote issued prepared made")
_HAS_TO = word_set("must should need needs shall")


def _how_a_summary_is(words: list[str], *, wants_summary: bool) -> set[int]:
    """Return the places of words such as "short", and in an explanation only after "in"."""
    found: set[int] = set()
    follows = False
    for i, word in enumerate(words):
        if word in _OF_A_SUMMARY and (wants_summary or follows):
            found.add(i)
        else:
            follows = word == "in"
    return found


def _is_read(words: list[str], i: int) -> bool:
    """Tell whether the question is what stands in the report, or who made it."""
    before, after = words[max(0, i - 3) : i], words[i + 1 : i + 2]
    if not _IT_SAYS.isdisjoint(after):
        return True
    return _HAS_TO.isdisjoint(words) and not (_WRITTEN_IN | _SOMEBODY_MADE).isdisjoint(before)


def _has_to_say(words: list[str], i: int) -> bool:
    """Tell whether the question is what a report must have, as in "what must the report contain"."""
    return not _HAS_TO.isdisjoint([*words[max(0, i - 3) : i], *words[i + 1 : i + 2]])


_DETERMINED = word_set(
    "this that these those the my our your its both which whose first second last"
)
_NOT_DETERMINED = word_set("a an any some every no")
_NO_PAPER_AFTER_THIS = word_set(
    "year month week time country morning quarter season app chat website site service way case "
    "العام السنة الشهر الأسبوع الموقع التطبيق"
)
_EMPTY_IT = phrases(
    "is it possible|is it necessary|is it true|is it legal|is it illegal|is it allowed|is it ok",
    "is it okay|is it mandatory|is it required|is it compulsory|is it better|is it safe|do it",
)
_ARABIC_PAPERS = words_in(
    "ورقة رسالة خطاب إيصال وصل فاتورة ملف صورة مستند وثيقة إشعار شهادة عقد صفحة قسيمة كشف بيان"
)
_JUBA_PAPERS = word_set(
    "waraga waragat warag jawab risala isal wasil fatura sura file feil malaf shahada agid mustanad kashf"
)
_JUBA_THIS = word_set("de da di dol dole")
_JUBA_TIMES = word_set("nahar yom shahar sana waqt wakit saa balad")
_JUBA_WORDS = word_set(
    "shunu sunu yatu kam bikam mita munu wen ween kif kef keif dair waraga waragat ana ita wala fahimni "
    "namba gurush dariba jawab risala wasil fatura sahi kazib"
)


def _arabic_forms() -> tuple[frozenset[str], frozenset[str]]:
    """Return the forms that mean one certain paper, such as "the letter" and "my letter", and all."""
    certain: set[str] = set()
    every: set[str] = set()
    for noun in _ARABIC_PAPERS:
        base = f"{noun[:-1]}ت" if noun.endswith("ه") else noun
        forms = {noun, f"{base}ين", f"{base}ان"}
        every |= forms
        certain |= {prefix + form for prefix in ("ال", "بال", "لل", "وال") for form in forms}
        certain |= {base + ending for ending in ("ي", "ك", "نا")}
    return frozenset(certain), frozenset(every | certain)


_ARABIC_CERTAIN, _ARABIC_ALL = _arabic_forms()
_ARABIC_POINTERS = word_set("هذا هذه هذي دا دي ده هذان هذين هاتين فيه فيها عليه عليها بها به")

# Who writes one of these and nothing else means the file, also without "this".
_SUMMARY = phrases(
    "summary|summaries|summarise|summarize|summarised|summarized|summarising|summarizing|overview|outline",
    "main point|main points|key point|key points|main idea|main ideas|important points|takeaways|gist",
    "tl dr|tldr|make it short|make this short|shorten|content|contents|sum up|sum it up|sum this up|sum that up|sum them up|in a nutshell",
    "لخص|لخصه|لخصها|لخصي|لخصوا|تلخيص|التلخيص|ملخص|ملخصا|الملخص|خلاصة|الخلاصة|باختصار|المحتوى|محتوى",
    "اختصر|اختصره|اختصرها|أهم النقاط|النقاط الرئيسية|النقاط الأساسية|النقاط المهمة|الأفكار الرئيسية|عن ماذا يتحدث|عن ماذا تتحدث|عم يتحدث",
    "lakhis|lakhisu|talkhis|mulakhas|mulakas|nugat muhim|nugat muhima|kalam muhim|bitkalim an shunu",
)
# A paper may have a row that begins with this word, so it stays a word to look for.
SUBJECT = phrases("ما موضوع|ما هو موضوع")
OVERVIEW = _SUMMARY | phrases(
    "translate|explain|describe|understand|what is this|what is it",
    "what is that|what are these|tell me about|what kind|what type|what sort",
    "اشرح|شرح|فسر|وضح|ما هذا|ما هذه|ما نوع|fahimni|sharih|de shunu|gul shunu|an shunu",
)
SURELY_GENUINE = phrases(
    "genuine|fake|scam|scams|scammer|fraud|fraudulent|authentic|legit|legitimate|forged|forgery|hoax",
    "phishing|counterfeit|con|trick|trap|cheat|cheating|cheated|is it ssra|is it the ssra|is this ssra",
    "مزور|مزورة|مزيف|مزيفة|احتيال|احتيالية|نصب|أصلية|أصلي|حقيقي|حقيقية|كاذب|كاذبة",
    "kazib|kidib|tazwir|muzawar|nasab|ihtiyal|hagigi|hagigiya",
)
MAYBE_GENUINE = phrases(
    "real|really|official|trust|original|true|right|correct|valid|ok|okay|safe|proper|believe",
    "فعلا|رسمي|رسمية|الرسمية|الرسمي|صحيح|صحيحة|موثوق|سليم|sahi|sah|rasmi|asli",
)
_JUDGEMENT = MAYBE_GENUINE | phrases(
    "legal|illegal|allowed|fair|wrong|mistake|error|accurate|normal|lawful|acceptable",
    "too high|too much|too low|خطأ|قانوني|قانونية|عادل|عادلة|مبالغ|مقبول|galat|galtan|ziada|ziyada",
)
# Who wonders whether to pay has to know first whether the paper is real.
WHETHER_TO_PAY = phrases(
    "should i pay|should we pay|must i pay|must we pay|have to pay|need to pay|trust",
    "do i owe|do we owe|that i owe|that we owe",
    "هل أدفع|هل ندفع|يجب أن أدفع|علي أن أدفع|لازم أدفع|lazim adfa",
)
# "Did SSRA send this?" and "is it from the government?" ask whether the paper is genuine.
_AUTHORITIES = (
    "ssra|nra|revenue authority|revenue office|tax authority|tax authorities|tax office|tax department"
    "|government|ministry|customs office|هيئة|الهيئة|للهيئة|هيئة الإيرادات|مكتب الضرائب|الحكومة|حكومة"
    "|الوزارة|وزارة|hakuma|hukuma|maktab dariba|maktab ta dariba"
)
AN_AUTHORITY = phrases(_AUTHORITIES)
OF_A_SENDER = word_set(
    "send sends sent come comes came issue issues issued write writes wrote written make made sign signed "
    "stamp stamped sender office department "
    "أرسلت أرسل أرسلته أرسلتها أصدرت أصدر أصدرته صادر صادرة جاء جاءت كتبت rasul rasulu katab ja "
    + _AUTHORITIES.replace("|", " ")
)
WHICH_IS_GENUINE = phrases(
    "which one is real|which is real|which one is the real|which is the real|which one is official"
    "|which is official|which one is right|which one can i|which can i trust",
)
EVERY_VALUE = phrases("amounts|dates|المبالغ|مبالغ|التواريخ|تواريخ|tawarikh")
COMPARES = phrases(
    "compare|comparison|same|difference|differences|different|differ|match|versus|bigger|smaller",
    "higher|lower",
    "قارن|مقارنة|فرق|الفرق|نفس|يختلف|تختلف|يختلفان|متطابق|متطابقة|متطابقان|مطابق",
    "أكبر|أصغر|أعلى|أقل|akbar|agal|zeyy|zey|zay|nafsu|mukhtalif|farig|garin",
)
_RULE = phrases(
    "how do i|how do we|how can i|how can we|how to|how should|how is|how are|how does|where do i",
    "where can i|where should i|can i|can we|could i|may i|may we|am i|why|what happens if|what if",
    "who can|who must|who should|who has to|what is a|what is an",
    "كيف|هل يجوز|هل يمكن|هل يمكنني|هل يحق|هل أستطيع|هل يجب|هل علي|لماذا|ليش|ليه",
    "ماذا يحدث|ماذا يحصل|ماذا لو|أين أدفع|أين يمكنني",
    "kif|kef|keif|leh|lesh|mana|mumkin|bigdar|agdar|gader|kan ma",
)
_MEANING = phrases("mean|means|meaning|يعني|تعني|معنى")
_FOR_WHOM = phrases("whose|for whom|to whom|addressed to|لمن|le munu|ta munu")
_WHERE = phrases("where is|where are|أين|wen|ween")
# "When must I pay?" asks for a date of the paper, and "must I pay?" for a rule.
_DUTY = phrases(
    "do i have to|do we have to|do i need|do we need|must i|must we|should i|should we",
)
_ASKS_A_FACT = phrases("how much|how many|when|what do i|what do we|what must i|what must we")
# These words say what kind of question it is. No row has to have them.
_LEFT_OUT = _NOTHING_SAID | frozenset(
    word.removeprefix("ال")
    for known in (OVERVIEW, SURELY_GENUINE, _JUDGEMENT, COMPARES, _RULE, _DUTY)
    for phrase in known
    for word in phrase.split()
    if not any(meaning.startswith("=") for meaning in meanings_of([word])[0][0])
)
_YES_OR_NO = word_set("is are was were does do did has have had can could هل")
_HOW_MUCH_OR_WHEN = phrases("how much|how many|when|كم|بكم|متى|kam|bikam|mita")
_OPEN_WORDS = word_set(
    "what when who whom whose which where how ما ماذا متى كم أين أي من shunu yatu kam mita munu wen ween"
)
_PAGES = word_set("page pages صفحة الصفحة بالصفحة safha safhat")
_FILES = word_set(
    "file document paper attachment letter photo ملف الملف الورقة ورقة المستند waraga feil malaf"
)
_ORDINALS = {
    word: number
    for number, words in {
        1: "first one 1 الأول الأولى awal",
        2: "second two 2 الثاني الثانية tani",
        3: "third three 3 الثالث الثالثة talit",
        -1: "last الأخير الأخيرة akhir",
    }.items()
    for word in words_in(words)
}


@dataclass(frozen=True)
class Term:
    """One word or phrase that the question is about."""

    meanings: frozenset[str]
    nearly: frozenset[str] = frozenset()
    """What may stand in the paper instead, such as "total" for "pay" in "how much do I pay"."""

    @property
    def is_bare(self) -> bool:
        return self.meanings <= _OF_A_BARE_QUESTION or "=date" in self.meanings

    @property
    def is_common(self) -> bool:
        return bool(self.meanings & _COMMON)


@dataclass(frozen=True)
class Question:
    words: list[str]
    runs: frozenset[str]
    asks: frozenset[Ask]
    terms: list[Term]
    papers: frozenset[PaperName]
    """Kinds of paper that it names, such as "on the invoice"."""
    page: int | None
    file: int | None
    names_paper: bool
    asks_rule: bool
    speaks_of_report: bool
    """Whether it has a word such as "report", which may mean the file or something else."""
    speaks_of_tax: bool
    names_tax: bool
    """Whether it has the name of a tax, or a word such as "penalty" and not only "deadline"."""
    speaks_of_ssra: bool
    """Whether it names SSRA or the country, as in "what is the account of SSRA?"."""
    is_open: bool
    """Whether it asks for more than a yes or no."""
    is_known: bool
    """Whether the rules know any word of it. They know none of most languages."""

    def has(self, known: frozenset[str]) -> bool:
        return not known.isdisjoint(self.runs)

    @property
    def wants_all(self) -> bool:
        """Whether it names nothing that one row could answer, as in "what is this?"."""
        return not self.terms and not self.asks

    @property
    def is_bare(self) -> bool:
        return all(term.is_bare for term in self.terms)

    @property
    def rare_terms(self) -> list[Term]:
        return [term for term in self.terms if not term.is_common]


def _numbered(words: list[str], nouns: frozenset[str]) -> tuple[int | None, set[int]]:
    """Return the number in "page 2" or "the second page", and the places of its words."""
    for i, word in enumerate(words):
        if word not in nouns:
            continue
        for k in (i + 1, i - 1):
            if 0 <= k < len(words):
                number = _ORDINALS.get(words[k])
                if number is None and words[k].isdecimal() and len(words[k]) <= 5:
                    number = int(words[k])
                if number is not None:
                    return number, {i, k}
    return None, set()


def _article_before(words: list[str], i: int) -> str | None:
    """Return the nearest word before a noun that says whether it is a certain one."""
    near = reversed(words[max(0, i - 3) : i])
    return next((word for word in near if word in _DETERMINED | _NOT_DETERMINED), None)


def _names_paper_in_english(words: list[str], *, just_attached: bool) -> bool:
    """Tell whether the question means the file: "this", "it", "the letter", but not "a letter"."""
    speaks_of_tax = False
    for i, word in enumerate(words):
        after = words[i + 1] if i + 1 < len(words) else ""
        if word in _ENGLISH_PAPERS:
            before = _article_before(words, i)
            if before in _DETERMINED or (before is None and just_attached):
                return True
        elif word in {"this", "these", "those"}:
            if after not in _NO_PAPER_AFTER_THIS:
                return True
        elif word == "that":
            if not after or words[max(0, i - 1)] in {"is", "about", "explain", "on", "in"}:
                return True
        elif word == "it":
            around = {
                " ".join(words[max(0, i - 1) : i + 2]),
                " ".join(words[max(0, i - 1) : i + 1]),
            }
            # In "what is VAT and who pays it" the word means the tax.
            if not speaks_of_tax and around.isdisjoint(_EMPTY_IT):
                return True
        elif word in {"here", "attached"}:
            return True
        speaks_of_tax = speaks_of_tax or stem(word) in TAX_NAMES or word in {"tax", "duty"}
    return False


def _names_paper_in_arabic(words: list[str]) -> bool:
    for i, word in enumerate(words):
        after = words[i + 1] if i + 1 < len(words) else ""
        if word in _ARABIC_CERTAIN:
            return True
        if word in _ARABIC_POINTERS and after not in _NO_PAPER_AFTER_THIS:
            return True
    return False


def _names_paper_in_juba_arabic(words: list[str]) -> bool:
    for i, word in enumerate(words):
        if word.startswith("warag"):
            return True
        if word in _JUBA_THIS and i > 0 and words[i - 1] not in _JUBA_TIMES:
            return True
        if word in _JUBA_PAPERS and i > 0 and words[i - 1] in {"fi", "min"}:
            return True
    return False


def _terms_of(words: list[str], left_out: set[int], asks: set[Ask]) -> list[Term]:
    """Return what the question is about, without the words that every question has."""
    found: dict[frozenset[str], Term] = {}
    for meanings, start, end in meanings_of(words):
        place = range(start, end)
        if all(k in left_out or words[k].removeprefix("ال") in _LEFT_OUT for k in place):
            continue
        if Ask.DATE not in asks:
            # "Before" is a last day in "when", and not in "before tax".
            meanings -= {"=deadline"}
        nearly: set[str] = set()
        if Ask.DATE in asks and words[start:end] == ["due"]:
            meanings = frozenset({"=deadline"})
        if "=pay" in meanings:
            meanings -= {"=salary"}
            nearly |= {"=total"} if Ask.AMOUNT in asks else set()
            nearly |= {"=deadline"} if Ask.DATE in asks else set()
        if meanings:
            found.setdefault(meanings, Term(meanings, frozenset(nearly)))
    # The common words come last, and a very long question loses only its last words.
    return sorted(found.values(), key=lambda term: term.is_common)[:_MOST_TERMS]


def _questions_in(text: str) -> str:
    """Return the sentences of a long text that end with a question mark, or the text itself."""
    if len(text.split()) <= _WORDS_OF_A_STORY:
        return text
    asked = [part for part in _SENTENCE_END_RE.split(text) if part.endswith(("?", "؟"))]
    return " ".join(asked) or text


def understand(question: str, *, language: str, just_attached: bool) -> Question:
    words = words_in(_questions_in(question[-MAX_QUESTION:]))
    runs = runs_of(words)
    meant = meanings_of(words)
    asks = {ask for ask, known in _ASKS.items() if not known.isdisjoint(runs)}
    if not _HOW_MUCH_OR_WHEN.isdisjoint(runs):
        asks -= {Ask.ACTION, Ask.PAYMENT}
    elif Ask.PAYMENT in asks:
        # "Where do I pay this amount?" wants no amount.
        asks = {Ask.PAYMENT}
    page, page_words = _numbered(words, _PAGES)
    file, file_words = _numbered(words, _FILES)
    is_juba = language == "pga" or len(_JUBA_WORDS.intersection(words)) >= 2
    names_paper = (
        page is not None
        or file is not None
        or _names_paper_in_english(words, just_attached=just_attached)
        or _names_paper_in_arabic(words)
        or (is_juba and _names_paper_in_juba_arabic(words))
    )
    papers: set[PaperName] = set()
    left_out = page_words | file_words
    # "Sum it up" wants no sum.
    left_out |= {
        i for i, word in enumerate(words) if word == "sum" and "up" in words[i + 1 : i + 3]
    }
    wants_summary = not _SUMMARY.isdisjoint(runs)
    if not runs.isdisjoint(OVERVIEW):
        left_out |= _how_a_summary_is(words, wants_summary=wants_summary)
    asks_number = any("=number" in meanings for meanings, _, _ in meant)
    for meanings, start, _ in meant:
        asks |= {_IDENTITIES[meaning] for meaning in meanings if meaning in _IDENTITIES}
        names = frozenset[PaperName]().union(*(_GROUPS_OF_PAPERS.get(m, ()) for m in meanings))
        if names:
            papers |= names
            if asks_number:
                asks.add(Ask.REFERENCE)
            elif names_paper and words[start] in _ENGLISH_PAPERS | _ARABIC_ALL | _JUBA_PAPERS:
                left_out.add(start)
    if asks & {Ask.TIN, Ask.ACCOUNT, Ask.PHONE}:
        asks.discard(Ask.REFERENCE)
    maybe_papers = {
        i
        for i, word in enumerate(words)
        if word in _MAYBE_PAPERS
        and (before := _article_before(words, i)) not in _NOT_DETERMINED | {"which", "whose"}
        and (before is not None or wants_summary)
    }
    terms = _terms_of(words, left_out | maybe_papers, asks)
    if maybe_papers and not names_paper:
        names_paper = not any(_has_to_say(words, i) for i in maybe_papers) and (
            all(term.is_bare for term in terms) or any(_is_read(words, i) for i in maybe_papers)
        )
        if not names_paper:
            terms = _terms_of(words, left_out, asks)
    if not runs.isdisjoint(_FOR_WHOM) or ("who" in words and words[-1] in {"for", "to"}):
        terms.append(Term(frozenset({"=owner"})))
    if not runs.isdisjoint(_WHERE) and (names_paper or just_attached) and Ask.PAYMENT not in asks:
        terms.append(Term(frozenset({"=address"})))
    is_open = not _OPEN_WORDS.isdisjoint(words) and _YES_OR_NO.isdisjoint(words[:1])
    asks_rule = (
        not _RULE.isdisjoint(runs)
        # "What does this mean" wants the whole paper, and "what does VAT mean here" a rule too.
        or (bool(terms) and not _MEANING.isdisjoint(runs))
        or (not is_open and not _JUDGEMENT.isdisjoint(runs))
        or (not _DUTY.isdisjoint(runs) and _ASKS_A_FACT.isdisjoint(runs))
    )
    speaks_of_ssra = not _OF_SSRA.isdisjoint(runs)
    if wants_summary and not (terms or asks or speaks_of_ssra):
        names_paper = True
    if asks_rule and not names_paper:
        # "How do I get a receipt?" speaks of receipts, and not of the one that is attached.
        terms = [term for term in terms if term.meanings.isdisjoint(_GROUPS_OF_PAPERS)]
    return Question(
        words=words,
        runs=runs,
        asks=frozenset(asks),
        terms=terms,
        papers=frozenset(papers),
        page=page,
        file=file,
        names_paper=names_paper,
        asks_rule=asks_rule,
        speaks_of_report=not _MAYBE_PAPERS.isdisjoint(words),
        speaks_of_tax=any(meanings & (_ABOUT_TAX | TAX_NAMES) for meanings, _, _ in meant),
        names_tax=any(
            meanings & (_ABOUT_TAX - {"=deadline"} | TAX_NAMES) for meanings, _, _ in meant
        ),
        speaks_of_ssra=speaks_of_ssra,
        is_open=is_open,
        is_known=names_paper
        or asks_rule
        or bool(asks)
        or any(meaning.startswith("=") for meanings, _, _ in meant for meaning in meanings),
    )
