"""What a person reads after the check of a sender, an account or an address.

The warning of a fraud must always reach the person, also when the section behind it is not published.
The output guard lets it pass without a source only if it is the text of this module.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from ssra_core import ChannelName, LocaleCode, fit_text

from ssra_runtime.safety_replies import channel_guidance
from ssra_runtime.schemas import ToolArtifact

_CHECKS = ("verify_payment_account", "verify_sender")


def find_channel_check(artifacts: Iterable[ToolArtifact]) -> dict[str, Any] | None:
    """Return the result of the check that this turn answers with, if there was one."""
    return next((a.structured_content for a in artifacts if a.tool in _CHECKS), None)


def is_warning(check: Mapping[str, Any]) -> bool:
    return check["status"] == "UNVERIFIED_OR_SCAM"


def channel_check_text(
    check: Mapping[str, Any], *, locale: LocaleCode, channel: ChannelName, max_len: int
) -> str:
    opening = f"{check['status']}: "
    guidance = channel_guidance(
        identifier=check["identifier"],
        status=check["status"],
        guidance=check["guidance"],
        locale=locale,
        channel=channel,
        max_len=max_len - len(opening),
    )
    return fit_text(f"{opening}{guidance}", fits=lambda text: len(text) <= max_len).text
