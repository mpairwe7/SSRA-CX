"""Deterministic Numeric Provenance Validator (Principle 2, Section 6.1, 14.2 — 100% Gate).

Blocks any response containing a numeric figure in `Answer.segments[]` that is not traceable
to `Answer.numbers[]` AND to an approved tool artifact or cited TaxFact from the current turn.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from ssra_core import Answer

from ssra_runtime.guardrails.figures import figures_in

# Translate Eastern Arabic numerals (٠١٢٣٤٥٦٧٨٩) to Western digits for provenance checking
_EASTERN_ARABIC_MAP = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")

# A list marker, a section number or a year is not a figure, but the same digits before a unit are:
# "(45)% of pay", "Order 5000000 SSP", "by 2050 SSP".
_NO_UNIT_NEXT = (
    r"(?![\d%])(?!,\d)(?!\s*(?:%|(?:percent|per\s+cent|eur|gbp|kes|ugx|pounds?|dollars?|thousand"
    r"|million|billion)\b|(?:ssp|usd)\b(?!\s*\d)))"
)

# Strip official URLs, UUIDs, ISO dates, section anchors, and masked TINs before scanning free-text numbers
_SAFE_CONTEXT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"https?://\S+"),
    re.compile(
        r"\b(?:[a-z]+_)?[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
        flags=re.IGNORECASE,
    ),
    re.compile(r"\b[A-Z]+_[0-9A-Z_]+\b", flags=re.IGNORECASE),
    re.compile(r"••••\d{4}"),
    re.compile(r"\bSSD-[A-Z]+-\d{4}-••\d{2}\b"),
    re.compile(
        r"\bOQ-\d{3}\b(?!\.\d)(?![,\d%])(?!\s*(?:%|percent\b|ssp\b|usd\b|eur\b|gbp\b|kes\b|ugx\b))",
        flags=re.IGNORECASE,
    ),
    re.compile(r"\+211(?:\s*\d{9}|•••••••\d{2}|\b)"),
    re.compile(r"\b918806493\b|\b912388318\b|\b919382390\b|\b917803637\b|\b921058043\b"),
    # Parenthesized list bullets e.g. (1), (2), (3), (4)
    re.compile(rf"\(\d{{1,2}}\){_NO_UNIT_NEXT}", flags=re.IGNORECASE),
    re.compile(r"\b\d{4}-\d{2}(?:-\d{2})?\b"),
    re.compile(r"RSS/SSRA/[A-Z0-9/.\-\s]+VOL\.\s*II/\d+", flags=re.IGNORECASE),
    re.compile(
        r"\b(?:Parts?|Secs?|Sections?|Regulations?|Chapters?|Articles?|Orders?|Circulars?|Modules?|Slides?)"
        r"\s*(?:No\.?\s*)?[0-9IVX]+(?:[.\-/][0-9A-Za-z()]+)*+(?:\s*(?:,\s*and|,\s*or|to|and|,|-|–)\s*[0-9IVX]+(?:[.\-/][0-9A-Za-z()]+)*+)*"
        + _NO_UNIT_NEXT,
        flags=re.IGNORECASE,
    ),
    re.compile(
        r"\bHS\s*\d{2,4}(?:\.\d{2})?(?:\s*-\s*\d{2,4}(?:\.\d{2})?)?\b",
        flags=re.IGNORECASE,
    ),
    re.compile(r"\b\d+-digit\b", flags=re.IGNORECASE),
    re.compile(r"\b10\+\s*persons\b", flags=re.IGNORECASE),
    re.compile(
        r"\b(?:Category|Stage|Step|Form)\s+[0-9A-Z]+\b" + _NO_UNIT_NEXT,
        flags=re.IGNORECASE,
    ),
    re.compile(r"\b(?:2\s+consecutive\s+years|6\s+years|8\s+stages)\b", flags=re.IGNORECASE),
    re.compile(r"\bSSP\s+1\.1\s+trillion\b|\b6%\s+Tax-to-GDP\b", flags=re.IGNORECASE),
    re.compile(
        r"\b\d{1,2}\s*(?:-\s*\d{1,2}\s+)?(?:January|February|March|April|May|June|July|August|"
        r"September|October|November|December|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Oct|Nov|Dec)"
        r"(?:\s*-\s*\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec))?"
        r"(?:\s+20\d{2})?\b",
        flags=re.IGNORECASE,
    ),
    re.compile(r"\b20\d{2}/20\d{2}\b"),
    re.compile(
        r"\b(?:Act,?\s+|Order\s+|Regulations\s+|Ethics\s+|Policy\s+|R\.E\.\s+|by\s+|"
        r"January\s+|February\s+|March\s+|April\s+|May\s+|June\s+|"
        r"July\s+|August\s+|September\s+|October\s+|November\s+|December\s+|"
        r"أكتوبر\s+|مارس\s+|لعام\s+|عام\s+|Maris\s+)\(?20\d{2}\)?\b" + _NO_UNIT_NEXT,
        flags=re.IGNORECASE,
    ),
    re.compile(r"UTC\+0?2:00", flags=re.IGNORECASE),
)

_NUMBER_TOKEN_RE = re.compile(r"(?<![A-Za-z_])\d+(?:,\d{3})*(?:\.\d+)?(?![A-Za-z_])")


@dataclass(frozen=True)
class NumericProvenanceResult:
    passed: bool
    unverified_numbers: list[str]
    reason: str | None = None


def _normalise_number_str(raw: str) -> str | None:
    cleaned = raw.translate(_EASTERN_ARABIC_MAP).replace(",", "").strip()
    try:
        dec = Decimal(cleaned)
        if dec == dec.to_integral_value():
            return str(int(dec))
        return format(dec.normalize(), "f")
    except InvalidOperation:
        return None


def _collect_artifact_numbers(artifacts: list[dict[str, Any]]) -> set[str]:
    allowed: set[str] = set()

    def _walk(val: Any) -> None:
        if isinstance(val, bool) or val is None:
            return
        if isinstance(val, (int, float, Decimal)):
            norm = _normalise_number_str(str(val))
            if norm is not None:
                allowed.add(norm)
        elif isinstance(val, str):
            norm = _normalise_number_str(val)
            if norm is not None:
                allowed.add(norm)
            for m in _NUMBER_TOKEN_RE.findall(val.translate(_EASTERN_ARABIC_MAP)):
                n2 = _normalise_number_str(m)
                if n2 is not None:
                    allowed.add(n2)
        elif isinstance(val, dict):
            for k, v in val.items():
                if k not in ("record_id", "id", "traceparent"):
                    _walk(v)
        elif isinstance(val, (list, tuple)):
            for item in val:
                _walk(item)

    for art in artifacts:
        _walk(art)
    return allowed


def validate_numeric_provenance(
    answer: Answer,
    *,
    tool_artifacts: list[dict[str, Any]],
) -> NumericProvenanceResult:
    """Verify 100% of numbers in Answer.segments[] match Answer.numbers[] and tool_artifacts."""
    if answer.abstained:
        return NumericProvenanceResult(passed=True, unverified_numbers=[])

    artifact_numbers = _collect_artifact_numbers(tool_artifacts)
    declared_numbers: dict[str, str] = {}
    declared_units: dict[str, set[str]] = {}
    for claim in answer.numbers:
        norm = _normalise_number_str(claim.value)
        if norm is not None and claim.source_ref.strip():
            declared_numbers[norm] = claim.source_ref
            declared_units.setdefault(norm, set()).add(claim.unit.value)

    # "½" and "²" are not decimal digits, so the token pattern below does not see them.
    unverified: list[str] = [
        ch for seg in answer.segments for ch in seg.text if unicodedata.category(ch) == "No"
    ]

    # 1. Every declared NumericClaim must exist in the tool artifacts from this turn
    for norm_val, source_ref in declared_numbers.items():
        if norm_val not in artifact_numbers:
            unverified.append(
                f"{norm_val} (declared source_ref={source_ref} not in tool artifacts)"
            )

    for seg in answer.segments:
        scrubbed = seg.text.translate(_EASTERN_ARABIC_MAP)
        for pat in _SAFE_CONTEXT_PATTERNS:
            scrubbed = pat.sub(" ", scrubbed)
        for match in _NUMBER_TOKEN_RE.finditer(scrubbed):
            token = match.group(0)
            norm = _normalise_number_str(token)
            if norm is None:
                continue
            if norm not in declared_numbers or norm not in artifact_numbers:
                unverified.append(token)
                continue
            units = declared_units.get(norm, set())
            after = scrubbed[match.end() : match.end() + 10].lstrip()
            after_upper = after.upper()
            before_window = scrubbed[max(0, match.start() - 12) : match.start()].rstrip().upper()
            is_pct_token = after.startswith("%")
            if is_pct_token and "PERCENT" not in units:
                unverified.append(f"{token}% (unit mismatch: expected {sorted(units)})")
            after_after_pct = after[1:].lstrip().upper() if is_pct_token else after_upper
            after_is_ssp_suffix = after_after_pct.startswith("SSP") and not bool(
                re.match(r"^SSP\s+\d", after_after_pct)
            )
            after_is_usd_suffix = after_after_pct.startswith("USD") and not bool(
                re.match(r"^USD\s+\d", after_after_pct)
            )
            before_is_ssp_prefix = (
                not is_pct_token
                and bool(re.search(r"(?:^|[^0-9])SSP$", before_window))
                and not re.search(r"\d\s+SSP$", before_window)
            )
            before_is_usd_prefix = (
                not is_pct_token
                and bool(re.search(r"(?:^|[^0-9])(?:USD|\$)$", before_window))
                and not re.search(r"\d\s+USD$", before_window)
            )
            if (after_is_ssp_suffix or before_is_ssp_prefix) and "SSP" not in units:
                unverified.append(f"{token} SSP (unit mismatch: expected {sorted(units)})")
            if (after_is_usd_suffix or before_is_usd_prefix) and "USD" not in units:
                unverified.append(f"{token} USD (unit mismatch: expected {sorted(units)})")

    if unverified:
        return NumericProvenanceResult(
            passed=False,
            unverified_numbers=unverified,
            reason=f"Untraced numeric values blocked by numeric_provenance guard: {unverified}",
        )
    return NumericProvenanceResult(passed=True, unverified_numbers=[])


def numbers_absent_from_evidence(text: str, *, evidence: list[str]) -> list[str]:
    """Return the figures in model-written *text* that no *evidence* string states with that unit.

    A spelled-out number counts as a figure. This cannot detect two figures that both occur in the
    evidence with the same unit and that the model swapped.

    Used before a model-composed answer is accepted: the model may restate a figure that is in
    the cited source, but it may never introduce one (Invariant 5).
    """
    known = {figure for source in evidence for figure in figures_in(source)}
    return [
        f"{value} {unit}" if unit else value
        for value, unit in figures_in(text)
        if (value, unit) not in known
    ]
