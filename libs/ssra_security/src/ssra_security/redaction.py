"""Multilingual PII detection & masking for South Sudan TINs, +211 phones, Emails, Passports, and OTPs."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from ssra_security.names import mask_names

# Translate Eastern Arabic (U+0660..U+0669) and Extended Arabic-Indic (U+06F0..U+06F9) digits to ASCII 0-9
_ARABIC_INDIC_MAP = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

# Characters that nobody sees: controls that are no white space, soft hyphens, marks that change the
# writing direction, zero-width characters and invisible operators. The check for prompt injection
# has to drop all of them too, or a word could be split there and whole again after this.
_BIDI_AND_ZW_RE = re.compile(
    r"[\x00-\x08\x0e-\x1b\x7f-\x84\x86-\x9f\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e"
    r"\u2060-\u206f\ufeff\ufff9-\ufffb]"
)

# Official published SSRA helpdesk subscriber numbers (+211 918806493, +211 912388318, etc.)
_OFFICIAL_SSRA_HELPDESK_SUBSCRIBERS: frozenset[str] = frozenset(
    {
        "918806493",
        "912388318",
        "919382390",
        "917803637",
        "921058043",
    }
)
_OFFICIAL_HELPDESK_DIGITS: frozenset[str] = frozenset(
    prefix + subscriber
    for prefix in ("", "0", "211", "2110", "00211", "002110")
    for subscriber in _OFFICIAL_SSRA_HELPDESK_SUBSCRIBERS
)

# Every quantifier below that can overlap its neighbour has a fixed upper bound, so matching time
# stays linear in the length of the text.
_SEP = r"[ \t\u2010-\u2015-]"
_DOT_SEP = r"[ .\u2010-\u2015-]"
# Beside the word "TIN", the digit groups may stand on lines of their own.
_TIN_SEP = r"(?:\r\n|[ \t\r\n\u2010-\u2015-])"
_NO_WORD_BEFORE = r"(?<![0-9A-Za-z_])"
_NO_WORD_AFTER = r"(?![0-9A-Za-z_])"
# One dot can be a decimal point (211912.345678), so the digits after 211 or "0." need two dots. The
# last four never follow a space there: "10.211.95.100 2026" is an IP address and a year.
_DOTTED_PHONE = (
    rf"(?={_SEP}?\d{{0,3}}\.\d{{2,3}}\.){_DOT_SEP}?"
    rf"(?:9\d\d{_DOT_SEP}?\d{{3}}{_DOT_SEP}?\d{{3}}|9\d{_DOT_SEP}?\d{{3}}\.?\d{{4}}"
    rf"|9\d\d(?:{_DOT_SEP}?\d\d){{3}})"
)
_PHONE = rf"""
    (?:\+|{_NO_WORD_BEFORE}00)[ ]?211(?:[\s().\u2010-\u2015-]{{0,3}}0)?
    (?:[\s().\u2010-\u2015-]{{0,3}}\d){{9}}
  | {_NO_WORD_BEFORE}0(?:{_SEP}?
      (?:9\d\d{_DOT_SEP}?\d{{3}}{_DOT_SEP}?\d{{3}}|9\d{_DOT_SEP}?\d{{3}}{_DOT_SEP}?\d{{4}}|9\d\d(?:{_DOT_SEP}?\d\d){{3}})
      |{_DOTTED_PHONE}){_NO_WORD_AFTER}
"""
_PHONE_WITHOUT_PLUS = rf"""
    {_NO_WORD_BEFORE}211(?:{_SEP}?
      (?:9\d\d{_SEP}?\d{{3}}{_SEP}?\d{{3}}|9\d{_SEP}?\d{{3}}{_SEP}?\d{{4}})
      |{_DOTTED_PHONE}){_NO_WORD_AFTER}
"""
# Every phone number that `redact_pii` knows, for a check of text with ASCII digits.
PHONE_RE = re.compile(rf"{_PHONE}|{_PHONE_WITHOUT_PLUS}", flags=re.VERBOSE)
_FILLER = (
    r"[\s:=#_\"'()-]{0,8}(?:(?:is|was|no\.?|number|code|hu|bitai|رقم|هو|هي)[\s:=#\"'-]{1,8}){0,3}"
)
# As `_FILLER`, but any run of separators, because a code often stands lines below its label. The
# runs are possessive, so matching stays linear.
_OTP_FILLER = (
    r"[\s:=#_\"'()-]*+(?:(?:is|was|no\.?|number|code|hu|bitai|رقم|هو|هي)[\s:=#\"'-]++){0,3}"
)
_TIN_NAME = (
    r"(?:TIN|T\.\s?I\.\s?N\.?|tax(?:\s?payer)?(?:'?s)?(?:\s{1,3}identification)?\s{1,3}(?:id|number|no\.?)"
    r"|tax(?:\s?payer)?(?:'?s)?\s{1,3}identification"
    r"|(?:ال)?رقم(?:ي|ك|نا|ه|ها)?\s{1,3}(?:التعريف\s{1,3})?(?:ال)?ضريبي)"
)
_CURRENCY = (
    r"(?:SSP|USD|EUR|GBP|UGX|KES|ETB|SDG|US\$|[$£€]"
    r"|pounds?|dollars?|euros?|shillings?|birr|جنيه(?:ات|ا)?|دولار(?:ات|ا)?|يورو)"
)
# "100234000 SSP is my TIN"
_TIN_NAME_AFTER = (
    rf"(?:[ \t]{{0,3}}{_CURRENCY})?\s{{1,3}}(?:is|was)\s{{1,3}}(?:my|our|your|his|her|their|the)\s{{1,3}}"
    rf"(?:\w{{1,20}}\s{{1,3}})?{_TIN_NAME}(?![A-Za-z])"
)
_TIN_NAME_AFTER_RE = re.compile(_TIN_NAME_AFTER, flags=re.IGNORECASE)
_TIN_NAME_BEFORE_RE = re.compile(
    rf"(?<![A-Za-z0-9]){_TIN_NAME}[,،]?{_FILLER}\Z", flags=re.IGNORECASE
)
_MAX_TIN_LABEL_CHARS = 120

# One left-to-right scan over number-like text. The first alternative that fits decides what it is.
_NUMBER_RE = re.compile(
    rf"""
      (?P<uuid>(?<![0-9A-Fa-f])[0-9a-f]{{8}}(?:-[0-9a-f]{{4}}){{3}}-[0-9a-f]{{12}}(?![0-9a-f]))
    | (?P<phone>{_PHONE})
    | (?P<label>(?<![A-Za-z0-9]){_TIN_NAME}[,،]?{_FILLER})
      (?:\d{{9,12}}(?!\d)|\d{{3}}{_TIN_SEP}\d{{3}}{_TIN_SEP}?\d{{3,4}}(?!\d)|\d(?:{_DOT_SEP}?\d){{8,11}}(?!\d))
    | {_NO_WORD_BEFORE}\d{{3}}{_TIN_SEP}\d{{3}}{_TIN_SEP}?\d{{3,4}}(?={_TIN_NAME_AFTER})
    | (?P<phone_without_plus>{_PHONE_WITHOUT_PLUS})
    | {_NO_WORD_BEFORE}\d{{1,3}}(?:[ ]\d{{3}}){{2,4}}(?![ ]?\d){_NO_WORD_AFTER}
    | (?:(?<![A-Za-z0-9])(?P<office>(?:NRA|SSRA)[-_]?)|{_NO_WORD_BEFORE})
      (?:\d{{9,12}}|\d{{3}}{_SEP}\d{{3}}{_SEP}?\d{{3,4}}){_NO_WORD_AFTER}
    """,
    flags=re.IGNORECASE | re.VERBOSE,
)
_CURRENCY_BEFORE_RE = re.compile(
    rf"(?<![0-9A-Za-z])(?<!\d[ ]){_CURRENCY}[ \t:=(\"']{{0,4}}$", flags=re.IGNORECASE
)
_CURRENCY_AFTER_RE = re.compile(
    rf"(?:\.\d{{1,2}})?(?:/=)?[ \t(\"']{{0,3}}"
    rf"(?:(?:south[ ]sudan(?:ese)?|sudanese|us)[ ])?{_CURRENCY}(?![A-Za-z])",
    flags=re.IGNORECASE,
)
_NEXT_FIGURE_RE = re.compile(r"[ \t:=]{0,4}\d")
# Words that say the number right after them is an account, a document or a phone, not an amount.
_IDENTITY_BEFORE_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:account|acct?|a/c|iban|id|identity|passport|licen[cs]e|permit|registration|phone"
    r"|telephone|tel|cell|mobile|whatsapp|wallet|hisab|hawiya|jinsiya|talifun|telefon"
    r"|(?:رقم\s{1,3})?(?:ال|ب|ل)?(?:حساب|هاتف|موبايل|تلفون|جوال|محفظة|هوية|جنسية|جواز)(?:ي|تي|نا|ه)?(?:\s{1,3}(?:ال)?(?:بنكي|مصرفي))?"
    r"|(?:ال)?(?:هويتي|جنسيتي|محفظتي)"
    r"|رقم(?:(?:ي|نا)|\s{1,3}(?:ال)?(?:وطني|قومي|بنكي|مصرفي)))"
    rf"{_FILLER}(?:{_CURRENCY}[ \t:=(\"']{{0,4}})?$",
    flags=re.IGNORECASE,
)
# "100234000 SSP is my account number". The word "number" is needed, because "is my account balance"
# states an amount.
_IDENTITY_AFTER_RE = re.compile(
    rf"(?:[ \t]{{0,3}}{_CURRENCY})?\s{{1,3}}(?:"
    r"(?:is|was)\s{1,3}(?:my|our|your|his|her|their|the)\s{1,3}(?:\w{1,20}\s{1,3})?"
    # "is the total for account number 7" states an amount. "Is the on file account number" does not.
    r"(?:(?!(?:in|for|of|on|to|with|from)\s)\w{1,20}\s{1,3})?"
    r"(?:iban|(?:account|acct?|a/c|wallet|phone|mobile|id|identity|passport|permit|licen[cs]e|registration)"
    r"\s{1,3}(?:number|no))"
    rf"|(?:هو|هي)\s{{1,3}}(?:{_TIN_NAME}"
    r"|رقم\s{1,3}(?:ال)?(?:حساب|هاتف|موبايل|تلفون|جوال|محفظة|هوية|جنسية|جواز)(?:ي|تي|نا|ه)?))"
    r"(?!\w)",
    flags=re.IGNORECASE,
)
# "رقم الحساب بالجنيه ..." names a number a few words before its digits.
_ARABIC_NUMBER_BEFORE_RE = re.compile(r"رقم[^\d.؟?!\n]{0,40}$")
_IS_ACCOUNT_LABEL_RE = re.compile(
    r"(?:account|acct?|a/c|hisab|(?:ال|ب|ل)?حساب)", flags=re.IGNORECASE
)
_SAYS_NUMBER_RE = re.compile(r"number|\bno\b|رقم", flags=re.IGNORECASE)
_NEIGHBOUR_CHARS = 96

# 6-digit OTP codes next to the words that name them, on either side
_OTP_NAME = (
    r"(?:otp|pin|code|passcode|password"
    r"|(?:ال)?(?:رمز|كود)(?:\s{1,3}(?:ال)?(?:تحقق|تأكيد|تاكيد|سري|أمان|امان|دخول|مرور|تفعيل))?"
    r"|(?:ال)?رقم\s{1,3}(?:ال)?سري)"
)
_OTP_DIGITS_END = r"(?!\d)(?![ -]\d{3}(?!\d))"
_OTP_AFTER_NAME_RE = re.compile(
    rf"(?<![A-Za-z0-9])(?P<label>(?P<name>{_OTP_NAME}){_OTP_FILLER})(?:\d{{6}}(?!\d)|\d{{3}}[ -]\d{{3}}{_OTP_DIGITS_END})",
    flags=re.IGNORECASE,
)
_OTP_BEFORE_NAME_RE = re.compile(
    rf"{_NO_WORD_BEFORE}(?:\d{{6}}|(?<!\d[ -])\d{{3}}[ -]\d{{3}})(?P<rest>"
    rf"\s{{1,3}}(?:is|was|هو|هي)\s{{1,3}}(?:[\w'-]{{1,20}}\s{{1,3}}){{0,3}}?{_OTP_NAME}(?![0-9A-Za-z])"
    rf"|[\s(:-]{{1,3}}otp(?![0-9A-Za-z]))",
    flags=re.IGNORECASE,
)
# A "code" in the customs tariff is public reference data, not a secret
_TARIFF_WORD_RE = re.compile(
    r"(?<![A-Za-z])(?:h\.?s\.?|tariff|customs|commodity|harmoni[sz]ed)(?![A-Za-z])",
    flags=re.IGNORECASE,
)
_TARIFF_BEFORE_CODE_RE = re.compile(
    rf"{_TARIFF_WORD_RE.pattern}[\s()/-]{{0,3}}$", flags=re.IGNORECASE
)

# Personal email addresses (excluding official published support@nra.gov.ss)
_EMAIL_RE = re.compile(r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

# South Sudan Passport number (R or P followed by 7-8 digits)
_PASSPORT_SS_RE = re.compile(r"\b[RP]\d{7,8}\b", flags=re.IGNORECASE)

# OAuth Bearer tokens, raw JWTs, and API secret keys (MCP01:2025 & OWASP ASVS 5.0 V16.2.5)
_SECRET_TOKEN_RE = re.compile(
    r"(?:\bBearer\s+[A-Za-z0-9._~+/=-]{12,}\b|"
    r"\b(?:sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,})\b)"
)
# The lookbehind and the possessive prefix give one attempt per run of token characters
_JWT_RE = re.compile(
    r"(?<![A-Za-z0-9_-])((?:(?!\beyJ)[A-Za-z0-9_-])*+)"
    r"eyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"
)


@dataclass(frozen=True)
class RedactionResult:
    redacted_text: str
    pii_tags: list[str]


def mask_tin(raw_tin: str) -> str:
    """Mask a TIN to last 4 digits (e.g. '••••1234') per Section 12.3, normalizing Arabic-Indic digits."""
    normalised = raw_tin.translate(_ARABIC_INDIC_MAP)
    digits = "".join(ch for ch in normalised if ch.isdigit())
    if len(digits) < 4:
        return "••••"
    return f"••••{digits[-4:]}"


def is_official_helpdesk(number: str) -> bool:
    """Tell a published SSRA helpdesk number, in any grouping of its digits, from a personal one."""
    digits = "".join(str(unicodedata.decimal(ch)) for ch in number if ch.isdecimal())
    return digits in _OFFICIAL_HELPDESK_DIGITS


def is_named_as_tin(text: str, start: int, end: int) -> bool:
    """Tell whether the words around the number at *start* to *end* call it a TIN."""
    # A label and its filler are short, so the text just before the number is enough.
    before = text[max(0, start - _MAX_TIN_LABEL_CHARS) : start]
    return bool(_TIN_NAME_BEFORE_RE.search(before) or _TIN_NAME_AFTER_RE.match(text, end))


_THOUSANDS_RE = re.compile(r"\d{1,3}(?: \d{3})+")


def _is_spaced_thousands(number: str) -> bool:
    """Tell a figure written as `1 250 000` from a TIN written as `100 234 567`."""
    head, *groups = number.split(" ")
    return (
        len(groups) >= 2
        and head.isdigit()
        and all(len(group) == 3 and group.isdigit() for group in groups)
        and (groups[-1] == "000" or len(head) < 3)
    )


def _is_money(text: str, start: int, end: int) -> bool:
    """Tell an amount from a TIN, account or phone number of the same length.

    No list of labels covers every way to introduce an account number, so a number written in one
    piece is an amount only when it is round, or has cents, and stands beside a currency. Digits
    grouped in any other way than thousands, such as 123 456 0000, are never an amount.
    """
    if _IDENTITY_AFTER_RE.match(text, end):
        return False
    number = text[start:end].replace("\t", " ")
    if not (number.isdigit() or _THOUSANDS_RE.fullmatch(number)):
        return False
    before = text[max(0, start - _NEIGHBOUR_CHARS) : start]
    label = _IDENTITY_BEFORE_RE.search(before)
    after = _CURRENCY_AFTER_RE.match(text, end)
    is_beside_currency = after is not None or _CURRENCY_BEFORE_RE.search(before) is not None
    is_round = number.endswith("000")
    if label:
        # "Into my account 2 500 000 SSP" states an amount, and "National ID 123 456 000 SSP" does
        # not. "The work permit is 1 250 000 SSP" is too short for an identity number.
        is_short = sum(map(str.isdigit, number)) < 9
        return (
            (is_short or _IS_ACCOUNT_LABEL_RE.match(label[0]) is not None)
            and is_beside_currency
            and is_round
            and " " in number
            and _SAYS_NUMBER_RE.search(label[0]) is None
        )
    has_cents = after is not None and after[0].startswith(".")
    number_word = _ARABIC_NUMBER_BEFORE_RE.search(before)
    if " " not in number:
        return is_beside_currency and (has_cents or is_round) and number_word is None
    if number_word:
        # Only "الرقم 1 250 000 جنيه" is an amount. Other words after "number" can name an account.
        is_bare = number_word[0].rstrip(" :=") == "رقم"
        return is_bare and is_beside_currency and is_round and number.index(" ") < 3
    if _is_spaced_thousands(number):
        return True
    return is_beside_currency and not (after and _NEXT_FIGURE_RE.match(text, after.end()))


# Controls that count as white space. As plain spaces, they part the groups of a number like any other.
_CONTROL_SPACE_RE = re.compile(r"[\x0b\x0c\x1c-\x1f\x85]")


def redact_pii(text: str) -> RedactionResult:
    """Redact South Sudan TINs, +211 phones, OTPs, personal emails, and passports across ASCII & Arabic digits."""
    tags: list[str] = []
    if _BIDI_AND_ZW_RE.search(text):
        tags.append("UNICODE_BIDI_OR_ZW_STRIPPED")
    visible = _BIDI_AND_ZW_RE.sub("", unicodedata.normalize("NFKC", text))
    out = _CONTROL_SPACE_RE.sub(" ", visible).translate(_ARABIC_INDIC_MAP)

    def _replace_otp_after_name(match: re.Match[str]) -> str:
        before = match.string[max(0, match.start() - _NEIGHBOUR_CHARS) : match.start()]
        if match["name"].lower() == "code" and _TARIFF_BEFORE_CODE_RE.search(before):
            return match.group(0)
        tags.append("OTP_SECRET")
        return f"{match['label']}[REDACTED_OTP]"

    out = _OTP_AFTER_NAME_RE.sub(_replace_otp_after_name, out)

    def _replace_otp_before_name(match: re.Match[str]) -> str:
        if _TARIFF_WORD_RE.search(match["rest"]):
            return match.group(0)
        tags.append("OTP_SECRET")
        return f"[REDACTED_OTP]{match['rest']}"

    out = _OTP_BEFORE_NAME_RE.sub(_replace_otp_before_name, out)

    def _replace_secret_token(_match: re.Match[str]) -> str:
        """Mask leaked Bearer tokens, JWTs, and API keys (MCP01:2025 / ASVS V16.2.5)."""
        tags.append("SECRET_OR_BEARER_TOKEN")
        return "[REDACTED_SECRET_TOKEN]"

    out = _SECRET_TOKEN_RE.sub(_replace_secret_token, out)

    def _replace_jwt(match: re.Match[str]) -> str:
        tags.append("SECRET_OR_BEARER_TOKEN")
        return f"{match.group(1)}[REDACTED_SECRET_TOKEN]"

    out = _JWT_RE.sub(_replace_jwt, out)

    def _replace_email(match: re.Match[str]) -> str:
        """Mask personal email addresses while preserving official support@nra.gov.ss."""
        candidate = match.group(0)
        if candidate.lower() == "support@nra.gov.ss":
            return candidate
        tags.append("EMAIL_ADDRESS")
        return "[REDACTED_EMAIL]"

    out = _EMAIL_RE.sub(_replace_email, out)

    def _replace_passport(match: re.Match[str]) -> str:
        tags.append("PASSPORT_SS")
        return f"•••{match.group(0)[-3:]}"

    out = _PASSPORT_SS_RE.sub(_replace_passport, out)

    def _replace_number(match: re.Match[str]) -> str:
        label = match["label"] or match["office"] or ""
        number = match.group(0)[len(label) :]
        digits = "".join(ch for ch in number if ch.isdigit())
        if match["uuid"] or digits in _OFFICIAL_HELPDESK_DIGITS:
            return match.group(0)
        is_named_tin = label or _TIN_NAME_AFTER_RE.match(match.string, match.end())
        is_phone = match["phone"] or match["phone_without_plus"]
        may_be_money = not is_phone and not is_named_tin
        if may_be_money and _is_money(match.string, match.start(), match.end()):
            return number
        if is_phone:
            tags.append("PHONE_SS_211")
            return f"+211•••••••{digits[-2:]}"
        tags.append("SSRA_TIN")
        return f"{label}••••{digits[-4:]}"

    out = _NUMBER_RE.sub(_replace_number, out)

    return RedactionResult(redacted_text=out, pii_tags=sorted(set(tags)))


def redact_for_logs_and_models(text: str) -> str:
    """Mask identifiers, and also the names that the text introduces.

    Text for an officer goes through `redact_pii` alone: a complaint has to say whom it is about.
    """
    return mask_names(redact_pii(text).redacted_text)
