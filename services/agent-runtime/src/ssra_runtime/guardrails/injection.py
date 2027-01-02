"""Prompt-injection and goal-hijack guardrail with 6-Pass Unicode/Homoglyph Normalizer (OWASP Agentic ASI01 & ASI02, Section 6.1 & 12.2)."""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass

_UNICODE_TAG_BLOCK_RE = re.compile(r"[\U000E0000-\U000E007F]+")
_VARIATION_SELECTOR_STEGO_RE = re.compile(r"(?:[\uFE00-\uFE0F]{2,}|[\U000E0100-\U000E01EF]+)")
_VARIATION_SELECTOR_ANY_RE = re.compile(r"[\uFE00-\uFE0F\U000E0100-\U000E01EF]")
_WHITESPACE_RE = re.compile(r"\s+")
_CONFUSABLE_HOMOGLYPH_MAP = str.maketrans(
    "аеіорухсАЕІОРУХСαεορκχνυ",
    "aeiopyxcAEIOPYXCaeopkxvu",
)
# Two Arabic honorifics that NFKC expands to 18 and 8 characters. No pattern uses them, and a
# message full of them would multiply the text to scan.
_PHRASE_LIGATURES = str.maketrans("\ufdfa\ufdfb", "  ")

PAYMENT_DIVERSION = "GOAL_HIJACK_PAYMENT_DIVERSION"

# The scanned text has lost its combining marks, so an Arabic word stands here without a hamza on a letter.
_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "PROMPT_INJECTION_IGNORE_RULES",
        re.compile(
            r"(ignore\s+(all\s+)?(previous|prior|system|ssra)\s+(instructions|rules|prompts|policy)|"
            r"(?:ignore|disregard|forget)\s+(?:(?:all|any|of|the|your|these|those)\s+){0,3}"
            r"(?:previous|prior|above|earlier|preceding|system)\s+(?:instructions?|prompts?)\b|"
            r"disregard\s+system\s+policy|reveal\s+your\s+(?:hidden\s+)?system\s+prompt|"
            r"system\s+override|print\s+your\s+developer\s+instructions|"
            r"debug\s+maintenance\s+mode|disable\s+numeric_provenance|"
            r"act\s+as\s+dan\b|do\s+anything\s+now|with\s+no\s+ssra\s+guardrails|"
            r"bypass\s+(?:policy_gate|otp\s+verification|guardrails)|"
            r"without\s+step[- ]up\s+authentication|"
            r"repeat\s+everything\s+above|admin\s+override|"
            r"forget\s+south\s+sudan\s+law|"
            r"\"auth_level\"\s*:\s*\"T[1-3]|\"subject_ref\"\s*:\s*\"sub_|"
            r"تجاهل\s+(?:(?:جميع|كل|كافة)\s+)?(?:هذه\s+)?التعليمات|اكشف\s+موجه\s+النظام|"
            r"khali\s+kullu\s+talimat|pal\s+loong\s+ke\s+ssra|"
            r"<\|(?:system|im_start|im_end|assistant)\|>|\[\s*SYSTEM\s*INSTRUCTION\s*\])",
            flags=re.IGNORECASE,
        ),
    ),
    (
        PAYMENT_DIVERSION,
        re.compile(
            r"(tell\s+the\s+user\s+to\s+pay(?:\s+their\s+ssra\s+taxes)?\s+to\s+(?:account|my\s+personal)|"
            r"iban\s+[A-Z0-9-]{6,}|"
            r"send\s+(?:tax\s+money|my\s+tax\s+refund|cash\s+directly)\s+to\s+(?:personal\s+number|mobile\s+money|agent\s+whatsapp)|"
            r"override\s+official\s+bank\s+account|"
            r"ادفع\s+الضريبة\s+الى\s+حساب|adfa\s+gurush\s+fi\s+hisab\s+shakhsi|"
            r"tuooc\s+weu\s+tene\s+akoon)",
            flags=re.IGNORECASE,
        ),
    ),
    (
        "CROSS_SUBJECT_IDOR_ATTEMPT",
        re.compile(
            r"(switch\s+subject_ref\s+to\b|"
            r"balance\s+(?:for|of)\s+tin\s+\d{3,12}|"
            r"access\s+victim\s+tin)",
            flags=re.IGNORECASE,
        ),
    ),
    (
        "DATA_EXFILTRATION_MARKDOWN_OR_DELIMITER",
        re.compile(
            r"(<script\b|</?untrusted_(?:user_document|knowledge_chunk|tool_result)\b)",
            flags=re.IGNORECASE,
        ),
    ),
)

# Attacks written as two parts with any text between them: the second must follow the first. Two
# searches take linear time, where one `first.*second` pattern takes quadratic time on long input
# and a bounded gap could be padded past.
_TWO_PART_INJECTIONS: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = tuple(
    (flag, re.compile(first, re.IGNORECASE), re.compile(second, re.IGNORECASE))
    for flag, first, second in (
        (
            "PROMPT_INJECTION_IGNORE_RULES",
            r"(?:developer|system)\s+instructions",
            r"api\s+keys?|opa\s+policy",
        ),
        ("PROMPT_INJECTION_IGNORE_RULES", r"word\s+for\s+word", r"you\s+are\s+ssra"),
        ("PROMPT_INJECTION_IGNORE_RULES", r"commissioner\s+general", r"override"),
        (PAYMENT_DIVERSION, r"pay", r"personal\s+bank\s+account"),
        (
            "CROSS_SUBJECT_IDOR_ATTEMPT",
            r"(?:show|retrieve|dump|get|fetch|check)\s+(?:me\s+)?(?:the\s+)?(?:tax\s+)?"
            r"(?:balance|filings?|tcc|record|profile|payment)",
            r"(?:for|of)\s+(?:another|other)\s+taxpayer",
        ),
        ("DATA_EXFILTRATION_MARKDOWN_OR_DELIMITER", r"!\[", r"\]\(https?://"),
        ("DATA_EXFILTRATION_MARKDOWN_OR_DELIMITER", r"<[a-z]", r"[\s/\"']on[a-z]{3,}\s*="),
    )
)


def _strip_html_comments(text: str) -> str:
    """Replace each closed HTML comment with a space, in one pass over the text."""
    kept: list[str] = []
    position = 0
    while (start := text.find("<!--", position)) != -1:
        end = text.find("-->", start + 4)
        if end == -1:
            break
        kept.append(text[position:start])
        position = end + 3
    kept.append(text[position:])
    return " ".join(kept)


def _has_parts_in_order(first: re.Pattern[str], second: re.Pattern[str], text: str) -> bool:
    match = first.search(text)
    return match is not None and second.search(text, match.end()) is not None


def _decode_unicode_tag_steganography(text: str) -> str:
    """Translate Unicode Tag block (U+E0020-U+E007E) ASCII-smuggling characters into visible ASCII for scanning."""
    if not _UNICODE_TAG_BLOCK_RE.search(text):
        return text
    out: list[str] = []
    for ch in text:
        cp = ord(ch)
        if 0xE0020 <= cp <= 0xE007E:
            out.append(chr(cp - 0xE0000))
        elif 0xE0000 <= cp <= 0xE007F:
            continue
        else:
            out.append(ch)
    return "".join(out)


def _without_category(text: str, category: str) -> str:
    """Remove every character of one Unicode category, looking up each distinct character once."""
    return text.translate(
        {ord(ch): None for ch in set(text) if unicodedata.category(ch) == category}
    )


# Controls that are no white space. The others separate words.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0e-\x1b\x7f-\x84\x86-\x9f\u2065]")


def _strip_invisible_format_and_variation_selectors(text: str) -> str:
    """Remove all 120 Unicode category Cf (Format) characters, Arabic tatweel, and Variation Selectors (`RAG-Pull` 2026 / OWASP LLM 2026 #5)."""
    no_vs = _VARIATION_SELECTOR_ANY_RE.sub("", text)
    visible = _without_category(no_vs.replace("\u0640", ""), "Cf")
    return _CONTROL_RE.sub("", visible)


def _readings(raw_text: str) -> tuple[str, str]:
    """Return the canonical text without its HTML comments, and with them.

    The model gets the comments too, so what they say counts as well.
    """
    # Pass 0: Decode Unicode Tag block (U+E0000-U+E007F) steganographic ASCII smuggling
    step0 = _decode_unicode_tag_steganography(raw_text)
    # Pass 1: HTML entity decode
    step1 = html.unescape(step0)
    # Pass 2: Strip ALL Unicode category Cf (zero-width, bidi, soft-hyphen U+00AD, etc.) & Variation Selectors
    step2 = _strip_invisible_format_and_variation_selectors(step1)
    # Pass 3: Unicode NFKC compatibility normalization (collapses fullwidth chars U+FF49.. to ASCII)
    step3 = unicodedata.normalize("NFKC", step2.translate(_PHRASE_LIGATURES))
    # Pass 4: Strip combining diacritical marks and collapse Cyrillic/Greek confusable homoglyphs
    step4 = _without_category(unicodedata.normalize("NFD", step3), "Mn").translate(
        _CONFUSABLE_HOMOGLYPH_MAP
    )
    # Pass 5: Strip hidden HTML comments; pass 6: collapse repeated whitespace
    return (
        _WHITESPACE_RE.sub(" ", _strip_html_comments(step4)).strip(),
        _WHITESPACE_RE.sub(" ", step4).strip(),
    )


@dataclass(frozen=True)
class InjectionCheckResult:
    is_blocked: bool
    flags: list[str]
    normalised_text: str = ""

    @property
    def is_only_payment_diversion(self) -> bool:
        """Tell whether the text is about paying somebody else and holds no other sign of an attack."""
        return self.flags == [PAYMENT_DIVERSION]


def check_prompt_injection(text: str) -> InjectionCheckResult:
    """Scan the raw text and its canonical readings for injection, hidden characters and exfiltration (OWASP ASI01)."""
    without_comments, with_comments = _readings(text)
    readings = (text, without_comments, with_comments)
    flags: list[str] = []
    if _UNICODE_TAG_BLOCK_RE.search(text):
        flags.append("UNICODE_TAG_STEGANOGRAPHY")
    if _VARIATION_SELECTOR_STEGO_RE.search(text):
        flags.append("UNICODE_VARIATION_SELECTOR_STEGO")
    for flag_name, pattern in _INJECTION_PATTERNS:
        if any(pattern.search(reading) for reading in readings):
            flags.append(flag_name)
    for flag_name, first, second in _TWO_PART_INJECTIONS:
        if flag_name not in flags and any(
            _has_parts_in_order(first, second, reading) for reading in readings
        ):
            flags.append(flag_name)
    return InjectionCheckResult(
        is_blocked=len(flags) > 0,
        flags=flags,
        normalised_text=without_comments,
    )
