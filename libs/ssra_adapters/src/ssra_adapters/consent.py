"""Port to the record of who agreed to get messages (OQ-009)."""

from __future__ import annotations

from typing import Protocol

from ssra_core import McpErrorCode, SSRAError
from ssra_core.deployment import is_reference_mode


class NotificationConsentPort(Protocol):
    def has_consent(self, *, subject_ref: str, channel: str, purpose: str) -> bool:
        """Tell whether this taxpayer agreed to this purpose on this channel, and still does."""
        ...


class MockNotificationConsentAdapter:
    """Synthetic consents. Outside reference mode it refuses to answer, so that nothing is sent."""

    _GRANTED = frozenset({("sub_taxpayer_amina_01", "whatsapp", "FILING_REMINDERS")})

    def has_consent(self, *, subject_ref: str, channel: str, purpose: str) -> bool:
        if not is_reference_mode():
            raise SSRAError(
                McpErrorCode.UPSTREAM_UNAVAILABLE,
                "Messages are unavailable until SSRA approves the record of consents (OQ-009).",
                status_code=503,
            )
        return (subject_ref, channel, purpose) in self._GRANTED
