"""Find every sender, contact, link and account that an "is this really SSRA?" message asks about.

A scam message names SSRA by definition, and a sender name can be forged. So SSRA's name counts as
official only when the question is about the name itself, for example "verify sender SSRA", and never
for a message or call the person received. Everything else the message shows is a candidate of its
own, and the caller must not vouch for the message unless all of them are official.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from ssra_runtime.nodes.amounts import fold_amount_text
from ssra_runtime.safety_replies import UNVERIFIED_CONTACT

UNVERIFIED_ACCOUNT = "unverified-collector-account"
MAX_CANDIDATES = 5

_TRAILING_PUNCTUATION = ".,;:)]?!'\"”’>"
_AUTHORITY_NAMES = frozenset(
    {
        "ssra",
        "nra",
        "south sudan revenue authority",
        "national revenue authority",
        "south sudan national revenue authority",
    }
)

_URL_RE = re.compile(r"\bhttps?://\S+", re.IGNORECASE)
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_REDACTED_EMAIL_RE = re.compile(r"\[redacted_email\]", re.IGNORECASE)
_MASKED_PHONE_RE = re.compile(r"\+\d{1,4}[\s-]?•+\d*")
_MASKED_NUMBER_RE = re.compile(r"•+\d*")
# DNS allows 63 characters in a label and 127 labels in a name, and an address allows 64 before the
# "@". These limits keep the search fast on a long message.
_DOMAIN_RE = re.compile(
    r"(?<![\w@/.-])((?:[^\s/$.?#()\[\]<>\"'“”,;:]{1,63}\.){1,126}[a-z\u0400-\u04ff]{2,}(?::[0-9A-Za-z]+)?(?:/\S*)?)",
    re.IGNORECASE,
)
# Bare names need a well-known ending: "I cannot log in.Please help" holds no address.
WEB_ADDRESS_RE = re.compile(
    r"(?:\bhttps?://|\bwww\.)\S{0,500}[^\s.,;:!?)\]،؛؟]"
    r"|(?<![\w@/.-])(?:[\w-]{1,63}\.){1,10}(?:com|net|org|info|ss|xyz|online|site|shop|top)\b(?:/[^\s.,;:!?،؛؟]*)?",
    re.IGNORECASE,
)
# A web address stands as "@" here.
_USES_OR_DOUBTS_AN_ADDRESS_RE = re.compile(
    r"\breal\b(?![\s-]+(?:estate|property|time))|\b(?:genuine|legit\w*|fake|safe|trust\w*)\b"
    r"|(?<!\w)(?:و|ف)?(?:ال)?(?:حقيقي\w*|صحيح\w*|امن\w*|موثوق\w*|مزيف\w*|اثق)(?!\w)|\bde\s+sah?\b|\bamin\b"
    # "How do I file after I log in to @?" asks about filing.
    r"|(?:^(?!.*\bhow\b).*|\bhow\s+(?:(?:do|can|should|would|to)\s+)?(?:(?:i|we)\s+)?)"
    r"\b(?:log|sign)\s?in\s+(?:(?:to|on|at|via|through|with)\s+)?@"
)
# Only the whole word is official, apart from punctuation around it: "EVIL-TSA-ETAX-BANK" and
# "TSA-ETAX-BANK:2" are other names.
_TSA_ACCOUNT_RE = re.compile(
    r"(?<!\S)[\"'“”‘’(\[]{0,4}(TSA-ETAX-BANK)[\"'“”‘’)\].,;:?!،؛؟]{0,8}(?!\S)", re.IGNORECASE
)
_NAME_WITH_TSA_ACCOUNT_RE = re.compile(r"\S{0,64}TSA-ETAX-BANK\S{0,64}", re.IGNORECASE)
_NOT_AN_ACCOUNT_RE = re.compile(
    r"\b(?:ssp|usd)\s*[\d,.]+|\$\s*[\d,.]+"
    r"|\b\d[\d,.]*\s*(?:ssp\b|usd\b|pounds?\b|dollars?\b|thousand\b|million\b|k\b|جنيه|دولار)"
    r"|\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b",
    re.IGNORECASE,
)
_PHONE_OR_ACCOUNT_RE = re.compile(r"(?<![\w.,])\+?\d(?:[\s()-]{0,2}\d){4,}")
_ACCOUNT_ID_RE = re.compile(
    r"\baccount\s*(?:number|no\.?|#)?\s*:?\s*((?=[A-Za-z0-9-]*\d)[A-Za-z0-9-]{3,24})\b",
    re.IGNORECASE,
)

_RECEIVED_FROM = r"\b(?:sms|texts?|messages?|msg|whatsapp|calls?|emails?|notifications?)(?:\s+\w+){0,3}?\s+from\b"
# Any word for a message or a call. Its sender name and number can be forged.
_RECEIVED_RE = re.compile(
    r"\b(?:sms|text(?:s|ed)?|messag(?:es?|ed)|msg|whatsapp|call(?:s|ed|er)?|phoned|rang|emails?|emailed"
    r"|letters?|notifications?|received|got|contacted|click|risala)\b|رسال[ةه]|اتصل|اتصال|مكالمة",
    re.IGNORECASE,
)
# "Is support@nra.gov.ss the official email?" and "What is the official SSRA phone number?" ask about
# a contact. The whole message must read like that. By then every identifier in it is a ";".
_CONTACT_QUESTION_RE = re.compile(
    r"^\W*(?:is\W+|(?:what|which|where)\s+(?:is|are)\s+|is\s+there\s+|do\s+you\s+have\s+"
    r"|(?:please\s+)?(?:give|tell|send)\s+me\s+)(?:(?:the|an?|any)\s+)?official\s+(?:(?:ssra|nra)\s+)?"
    r"(?:e-?mail|phone|call\s+cent(?:re|er)|whatsapp)(?:\s+(?:address|number|line|channel))?"
    r"(?:\s+(?:of|for|in)\s+(?:the\s+)?\w+){0,2}\W*$"
    r"|^\W*(?:verify|check|confirm)\s+(?:the\s+)?sender\s+(?:id|name)\s+(?:from\s+)?(?:ssra|nra)\s+sms\W*$",
    re.IGNORECASE,
)
_THIS_RE = re.compile(r"\bthis\b", re.IGNORECASE)
_SENDER_CUE_RE = re.compile(
    rf"(?:\bsender\b(?:\s+(?:id|name|number)\b)*|{_RECEIVED_FROM})"
    r"[\s:]*(?:(?:is|from|named|called|the|an?)\b[\s:]*)*",
    re.IGNORECASE,
)
_NAME_BEFORE_SENDER_RE = re.compile(
    r"(?<![^\s,;:!?()\"“”'‘’])([^\s,;:!?()\"“”'‘’]+)\s+sender\b", re.IGNORECASE
)
_NAME_WORD_RE = re.compile(r"[\s\"“'‘]*([^\s,;:!?()\"“”'‘’—–]+)([,;:!?()\"”’—–]?)")
_NOT_PART_OF_A_NAME = frozenset(
    "a about account an and are as asking asks at by call called calling can check claiming claims "
    "contact demanding did do does email fake for from genuine had has have he i id if in is it its "
    "kindly legit legitimate link me message my name now number official on or phone please real "
    "really received regarding requesting said saying says scam sender she sms telling text that the "
    "they this to today told url valid verify wants was website we whether which who whose with "
    "yesterday you your".split()
)
_MAX_NAME_WORDS = 7
_MAX_NAME_CHARS = 160

# Sender IDs are written as SSRA-REFUND, TaxRefund-SS or KcbLoans.
_ID_SHAPED_RE = re.compile(
    r"(?<![\w.@/-])(?:[A-Z0-9]{2,}(?:[-_][A-Za-z0-9]+)+|[A-Za-z]+[-_][A-Z]{2,}\w*"
    r"|[A-Z]?[a-z]+[A-Z]\w*(?:[-_]\w+)*|(?i:\w*(?:ssra|nra)\w*(?:[-_]\w+)*))(?![\w@])"
)
_APP_NAMES = frozenset({"whatsapp", "facebook", "youtube", "iphone", "telegram"})

_DOUBTED_RE = re.compile(r"\b(?:fake|scam\w*|fraud\w*|impostor|imposter)\b", re.IGNORECASE)
_ASKS_FOR_SECRET_OR_CASH_RE = re.compile(
    r"\b(?:ask\w*|request\w*|demand\w*|want\w*|need\w*|send|share|give|provide|tell|pay)\b"
    r"[^.?!]{0,40}\b(?:otp|password|pass\s?code|pin|cash|mobile\s+money|m-?gurush|momo)\b"
    r"|\b(?:told|tells?|said|says?|ask(?:s|ed)?|wants?|demand(?:s|ed)?)\b[^.?!]{0,30}"
    r"\b(?:pay|deposit|send|transfer)\b"
    r"|\b(?:send|transfer)\w*\s+(?:\w+\s+){0,2}money\b|\bpersonal\s+(?:\w+\s+)?(?:account|number)\b",
    re.IGNORECASE,
)
_CASH_COLLECTOR_RE = re.compile(r"\bcash[\s-]+collectors?\b", re.IGNORECASE)


@dataclass(frozen=True)
class ChannelCandidates:
    """What to look up in the registry. `identifiers` is never empty."""

    identifiers: tuple[str, ...]
    mode: Literal["sender", "payment_account"]
    is_named: bool
    """False when the message names nothing to check, and the only identifier is a placeholder."""


def _is_authority_name(name: str) -> bool:
    folded = " ".join(name.lower().split())
    return folded.removesuffix(" of south sudan") in _AUTHORITY_NAMES


def _read_name(text: str) -> str:
    """Read the sender name at the start of *text*, up to punctuation or an ordinary word."""
    words: list[str] = []
    position = 0
    while len(words) < _MAX_NAME_WORDS:
        match = _NAME_WORD_RE.match(text, position)
        if match is None or match.group(1).lower().rstrip(".") in _NOT_PART_OF_A_NAME:
            break
        words.append(match.group(1).rstrip("."))
        position = match.end()
        if match.group(2) or match.group(1).endswith("."):
            break
    return " ".join(w for w in words if w)


def _sender_names(text: str) -> list[str]:
    names: list[str] = []
    for cue in _SENDER_CUE_RE.finditer(text):
        name = _read_name(text[cue.end() : cue.end() + _MAX_NAME_CHARS])
        if not name and (
            before := _NAME_BEFORE_SENDER_RE.search(
                text[max(0, cue.start() - _MAX_NAME_CHARS) : cue.start() + 6]
            )
        ):
            word = before.group(1)
            name = "" if word.lower() in _NOT_PART_OF_A_NAME else word
        if name:
            names.append(name)
    return names


def asks_about_a_web_address(text: str) -> bool:
    """Tell whether *text* doubts a web address or wants to log in there."""
    marked, found = WEB_ADDRESS_RE.subn(" @ ", text)
    return found > 0 and _USES_OR_DOUBTS_AN_ADDRESS_RE.search(fold_amount_text(marked)) is not None


def find_channel_candidates(text: str) -> ChannelCandidates:
    """Return every identifier in *text* that has to be official before SSRA can vouch for it."""
    found: list[str] = []
    remaining = text

    def take(pattern: re.Pattern[str], as_identifier: str | None = None) -> bool:
        nonlocal remaining
        matches = list(pattern.finditer(remaining))
        for match in matches:
            value = match.group(match.lastindex or 0).strip().rstrip(_TRAILING_PUNCTUATION)
            found.append(as_identifier or value)
        remaining = pattern.sub(" ; ", remaining)
        return bool(matches)

    take(_URL_RE)
    has_contact = take(_REDACTED_EMAIL_RE, UNVERIFIED_CONTACT)
    has_contact |= take(_EMAIL_RE)
    has_contact |= take(_MASKED_PHONE_RE, UNVERIFIED_CONTACT)
    has_contact |= take(_MASKED_NUMBER_RE, UNVERIFIED_ACCOUNT)
    take(_DOMAIN_RE)
    take(_TSA_ACCOUNT_RE)
    take(_NAME_WITH_TSA_ACCOUNT_RE)
    remaining = _NOT_AN_ACCOUNT_RE.sub(" ; ", remaining)
    has_contact |= take(_PHONE_OR_ACCOUNT_RE)
    take(_ACCOUNT_ID_RE)

    if _RECEIVED_RE.search(remaining) and not _CONTACT_QUESTION_RE.search(remaining):
        has_contact = True
        found.append(UNVERIFIED_CONTACT)
    names = _sender_names(remaining)
    if _THIS_RE.search(remaining) and any(_is_authority_name(name) for name in names):
        # "The sender is SSRA, is this legitimate?" is about something the person received.
        has_contact = True
        found.append(UNVERIFIED_CONTACT)
    found.extend("SSRA" if _is_authority_name(name) else name for name in names)
    found.extend(
        token
        for token in _ID_SHAPED_RE.findall(remaining)
        if token.lower() not in _APP_NAMES
        and not _is_authority_name(token)
        and not any(token in name for name in names)
    )

    is_sender_query = _SENDER_CUE_RE.search(text) is not None
    is_suspicious = (
        _CASH_COLLECTOR_RE.search(text) is not None
        or (bool(names) and _DOUBTED_RE.search(text) is not None)
        or ((bool(names) or has_contact) and _ASKS_FOR_SECRET_OR_CASH_RE.search(text) is not None)
    )
    is_named = is_suspicious or bool(found)
    if is_suspicious or not found:
        found.append(UNVERIFIED_ACCOUNT)

    unique = list(dict.fromkeys(found))
    if len(unique) > MAX_CANDIDATES:
        unique = [*unique[: MAX_CANDIDATES - 1], UNVERIFIED_ACCOUNT]
    return ChannelCandidates(
        identifiers=tuple(unique),
        mode="sender" if is_sender_query or has_contact else "payment_account",
        is_named=is_named,
    )
