from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

from ssra_core import McpErrorCode, SSRAError

from ssra_api.analytics_api.domain.privacy_and_stats import SuppressedInsightCell


class AnalyticsWarehousePort(Protocol):
    async def fetch_regional_insights(
        self, *, window_hours: int, k_min: int
    ) -> Sequence[SuppressedInsightCell]: ...


class UnconfiguredAnalyticsWarehouseAdapter:
    async def fetch_regional_insights(
        self, *, window_hours: int, k_min: int
    ) -> Sequence[SuppressedInsightCell]:
        del window_hours, k_min
        raise SSRAError(
            McpErrorCode.UPSTREAM_UNAVAILABLE,
            "Analytics warehouse is unconfigured pending OQ-013 approval.",
            status_code=503,
        )
