"""Find out whether a message names a web address that is not under ".gov.ss" (ADR-069).

Nothing here takes an address apart. A quote mark, a comma, an "@" or a second address can hide where an
address leads, and each program reads such a text in its own way. So every name with a dot in it counts,
wherever it stands, and only one that ends in ".gov.ss" belongs to the government.

Nothing reads what the person wants with the address.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterator
from pathlib import Path
from typing import Literal

_GOVERNMENT = ".gov.ss"
# These decide the place of the note, and nothing else.
_LIKE_THE_OFFICE_RE = re.compile(r"ssra|nra|tax|gov|custom|revenue")
_AROUND = ".,;:!?()<>\"'*_~-،؛؟"


def _decoded(label: str) -> str:
    """Return *label* as it is read, if it is written in punycode."""
    if not label.startswith("xn--") or len(label) > 63:
        return label
    try:
        return label[4:].encode("ascii").decode("punycode").lower()
    except (ValueError, OverflowError):
        return label


def _read_endings() -> tuple[frozenset[str], frozenset[str]]:
    """Return the endings in Latin letters, and the others both in punycode and as they are read."""
    lines = Path(__file__).with_name("web_endings.txt").read_text(encoding="ascii").split("\n")
    endings = frozenset(lines[1:-1])
    others = {ending for ending in endings if ending.startswith("xn--")}
    return endings - others, frozenset(others.union(map(_decoded, others)))


# --- Endings ---
# The list of IANA. Nobody can open a name with another ending, so behind its dot a new sentence begins:
# "I went to ssra.they said wait".
_LATIN_ENDINGS, _OTHER_ENDINGS = _read_endings()
_FILES = frozenset(
    "csv doc docx gif heic html jpeg jpg mov pdf png ppt pptx txt xls xlsx zip".split()
)
# A name with one of these is an address, whatever the name is.
_SURE_ENDINGS = frozenset(
    "com net org info biz gov int edu xyz online site website shop store app dev tech cloud club link live"
    " page pro vip top icu buzz cyou sbs cfd lol mobi africa space click digital world support services ss".split()
)
# Two letters can also be a word after a full stop without a space: "i paid.no receipt came".
_WORDS = frozenset(
    "al am an as at be bi by da de do el fi ga gi go he hu if in is it ka ku la le li ma me mu my na ne no of ok"
    " on or pm sa so ta to up us wa we ya".split()
)
# These begin a sentence even behind a name of the office: "I went to ssra.is it open", "ssra.ma rudu".
_BEGIN_A_SENTENCE = frozenset(
    "am as at be de do fi here how in is it la like ma my new no now one open so to you".split()
)
_NAME_OF_SSRA_RE = re.compile(r"ssra|nra|etax")
# "customs-juba" and "southsudantax" are made up for an address. These are words.
_WORD_ABOUT_TAX_RE = re.compile(
    r"(?:(?:pre|post|after|before|non|self|e)-?)?"
    r"(?:tax(?:i|is|es|ing|ed|able|ation|payers?)?|customs?|customers?|revenues?|gov(?:ern\w*)?)"
    r"|ssra|nra|syntax"
)

# --- Names ---
_UNSEEN_RE = re.compile(
    "[\u00ad\u034f\u061c\u115f\u1160\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f\u3164\ufe00-\ufe0f"
    "\ufeff\uffa0\U000e0000-\U000e0fff]+"
)
_MASKED_EMAIL = "[REDACTED_EMAIL]"
# Wide letters and signs are read as the usual ones, and these dots as a dot. Nobody can tell the hyphens apart.
_BEFORE_READING = str.maketrans(
    # No program takes a wide "/" for the end of the host, so these four stay as they are.
    {chr(sign + 0xFEE0): chr(sign) for sign in range(0x21, 0x7F) if chr(sign) not in "/\\?#"}
    | dict.fromkeys("\u2024\u3002\uff61", ".")
    | dict.fromkeys("\u2010\u2011", "-")
)
_ACCENTS_RE = re.compile(r"[\u0300-\u036f]+")
_LOOK_ALIKES = str.maketrans("аеіорсхуѕԁԛԝгտոսαεικνορτυχ", "aeiopcxysdqwrtnuaeiknoptux")
# An Arabic word can follow an address without a space.
_LATIN_BEFORE_ARABIC_RE = re.compile(r"(?<![a-z])([a-z]++)[\u0600-\u06ff]++", re.IGNORECASE)

# "etax-nra[.]com", "etax-nra (dot) com", "etax-nra dot com" and, from the keyboard of a phone, "etax-nra. com".
_DOT = r"(?:[ ]?\.[ ]?(?=(?:com|org)\b)|\.|%2e|[ ]?[\[({][ ]?(?:\.|dot)[ ]?[\])}][ ]?|[ ]dot[ ])"
_DOT_RE = re.compile(_DOT, re.IGNORECASE)
_NAME_RE = re.compile(r"(?<![\w-])[\w-]++(?:\.[\w-]++)++")
# The quantifiers are possessive, and a name begins where no letter stands before it. So each character is
# read once, and a long message stays fast.
_find = re.compile(
    # What stands between "https://" and the path, up to the next address. A space before an "@" does
    # not end it.
    r"h(?:tt|xx)ps?:[/\\／＼]*+(?P<authority>(?:[^\s/\\?#h]|h(?!(?:tt|xx)ps?:[/\\／＼])|\s++(?=@))++)"
    # An email address leads nowhere. Words of the government before the "@", or none before it and a
    # path behind it, belong to an address that hides where it leads.
    + r"|(?<![\w.+%:-])(?P<before>[\w.+%:-]*+)@(?P<behind>[\w.-]*+)(?P<goes_on>[/\\])?"
    + rf"|(?<![\w-])(?:(?P<opens>(?<=//))|(?P<inside>(?<=/)))?(?P<name>[\w-]++(?:{_DOT}[\w-]++)++)(?P<path>(?::\d++)?/)?",
    re.IGNORECASE,
).finditer


def place_of_address_note(text: str) -> Literal["first", "last"] | None:
    """Return where the answer says that the message names an address of somebody else, if it does."""
    if not text.isascii():
        text = _UNSEEN_RE.sub("", text).translate(_BEFORE_READING)
    place = None
    for host in {host for found in _find(text) for host in _hosts(found) if host}:
        if f".{host}".endswith(_GOVERNMENT):
            continue
        if _LIKE_THE_OFFICE_RE.search(_in_latin_letters(host)):
            return "first"
        place = "last"
    return place


def _hosts(found: re.Match[str]) -> Iterator[str]:
    authority, before, name = found.group("authority", "before", "name")
    if name is not None:
        yield _host_in_a_sentence(
            _DOT_RE.sub(".", name),
            has_path=found["path"] is not None or found["opens"] is not None,
            is_in_a_path=found["inside"] is not None,
        )
        return
    if authority is None:
        is_hiding = _GOVERNMENT[1:] in before.lower() if before else found["goes_on"]
        if not is_hiding:
            return
        authority = f"{before}@{found['behind']}"
    written = _DOT_RE.sub(".", authority)
    for dotted in _NAME_RE.findall(written):
        host = ".".join(_labels(dotted)).lower()
        # "https://etax.nra.gov.ss.please help me": no address ends in "please".
        before, is_ours, behind = host.partition(f"{_GOVERNMENT}.")
        if is_ours and not any(map(_is_an_ending, behind.split("."))):
            host = before + _GOVERNMENT
        yield host
    # The page masks the email addresses of a message that it sends again, and the host with them.
    if _MASKED_EMAIL in written:
        yield _MASKED_EMAIL
    # A host without a dot, such as a number.
    host = written.rpartition("@")[2]
    if not _NAME_RE.search(host):
        yield host.lower().strip(_AROUND)


def _host_in_a_sentence(name: str, *, has_path: bool, is_in_a_path: bool) -> str:
    """Return the address that *name* begins with, or nothing. It stands without "https://" there."""
    labels = _labels(name)
    # Each part is read once, so that a long chain of dots stays fast.
    latin = [_in_latin_letters(label.lower()) for label in labels]
    if latin[-1] in _FILES:
        return ""
    is_ours = [_NAME_OF_SSRA_RE.search(part) is not None for part in latin]
    first_of_ssra = is_ours.index(True) if True in is_ours else len(labels)
    # Behind a dot that ends no address stands the next sentence. What stands before it can be one.
    for last in range(len(labels) - 1, 0, -1):
        ending, before = latin[last], latin[last - 1]
        if ending in _SURE_ENDINGS:
            break
        # A path has file names: "etax.nra.gov.ss/taxreturn.do".
        if not (ending in _LATIN_ENDINGS or _is_an_ending(labels[last].lower())) or (
            is_in_a_path and len(ending) == 2
        ):
            continue
        if _is_made_up(before):
            break
        if is_in_a_path:
            continue
        if latin[0] == "www" or (has_path and last == len(labels) - 1):
            break
        # A capital letter begins a sentence: "I cannot log in.Help me". So does a word such as "موقع".
        if labels[last].istitle() or ending not in _LATIN_ENDINGS:
            continue
        if len(ending) == 2 and ending not in _WORDS:
            break
        if first_of_ssra < last and (last > 1 or ending not in _BEGIN_A_SENTENCE):
            break
    else:
        return ""
    return ".".join(labels[: last + 1]).lower()


def _is_an_ending(label: str) -> bool:
    return label in _LATIN_ENDINGS or label in _OTHER_ENDINGS


def _is_made_up(label: str) -> bool:
    """Tell whether *label* holds a word of the office and more, as no word of a sentence does."""
    return bool(_LIKE_THE_OFFICE_RE.search(label)) and not _WORD_ABOUT_TAX_RE.fullmatch(label)


def _labels(name: str) -> list[str]:
    *before, ending = unicodedata.normalize("NFKC", name).strip("._-").split(".")
    return [*before, _LATIN_BEFORE_ARABIC_RE.sub(r"\1", ending)]


def _in_latin_letters(host: str) -> str:
    """Return *host* with punycode decoded, and with Latin letters for those that look like them."""
    if "xn--" in host:
        host = ".".join(map(_decoded, host.split(".")))
    if host.isascii():
        return host
    return _ACCENTS_RE.sub("", unicodedata.normalize("NFD", host)).translate(_LOOK_ALIKES)
