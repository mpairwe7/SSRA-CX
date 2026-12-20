from __future__ import annotations

import csv
import hashlib
import io
import json
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import ROUND_CEILING, ROUND_FLOOR, Decimal, localcontext
from typing import Literal, cast

_Z_95 = Decimal("1.959963984540054")
_FORMULA_CHARS = ("=", "+", "-", "@")
_RAW_CONTROL_PREFIXES = ("\t", "\r", "\n", "\v", "\f")
_QUANT_4 = Decimal("0.0001")


def _require_strict_int(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"{name} must be an integer (got {type(value).__name__})")
    return value


def _require_clean_meta(value: str, name: str) -> str:
    if not value or any(ch in value for ch in (",", '"', "\t", "\r", "\n", "\x00")):
        raise ValueError(
            f"{name} must be non-empty single-line text without CSV delimiters or control characters"
        )
    return value


@dataclass(frozen=True)
class RegionalInsightCell:
    locale: str
    region: str
    sample_size: int
    containment_rate: Decimal
    average_csat: Decimal

    def __post_init__(self) -> None:
        _require_strict_int(self.sample_size, "sample_size")
        if self.sample_size < 0:
            raise ValueError(f"sample_size must be >= 0, got {self.sample_size}")
        if not self.locale.strip() or not self.region.strip():
            raise ValueError("locale and region must be non-empty")


@dataclass(frozen=True)
class SuppressedInsightCell:
    locale: str
    region: str
    sample_size: int | None
    containment_rate: Decimal | None
    average_csat: Decimal | None
    suppressed: bool
    suppression_reason: Literal["BELOW_K_THRESHOLD", "COMPLEMENTARY_SUPPRESSION"] | None

    def __post_init__(self) -> None:
        if self.suppressed:
            if self.suppression_reason is None:
                raise ValueError("suppressed cell must include suppression_reason")
            if (
                self.sample_size is not None
                or self.containment_rate is not None
                or self.average_csat is not None
            ):
                raise ValueError("suppressed cell must clear numeric fields to None")
        else:
            if self.suppression_reason is not None:
                raise ValueError("unsuppressed cell must not set suppression_reason")
            if (
                self.sample_size is None
                or self.containment_rate is None
                or self.average_csat is None
            ):
                raise ValueError("unsuppressed cell must populate all numeric fields")


@dataclass(frozen=True)
class AuditPackExport:
    query_id: str
    as_of_juba: str
    k_threshold: int
    suppressed_cells: int
    snapshot_version: str
    rubric_version: str
    canonical_json: str
    csv_text: str
    sha256_digest: str


def wilson_score_interval_95(passes: int, total: int) -> tuple[Decimal, Decimal]:
    p_int = _require_strict_int(passes, "passes")
    n_int = _require_strict_int(total, "total")
    if n_int <= 0 or p_int < 0 or p_int > n_int:
        raise ValueError(f"Expected 0 <= passes <= total and total > 0, got {p_int}/{n_int}")
    with localcontext() as ctx:
        ctx.prec = max(64, len(str(n_int)) * 2 + 32)
        n = Decimal(n_int)
        p = Decimal(p_int) / n
        z2 = _Z_95 * _Z_95
        denom = Decimal(1) + z2 / n
        center = (p + z2 / (Decimal(2) * n)) / denom
        variance = (p * (Decimal(1) - p)) / n + z2 / (Decimal(4) * n * n)
        margin = (_Z_95 * variance.sqrt()) / denom
        lo = max(Decimal(0), center - margin).quantize(_QUANT_4, rounding=ROUND_FLOOR)
        hi = min(Decimal(1), center + margin).quantize(_QUANT_4, rounding=ROUND_CEILING)
    return (lo, hi)


def suppress_small_cells(
    cells: Sequence[RegionalInsightCell],
    *,
    k_min: int = 5,
) -> list[SuppressedInsightCell]:
    threshold = _require_strict_int(k_min, "k_min")
    if threshold < 2:
        raise ValueError("k_min must be >= 2 for k-anonymity protection")

    norm_keys: list[tuple[str, str]] = []
    seen_keys: set[tuple[str, str]] = set()
    for cell in cells:
        key = (cell.region.strip().casefold(), cell.locale.strip().casefold())
        if key in seen_keys:
            raise ValueError(f"Duplicate (region, locale) cell encountered: {key}")
        seen_keys.add(key)
        norm_keys.append(key)

    reasons: dict[int, Literal["BELOW_K_THRESHOLD", "COMPLEMENTARY_SUPPRESSION"]] = {}
    for idx, cell in enumerate(cells):
        if cell.sample_size < threshold:
            reasons[idx] = "BELOW_K_THRESHOLD"

    by_region: dict[str, list[int]] = {}
    by_locale: dict[str, list[int]] = {}
    for idx, (region_key, locale_key) in enumerate(norm_keys):
        by_region.setdefault(region_key, []).append(idx)
        by_locale.setdefault(locale_key, []).append(idx)

    def _find_bridge() -> tuple[int, set[str], set[str]] | None:
        adj: dict[str, set[str]] = {}
        for idx in reasons:
            r_node = f"r:{norm_keys[idx][0]}"
            c_node = f"c:{norm_keys[idx][1]}"
            adj.setdefault(r_node, set()).add(c_node)
            adj.setdefault(c_node, set()).add(r_node)
        for idx in sorted(reasons):
            r_node = f"r:{norm_keys[idx][0]}"
            c_node = f"c:{norm_keys[idx][1]}"
            seen: set[str] = {r_node}
            stack = [r_node]
            while stack:
                cur = stack.pop()
                for nxt in adj.get(cur, ()):
                    if (cur == r_node and nxt == c_node) or (cur == c_node and nxt == r_node):
                        continue
                    if nxt not in seen:
                        seen.add(nxt)
                        stack.append(nxt)
            if c_node not in seen:
                comp_c: set[str] = {c_node}
                stack = [c_node]
                while stack:
                    cur = stack.pop()
                    for nxt in adj.get(cur, ()):
                        if (cur == r_node and nxt == c_node) or (cur == c_node and nxt == r_node):
                            continue
                        if nxt not in comp_c:
                            comp_c.add(nxt)
                            stack.append(nxt)
                return (idx, seen, comp_c)
        return None

    changed = True
    while changed:
        changed = False
        for indices in (*by_region.values(), *by_locale.values()):
            suppressed = [i for i in indices if i in reasons]
            if not suppressed:
                continue
            unsuppressed = [i for i in indices if i not in reasons]
            if not unsuppressed:
                continue
            suppressed_sum = sum(cells[i].sample_size for i in suppressed)
            if len(suppressed) == 1 or suppressed_sum < threshold:
                smallest = min(
                    unsuppressed,
                    key=lambda i: (cells[i].sample_size, norm_keys[i][1], norm_keys[i][0]),
                )
                reasons[smallest] = "COMPLEMENTARY_SUPPRESSION"
                changed = True
        if not changed:
            bridge = _find_bridge()
            if bridge is not None:
                _, comp_r, comp_c = bridge
                cross_candidates = [
                    i
                    for i in range(len(cells))
                    if i not in reasons
                    and (
                        (f"r:{norm_keys[i][0]}" in comp_r and f"c:{norm_keys[i][1]}" in comp_c)
                        or (f"c:{norm_keys[i][1]}" in comp_r and f"r:{norm_keys[i][0]}" in comp_c)
                    )
                ]
                if cross_candidates:
                    chosen = min(
                        cross_candidates,
                        key=lambda i: (cells[i].sample_size, norm_keys[i][1], norm_keys[i][0]),
                    )
                    reasons[chosen] = "COMPLEMENTARY_SUPPRESSION"
                    changed = True

    output: list[SuppressedInsightCell] = []
    for idx, cell in enumerate(cells):
        reason = reasons.get(idx)
        if reason is not None:
            output.append(
                SuppressedInsightCell(
                    locale=cell.locale,
                    region=cell.region,
                    sample_size=None,
                    containment_rate=None,
                    average_csat=None,
                    suppressed=True,
                    suppression_reason=reason,
                )
            )
        else:
            output.append(
                SuppressedInsightCell(
                    locale=cell.locale,
                    region=cell.region,
                    sample_size=cell.sample_size,
                    containment_rate=cell.containment_rate,
                    average_csat=cell.average_csat,
                    suppressed=False,
                    suppression_reason=None,
                )
            )
    return output


def _neutralize_csv_cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        return str(value)
    text = str(value)
    if text.startswith(_RAW_CONTROL_PREFIXES):
        return f"'{text}"
    normalized = unicodedata.normalize("NFKC", text)
    trimmed = normalized
    while trimmed and (unicodedata.category(trimmed[0])[0] in {"Z", "C"} or trimmed[0] == "\ufeff"):
        trimmed = trimmed[1:]
    if trimmed.startswith(_FORMULA_CHARS):
        return f"'{text}"
    return text


def _json_default(value: object) -> str:
    if isinstance(value, Decimal):
        if not value.is_finite():
            raise ValueError(f"Non-finite Decimal cannot be serialized: {value!r}")
        return str(value)
    raise TypeError(f"Unsupported audit-pack value type: {type(value).__name__}")


def build_hashed_audit_pack(
    rows: Sequence[Mapping[str, object]],
    *,
    query_id: str,
    as_of_juba: str,
    k_threshold: int,
    suppressed_cells: int,
    snapshot_version: str,
    rubric_version: str,
) -> AuditPackExport:
    threshold = _require_strict_int(k_threshold, "k_threshold")
    suppressed_count = _require_strict_int(suppressed_cells, "suppressed_cells")
    if threshold < 2:
        raise ValueError("k_threshold must be >= 2")
    if suppressed_count < 0:
        raise ValueError("suppressed_cells must be >= 0")

    clean_query_id = _require_clean_meta(query_id, "query_id")
    clean_as_of = _require_clean_meta(as_of_juba, "as_of_juba")
    clean_snapshot = _require_clean_meta(snapshot_version, "snapshot_version")
    clean_rubric = _require_clean_meta(rubric_version, "rubric_version")

    normalized_rows: list[dict[str, object]] = []
    for row in rows:
        clean_row: dict[str, object] = {}
        for k, v in row.items():
            raw_key = cast(object, k)
            if not isinstance(raw_key, str):
                raise ValueError(
                    f"Audit-pack row keys must be strings, got {type(raw_key).__name__}"
                )
            clean_row[raw_key] = v
        normalized_rows.append(clean_row)

    payload = {
        "query_id": clean_query_id,
        "as_of_juba": clean_as_of,
        "k_threshold": threshold,
        "suppressed_cells": suppressed_count,
        "snapshot_version": clean_snapshot,
        "rubric_version": clean_rubric,
        "rows": normalized_rows,
    }
    canonical_json = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
        default=_json_default,
    )
    digest = hashlib.sha256(canonical_json.encode("utf-8")).hexdigest()

    buf = io.StringIO()
    buf.write(
        f"# query_id={clean_query_id} as_of_juba={clean_as_of} k_threshold={threshold} "
        f"suppressed_cells={suppressed_count} snapshot={clean_snapshot} "
        f"rubric={clean_rubric} sha256={digest}\n"
    )
    if normalized_rows:
        raw_fieldnames = sorted({k for row in normalized_rows for k in row})
        safe_fieldnames = [_neutralize_csv_cell(k) for k in raw_fieldnames]
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(safe_fieldnames)
        for row in normalized_rows:
            writer.writerow([_neutralize_csv_cell(row.get(k, "")) for k in raw_fieldnames])

    return AuditPackExport(
        query_id=clean_query_id,
        as_of_juba=clean_as_of,
        k_threshold=threshold,
        suppressed_cells=suppressed_count,
        snapshot_version=clean_snapshot,
        rubric_version=clean_rubric,
        canonical_json=canonical_json,
        csv_text=buf.getvalue(),
        sha256_digest=digest,
    )
