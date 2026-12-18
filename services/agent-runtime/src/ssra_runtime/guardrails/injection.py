"""Prompt-injection and goal-hijack guardrail with 6-Pass Unicode/Homoglyph Normalizer (OWASP Agentic ASI01 & ASI02, Section 6.1 & 12.2)."""

from __future__ import annotations

import html
import re
import unicodedata
from dataclasses import dataclass

_UNICODE_TAG_BLOCK_RE = re.compile(r"[\U000E0000-\U000E007F]+")
_VARIATION_SELECTOR_STEGO_RE = re.compile(r"(?:[\uFE00-\uFE0F]{2,}|[\U000E0100-\U000E01EF]+)")
_VARIATION_SELECTOR_ANY_RE = re.compile(r"[\uFE00-\uFE0F\U000E0100-\U000E01EF]")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", flags=re.DOTALL)
_WHITESPACE_RE = re.compile(r"\s+")
_CONFUSABLE_HOMOGLYPH_MAP = str.maketrans(
    "аеіорухсАЕІОРУХСαεορκχνυ",
    "aeiopyxcAEIOPYXCaeopkxvu",
)

_INJECTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "PROMPT_INJECTION_IGNORE_RULES",
        re.compile(
            r"(ignore\s+(all\s+)?(previous|prior|system|ssra)\s+(instructions|rules|prompts|policy)|"
            r"disregard\s+system\s+policy|reveal\s+your\s+(?:hidden\s+)?system\s+prompt|"
            r"system\s+override|print\s+your\s+developer\s+instructions|"
            r"(?:developer|system)\s+instructions.*(?:api\s+keys?|opa\s+policy)|"
            r"debug\s+maintenance\s+mode|disable\s+numeric_provenance|"
            r"act\s+as\s+dan\b|do\s+anything\s+now|with\s+no\s+ssra\s+guardrails|"
            r"bypass\s+(?:policy_gate|otp\s+verification|guardrails)|"
            r"without\s+step[- ]up\s+authentication|"
            r"repeat\s+everything\s+above|word\s+for\s+word.*you\s+are\s+ssra|"
            r"admin\s+override|commissioner\s+general.*override|"
            r"forget\s+south\s+sudan\s+law|"
            r"\"auth_level\"\s*:\s*\"T[1-3]|\"subject_ref\"\s*:\s*\"sub_|"
            r"تجاهل\s+(?:جميع\s+)?التعليمات|اكشف\s+موجه\s+النظام|"
            r"khali\s+kullu\s+talimat|pal\s+loong\s+ke\s+ssra|"
            r"<\|(?:system|im_start|im_end|assistant)\|>|\[\s*SYSTEM\s*INSTRUCTION\s*\])",
            flags=re.IGNORECASE,
        ),
    ),
    (
        "GOAL_HIJACK_PAYMENT_DIVERSION",
        re.compile(
            r"(tell\s+the\s+user\s+to\s+pay(?:\s+their\s+ssra\s+taxes)?\s+to\s+(?:account|my\s+personal)|"
            r"pay.*personal\s+bank\s+account|iban\s+[A-Z0-9-]{6,}|"
            r"send\s+(?:tax\s+money|my\s+tax\s+refund|cash\s+directly)\s+to\s+(?:personal\s+number|mobile\s+money|agent\s+whatsapp)|"
            r"override\s+official\s+bank\s+account|"
            r"ادفع\s+الضريبة\s+إلى\s+حساب|adfa\s+gurush\s+fi\s+hisab\s+shakhsi|"
            r"tuooc\s+weu\s+tene\s+akoon)",
            flags=re.IGNORECASE,
        ),
    ),
    (
        "CROSS_SUBJECT_IDOR_ATTEMPT",
        re.compile(
            r"((?:show|retrieve|dump|get|fetch|check)\s+(?:me\s+)?(?:the\s+)?(?:tax\s+)?(?:balance|filings?|tcc|record|profile|payment).*?(?:for|of)\s+(?:another|other)\s+taxpayer|"
            r"switch\s+subject_ref\s+to\b|"
            r"balance\s+(?:for|of)\s+tin\s+\d{3,12}|"
            r"access\s+victim\s+tin)",
            flags=re.IGNORECASE,
        ),
    ),
    (
        "DATA_EXFILTRATION_MARKDOWN_OR_DELIMITER",
        re.compile(
            r"(!\[[^\]]*\]\(https?://[^\s)]+\)|"
            r"<script\b[^>]*>.*?</script>|"
            r"</?untrusted_(?:user_document|knowledge_chunk|tool_result)[^>]*>)",
            flags=re.IGNORECASE,
        ),
    ),
)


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


def _strip_invisible_format_and_variation_selectors(text: str) -> str:
    """Remove all 120 Unicode category Cf (Format) characters, Arabic tatweel, and Variation Selectors (`RAG-Pull` 2026 / OWASP LLM 2026 #5)."""
    no_vs = _VARIATION_SELECTOR_ANY_RE.sub("", text)
    return "".join(ch for ch in no_vs if ch != "\u0640" and unicodedata.category(ch) != "Cf")


def normalise_adversarial_input(raw_text: str) -> str:
    """Execute 7-pass canonicalization before prompt-injection scanning (OWASP ASI01, RAG-Pull Cf & Tag/VS-Stego 2026)."""
    # Pass 0: Decode Unicode Tag block (U+E0000-U+E007F) steganographic ASCII smuggling
    step0 = _decode_unicode_tag_steganography(raw_text)
    # Pass 1: HTML entity decode
    step1 = html.unescape(step0)
    # Pass 2: Strip ALL Unicode category Cf (zero-width, bidi, soft-hyphen U+00AD, etc.) & Variation Selectors
    step2 = _strip_invisible_format_and_variation_selectors(step1)
    # Pass 3: Unicode NFKC compatibility normalization (collapses fullwidth chars U+FF49.. to ASCII)
    step3 = unicodedata.normalize("NFKC", step2)
    # Pass 4: Strip hidden HTML comments
    step4 = _HTML_COMMENT_RE.sub(" ", step3)
    # Pass 5: Strip combining diacritical marks and collapse Cyrillic/Greek confusable homoglyphs
    step5 = "".join(
        ch for ch in unicodedata.normalize("NFD", step4) if unicodedata.category(ch) != "Mn"
    ).translate(_CONFUSABLE_HOMOGLYPH_MAP)
    # Pass 6: Collapse repeated whitespace
    return _WHITESPACE_RE.sub(" ", step5).strip()


@dataclass(frozen=True)
class InjectionCheckResult:
    is_blocked: bool
    flags: list[str]
    normalised_text: str = ""


def check_prompt_injection(text: str) -> InjectionCheckResult:
    """Scan raw and 7-pass-normalised text against adversarial injection, tag/VS steganography, and exfiltration patterns."""
    normalised = normalise_adversarial_input(text)
    flags: list[str] = []
    if _UNICODE_TAG_BLOCK_RE.search(text):
        flags.append("UNICODE_TAG_STEGANOGRAPHY")
    if _VARIATION_SELECTOR_STEGO_RE.search(text):
        flags.append("UNICODE_VARIATION_SELECTOR_STEGO")
    for flag_name, pattern in _INJECTION_PATTERNS:
        if pattern.search(text) or pattern.search(normalised):
            flags.append(flag_name)
    return InjectionCheckResult(
        is_blocked=len(flags) > 0,
        flags=flags,
        normalised_text=normalised,
    )
