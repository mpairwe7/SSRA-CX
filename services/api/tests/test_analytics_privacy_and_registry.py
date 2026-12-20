from __future__ import annotations

import asyncio
import dataclasses
import hashlib
import json
import threading
from decimal import Decimal
from pathlib import Path
from typing import cast

import pytest
import yaml
from pydantic import ValidationError
from ssra_api.analytics_api.api import SubmitFeedbackRequest
from ssra_api.analytics_api.application import (
    MAX_FEEDBACK_ITEMS,
    record_user_feedback_use_case,
    reset_reference_feedback_store,
)
from ssra_api.analytics_api.domain.privacy_and_stats import (
    RegionalInsightCell,
    SuppressedInsightCell,
    build_hashed_audit_pack,
    suppress_small_cells,
    wilson_score_interval_95,
)
from ssra_api.analytics_api.infrastructure.ports import UnconfiguredAnalyticsWarehouseAdapter
from ssra_core import SSRAError

ROOT = Path(__file__).resolve().parents[3]


def test_wilson_score_interval_95_boundaries_and_validation() -> None:
    lo_zero, hi_zero = wilson_score_interval_95(0, 5)
    assert lo_zero == Decimal("0.0000")
    assert Decimal("0.4000") < hi_zero < Decimal("0.5000")

    lo_full, hi_full = wilson_score_interval_95(100_000, 100_000)
    assert lo_full < Decimal("1.0000")
    assert hi_full == Decimal("1.0000")

    lo_huge, hi_huge = wilson_score_interval_95(10**400, 10**400)
    assert lo_huge == Decimal("0.9999")
    assert lo_huge < Decimal("1.0000")
    assert hi_huge == Decimal("1.0000")

    with pytest.raises(ValueError):
        wilson_score_interval_95(0, 0)
    with pytest.raises(ValueError):
        wilson_score_interval_95(6, 5)
    with pytest.raises(ValueError):
        wilson_score_interval_95(-1, 5)
    with pytest.raises(ValueError):
        wilson_score_interval_95(cast(int, True), 5)
    with pytest.raises(ValueError):
        wilson_score_interval_95(cast(int, float("nan")), 10)
    with pytest.raises(ValueError):
        wilson_score_interval_95(5, cast(int, float("inf")))
    with pytest.raises(ValueError):
        wilson_score_interval_95(cast(int, 1.5), 5)


def test_suppress_small_cells_prevents_primary_sum_and_cross_margin_differencing() -> None:
    with pytest.raises(ValueError):
        suppress_small_cells([], k_min=1)
    with pytest.raises(ValueError):
        RegionalInsightCell("shk", "Upper Nile", -1, Decimal("0.9"), Decimal("4.0"))
    with pytest.raises(ValueError):
        RegionalInsightCell("shk", "Upper Nile", cast(int, True), Decimal("0.9"), Decimal("4.0"))
    with pytest.raises(ValueError):
        RegionalInsightCell(" ", "Upper Nile", 10, Decimal("0.9"), Decimal("4.0"))
    with pytest.raises(ValueError):
        SuppressedInsightCell(
            "en", "Juba", 10, Decimal("0.9"), Decimal("4.0"), True, "BELOW_K_THRESHOLD"
        )
    with pytest.raises(ValueError):
        SuppressedInsightCell(
            "en", "Juba", 10, Decimal("0.9"), Decimal("4.0"), False, "BELOW_K_THRESHOLD"
        )
    with pytest.raises(ValueError):
        SuppressedInsightCell("en", "Juba", None, None, None, True, None)
    with pytest.raises(ValueError):
        SuppressedInsightCell("en", "Juba", None, Decimal("0.9"), Decimal("4.0"), False, None)

    dup = [
        RegionalInsightCell("en", "Upper Nile", 10, Decimal("0.9"), Decimal("4.0")),
        RegionalInsightCell("EN", "upper nile ", 12, Decimal("0.8"), Decimal("4.1")),
    ]
    with pytest.raises(ValueError):
        suppress_small_cells(dup, k_min=5)

    group_sum_cells = [
        RegionalInsightCell("shk", "Upper Nile", 1, Decimal("1.0"), Decimal("4.0")),
        RegionalInsightCell("din", "Upper Nile", 1, Decimal("1.0"), Decimal("4.0")),
        RegionalInsightCell("en", "Upper Nile", 40, Decimal("0.9"), Decimal("4.2")),
    ]
    res_sum = suppress_small_cells(group_sum_cells, k_min=5)
    assert all(c.suppressed for c in res_sum)
    assert res_sum[2].suppression_reason == "COMPLEMENTARY_SUPPRESSION"

    cross_margin_cells = [
        RegionalInsightCell("shk", "Upper Nile", 3, Decimal("1.0"), Decimal("4.0")),
        RegionalInsightCell("en", "Upper Nile", 40, Decimal("0.9"), Decimal("4.2")),
        RegionalInsightCell("shk", "Juba", 20, Decimal("0.9"), Decimal("4.1")),
        RegionalInsightCell("en", "Juba", 100, Decimal("0.9"), Decimal("4.3")),
        RegionalInsightCell("ar", "Wau", 60, Decimal("0.9"), Decimal("4.2")),
        RegionalInsightCell("din", "Wau", 50, Decimal("0.9"), Decimal("4.4")),
    ]
    res_margin = suppress_small_cells(cross_margin_cells, k_min=5)
    by_pair = {(c.region, c.locale): c for c in res_margin}
    assert by_pair[("Upper Nile", "shk")].suppression_reason == "BELOW_K_THRESHOLD"
    assert by_pair[("Upper Nile", "en")].suppression_reason == "COMPLEMENTARY_SUPPRESSION"
    assert by_pair[("Juba", "shk")].suppression_reason == "COMPLEMENTARY_SUPPRESSION"
    assert by_pair[("Juba", "en")].suppression_reason == "COMPLEMENTARY_SUPPRESSION"
    assert not by_pair[("Wau", "ar")].suppressed
    assert not by_pair[("Wau", "din")].suppressed
    assert by_pair[("Upper Nile", "shk")].sample_size is None

    bridge_cells = [
        RegionalInsightCell("w", "A", 3, Decimal("0.9"), Decimal("4.0")),
        RegionalInsightCell("x", "A", 3, Decimal("0.9"), Decimal("4.0")),
        RegionalInsightCell("y", "A", 100, Decimal("0.9"), Decimal("4.0")),
        RegionalInsightCell("z", "A", 100, Decimal("0.9"), Decimal("4.0")),
        RegionalInsightCell("w", "B", 3, Decimal("0.9"), Decimal("4.0")),
        RegionalInsightCell("x", "B", 3, Decimal("0.9"), Decimal("4.0")),
        RegionalInsightCell("y", "B", 3, Decimal("0.9"), Decimal("4.0")),
        RegionalInsightCell("z", "B", 100, Decimal("0.9"), Decimal("4.0")),
        RegionalInsightCell("w", "C", 100, Decimal("0.9"), Decimal("4.0")),
        RegionalInsightCell("x", "C", 100, Decimal("0.9"), Decimal("4.0")),
        RegionalInsightCell("y", "C", 3, Decimal("0.9"), Decimal("4.0")),
        RegionalInsightCell("z", "C", 3, Decimal("0.9"), Decimal("4.0")),
        RegionalInsightCell("w", "D", 100, Decimal("0.9"), Decimal("4.0")),
        RegionalInsightCell("x", "D", 100, Decimal("0.9"), Decimal("4.0")),
        RegionalInsightCell("y", "D", 3, Decimal("0.9"), Decimal("4.0")),
        RegionalInsightCell("z", "D", 3, Decimal("0.9"), Decimal("4.0")),
    ]
    res_bridge = suppress_small_cells(bridge_cells, k_min=5)
    assert any(c.suppression_reason == "COMPLEMENTARY_SUPPRESSION" for c in res_bridge)
    assert sum(1 for c in res_bridge if c.suppressed) >= 10


def test_build_hashed_audit_pack_neutralizes_csv_and_handles_decimals() -> None:
    cell = RegionalInsightCell("en", "Juba", 25, Decimal("0.9200"), Decimal("4.5"))
    pack = build_hashed_audit_pack(
        [
            {
                **dataclasses.asdict(cell),
                "=cmd|' /C calc'!A0": " =1+1",
                "lf": "\n=1+1",
                "bom": "\ufeff=1+1",
                "fullwidth": "\uff1d1+1",
                "neg_int": -3,
                "neg_dec": Decimal("-0.5"),
                "empty": None,
            }
        ],
        query_id="qry_test_001",
        as_of_juba="2026-12-20T06:00:00+02:00",
        k_threshold=5,
        suppressed_cells=0,
        snapshot_version="2026.10.1",
        rubric_version="2026.12.2",
    )
    expected = hashlib.sha256(pack.canonical_json.encode("utf-8")).hexdigest()
    assert pack.sha256_digest == expected
    assert pack.csv_text.startswith("# query_id=qry_test_001 ")
    assert "'=cmd|' /C calc'!A0" in pack.csv_text
    assert "' =1+1" in pack.csv_text
    assert "'\n=1+1" in pack.csv_text
    assert "'\ufeff=1+1" in pack.csv_text
    assert "'\uff1d1+1" in pack.csv_text
    assert ",-3," in pack.csv_text
    assert "'-3" not in pack.csv_text
    assert ",-0.5," in pack.csv_text
    assert "None" not in pack.csv_text
    assert '"0.9200"' in pack.canonical_json

    with pytest.raises(ValueError):
        build_hashed_audit_pack(
            [{"a": 1}],
            query_id="q,=1+1,",
            as_of_juba="2026-12-20T06:00:00+02:00",
            k_threshold=5,
            suppressed_cells=0,
            snapshot_version="2026.10.1",
            rubric_version="2026.12.2",
        )

    with pytest.raises(ValueError):
        build_hashed_audit_pack(
            [{"a": 1}],
            query_id="q\n=INJECTED",
            as_of_juba="2026-12-20T06:00:00+02:00",
            k_threshold=5,
            suppressed_cells=0,
            snapshot_version="2026.10.1",
            rubric_version="2026.12.2",
        )
    with pytest.raises(ValueError):
        build_hashed_audit_pack(
            [{"bad": float("nan")}],
            query_id="q1",
            as_of_juba="2026-12-20T06:00:00+02:00",
            k_threshold=5,
            suppressed_cells=0,
            snapshot_version="2026.10.1",
            rubric_version="2026.12.2",
        )
    with pytest.raises(ValueError):
        build_hashed_audit_pack(
            [{"bad": Decimal("NaN")}],
            query_id="q1",
            as_of_juba="2026-12-20T06:00:00+02:00",
            k_threshold=5,
            suppressed_cells=0,
            snapshot_version="2026.10.1",
            rubric_version="2026.12.2",
        )
    with pytest.raises(TypeError):
        build_hashed_audit_pack(
            [{"bad": object()}],
            query_id="q1",
            as_of_juba="2026-12-20T06:00:00+02:00",
            k_threshold=5,
            suppressed_cells=0,
            snapshot_version="2026.10.1",
            rubric_version="2026.12.2",
        )
    with pytest.raises(ValueError):
        build_hashed_audit_pack(
            [{cast(str, 123): "x"}],
            query_id="q1",
            as_of_juba="2026-12-20T06:00:00+02:00",
            k_threshold=5,
            suppressed_cells=0,
            snapshot_version="2026.10.1",
            rubric_version="2026.12.2",
        )
    with pytest.raises(ValueError):
        build_hashed_audit_pack(
            [],
            query_id="q1",
            as_of_juba="2026-12-20T06:00:00+02:00",
            k_threshold=1,
            suppressed_cells=0,
            snapshot_version="2026.10.1",
            rubric_version="2026.12.2",
        )
    with pytest.raises(ValueError):
        build_hashed_audit_pack(
            [],
            query_id="q1",
            as_of_juba="2026-12-20T06:00:00+02:00",
            k_threshold=5,
            suppressed_cells=-1,
            snapshot_version="2026.10.1",
            rubric_version="2026.12.2",
        )


def test_warehouse_adapter_fails_closed_503() -> None:
    adapter = UnconfiguredAnalyticsWarehouseAdapter()
    with pytest.raises(SSRAError) as exc:
        asyncio.run(adapter.fetch_regional_insights(window_hours=24, k_min=5))
    assert exc.value.status_code == 503
    assert "OQ-013" in str(exc.value)


def test_feedback_store_bounded_lru_thread_safe_and_request_length_capped() -> None:
    reset_reference_feedback_store()
    first = record_user_feedback_use_case(
        conversation_id="conv_0", csat=5, reason="ACCURATE", locale="en"
    )
    dup = record_user_feedback_use_case(
        conversation_id="conv_0", csat=5, reason="ACCURATE", locale="en"
    )
    assert dup.feedback_id == first.feedback_id

    for i in range(1, MAX_FEEDBACK_ITEMS + 2):
        record_user_feedback_use_case(
            conversation_id=f"conv_{i}", csat=5, reason="ACCURATE", locale="en"
        )
    evicted = record_user_feedback_use_case(
        conversation_id="conv_0", csat=5, reason="ACCURATE", locale="en"
    )
    assert evicted.feedback_id != first.feedback_id

    ids: list[str] = []
    barrier = threading.Barrier(4)

    def _submit() -> None:
        barrier.wait()
        item = record_user_feedback_use_case(
            conversation_id="conv_race", csat=5, reason="ACCURATE", locale="en"
        )
        ids.append(item.feedback_id)

    threads = [threading.Thread(target=_submit) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(ids)) == 1

    with pytest.raises(ValidationError):
        SubmitFeedbackRequest(conversation_id="x" * 129, csat=5, reason="ACCURATE", locale="en")
    with pytest.raises(ValidationError):
        SubmitFeedbackRequest(conversation_id="c1", csat=5, reason="ACCURATE", locale="x" * 33)


def test_metrics_registry_and_dashboard_parity() -> None:
    registry = yaml.safe_load((ROOT / "analytics" / "metrics-registry.yaml").read_text("utf-8"))
    gates = yaml.safe_load((ROOT / "evals" / "rubrics" / "launch-gates.yaml").read_text("utf-8"))
    assert registry["timezone"] == "Africa/Juba"
    assert registry["open_question"] == "OQ-013"
    assert registry["rubric_version"] == gates["version"]

    by_id = {m["id"]: m for m in registry["metrics"]}
    assert by_id["numeric_accuracy"]["slo_min"] == gates["gates"]["numeric_accuracy_min"]
    assert by_id["citation_precision"]["slo_min"] == gates["gates"]["citation_precision_min"]
    assert by_id["groundedness"]["slo_min"] == gates["gates"]["groundedness_min"]
    assert by_id["abstention_f1"]["slo_min"] == gates["gates"]["abstention_f1_min"]
    assert "12(3)(d)" not in by_id["human_override_rate"]["governance_ref"]
    assert by_id["chat_p95_response_time_ms"]["denominator"] is None

    dashboard = json.loads(
        (ROOT / "infra" / "observability" / "dashboards" / "ssra-cx-overview.json").read_text(
            "utf-8"
        )
    )
    assert dashboard["timezone"] == "Africa/Juba"
    assert len(dashboard["panels"]) == 13
    occupied: set[tuple[int, int]] = set()
    for panel in dashboard["panels"]:
        gp = panel["gridPos"]
        assert gp["x"] >= 0 and gp["x"] + gp["w"] <= 24 and gp["h"] > 0
        for x in range(gp["x"], gp["x"] + gp["w"]):
            for y in range(gp["y"], gp["y"] + gp["h"]):
                assert (x, y) not in occupied, f"Overlapping panel grid cell {(x, y)}"
                occupied.add((x, y))
        assert "12(3)(d)" not in panel["title"]
