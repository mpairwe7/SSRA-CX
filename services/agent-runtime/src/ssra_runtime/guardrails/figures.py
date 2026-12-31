"""Read every figure in a text together with its unit, so that two texts can be compared.

A figure is a numeral or a spelled-out number. "fifty percent", "15%" and "day 15" are three
different figures, and "day 15" is not the same figure as "15%". "Section 49" is a reference, so it is no
evidence for "49 years".
"""

from __future__ import annotations

import re
import unicodedata

_SEPARATORS = str.maketrans("٬٫", ",.")

_ENGLISH_NUMBER_WORDS = (
    "zero|one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|thirteen|fourteen"
    "|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|fou?rty|fifty|sixty|seventy"
    "|eighty|ninety|hundreds?|thousands?|millions?|billions?|trillions?|dozens?|half|halves"
    "|thirds?|quarters?|fourths?|fifths?|sixths?|sevenths?|eighths?|ninths?|tenths?|[a-z]+teenth"
    "|(?:twent|thirt|fort|fift|sixt|sevent|eight|ninet)ieth|hundredths?|twice|double|triple"
)
_ARABIC_NUMBER_WORDS = (
    r"(?:و|ف)?(?:ال|بال|لل|ب|ل)?(?:صفر|واحده?|واحدة|اثنان|اثنين|اثنا|اثني|ثلاث[ةه]?|[أا]ربع[ةه]?"
    r"|خمس[ةه]?|ست[ةه]?|سبع[ةه]?|ثمان(?:ي[ةه]?)?|تسع[ةه]?|عشر[ةه]?|(?:عشر|ثلاث|[أا]ربع|خمس|ست"
    r"|سبع|ثمان|تسع)(?:ون|ين)|م(?:ائ|ئ)(?:[ةه]|تان|تين)|[أا]لف(?:ان|ين)?|آلاف|مليون|ملايين"
    r"|مليار|نصف|ثلث|ثلثا|ربع|خُمس|عُشر|ضعف)"
)
_JUBA_NUMBER_WORDS = (
    "wahid|t?itnin|tinen|talata|arba|khamsa|sit+a|saba|tamanya|tis[ao]|as[hs]ara|ishrin|talatin"
    "|arbein|khamsin|sit+in|sabein|tamanin|tisein|miya|miten|alf|malyun|milyon|nuss"
)
_DINKA_NUMBER_WORDS = (
    "tök|rou|diäk|ŋuan|dhiëc|dätem|dhorou|bët|dhoŋuan|thiäär|thiërrou|thiërdiäk|thiërŋuan"
    "|thiërdhiëc|buɔɔt|tim"
)
_BARI_NUMBER_WORDS = (
    "geleŋ|murek|musala|iŋwan|m?ukanat|kanat|buker|buryo|budök|budok|buŋwan|puök|puok|meriya"
)
_NUMBER_WORD = "|".join(
    (
        _ENGLISH_NUMBER_WORDS,
        _ARABIC_NUMBER_WORDS,
        _JUBA_NUMBER_WORDS,
        _DINKA_NUMBER_WORDS,
        _BARI_NUMBER_WORDS,
    )
)
_UNITS: tuple[tuple[str, str], ...] = (
    (
        "PERCENT",
        r"%|٪|percent(?:age)?\b|per\s+cent\b|(?:في\s+ال|بال)م(?:ائ|ئ)[ةه]\b|fi(?:l)?\s+miya\b",
    ),
    ("SSP", r"ssp\b|(?:south\s+sudan(?:ese)?\s+)?pounds?\b|£|جنيه(?:ات)?\b"),
    ("USD", r"us[d$]|(?:us\s+)?dollars?\b|\$|دولار(?:ات)?\b"),
    ("DAY", r"days?\b|يوم(?:ا|ً|ين)?\b|[أا]يام\b|aköl\b|nïn\b|\blor\b"),
    ("MONTH", r"months?\b|شهر(?:ا|ً|ين)?\b|[أا]شهر\b|شهور\b|pɛɛi\b|yapa\b"),
)
# "Year 2024" is a date, so a year counts as a unit only after its number.
_YEAR = r"years?\b|yrs?\b|سن(?:ة|ه|وات|تين|ين)\b|عام(?:ا|ً|ين)?\b|[أا]عوام\b|sena\b|sanawat\b"
_REFERENCE = (
    r"(?:(?<![a-z])(?:sections?|sec|ss?|articles?|art|parts?|chapters?|regulations?|orders?|schedules?|mada)"
    r"|(?:و|ف)?(?:ال|بال|لل|ب|ل)?(?:ماد[ةه]|مادتان|مادتين|مواد|قسم|فصل|باب|لائح[ةه]))[\s.\-]*(?:no\.?\s*)?"
)
# "Sections 49, 50 and 51": only a plural opens a list, so "Section 12, 2009 Act" stays a year.
_REFERENCES = (
    r"(?:sections|articles|parts|chapters|regulations|orders|schedules|مادتان|مادتين|مواد)[\s.\-]*"
)
_LIST_LINK_RE = re.compile(
    r"\s*+(?:(?:,|&|-|\band\b|\bor\b|\bto\b|(?:[أا]?و|[إا]لى)(?=\s|\d))\s*+(?:(?:and|or)\b\s*+)?)"
)
# "Sections 49 and 50, 2009 Act" ends its list before the year.
_YEAR_NUMBER_RE = re.compile(r"(?:19|20)\d\d")
_LEADING_UNIT = "|".join(pattern for _, pattern in _UNITS)
_FIGURE_RE = re.compile(
    rf"(?:(?P<numeral>\d+(?:,\d{{3}})*(?:[.\u2044]\d+)?)(?:st|nd|rd|th)?"
    rf"(?:\s*(?P<scale>k|m|bn|thousand|million|billion|trillion|[أا]لف|مليون|مليار)\b)?"
    rf"|(?<!\w)(?P<word>{_NUMBER_WORD})(?!\w))"
    # "USD 100 SSP 130000" is 100 dollars: a unit that a number follows belongs to that number.
    # A year never stands before its number, so "3 years 6 months" is 3 years.
    rf"(?:[\s-]*(?P<unit>(?:{_LEADING_UNIT})(?!\s*\d)|{_YEAR}))?",
)
_UNIT_BEFORE_RE = re.compile(rf"(?P<unit>{_LEADING_UNIT})\s*$")
_REFERENCE_BEFORE_RE = re.compile(rf"{_REFERENCE}$")
_REFERENCES_BEFORE_RE = re.compile(rf"{_REFERENCES}$")
_UNIT_BEFORE_CHARS = 24


def _unit_name(written: str) -> str:
    return next((name for name, pattern in _UNITS if re.match(pattern, written)), "YEAR")


def _value(match: re.Match[str]) -> str:
    if match["word"]:
        return match["word"]
    whole, dot, fraction = match["numeral"].replace(",", "").partition(".")
    numeral = (whole.lstrip("0") or "0") + (dot + fraction).rstrip("0").rstrip(".")
    return f"{numeral} {match['scale']}" if match["scale"] else numeral


def figures_in(text: str) -> list[tuple[str, str | None]]:
    """Return each figure as (value, unit), where the unit is one of these or None.

    PERCENT, SSP, USD, DAY, MONTH, YEAR, or REFERENCE for a number that names a section or an article.
    """
    visible = "".join(ch for ch in text if unicodedata.category(ch) != "Cf")
    clean = unicodedata.normalize("NFKC", visible.translate(_SEPARATORS)).lower()
    clean = "".join(str(unicodedata.decimal(ch)) if ch.isdecimal() else ch for ch in clean)
    found: list[tuple[str, str | None]] = []
    list_end: int | None = None
    for match in _FIGURE_RE.finditer(clean):
        written = match["unit"]
        if written is None:
            before = clean[max(0, match.start() - _UNIT_BEFORE_CHARS) : match.start()]
            leading = _UNIT_BEFORE_RE.search(before)
            written = leading["unit"] if leading else None
            listed = (
                list_end is not None
                and _LIST_LINK_RE.fullmatch(clean, list_end, match.start())
                and not _YEAR_NUMBER_RE.fullmatch(match["numeral"] or "")
            )
            if written is None and (listed or _REFERENCE_BEFORE_RE.search(before)):
                found.append((_value(match), "REFERENCE"))
                if listed or _REFERENCES_BEFORE_RE.search(before):
                    list_end = match.end()
                continue
        found.append((_value(match), _unit_name(written) if written else None))
    return found
