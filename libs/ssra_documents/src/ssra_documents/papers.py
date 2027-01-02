"""What the rows of one file hold: kinds of values, its name at the top, and what to warn about."""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from copy import copy
from functools import cached_property

from ssra_documents.asking import Ask, PaperName, phrases, runs_of, word_set
from ssra_documents.fields import FieldName
from ssra_documents.numbers import LOOKALIKES, lookalike_words, numbers_in, western_digits
from ssra_documents.text import DocumentText, PrintedRow
from ssra_documents.words import meanings_of, stem, words_in

_LONG_NUMBER_RE = re.compile(r"\d(?:[ \-]?\d){5,}")
_MAYBE_PHONE_RE = re.compile(r"(?<![\w.,/\-])(?:\+|00)?\d(?:[ ()\-]{0,2}\d){6,14}(?!\w)")
_TIMES = word_set(
    "jan january feb february mar march apr april may jun june jul july aug august sep sept september "
    "oct october nov november dec december day days week weeks month months year years today tomorrow "
    "يناير فبراير مارس أبريل مايو يونيو يوليو أغسطس سبتمبر أكتوبر نوفمبر ديسمبر يوم أيام أسبوع أسابيع "
    "شهر أشهر سنة سنوات اليوم غدا yom ayam usbu shahar sana bukra nahar"
)

# What a paper calls itself, the more exact names first. The words are compared by their stems.
_PAPER_NAMES: tuple[tuple[PaperName, frozenset[str]], ...] = tuple(
    (name, frozenset(" ".join(stem(w) for w in phrase.split()) for phrase in phrases(known)))
    for name, known in (
        (
            PaperName.PAYSLIP,
            "payslip|pay slip|salary slip|قسيمة راتب|كشف راتب|كشف مرتب|kashf mahiya",
        ),
        (
            PaperName.PAYMENT_SLIP,
            "payment slip|deposit slip|pay in slip|paying in slip|payment advice|قسيمة دفع|قسيمة إيداع|"
            "إذن دفع",
        ),
        (
            PaperName.ASSESSMENT_NOTICE,
            "notice of assessment|assessment notice|notice of tax assessment|إشعار تقدير|إشعار ربط|"
            "تقدير ضريبي|ربط ضريبي",
        ),
        (
            PaperName.CUSTOMS_DECLARATION,
            "customs declaration|import declaration|export declaration|single administrative document|"
            "بيان جمركي|إقرار جمركي|bayan ta gamarik|bayan ta gumruk",
        ),
        (PaperName.TAX_RETURN, "tax return|vat return|paye return|إقرار ضريبي"),
        (
            PaperName.BANK_STATEMENT,
            "bank statement|statement of account|account statement|كشف حساب|kashf hisab",
        ),
        (PaperName.CERTIFICATE, "certificate|شهادة|shahada"),
        (PaperName.CONTRACT, "contract|agreement|عقد|اتفاقية|agid"),
        (PaperName.INVOICE, "invoice|فاتورة|fatura"),
        (PaperName.RECEIPT, "receipt|إيصال|سند قبض|wasil|isal"),
        (PaperName.LETTER, "letter|خطاب|رسالة|risala|jawab"),
    )
)
_LETTERS_BEGIN = word_set("dear subject re السيد السادة السيدة الموضوع")
# A sentence that speaks of a receipt is no receipt, and neither is "this is not a receipt".
_SENTENCES = word_set("we you your our i is are has have had will was were not never this ليس لا")
_LONGEST_NAME = 10

_PAY = word_set(
    "pay settle give bring hand remit ادفع ادفعوا دفع الدفع سلم سلموا تسليم dafa adfa adfau jib jibu wadi"
)
_SEND = word_set(
    "send transfer deposit أرسل أرسلوا إرسال حول حولوا تحويل التحويل rasul rasulu arsil hawil hawilu"
)
_NOT = word_set("not never nobody cannot without لا لن ليس بدون ma mafi")
_HAND_OVER = word_set("give bring hand سلم سلموا تسليم jib jibu wadi")
_OFFICERS = word_set("inspector officer agent collector المفتش للمفتش الضابط للضابط mufatish zabit")
_PERSONS = _OFFICERS | word_set("my personal mr mrs ms شخصي الشخصي shakhsi")
_CASH = {"=cash", "=mobile money"}
_CASH_ONLY = phrases("cash only|only cash|only in cash|نقدا فقط|كاش فقط|cash bas|kash bas")
_SENTENCE_END_RE = re.compile(r"[.!?؟;؛]")
_MOST_ROWS_BEFORE = 2


# A mobile number as people here write it, or one with the code of South Sudan or a neighbour.
_PHONE_RE = re.compile(
    r"\+\d{9,14}|0[79]\d{8}|(?:00)?(?:211|236|243|249|251|254|256)\d{9}", re.ASCII
)


def _phones_in(text: str) -> list[str]:
    """Return the numbers that may be a phone, also if a digit was read as a letter."""
    western = western_digits(text)
    found: list[str] = []
    for match in _MAYBE_PHONE_RE.finditer(western.translate(LOOKALIKES)):
        number = re.sub(r"\D", "", match.group())
        if sum(letter.isdecimal() for letter in western[slice(*match.span())]) >= 6:
            found.append(("+" if match.group()[0] == "+" else "") + number)
    return found


class Row:
    """A printed row with what the rules see in it."""

    def __init__(self, file: int, place: int, printed: PrintedRow) -> None:
        self.file = file
        self.place = place
        self.printed = printed
        self.words = words_in(printed.text)
        self.meanings: frozenset[str] = frozenset[str]().union(
            *(meanings for meanings, _, _ in meanings_of(self.words))
        )
        self.label: frozenset[str] = frozenset()
        """What the names of the columns mean, or the label that stands alone in the row above."""

    @property
    def page(self) -> int:
        return self.printed.page

    @cached_property
    def names(self) -> frozenset[FieldName]:
        return frozenset(value.name for value in self.printed.values)

    def _has_long_number(self, digits: int = 6) -> bool:
        longs = _LONG_NUMBER_RE.findall(western_digits(self.printed.text))
        return any(len(re.sub(r"\D", "", long)) >= digits for long in longs)

    @cached_property
    def has_digit(self) -> bool:
        return bool(numbers_in(self.printed.text) or lookalike_words(self.printed.text))

    @cached_property
    def has_account(self) -> bool:
        """Whether money may go where the row says: also "Bank details: 0112233445566"."""
        if FieldName.ACCOUNT_NUMBER in self.names:
            return True
        label = self.meanings | self.label
        if "=account" in label and self._has_long_number():
            return True
        # "Phone" in the row above, or over one column, says nothing against a bank or "send it to".
        names_a_place_for_money = "=bank" in label or not _SEND.isdisjoint(self.words)
        if "=phone" in self.meanings or ("=phone" in self.label and not names_a_place_for_money):
            return False
        return ("=bank" in label and self._has_long_number(8)) or (
            not _SEND.isdisjoint(self.words)
            and self._has_long_number(10)
            and not any(map(_PHONE_RE.fullmatch, _phones_in(self.printed.text)))
        )

    @cached_property
    def has_phone(self) -> bool:
        is_labelled = "=phone" in self.meanings | self.label
        return any(
            _PHONE_RE.fullmatch(number) or (is_labelled and len(number) <= 15)
            for number in _phones_in(self.printed.text)
        ) and not (self.has_account and not is_labelled)

    @cached_property
    def has_unnamed_number(self) -> bool:
        """Whether it has a number as long as that of an account, and no word that says what it is."""
        is_named = self.names - {FieldName.AMOUNT, FieldName.DATE} or self.meanings & {
            "=tin",
            "=reference",
            "=number",
            "=phone",
        }
        return not is_named and not self.has_phone and self._has_long_number(10)

    @cached_property
    def _amounts(self) -> float:
        """Say how surely the row has an amount: 1 with a currency or as money is written."""
        if FieldName.AMOUNT in self.names:
            return 1
        text = western_digits(self.printed.text)
        for value in self.printed.values:
            text = text.replace(western_digits(value.value), " ", 1)
        if self.has_phone or self.has_account:
            return 0
        numbers = [*numbers_in(text), *(likely for _, likely in lookalike_words(text))]
        if any(
            "," in number
            or "." in number
            or (len(number) >= 3 and number[0] != "0" and not re.fullmatch("(?:19|20)..", number))
            for number in numbers
        ):
            return 1
        return 0.6 if numbers else 0

    def fits_any(self, asks: Iterable[Ask]) -> float:
        return max((self.fits(ask) for ask in asks), default=0)

    def fits(self, ask: Ask) -> float:
        """Say how well the row can answer a question for this kind of value, from 0 to 1."""
        match ask:
            case Ask.AMOUNT:
                return self._amounts
            case Ask.COUNT:
                return 1 if self.has_digit else 0
            case Ask.DATE:
                if FieldName.DATE in self.names:
                    return 1
                return 0.8 if self.has_digit and not _TIMES.isdisjoint(self.words) else 0
            case Ask.RATE:
                if FieldName.RATE in self.names or "%" in self.printed.text:
                    return 1
                return 0.8 if self.has_digit and "=rate" in self.meanings else 0
            case Ask.TIN:
                known = "=tin" in self.meanings and self._has_long_number()
                return 1 if FieldName.TIN in self.names or known else 0
            case Ask.ACCOUNT:
                return 1 if self.has_account else 0
            case Ask.PHONE:
                return 1 if self.has_phone else 0
            case Ask.REFERENCE:
                if FieldName.DOCUMENT_REFERENCE in self.names:
                    return 1
                is_numbered = bool(self.meanings & {"=number", "=reference"}) and self.has_digit
                return 1 if is_numbered and not (self.has_phone or self.has_account) else 0
            case Ask.PAYMENT | Ask.ACTION | Ask.ISSUER:
                return 0


class Paper:
    """One attached file."""

    def __init__(self, file: int, text: DocumentText) -> None:
        self.file = file
        self._every = [Row(file, place, row) for place, row in enumerate(text.rows)]
        self.rows = self._every
        """The rows that may answer. `on_page` leaves only those of one page."""
        for row in self._every:
            if (header := self.header_of(row)) is not None:
                row.label = header.meanings
            elif is_label_of(row, after := self.after(row)) and after is not None:
                after.label = row.meanings

    def on_page(self, page: int) -> Paper:
        """Return the same paper, where only the rows of one page may answer."""
        same = copy(self)
        same.rows = [row for row in self._every if row.page == page]
        return same

    def after(self, row: Row) -> Row | None:
        """Return the next row of the same page."""
        later = self._every[row.place + 1 : row.place + 2]
        return later[0] if later and later[0].page == row.page else None

    def header_of(self, row: Row) -> Row | None:
        """Return the row with the names of the columns, for a row of a table with several cells."""
        return None if row.printed.header is None else self._every[row.printed.header]

    @property
    def name(self) -> tuple[PaperName, Row] | None:
        """Return what the paper calls itself, and the row that says so."""
        return None if self._called is None else self._called[1:]

    @property
    def title(self) -> Row | None:
        return self._called[2] if self._called is not None and self._called[0] == 0 else None

    @cached_property
    def _called(self) -> tuple[int, PaperName, Row] | None:
        """Look for the name of a paper where a name stands: in a heading or at the top."""
        best: tuple[int, PaperName, Row] | None = None
        for row in self._every:
            if not row.printed.may_name_paper or not row.words:
                continue
            found = _name_in(row)
            if found is not None and (best is None or found[0] < best[0]):
                best = (*found, row)
        return best

    @cached_property
    def rows_that_ask_for_cash(self) -> list[Row]:
        """The rows that ask for cash, for mobile money or for a transfer to a person."""
        return list(dict.fromkeys(self._asking_rows()))

    def _asking_rows(self) -> Iterator[Row]:
        begun: list[tuple[Row, list[str]]] = []
        for row in self._every:
            if begun and begun[-1][0].page != row.page:
                begun = []
            # A sentence may go on in the next row. In the one after it only if the rows look like one
            # text, or a page without a full stop would be one sentence.
            begun = begun[-_MOST_ROWS_BEFORE:] if _goes_on(row) else begun[-1:]
            *ended, rest = _SENTENCE_END_RE.split(row.printed.text)
            for k, sentence in enumerate([*ended, rest]):
                before = begun if k == 0 else []
                here = [*(word for _, words in before for word in words), *words_in(sentence)]
                rows = [*(earlier for earlier, _ in before), row]
                if _asks_for_cash(here, rows):
                    yield from rows
            # No sentence goes on over a row such as "Receipt No: 77".
            is_over = ended or ":" in row.printed.text
            begun = [*([] if is_over else begun), (row, words_in(rest))]


def _goes_on(row: Row) -> bool:
    """Tell whether a row looks like the middle of a sentence: no capital at its start, and no label."""
    first = next((letter for letter in row.printed.text if letter.isalpha()), "")
    return bool(first) and not first.isupper() and ":" not in row.printed.text


def is_label_of(row: Row, after: Row | None) -> bool:
    """Tell whether a row only names what stands in the short row below it."""
    return not row.has_digit and after is not None and len(after.words) <= 4


def _name_in(row: Row) -> tuple[int, PaperName] | None:
    """Return the name of a paper in a row, with 0 for a title, 1 for a label and 2 for a letter."""
    if row.words[0] in _LETTERS_BEGIN:
        return 2, PaperName.LETTER
    if len(row.words) > _LONGEST_NAME or not _SENTENCES.isdisjoint(row.words):
        return None
    runs = runs_of([stem(word) for word in row.words])
    for name, known in _PAPER_NAMES:
        if not known.isdisjoint(runs):
            is_label = "=number" in row.meanings or ":" in row.printed.text
            return (2 if name is PaperName.LETTER else 1 if is_label else 0), name
    return None


def _asks_for_cash(words: list[str], rows: Iterable[Row]) -> bool:
    """Tell whether one sentence asks for cash, for mobile money or for a transfer to a person.

    "Payment method: cash" does not ask, and "never pay cash" warns of it.
    """
    meant = meanings_of(words)
    asking = [i for i, word in enumerate(words) if word in _PAY | _SEND]
    cash = [start for meanings, start, _ in meant if meanings & _CASH]
    if cash and not _CASH_ONLY.isdisjoint(runs_of(words)):
        return True
    if not asking:
        return False
    if not cash:
        speaks_of_money = any("=amount" in meanings for meanings, _, _ in meant) or any(
            FieldName.AMOUNT in row.names for row in rows
        )
        is_sent_to_a_person = not _SEND.isdisjoint(words) and (
            not _PERSONS.isdisjoint(words) or any(row.has_phone for row in rows)
        )
        # "Give the officer SSP 500", and not "the officer will give you a receipt".
        handing = [i for i in asking if words[i] in _HAND_OVER]
        officers = [i for i, word in enumerate(words) if word in _OFFICERS]
        is_handed_over = bool(handing and officers) and handing[0] < officers[-1]
        if not (speaks_of_money and (is_sent_to_a_person or is_handed_over)):
            return False
    return any(
        _NOT.isdisjoint(words[max(0, place - 4) : place]) for place in (cash or asking)
    ) and any(_NOT.isdisjoint(words[max(0, place - 3) : place]) for place in asking)
