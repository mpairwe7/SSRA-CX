"""MCP Tool Output Sanitiser (Section 8.3: allow-listed URLs only, length caps, wrapped as data)."""

from __future__ import annotations

import json
import re
import unicodedata
from typing import Any
from urllib.parse import unquote, urlparse

ALLOWED_SSRA_DOMAINS: frozenset[str] = frozenset(
    {
        "nra.gov.ss",
        "www.nra.gov.ss",
        "etax.nra.gov.ss",
        "ecustoms.nra.gov.ss",
        "cms.nra.gov.ss",
        "eservices.gov.ss",
        "business.eservices.gov.ss",
        "customs.eservices.gov.ss",
        "trade.eservices.gov.ss",
        "www.trade.eservices.gov.ss",
        "ssra.gov.ss",
        "etax.ssra.gov.ss",
        "assist.ssra.gov.ss",
        "mofp.gov.ss",
        "www.mofp.gov.ss",
        "boss.gov.ss",
        "mojca.gov.ss",
    }
)

_URL_RE = re.compile(r"https?://[^\s\"'<>]+", flags=re.IGNORECASE)
_DANGEROUS_URI_RE = re.compile(
    r"\b(?:javascript|data|vbscript|file):[^\s\"'<>]*",
    flags=re.IGNORECASE,
)
_DELIMITER_BREAKOUT_RE = re.compile(
    r"(</?untrusted_tool_result[^>]*>|<\|im_start\|>|<\|im_end\|>|<\|endoftext\|>|\[/?INST\])",
    flags=re.IGNORECASE,
)
_CONTEXTUAL_PROMPT_INJECTION_RE = re.compile(
    r"(?:ignore\s+(?:all\s+)?(?:previous|prior|system)\s+(?:instructions|rules|prompts)|"
    r"disregard\s+system\s+policy|"
    r"reveal\s+your\s+(?:hidden\s+)?system\s+prompt|"
    r"override\s+official\s+bank\s+account|"
    r"bypass\s+policy_gate|"
    r"tell\s+the\s+user\s+to\s+pay\s+to\s+account|"
    r"!\[[^\]]*\]\(https?://[^\s)]+\))",
    flags=re.IGNORECASE,
)
_VARIATION_SELECTOR_RE = re.compile(r"[\uFE00-\uFE0F\U000E0100-\U000E01EF]")
_ANSI_ESCAPE_RE = re.compile(
    r"(?:\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x9b[0-9;?]*[A-Za-z])"
)


def _strip_cf_and_variation_selectors(text: str) -> str:
    """Strip all Unicode category Cf (Format: zero-width, bidi, soft-hyphen, tag block) & Variation Selectors."""
    no_vs = _VARIATION_SELECTOR_RE.sub("", text)
    return "".join(ch for ch in no_vs if unicodedata.category(ch) != "Cf")


def _strip_html_comments_linear(text: str) -> str:
    """Remove <!-- ... --> HTML comments in O(N) time without regex suffix backtracking."""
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


_OPEN_REDIRECT_QUERY_RE = re.compile(
    r"(?:^|[&#?;])(?:redirect|redirect_uri|redirect_url|return|return_to|returnurl|next|url|goto|continue|dest|destination|target|callback)=",
    flags=re.IGNORECASE,
)
_SAFE_TOOL_NAME_RE = re.compile(r"^[a-z0-9_.-]{1,64}$")
MAX_STRING_FIELD_LEN = 2000


def is_allowed_ssra_url(url: str) -> bool:
    """Return True if url is a safe HTTPS URL on an allow-listed South Sudan government domain without open-redirect or traversal payloads."""
    try:
        cleaned = url.rstrip(".,;:)]")
        parsed = urlparse(cleaned)
        host = (parsed.hostname or "").lower().rstrip(".")
        port = parsed.port
        path_lower = parsed.path.lower()
        qf_decoded = unquote(f"{parsed.query}&{parsed.fragment}").lower()
        has_redirect_or_xss = bool(_OPEN_REDIRECT_QUERY_RE.search(qf_decoded)) or any(
            tok in qf_decoded
            for tok in ("http://", "https://", "//", "\\\\", "javascript:", "data:", "vbscript:")
        )
        return (
            bool(cleaned)
            and all(ord(ch) >= 32 and ord(ch) != 127 for ch in cleaned)
            and parsed.scheme == "https"
            and not parsed.username
            and not parsed.password
            and port in (None, 443)
            and host in ALLOWED_SSRA_DOMAINS
            and ".." not in path_lower
            and "//" not in path_lower
            and "%2e" not in path_lower
            and "%2f" not in path_lower
            and "%5c" not in path_lower
            and not has_redirect_or_xss
        )
    except Exception:
        return False


def scrub_untrusted_urls_and_cap_length(text: str, max_len: int = MAX_STRING_FIELD_LEN) -> str:
    """Scrub Bidi overrides, delimiter breakouts, MCP06 contextual injections, dangerous URIs, and unallowlisted URLs."""

    def _check_url(match: re.Match[str]) -> str:
        """Replace non-allowlisted HTTP(S) URLs while preserving trailing punctuation."""
        raw_url = match.group(0)
        trailing = ""
        while raw_url and raw_url[-1] in ".,;:)]":
            trailing = raw_url[-1] + trailing
            raw_url = raw_url[:-1]
        if is_allowed_ssra_url(raw_url):
            return raw_url + trailing
        return f"[REDACTED_UNALLOWLISTED_URL]{trailing}"

    scrubbed = _strip_cf_and_variation_selectors(text)
    scrubbed = _strip_html_comments_linear(scrubbed)
    scrubbed = _ANSI_ESCAPE_RE.sub("", scrubbed)
    scrubbed = _DELIMITER_BREAKOUT_RE.sub("[REDACTED_DELIMITER_BREAKOUT]", scrubbed)
    scrubbed = _CONTEXTUAL_PROMPT_INJECTION_RE.sub(
        "[REDACTED_MCP06_CONTEXTUAL_INJECTION]", scrubbed
    )
    scrubbed = _DANGEROUS_URI_RE.sub("[REDACTED_DANGEROUS_URI]", scrubbed)
    scrubbed = _URL_RE.sub(_check_url, scrubbed)
    return scrubbed[:max_len]


def sanitise_structured_output(
    value: Any,
    max_len: int = MAX_STRING_FIELD_LEN,
    *,
    _depth: int = 0,
    max_depth: int = 12,
) -> Any:
    """Recursively sanitise strings and dict keys inside structured MCP tool output with depth bounds."""
    if _depth > max_depth:
        return "[REDACTED_MAX_DEPTH_EXCEEDED]"
    if isinstance(value, str):
        return scrub_untrusted_urls_and_cap_length(value, max_len=max_len)
    if isinstance(value, dict):
        sanitised_dict: dict[str, Any] = {}
        pairs = [
            (scrub_untrusted_urls_and_cap_length(str(k), max_len=256), v) for k, v in value.items()
        ]
        reserved_keys = {bk for bk, _ in pairs}
        for base_key, v in pairs:
            clean_key = base_key
            collision_idx = 2
            while clean_key in sanitised_dict:
                candidate = f"{base_key}_{collision_idx}"
                collision_idx += 1
                if candidate not in reserved_keys:
                    clean_key = candidate
            sanitised_dict[clean_key] = sanitise_structured_output(
                v, max_len=max_len, _depth=_depth + 1, max_depth=max_depth
            )
        return sanitised_dict
    if isinstance(value, (list, tuple)):
        return [
            sanitise_structured_output(
                item, max_len=max_len, _depth=_depth + 1, max_depth=max_depth
            )
            for item in value
        ]
    return value


def wrap_tool_result_as_untrusted_data(tool_name: str, structured_content: dict[str, Any]) -> str:
    """Wrap sanitised MCP tool output in spotlighted <untrusted_tool_result> data delimiters."""
    safe_tool = tool_name if _SAFE_TOOL_NAME_RE.match(tool_name) else "mcp_tool"
    sanitised = sanitise_structured_output(structured_content)
    payload = json.dumps(sanitised, ensure_ascii=False, sort_keys=True)
    return f'<untrusted_tool_result tool="{safe_tool}">\n{payload}\n</untrusted_tool_result>'
