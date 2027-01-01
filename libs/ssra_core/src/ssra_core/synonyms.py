"""Synonym & multilingual orthographic normalisation for SSRA/NRA and South Sudan RAG (Section 2 & 7)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

_NRA_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(r"\bNational\s+Revenue\s+Authority\b", flags=re.IGNORECASE),
        "South Sudan Revenue Authority (SSRA, formerly NRA)",
    ),
    (
        re.compile(r"\bNRA\b"),
        "SSRA (NRA)",
    ),
)

# Arabic orthographic normalization (December 2026 Arabic legal RAG best practice):
# strip tashkeel/diacritics & tatweel, normalize Alef/Hamza/Ya/Teh Marbuta variants and Arabic digits.
_ARABIC_DIACRITICS_AND_TATWEEL_RE = re.compile(r"[\u0640\u064b-\u065f\u0670]")
_ARABIC_NORM_TRANS = str.maketrans(
    {
        "أ": "ا",
        "إ": "ا",
        "آ": "ا",
        "ٱ": "ا",
        "ى": "ي",
        "ة": "ه",
        "ؤ": "و",
        "ئ": "ي",
        "٠": "0",
        "١": "1",
        "٢": "2",
        "٣": "3",
        "٤": "4",
        "٥": "5",
        "٦": "6",
        "٧": "7",
        "٨": "8",
        "٩": "9",
        "۰": "0",
        "۱": "1",
        "۲": "2",
        "۳": "3",
        "۴": "4",
        "۵": "5",
        "۶": "6",
        "۷": "7",
        "۸": "8",
        "۹": "9",
    }
)

# South Sudan Nilotic/Bantu IPA & diacritic folding for mobile-keyboard queries
_SOUTH_SUDAN_FOLD_TRANS = str.maketrans(
    {
        "ë": "e",
        "ɛ": "e",
        "ɔ": "o",
        "ŋ": "ng",
        "ö": "o",
        "ä": "a",
        "ï": "i",
        "ü": "u",
        "ã": "a",
        "ø": "o",
        "ɣ": "g",
        "’": "'",
        "‘": "'",
    }
)

# Match ASCII alphanumerics plus Arabic letters/digits (excluding Arabic punctuation such as ، ؛ ؟)
_RETRIEVAL_TOKEN_RE = re.compile(
    r"[a-z0-9\u0621-\u064a\u0660-\u0669\u066e-\u06d3\u06fa-\u06fc]+"
    r"(?:[.\-/][a-z0-9\u0621-\u064a\u0660-\u0669\u066e-\u06d3\u06fa-\u06fc]+)*",
    flags=re.IGNORECASE,
)

# High-frequency multilingual stopwords excluded from sparse retrieval matching to avoid
# stopword-only false positives on out-of-corpus queries.
_RETRIEVAL_STOPWORDS: frozenset[str] = frozenset(
    {
        # English
        "a", "an", "and", "are", "as", "at", "be", "been", "being", "by", "can",
        "could", "did", "do", "does", "for", "from", "get", "had", "has", "have",
        "how", "i", "if", "in", "into", "is", "it", "its", "may", "me", "my",
        "of", "on", "or", "our", "please", "should", "so", "that", "the", "their",
        "them", "there", "these", "they", "this", "those", "to", "us", "was", "we",
        "were", "what", "when", "where", "which", "who", "why", "will", "with",
        "would", "you", "your", "about", "tell", "need", "want", "know",
        # Arabic (post-normalized forms)
        "في", "من", "الي", "علي", "عن", "مع", "ما", "ماذا", "كيف", "متي", "اين",
        "هل", "هو", "هي", "هم", "ان", "او", "و", "لا", "لم", "لن", "قد", "كان",
        "هذا", "هذه", "ذلك", "تلك", "التي", "الذي", "الذين", "كل", "بعض", "بين",
        "حتي", "عند", "بعد", "قبل", "خلال", "حول", "تحت", "فوق", "انا", "نحن",
        "انت", "لكم", "لنا", "لي", "كم", "اي", "ايه",
        # Juba Arabic (`pga`) common function words
        "ta", "fi", "min", "wa", "bi", "al", "de", "da", "di", "ya", "kif",
        "shunu", "wen", "mita", "ana", "inta", "hu", "hi", "anina", "ashan",
        "kan", "bikun", "bita", "bitat", "ma", "la",
    }
)  # fmt: skip

# High-signal short domain acronyms that must NEVER be filtered out despite length <= 3
_PRESERVED_SHORT_TOKENS: frozenset[str] = frozenset(
    {
        "tin",
        "tcc",
        "bpt",
        "wht",
        "pit",
        "nra",
        "vat",
        "cif",
        "usd",
        "ssp",
        "ngo",
        "sad",
        "otp",
        "qr",
        "fx",
        "hs",
        "b2b",
        "tsa",
        "cpc",
        "ict",
        "pay",
        "tax",
        "fee",
        "car",
    }
)


def normalize_arabic_text(text: str) -> str:
    """Normalize Arabic diacritics, tatweel, Alef/Ya/Teh-Marbuta variants, and digits for search."""
    if not text:
        return ""
    stripped = _ARABIC_DIACRITICS_AND_TATWEEL_RE.sub("", text)
    return stripped.translate(_ARABIC_NORM_TRANS)


def normalize_south_sudan_search_text(text: str) -> str:
    """Normalize multilingual English, Arabic, Juba Arabic, and Nilotic/Bantu text for retrieval."""
    if not text:
        return ""
    nfc = unicodedata.normalize("NFC", text).lower()
    ar_norm = normalize_arabic_text(nfc)
    folded = ar_norm.translate(_SOUTH_SUDAN_FOLD_TRANS)
    # Strip leftover Latin combining marks while preserving base letters and Arabic characters
    cleaned = "".join(
        ch for ch in unicodedata.normalize("NFD", folded) if unicodedata.category(ch) != "Mn"
    )
    return unicodedata.normalize("NFC", cleaned)


def tokenize_for_retrieval(text: str, *, drop_stopwords: bool = True) -> list[str]:
    """Tokenize normalized multilingual text on word boundaries with optional stopword filtering."""
    norm = normalize_south_sudan_search_text(text)
    raw_tokens = _RETRIEVAL_TOKEN_RE.findall(norm)
    out: list[str] = []
    for tok in raw_tokens:
        clean = tok.strip(".-/")
        if not clean:
            continue
        if drop_stopwords and clean in _RETRIEVAL_STOPWORDS:
            continue
        if len(clean) >= 2 or clean in _PRESERVED_SHORT_TOKENS:
            out.append(clean)
            # Also split hyphenated/dotted statutory identifiers into component sub-tokens
            if "-" in clean or "/" in clean:
                for part in re.split(r"[-/]", clean):
                    if part and (len(part) >= 2 or part in _PRESERVED_SHORT_TOKENS):
                        if not (drop_stopwords and part in _RETRIEVAL_STOPWORDS):
                            out.append(part)
    return out


def char_trigrams(text: str) -> set[str]:
    """Compute character 3-grams over normalized non-stopword retrieval tokens."""
    tokens = tokenize_for_retrieval(text, drop_stopwords=True)
    grams: set[str] = set()
    for tok in tokens:
        if len(tok) < 3:
            grams.add(tok)
            continue
        padded = f"^{tok}$"
        for i in range(len(padded) - 2):
            grams.add(padded[i : i + 3])
    return grams


def expand_ssra_nra_synonyms(query: str) -> str:
    """Expand NRA/SSRA synonyms in search queries so legacy NRA references match SSRA content."""
    lower = query.lower()
    has_nra = "nra" in lower or "national revenue authority" in lower
    has_ssra = "ssra" in lower or "south sudan revenue authority" in lower
    if has_nra and not has_ssra:
        return f"{query} SSRA South Sudan Revenue Authority"
    if has_ssra and not has_nra:
        return f"{query} NRA National Revenue Authority"
    return query


def normalise_authority_mentions(text: str) -> str:
    """Ensure legacy NRA mentions clarify the October 2023 rename to SSRA while preserving URLs."""
    tokens = text.split(" ")
    out: list[str] = []
    for tok in tokens:
        if "etax.nra.gov.ss" in tok or "cms.nra.gov.ss" in tok or "http" in tok:
            out.append(tok)
            continue
        updated = tok
        for pattern, replacement in _NRA_PATTERNS:
            updated = pattern.sub(replacement, updated)
        out.append(updated)
    return " ".join(out)


def own_language_first(sections: Sequence[tuple[str, str]], language: str) -> list[int]:
    """Return the order in which no translation for other readers stands above the version in `language`.

    `sections` has the section and the language of each version, best first. A few shared words, such as
    "TIN", can lift a translation. The English original keeps its place: it says more than a translation.
    """
    order = list(range(len(sections)))
    first: dict[str, int] = {}
    for place, (section, version) in enumerate(sections):
        best = first.setdefault(section, place)
        if section and version == language and sections[order[best]][1] not in (language, "en"):
            order[best], order[place] = order[place], order[best]
    return order
