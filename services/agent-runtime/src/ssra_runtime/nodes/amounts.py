"""Read the money amounts a person stated, or report that they cannot be read exactly.

A calculator may only run on a figure the person gave. So this parser never guesses: a number it
cannot read exactly (a minus sign, a spelled-out number, broken digit groups, arithmetic) sets
`unreadable`, and the caller asks again instead of computing.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Literal

type Currency = Literal["SSP", "USD", "OTHER"]
type Period = Literal["MONTH", "OTHER"]
type HsCodeReading = Literal["AMOUNT", "CODE", "UNCLEAR"]

MASK_CHAR = "•"
_MAX_DIGITS = 15
# A longer text, or one with more numbers, is not a request to calculate one figure.
_MAX_TEXT_CHARS = 8192
_MAX_NUMBERS = 40
# How far around a number its currency, label, sign and period are looked for.
_CONTEXT_CHARS = 64

_ARABIC_DIACRITICS_RE = re.compile(r"[\u064b-\u0652\u0640]")
_FOLD = str.maketrans(
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٬٫أإآةى−‑",
    "01234567890123456789,.اااهي--",
)

_SCALES: dict[str, int] = {
    **dict.fromkeys(("k", "thousand", "thousands", "الف", "الاف"), 1_000),
    **dict.fromkeys(("m", "mn", "mln", "million", "millions", "مليون", "ملايين"), 1_000_000),
    **dict.fromkeys(("bn", "billion", "billions", "مليار", "مليارات"), 1_000_000_000),
}
_ONE_LETTER_SCALES = frozenset({"k", "m"})
_CURRENCIES: tuple[tuple[Currency, str], ...] = (
    (
        "OTHER",
        r"pounds?\s+sterling|sterling|(?:british|egyptian|(?<!south )sudanese)\s+pounds?"
        r"|(?:canadian|australian)\s+dollars?|eur|euros?|gbp|kes|kshs?|ugx|ushs?|shs|shillings?"
        r"|tzs|etb|birr|sdg|egp|aed|dirhams?|riyals?|cny|yuan|rmb|rupees?|naira|£|€|¥"
        r"|جنيه\w*\s+(?:ال)?(?:استرليني|مصري|سوداني)|يورو|شلن|ريال|درهم",
    ),
    ("SSP", r"ssp|ss£|south\s+sudan(?:ese)?\s+pounds?|pounds?|جنيه\w*(?:\s+جنوب\s+سوداني)?"),
    ("USD", r"usd|us\s?\$|\$|(?:us|u\.s\.|american)\s+dollars?|dollars?|دولار\w*"),
)
_CURRENCY_RE = "|".join(f"(?P<{name}>{pattern})" for name, pattern in _CURRENCIES)
_CURRENCY_AFTER_RE = re.compile(rf"[\s)]*(?:/[=-])?[\s(]*(?:in\s+)?(?:{_CURRENCY_RE})(?![^\W\d_])")
_CURRENCY_BEFORE_RE = re.compile(rf"(?<![^\W\d_])(?:{_CURRENCY_RE})[\s):=]*$")
_HS_CODE_RE = re.compile(r"\b\d{4}\.\d{2}\b")
# In "5000 USD 8703.23" the currency belongs to the number before it.
_OWN_LABEL_BEFORE_RE = re.compile(
    rf"(?<!\d)(?<!\d )(?<![^\W\d_])(?:{_CURRENCY_RE})[\s):=]*$|\bcif(?: value)?(?: is| of)?[\s:=]*$"
)
_CIF_BEFORE_RE = re.compile(r"\bcif\b[^\d.;?!]{0,24}$")
_CIF_AFTER_RE = re.compile(r"\s*(?:\(\s*)?cif\b")

# A number is either 3-digit groups split by single spaces, or one unbroken run of digits and
# the punctuation people join digits with.
_NUMBER_RE = re.compile(
    r"\d{1,3}(?: \d{3})+(?:\.\d+)?(?![\d,'’/:]|\.\d| \d)"
    # ".5 million" starts with its decimal point. In "SSP.500" and "sec.5" the point is punctuation.
    r"|(?:(?<![\w.)])\.(?=\d))?\d(?:[\d.,'’_،⁄/:+–—-]*\d)?"
)
_EXACT_RE = re.compile(
    r"(?:(?:0|[1-9]\d*)|[1-9]\d{0,2}(?:,\d{3})+|[1-9]\d{0,2}(?: \d{3})+)(?:\.\d+)?"
)
_DATE_OR_TIME_RE = re.compile(
    r"(?:19|20)\d{2}[-–/](?:(?:19|20)\d{2}|\d{1,2}(?:[-–/]\d{1,2})?)"
    r"|\d{1,2}[./-]\d{1,2}[./-](?:\d{2}|\d{4})|\d{1,2}:\d{2}(?::\d{2})?"
)
_NUMBER_NEXT_RE = re.compile(r"[\s:=]*\d")
_EXPONENT_RE = re.compile(r"e[+-]?\d")
_YEAR_RE = re.compile(r"(?:19|20)\d{2}")
_REFERENCE_BEFORE_RE = re.compile(
    r"[^\W_]-$|\b(?:circular|section|sec|article|act|no|number|order|regulation|chapter|part|form|slot|ref"
    r"|reference|id|tin|code|hs|step|module|page|case|account|acct|phone|tel|otp|pin|invoice"
    r"|receipt|plate|رقم|تعميم|الماده)\W{0,3}$"
)
_PERCENT_AFTER_RE = re.compile(r"\s*(?:%|٪|percent\b|per\s+cent\b|(?:في|ب)\s*ال(?:مائه|مئه|ميه))")
_ORDINAL_AFTER_RE = re.compile(r"(?:st|nd|rd|th)\b")
_ARITHMETIC_AFTER_RE = re.compile(r"\s*[x×*÷]\s*\d|\s+times\s+\d")
_ARITHMETIC_BEFORE_RE = re.compile(r"\d\s*[x×*÷]\s*$|\btimes\s+$")
_MINUS_BEFORE_RE = re.compile(r"[-–—]\s*$|\b(?:minus|negative|سالب|ناقص)\s+$")
_SCALE_AFTER_RE = re.compile(
    rf"(?P<gap>\s?)(?P<scale>{'|'.join(sorted(_SCALES, key=len, reverse=True))})(?=ssp|usd|\b)"
)
_PLUS_A_FRACTION_RE = re.compile(
    r"\s*(?:and\s+)?(?:an?\s+)?(?:half|quarter)\b|\s*و\s*(?:نصف|نص|ربع)\b"
)

_SPELLED_DIGIT = (
    r"one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen|fifteen"
    r"|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety"
    r"|واحد|اثن(?:ين|ان)|ثلاث(?:ه|ون|ين)?|اربع(?:ه|ون|ين)?|خمس(?:ه|ون|ين)?|ست(?:ه|ون|ين)?"
    r"|سبع(?:ه|ون|ين)?|ثمان(?:ي|يه|ون|ين)?|تسع(?:ه|ون|ين)?|عشر(?:ه|ون|ين)?"
)
_SPELLED_NUMBER_RE = re.compile(
    r"\b(?:hundred|thousand|million|billion|trillion|lakh|crore)s?\b(?!\s+of\b|\s+per\s?cent)"
    r"|\b(?:alf|alaf|miya|mitein|mil[iy]*on)\b"
    r"|\bو?(?:الف(?:ين|ان)?|الاف|مليون(?:ين|ان)?|ملايين|مليار(?:ين|ات)?|\w*(?:مائه|مئه)"
    r"|مئت(?:ين|ان)|مائت(?:ين|ان)|ميه|ميتين)\b"
    rf"|\b(?:{_SPELLED_DIGIT})\s+(?:ssp|usd|pounds?|dollars?|جنيه\w*|دولار\w*)"
)

_COUNT_WORD = r"\d{1,3}|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|several|few|couple\s+of|half\s+an?"
_UNIT_OF_TIME = r"(?:year|yr|annum|quarter|week|fortnight|day|hour)"
_OTHER_PERIOD_RE = re.compile(
    rf"\b(?:yearly|annual(?:ly)?|quarterly|weekly|fortnightly|daily|hourly|bi-?weekly|bi-?monthly)\b"
    rf"|(?:\b(?:per|an?|each|every)\s+|/\s*){_UNIT_OF_TIME}\b"
    r"|\b(?:whole|full|entire|for\s+the)\s+(?:year|quarter)\b(?!\s*\d)"
    rf"|(?<!\d)(?!1\s*-?\s*month\b)(?:\b(?:{_COUNT_WORD}))\s*-?\s*(?:months?|years?|quarters?|weeks?)\b"
    r"|\b(?:worked|for|over)\s+\d+\s+days\b"
    r"|سنوي\w*|اسبوعي\w*|يوميا|(?:في|كل)\s+(?:السنه|سنه)(?!\s+الماليه)|بالسنه|شهرين|سنتين"
    r"|(?<!\d)(?!1\s)\d+\s*(?:اشهر|شهور|شهرا?|سنوات)\b"
    r"|(?:ثلاثه|اربعه|خمسه|سته|سبعه|ثمانيه|تسعه|عشره|عده)\s+(?:اشهر|شهور)"
    r"|\bsanawi\w*|\b(?:fi|ta|kull?u?)\s+sana\b(?!\s*\d)|\b(?!1\s)\d+\s+sh[ao]h(?:a|u)r\b"
)
_MONTHLY_RE = re.compile(
    r"\bmonth(?:ly)?\b|شهريا?\b|شهريه\b|(?:في|كل)\s+(?:ال)?شهر\b|بالشهر|\bshahri\w*|\b(?:fi|ta|kull?u?)\s+shahar\b"
)
_PAY_WORDS = (
    r"(?:gross|net|basic|salar(?:y|ies)|pay|wages?|incomes?|earnings?|of|is|was|for|at|me|my|a|the)"
)
_MONTHLY_BEFORE_RE = re.compile(rf"\bmonth(?:ly)?(?:\s+{_PAY_WORDS})*[\s:=]*$")
_MONTHLY_AFTER_RE = re.compile(
    rf"^\W{{0,3}}(?:{_PAY_WORDS}\s+)*(?:(?:per|a|each|every)\s+month\b|/?\s*month(?:ly)?\b"
    r"|شهريا?\b|في\s+الشهر|كل\s+شهر|بالشهر)"
)
_OTHER_PERIOD_AFTER_RE = re.compile(
    rf"^\W{{0,3}}(?:{_PAY_WORDS}\s+)*(?:{_OTHER_PERIOD_RE.pattern})"
)


@dataclass(frozen=True)
class StatedAmount:
    """One amount as the person stated it. `None` means they did not say."""

    value: str
    currency: Currency | None
    period: Period | None
    is_cif: bool
    start: int


@dataclass(frozen=True)
class AmountReading:
    """Every distinct amount in text order, plus whether some number could not be read exactly."""

    amounts: tuple[StatedAmount, ...] = ()
    unreadable: bool = False

    @property
    def mentions_money(self) -> bool:
        return bool(self.amounts) or self.unreadable


def fold_amount_text(text: str) -> str:
    """Lower-case text with Arabic digits, separators, letters and spacing in one form."""
    folded = _ARABIC_DIACRITICS_RE.sub("", unicodedata.normalize("NFKC", text)).translate(_FOLD)
    return " ".join(folded.lower().split())


def _currency_in(match: re.Match[str] | None) -> Currency | None:
    if match is None:
        return None
    return next((name for name, _ in _CURRENCIES if match.group(name)), None)


def _to_decimal_string(token: str, scale: int) -> str | None:
    """Return the exact value of a well-formed number, or None when it cannot be read exactly."""
    token = f"0{token}" if token.startswith(".") else token
    if _EXACT_RE.fullmatch(token) is None or sum(map(str.isdigit, token)) > _MAX_DIGITS:
        return None
    fraction = token.partition(".")[2]
    # "250.000" is 250 to some writers and 250000 to others. Money has at most two decimals.
    if scale == 1 and len(fraction) > 2:
        return None
    value = Decimal(token.replace(",", "").replace(" ", "")) * scale
    if value != value.quantize(Decimal("0.01")):
        return None
    plain = format(value, "f")
    return plain.rstrip("0").rstrip(".") if "." in plain else plain


def _period_of(before: str, after: str, *, elsewhere: Period | None) -> Period | None:
    """Prefer the period written next to the amount over one mentioned elsewhere in the text."""
    if _OTHER_PERIOD_AFTER_RE.search(after):
        return "OTHER"
    if _MONTHLY_AFTER_RE.search(after) or _MONTHLY_BEFORE_RE.search(before):
        return "MONTH"
    return elsewhere


def _merge_repeats(amounts: list[StatedAmount]) -> tuple[StatedAmount, ...]:
    """Join repeats of one figure, so '300,000 SSP ... 300000' is one amount and not a conflict.

    "500,000 a month, sorry, 500,000 a year" stays two amounts, because only the person knows which.
    """
    merged: list[StatedAmount] = []
    for amount in amounts:
        for i, seen in enumerate(merged):
            if (
                seen.value == amount.value
                and (seen.currency == amount.currency or None in (seen.currency, amount.currency))
                and (seen.period == amount.period or None in (seen.period, amount.period))
            ):
                merged[i] = replace(
                    seen,
                    currency=seen.currency or amount.currency,
                    period=seen.period or amount.period,
                    is_cif=seen.is_cif or amount.is_cif,
                )
                break
        else:
            merged.append(amount)
    return tuple(merged)


@dataclass(frozen=True)
class _Number:
    """A number token with the scale word and currency written around it."""

    token: str
    start: int
    end: int
    scale_match: re.Match[str] | None
    currency: Currency | None
    currency_conflict: bool
    # Where the figure starts and stops once its currency and scale words are included.
    span: tuple[int, int]

    @property
    def scale(self) -> int:
        return _SCALES[self.scale_match.group("scale")] if self.scale_match else 1


def _read_number(text: str, match: re.Match[str], currency_free_from: int) -> _Number:
    """Attach the scale word and currency to a number. A currency word belongs to one number only."""
    start, end = match.span()
    token = match.group(0)
    scale_match = _SCALE_AFTER_RE.match(text, end)
    span_start, span_end = start, scale_match.end() if scale_match else end

    window_start = max(currency_free_from, start - _CONTEXT_CHARS)
    prefix_match = _CURRENCY_BEFORE_RE.search(text[window_start:start])
    suffix_match = _CURRENCY_AFTER_RE.match(text, span_end)
    is_plain_year = scale_match is None and _YEAR_RE.fullmatch(token) is not None
    if (
        suffix_match is not None
        and (prefix_match is not None or is_plain_year)
        and _NUMBER_NEXT_RE.match(text, suffix_match.end())
    ):
        suffix_match = None  # "SSP 300,000 USD 10,000": the second word labels the second number.

    prefix, suffix = _currency_in(prefix_match), _currency_in(suffix_match)
    if prefix_match is not None:
        span_start = window_start + prefix_match.start()
    if suffix_match is not None:
        span_end = suffix_match.end()
    return _Number(
        token=token,
        start=start,
        end=end,
        scale_match=scale_match,
        currency=prefix or suffix,
        currency_conflict=None not in (prefix, suffix) and prefix != suffix,
        span=(span_start, span_end),
    )


def _is_not_money(number: _Number, before: str, after: str, *, answers_request: bool) -> bool:
    """Tell years, dates, reference numbers and small counts from an amount with no currency.

    In a bare reply to our own request for an amount, "500" and "2000" are amounts.
    """
    digits = sum(ch.isdigit() for ch in number.token)
    well_formed = _to_decimal_string(number.token, 1) is not None
    whole_digits = sum(ch.isdigit() for ch in number.token.partition(".")[0])
    return (
        before[-1:].isalpha()
        or before[-1:] == "_"
        or (before[-1:] == "+" and digits >= 9)
        or _REFERENCE_BEFORE_RE.search(before) is not None
        or _DATE_OR_TIME_RE.fullmatch(number.token) is not None
        or (
            not answers_request
            and (
                _YEAR_RE.fullmatch(number.token) is not None
                or (whole_digits < 4 if well_formed else digits < 5)
            )
        )
    ) and not (_ARITHMETIC_AFTER_RE.match(after) or _EXPONENT_RE.match(after))


def _is_ambiguous(number: _Number, text: str, before: str, after: str) -> bool:
    """Tell whether the words or signs around a number change its value in a way not read here."""
    span_start, span_end = number.span
    scale = number.scale_match
    return (
        number.currency_conflict
        or _MINUS_BEFORE_RE.search(before) is not None
        or _MINUS_BEFORE_RE.search(text[max(0, span_start - _CONTEXT_CHARS) : span_start])
        is not None
        or _ARITHMETIC_BEFORE_RE.search(before) is not None
        or _ARITHMETIC_AFTER_RE.match(after) is not None
        or _ARITHMETIC_AFTER_RE.match(text, span_end) is not None
        or (scale is None and number.currency is None and after[:1].isalpha())
        or (scale is not None and _PLUS_A_FRACTION_RE.match(text, scale.end()) is not None)
        # "5 m" without a currency may be five metres or five months.
        or (
            scale is not None
            and number.currency is None
            and scale.group("scale") in _ONE_LETTER_SCALES
            and scale.group("gap") != ""
        )
    )


def find_hs_codes(folded_text: str) -> list[re.Match[str]]:
    """Find figures written like a tariff code, such as 8703.23, that have no currency of their own."""
    return [
        match
        for match in _HS_CODE_RE.finditer(folded_text)
        if not _OWN_LABEL_BEFORE_RE.search(
            folded_text[max(0, match.start() - _CONTEXT_CHARS) : match.start()]
        )
        and (
            (currency := _CURRENCY_AFTER_RE.match(folded_text, match.end())) is None
            or _NUMBER_NEXT_RE.match(folded_text, currency.end()) is not None
        )
    ]


def read_amounts(
    raw_text: str, *, answers_request: bool = False, hs_codes: HsCodeReading = "AMOUNT"
) -> AmountReading:
    """Read every money amount stated in *raw_text*.

    Set *answers_request* when the text is only a figure that we asked for in the turn before.
    *hs_codes* says what a figure such as 8703.23 without a currency is: an amount, a tariff code,
    or either, so that we have to ask.
    """
    text = fold_amount_text(raw_text)
    if len(text) > _MAX_TEXT_CHARS or len(_NUMBER_RE.findall(text)) > _MAX_NUMBERS:
        return AmountReading(unreadable=True)
    codes = find_hs_codes(text) if hs_codes != "AMOUNT" else []
    for code in codes:
        text = f"{text[: code.start()]}{' ' * len(code[0])}{text[code.end() :]}"
    period_elsewhere: Period | None = None
    if _OTHER_PERIOD_RE.search(text):
        period_elsewhere = "OTHER"
    elif _MONTHLY_RE.search(text):
        period_elsewhere = "MONTH"

    amounts: list[StatedAmount] = []
    unreadable = bool(codes) and hs_codes == "UNCLEAR"
    unread_text = list(text)
    currency_free_from = 0
    for match in _NUMBER_RE.finditer(text):
        start, end = match.span()
        before = text[max(0, start - _CONTEXT_CHARS) : start]
        after = text[end : end + _CONTEXT_CHARS]
        if MASK_CHAR in before[-1:] + after[:1] or _ORDINAL_AFTER_RE.match(after):
            continue
        if percent := _PERCENT_AFTER_RE.match(after):
            unread_text[start : end + percent.end()] = " " * (end + percent.end() - start)
            continue

        number = _read_number(text, match, currency_free_from)
        span_end = number.span[1]
        is_cif = bool(_CIF_BEFORE_RE.search(before) or _CIF_AFTER_RE.match(text, span_end))
        is_labelled = number.currency is not None or is_cif or number.scale_match is not None
        if not is_labelled and _is_not_money(
            number, before, after, answers_request=answers_request
        ):
            continue

        currency_free_from = span_end
        unread_text[start:span_end] = " " * (span_end - start)
        value = _to_decimal_string(number.token, number.scale)
        if value is None or _is_ambiguous(number, text, before, after):
            unreadable = True
            continue
        amounts.append(
            StatedAmount(
                value=value,
                currency=number.currency,
                period=_period_of(
                    before, text[span_end : span_end + _CONTEXT_CHARS], elsewhere=period_elsewhere
                ),
                is_cif=is_cif,
                start=start,
            )
        )

    if _SPELLED_NUMBER_RE.search("".join(unread_text)):
        unreadable = True
    return AmountReading(amounts=_merge_repeats(amounts), unreadable=unreadable)
