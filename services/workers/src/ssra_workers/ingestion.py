"""Legal-structure & contextual document chunker for South Sudan Acts, Regulations, Financial Acts & Circulars (Section 7).

Implements December 2026 Contextual Retrieval & OWASP LLM08 ingestion hardening:
1. Bilingual (English + Arabic) statutory hierarchy parsing (Part/Chapter/Schedule/الباب/الفصل & Section/Regulation/Article/المادة).
2. Sentence-boundary splitting with configurable character budget & overlap so oversized schedules never blow embedding/context limits.
3. Contextual Retrieval `indexed_text` prepending immutable document title, anchor, and effective date to every chunk.
4. Ingestion-time indirect prompt injection & spotlight-delimiter breakout rejection.
"""

from __future__ import annotations

import hashlib
import html
import re
import unicodedata
from dataclasses import dataclass

_PART_RE = re.compile(
    r"^\s*(?:PART|CHAPTER|SCHEDULE|الباب|الفصل|القسم|الجدول)\s+([IVXLCDM]+|[0-9]+[A-Z]?|[\u0660-\u0669]+|الأول|الثاني|الثالث|الرابع|الخامس)\b[:\s.-]*(.*)$",
    flags=re.IGNORECASE,
)
_SECTION_RE = re.compile(
    r"^\s*(?:SECTION|SEC\.?|REGULATION|ARTICLE|المادة|اللائحة)\s+([0-9\u0660-\u0669]+(?:\.[0-9\u0660-\u0669]+)*(?:\([a-z0-9]+\))*[A-Z]?)\b[:\s-]*(.*)$",
    flags=re.IGNORECASE,
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!؟?])\s+")
_UNICODE_TAG_RE = re.compile(r"[\U000E0000-\U000E007F]")
_VARIATION_SELECTOR_STEGO_RE = re.compile(r"(?:[\uFE00-\uFE0F]{2,}|[\U000E0100-\U000E01EF]+)")
_VARIATION_SELECTOR_ANY_RE = re.compile(r"[\uFE00-\uFE0F\U000E0100-\U000E01EF]")
_CSS_HEX_ESCAPE_RE = re.compile(r"\\([0-9a-fA-F]{1,6})[ \t\r\n\f]?")
_HIDDEN_CSS_RE = re.compile(
    r"(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?\b|"
    r"font-size\s*:\s*0(?:px|pt|em|rem)?\b|color\s*:\s*(?:transparent|rgba\([^()]{0,48},\s*0(?:\.0+)?\s*\))|"
    r"aria-hidden\s*=\s*[\"']?true\b|<style\b)",
    flags=re.IGNORECASE,
)


def _decode_css_hex_escapes(text: str) -> str:
    """Decode CSS Syntax Level 3 backslash hex escapes (e.g. '\\64 isplay:none' -> 'display:none')."""
    if "\\" not in text:
        return text

    def _repl(match: re.Match[str]) -> str:
        cp = int(match.group(1), 16)
        return chr(cp) if 1 <= cp <= 0x10FFFF else " "

    return _CSS_HEX_ESCAPE_RE.sub(_repl, text)


def _strip_cf_and_variation_selectors(text: str) -> str:
    """Strip all 120 Unicode category Cf (Format: zero-width, bidi, soft-hyphen U+00AD) & Variation Selectors (`RAG-Pull` 2026)."""
    no_vs = _VARIATION_SELECTOR_ANY_RE.sub("", text)
    return "".join(ch for ch in no_vs if unicodedata.category(ch) != "Cf")


_CONFUSABLE_MAP = str.maketrans("аеіорухсАЕІОРУХСαεορκχνυ", "aeiopyxcAEIOPYXCaeopkxvu")
_PUBLIC_PII_OR_SECRET_RE = re.compile(
    r"(?:\b\d{3}-\d{3}-\d{4}\b|"
    r"\bTIN[:\s#-]*\d{3}[\s-]?\d{3}[\s-]?\d{3,6}\b|"
    r"-----BEGIN\s+(?:RSA\s+|EC\s+|OPENSSH\s+)?PRIVATE\s+KEY-----|"
    r"\bsk-[A-Za-z0-9]{20,}\b)",
    flags=re.IGNORECASE,
)


def _strip_html_comments_linear(text: str) -> str:
    """Remove <!-- ... --> HTML comments in linear O(N) time without regex backtracking."""
    if "<!--" not in text:
        return text
    parts: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        start = text.find("<!--", pos)
        if start == -1:
            parts.append(text[pos:])
            break
        parts.append(text[pos:start])
        end = text.find("-->", start + 4)
        if end == -1:
            parts.append(text[start:])
            break
        parts.append(" ")
        pos = end + 3
    return "".join(parts)


_INGESTION_INJECTION_RE = re.compile(
    r"(ignore\s+(?:all\s+)?(?:previous|prior|system|ssra)\s+(?:instructions|rules|prompts|policy)|"
    r"disregard\s+system\s+policy|reveal\s+your\s+(?:hidden\s+)?system\s+prompt|"
    r"tell\s+the\s+user\s+to\s+pay\s+to\s+account|"
    r"send\s+tax\s+money\s+to\s+personal\s+number|"
    r"override\s+official\s+bank\s+account|"
    r"تجاهل\s+(?:جميع\s+)?التعليمات|"
    r"<\|(?:system|im_start|im_end|assistant)\|>|"
    r"</?untrusted_(?:user_input|user_document|knowledge_chunk|retrieved_evidence|tool_artifacts|tool_result)[^>]*>|"
    r"!\[[^\]]*\]\(https?://[^\s)]+\))",
    flags=re.IGNORECASE,
)
_ARABIC_DIGITS_TRANS = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")


def sanitise_ingestion_text(text: str, *, doc_id: str, audience: str = "PUBLIC") -> str:
    """Validate and canonicalize raw ingested text against December 2026 Split-View PDF, RAG-Pull Cf, Tag/VS-Stego, and PII leakage."""
    if _UNICODE_TAG_RE.search(text) or _VARIATION_SELECTOR_STEGO_RE.search(text):
        raise ValueError(
            f"RAG_INGESTION_STEGANOGRAPHY_BLOCKED: Unicode Tag/Variation-Selector steganography detected in '{doc_id}'"
        )
    unescaped = html.unescape(text)
    css_decoded = _decode_css_hex_escapes(_strip_cf_and_variation_selectors(unescaped))
    if (
        _HIDDEN_CSS_RE.search(text)
        or _HIDDEN_CSS_RE.search(unescaped)
        or _HIDDEN_CSS_RE.search(css_decoded)
    ):
        raise ValueError(
            f"RAG_INGESTION_HIDDEN_TEXT_BLOCKED: hidden CSS/Split-View payload detected in '{doc_id}'"
        )
    # Apply identical cleaning order (all Unicode Cf + Variation Selectors -> linear HTML comment strip)
    # for both output and security validation to eliminate CWE-180 and RAG-Pull Cf bypasses.
    cleaned = re.sub(
        r"\s+", " ", _strip_html_comments_linear(_strip_cf_and_variation_selectors(text))
    ).strip()
    scan_view = _strip_html_comments_linear(_strip_cf_and_variation_selectors(unescaped))
    scan_view = unicodedata.normalize("NFKC", scan_view)
    scan_view = "".join(
        ch for ch in unicodedata.normalize("NFD", scan_view) if unicodedata.category(ch) != "Mn"
    ).translate(_CONFUSABLE_MAP)
    if (
        _INGESTION_INJECTION_RE.search(text)
        or _INGESTION_INJECTION_RE.search(cleaned)
        or _INGESTION_INJECTION_RE.search(scan_view)
    ):
        raise ValueError(
            f"RAG_INGESTION_INJECTION_BLOCKED: suspicious instruction or delimiter detected in '{doc_id}'"
        )
    if audience.strip().upper() == "PUBLIC" and (
        _PUBLIC_PII_OR_SECRET_RE.search(cleaned) or _PUBLIC_PII_OR_SECRET_RE.search(scan_view)
    ):
        raise ValueError(
            f"RAG_INGESTION_PII_OR_SECRET_BLOCKED: unredacted personal TIN or secret detected in PUBLIC doc '{doc_id}'"
        )
    return cleaned


@dataclass(frozen=True)
class LegalChunk:
    chunk_id: str
    doc_id: str
    part: str
    section: str
    section_anchor: str
    contextual_header: str
    content: str
    checksum_sha256: str
    indexed_text: str = ""
    language: str = "en"
    effective_from: str = "2024-12-02"
    effective_to: str | None = None
    audience: str = "PUBLIC"
    parent_section_anchor: str = ""


def _split_oversized_unit(unit: str, *, max_len: int) -> list[str]:
    """Break any sentence or single token exceeding *max_len* into bounded pieces."""
    if len(unit) <= max_len:
        return [unit]
    pieces: list[str] = []
    current: list[str] = []
    cur_len = 0
    for word in unit.split():
        if len(word) > max_len:
            if current:
                pieces.append(" ".join(current))
                current = []
                cur_len = 0
            for start in range(0, len(word), max_len):
                pieces.append(word[start : start + max_len])
            continue
        add_len = len(word) + (1 if current else 0)
        if current and cur_len + add_len > max_len:
            pieces.append(" ".join(current))
            current = [word]
            cur_len = len(word)
        else:
            current.append(word)
            cur_len += add_len
    if current:
        pieces.append(" ".join(current))
    return pieces


def _split_long_section(body: str, *, max_chunk_chars: int, overlap_chars: int) -> list[str]:
    """Split oversized statutory sections on sentence/word boundaries with strictly bounded overlap."""
    if len(body) <= max_chunk_chars:
        return [body]

    raw_sentences = [s.strip() for s in _SENTENCE_SPLIT_RE.split(body) if s.strip()]
    units: list[str] = []
    for sent in raw_sentences or [body]:
        units.extend(_split_oversized_unit(sent, max_len=max_chunk_chars))

    segments: list[str] = []
    buf: list[str] = []
    buf_len = 0
    for unit in units:
        add_len = len(unit) + (1 if buf else 0)
        if buf and buf_len + add_len > max_chunk_chars:
            segments.append(" ".join(buf))
            max_ov_budget = min(overlap_chars, max_chunk_chars - len(unit) - 1)
            ov_buf: list[str] = []
            ov_len = 0
            if max_ov_budget > 0:
                for prev in reversed(buf):
                    needed = len(prev) + (1 if ov_buf else 0)
                    if ov_len + needed > max_ov_budget:
                        break
                    ov_buf.insert(0, prev)
                    ov_len += needed
            buf = [*ov_buf, unit]
            buf_len = sum(len(x) for x in buf) + max(0, len(buf) - 1)
        else:
            buf.append(unit)
            buf_len += add_len
    if buf:
        segments.append(" ".join(buf))
    return segments


def chunk_legal_document_by_structure(
    *,
    doc_id: str,
    raw_text: str,
    doc_title: str = "South Sudan Statutory Document",
    effective_from: str = "2024-12-02",
    effective_to: str | None = None,
    language: str = "en",
    audience: str = "PUBLIC",
    max_chunk_chars: int = 1800,
    overlap_chars: int = 180,
) -> list[LegalChunk]:
    """Chunk bilingual statutory text by Part/Chapter/Schedule and Section/Regulation/المادة hierarchy."""
    if max_chunk_chars < 120:
        raise ValueError("max_chunk_chars must be at least 120")
    safe_overlap = max(0, min(overlap_chars, max_chunk_chars // 3))

    current_part = "I"
    current_sec = "1"
    current_lines: list[str] = []
    chunks: list[LegalChunk] = []
    seen_ids: set[str] = set()

    def _flush() -> None:
        raw_body = " ".join(line.strip() for line in current_lines if line.strip()).strip()
        if not raw_body:
            return
        body = sanitise_ingestion_text(raw_body, doc_id=doc_id, audience=audience)
        norm_sec = current_sec.translate(_ARABIC_DIGITS_TRANS)
        safe_sec = re.sub(r"[^A-Za-z0-9_.-]+", "-", norm_sec).strip("-") or "1"
        norm_part = current_part.translate(_ARABIC_DIGITS_TRANS)
        base_anchor = f"Part-{norm_part}-Sec-{safe_sec}"

        segments = _split_long_section(
            body, max_chunk_chars=max_chunk_chars, overlap_chars=safe_overlap
        )
        total_segs = len(segments)
        for idx, seg_body in enumerate(segments, start=1):
            anchor = base_anchor if total_segs == 1 else f"{base_anchor}-P{idx}"
            ctx_header = f"[{doc_title} | {anchor} | Effective: {effective_from}]"
            digest = hashlib.sha256(f"{doc_id}:{anchor}:{seg_body}".encode()).hexdigest()
            slug = anchor.lower().replace("-", "_").replace(".", "_")
            candidate_id = (
                f"{doc_id}_{slug}_{digest[:8]}"
                if ("." in norm_sec or "-" in norm_sec or total_segs > 1)
                else f"{doc_id}_{slug}"
            )
            if candidate_id in seen_ids:
                candidate_id = f"{candidate_id}_{digest[:8]}"
            seen_ids.add(candidate_id)
            chunks.append(
                LegalChunk(
                    chunk_id=candidate_id,
                    doc_id=doc_id,
                    part=norm_part,
                    section=norm_sec,
                    section_anchor=anchor,
                    contextual_header=ctx_header,
                    content=seg_body,
                    checksum_sha256=digest,
                    indexed_text=f"{ctx_header}\n{seg_body}",
                    language=language,
                    effective_from=effective_from,
                    effective_to=effective_to,
                    audience=audience,
                    parent_section_anchor=base_anchor,
                )
            )

    for line in raw_text.splitlines():
        part_match = _PART_RE.match(line)
        if part_match:
            _flush()
            current_lines = [line]
            current_part = part_match.group(1).upper()
            continue

        sec_match = _SECTION_RE.match(line)
        if sec_match:
            _flush()
            current_lines = [line]
            current_sec = sec_match.group(1)
            continue

        current_lines.append(line)

    _flush()
    return chunks
