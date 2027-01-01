"""The words that questions and papers share, in English, Arabic and Juba Arabic (ADR-061).

Two words are the same for a question when their stems are, or when they stand in one group below. The
groups are short on purpose: a wrong group gives a wrong quote, a missing one only an honest "not
found". No native speaker has checked the Arabic and the Juba Arabic.
"""

from __future__ import annotations

import re
import unicodedata

from ssra_documents.numbers import western_digits

_ARABIC_SIGNS_RE = re.compile("[\u0640\u064b-\u065f\u0670]")
_ARABIC_LETTERS = str.maketrans(
    {**dict.fromkeys("أإآٱ", "ا"), "ى": "ي", "ة": "ه", "ؤ": "و", "ئ": "ي"}
)
_WORD_RE = re.compile(r"\d+(?:[.,]\d+)*|[^\W\d_]+(?:['’][^\W\d_]+)*")
_DOUBLE_RE = re.compile(r"([^\W\d_])\1+")
_ARABIC_PREFIXES = ("وال", "بال", "فال", "كال", "لل", "ال")


def words_in(text: str) -> list[str]:
    """Return the words of a text in one spelling: small letters, western digits, no Arabic signs."""
    plain = unicodedata.normalize("NFKC", western_digits(text)).casefold()
    plain = _ARABIC_SIGNS_RE.sub("", plain).translate(_ARABIC_LETTERS)
    words: list[str] = []
    for word in _WORD_RE.findall(plain):
        before, _, after = word.replace("’", "'").rpartition("'")
        if before and after == "s":
            words.append(before.replace("'", ""))
        elif after == "t" and before.endswith("n"):
            words += [before[:-1], "not"]
        else:
            words.append(word.replace("'", "").replace("’", ""))
    return words


def stem(word: str) -> str:
    """Return a word without its usual endings: "collector" and "collected" give the same."""
    if "\u0600" <= word[0] <= "\u06ff":
        for prefix in _ARABIC_PREFIXES:
            if word.startswith(prefix) and len(word) - len(prefix) >= 3:
                word = word.removeprefix(prefix)
                break
        return word[:-1] if len(word) > 3 and word.endswith("ه") else word
    if len(word) > 4 and word.endswith("ies"):
        word = word[:-3] + "y"
    elif len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    for ending in ("ing", "ed"):
        if len(word) >= len(ending) + 3 and word.endswith(ending):
            word = word.removesuffix(ending)
            break
    if len(word) >= 7 and word.endswith(("tor", "ter")):
        word = word[:-2]
    if len(word) > 4 and word.endswith("e"):
        word = word[:-1]
    return _DOUBLE_RE.sub(r"\1", word)


# Each line is one group. Words of a phrase are joined with "+".
_GROUPS = {
    "total": "total sum balance remaining outstanding payable owe owes owed owing due amount+due "
    "إجمالي مجموع جملة كلي مستحق مستحقة مطلوب مطلوبة متبقي jumla majmu",
    "subtotal": "subtotal before+tax excluding+tax without+tax",
    "penalty": "penalty fine surcharge غرامة غرامات عقوبة جزاء gharama garama gerama gharamat",
    "interest": "interest فائدة فوائد faida",
    "tax": "tax taxation ضريبة ضرائب ضريبي ضريبية dariba daribat daraib",
    "customs": "customs duty tariff جمارك جمركي جمركية gumruk gumurk gamarik jamarik jumruk",
    "fee": "fee charge levy رسوم رسم rusum",
    "rent": "rent rental إيجار أجرة ijar ejar",
    "salary": "salary wage pay+slip pay راتب مرتب أجر رواتب mahiya murattab ratib",
    "net": "net صافي safi",
    "basic": "basic أساسي asasi",
    "transport": "transport transportation freight delivery haulage shipping "
    "نقل ترحيل توصيل شحن nagil nagl tarhil tarheel",
    "signature": "sign signature signatory وقع توقيع imda tawgi wagi",
    "address": "address street road avenue plot box premises building عنوان شارع مبنى unwan sharia",
    "name": "name اسم isim ism",
    "date": "date dated تاريخ تواريخ tarikh tarik tawarikh",
    "issue": "issue issued issuance date dated صدر صدرت إصدار تاريخ tarikh",
    "deadline": "deadline before until till latest due+date last+day final+date last+date within "
    "not+later آخر+موعد آخر+يوم موعد+نهائي قبل gabul akhir+yom yom+akhir",
    "expiry": "expire expiry until till end حتى انتهاء ينتهي تنتهي تسري سريان صلاحية صالحة صالح "
    "kamil bikamil hatta intaha bintahi",
    "start": "start begin commence يبدأ تبدأ بداية bada abda",
    "phone": "phone telephone tel mobile call contact whatsapp هاتف تلفون تليفون جوال موبايل اتصال "
    "اتصل واتساب telefon telefoon talifon",
    "account": "account a+c acc acct iban حساب hisab",
    "tin": "tin taxpayer+identification taxpayer+number tax+number tax+identification "
    "رقم+ضريبي رقم+تعريفي رقم+تعريف namba+ta+dariba",
    "reference": "reference ref مرجع marja",
    "number": "number no num رقم نمرة namba nimra ragam",
    "amount": "amount money price cost value sum مبلغ مبالغ قيمة سعر ثمن تكلفة gurush gurus mablag mablagh "
    "siir taman",
    "pay": "pay paid payment payable settle ادفع دفع دفعت دفعنا أدفع ندفع يدفع تدفع سداد سدد أسدد تسديد "
    "dafa adfa bidfa bitdafa",
    "discount": "discount خصم تخفيض takhfid",
    "refund": "refund استرداد rajja",
    "meeting": "meeting appointment hearing اجتماع مقابلة ijtima ijtimaa",
    "company": "company firm employer شركة مؤسسة sherika sharika",
    "worker": "employee staff worker موظف عامل muwazaf amil",
    "owner": "name customer client taxpayer employee certify bill+to received+from issued+to dear who+paid "
    "اسم مكلف ممول عميل السيد السادة ism isim",
    "bank": "bank بنك مصرف banki",
    "allowance": "allowance بدل badal",
    "housing": "housing house سكن sakan",
    "deduction": "deduct deduction withhold withheld استقطاع مستقطع mustaqta",
    "insurance": "insurance تأمين tamin",
    "head": "director manager head commissioner مدير mudir",
    "appeal": "appeal objection object dispute disagree agree contest استئناف اعتراض أعترض تظلم "
    "istinaf itirad itiraz",
    "period": "period فترة مدة fatra muda",
    "office": "office مكتب maktab",
    "shop": "shop store دكان متجر dukan",
    "police": "police شرطة bolis",
    "close": "close closed closure إغلاق يغلق قفل gofulu agfil",
    "quantity": "quantity qty كمية عدد kimiya adad",
    "rate": "rate percent percentage نسبة معدل nisba",
    "receipt": "receipt إيصال وصل wasil isal risid",
    "invoice": "invoice bill فاتورة fatura",
    "certificate": "certificate شهادة shahada",
    "declaration": "declaration بيان إقرار bayan",
    "notice": "notice إشعار إخطار",
    "letter": "letter خطاب رسالة risala jawab",
    "contract": "contract agreement lease عقد اتفاقية agid",
    "statement": "statement كشف kashf",
    "slip": "slip قسيمة",
    "mobile money": "mobile+money momo m+gurush mgurush m+pesa mpesa mtn zain+cash "
    "western+union moneygram paybill pay+bill airtime voucher محفظة موبايل+موني رصيد",
    "cash": "cash نقدا نقد كاش kash",
}


def _stems(phrase: str) -> tuple[str, ...]:
    return tuple(stem(word) for part in phrase.split("+") for word in words_in(part))


def _meanings() -> dict[tuple[str, ...], frozenset[str]]:
    found: dict[tuple[str, ...], set[str]] = {}
    for group, words in _GROUPS.items():
        for phrase in words.split():
            found.setdefault(_stems(phrase), set()).add(f"={group}")
    return {phrase: frozenset(groups) for phrase, groups in found.items()}


_MEANINGS = _meanings()
_LONGEST = max(map(len, _MEANINGS))


def meanings_of(words: list[str]) -> list[tuple[frozenset[str], int, int]]:
    """Return what each word or phrase means, with the place of its first word and of the next one.

    The meaning is the names of its groups, or its stem if no group has it. The longest phrase wins.
    """
    stems = [stem(word) for word in words]
    found: list[tuple[frozenset[str], int, int]] = []
    start = 0
    while start < len(stems):
        for length in range(min(_LONGEST, len(stems) - start), 0, -1):
            groups = _MEANINGS.get(tuple(stems[start : start + length]))
            if groups is not None:
                break
        else:
            groups, length = frozenset({stems[start]}), 1
        found.append((groups, start, start + length))
        start += length
    return found
