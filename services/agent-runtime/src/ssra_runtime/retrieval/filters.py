"""Metadata, Snapshot, Approval-State & Bi-Temporal ACL filters for hybrid retrieval (Section 7, OWASP LLM08)."""

from __future__ import annotations

from datetime import date
from typing import Any


def _parse_iso_date_fail_closed(raw: object) -> date | None:
    """Parse an ISO-8601 date string safely, returning None on missing or malformed values."""
    if raw is None:
        return None
    text = str(raw).strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def filter_published_chunks(
    chunks: list[dict[str, Any]],
    *,
    snapshot_version: str,
    as_of: date,
    audience: str = "PUBLIC",
) -> list[dict[str, Any]]:
    """Fail-closed metadata filter enforcing snapshot version, PUBLISHED approval, audience ACL, and bi-temporal window."""
    out: list[dict[str, Any]] = []
    expected_snapshot = snapshot_version.strip()
    for chk in chunks:
        # 1. Audience ACL check (fail closed when audience metadata is absent or non-matching)
        raw_audience = chk.get("audience")
        if (
            not isinstance(raw_audience, str)
            or raw_audience.strip().upper() != audience.strip().upper()
        ):
            continue

        # 2. Approval state check (fail closed unless explicitly PUBLISHED)
        approval_state = chk.get("approval_state")
        if not isinstance(approval_state, str) or approval_state.strip().upper() != "PUBLISHED":
            continue

        # 3. Snapshot version isolation (fail closed when snapshot_version is missing or mismatched)
        chk_snapshot = chk.get("snapshot_version")
        if expected_snapshot and (
            not isinstance(chk_snapshot, str) or chk_snapshot.strip() != expected_snapshot
        ):
            continue

        # 4. Supersession check: reject chunks marked as superseded
        if chk.get("superseded_by"):
            continue

        # 5. Bi-temporal valid-time window check (fail closed on missing or malformed effective_from)
        eff_from = _parse_iso_date_fail_closed(chk.get("effective_from"))
        if eff_from is None or eff_from > as_of:
            continue

        eff_to_raw = chk.get("effective_to")
        if eff_to_raw is not None and str(eff_to_raw).strip() != "":
            eff_to = _parse_iso_date_fail_closed(eff_to_raw)
            if eff_to is None or as_of > eff_to:
                continue

        out.append(chk)
    return out
