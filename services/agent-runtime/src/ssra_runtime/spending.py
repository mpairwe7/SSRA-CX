"""What model calls cost today, counted for all gateway processes together (ADR-055).

Before a call, its highest possible cost is added, and the call is refused if a limit would be passed.
Afterwards the sum is corrected to the real cost. So two calls at the same time cannot both use the
last of the money, and a call that reports no cost counts in full.
"""

from __future__ import annotations

import logging
import math
import os
import time
from dataclasses import dataclass, replace
from datetime import datetime
from zoneinfo import ZoneInfo

from ssra_core import McpErrorCode, SSRAError
from ssra_core.deployment import is_reference_mode
from ssra_core.observability import record_gateway_spend
from ssra_security import SharedState

DEFAULT_DAILY_USD_CAP = 150.0
DEFAULT_DAILY_TOKENS_PER_CONVERSATION = 100_000

_log = logging.getLogger("ssra.spending")
_NAMESPACE = "spend"
_NANO = 1_000_000_000
# Longer than a day, so that no counter ends while its day still runs somewhere.
_KEPT_SECONDS = 2 * 86_400
_REREAD_SECONDS = 2.0


def juba_date() -> str:
    return datetime.now(ZoneInfo("Africa/Juba")).date().isoformat()


def _amount(name: str, value_set: str | None) -> float | None:
    """Return a setting that is a number from 0 up, or None if it is empty."""
    raw = (value_set or "").strip()
    if not raw:
        return None
    try:
        value = float(raw)
    except ValueError:
        value = math.nan
    if not (math.isfinite(value) and value >= 0):
        raise SSRAError(
            McpErrorCode.UPSTREAM_UNAVAILABLE,
            f"{name} must be a number from 0 up",
            status_code=503,
        )
    return value


@dataclass(frozen=True)
class TokenPrices:
    """Price of 1,000 tokens in USD."""

    read: float
    written: float

    @classmethod
    def from_env(cls) -> TokenPrices:
        """Read both prices. Outside reference mode a missing one is an error and not 0."""
        prices: list[float] = []
        settings = {
            "SSRA_LLM_INPUT_COST_PER_1K_USD": os.environ.get("SSRA_LLM_INPUT_COST_PER_1K_USD"),
            "SSRA_LLM_OUTPUT_COST_PER_1K_USD": os.environ.get("SSRA_LLM_OUTPUT_COST_PER_1K_USD"),
        }
        for name, value in settings.items():
            price = _amount(name, value)
            if price is None and not is_reference_mode():
                raise SSRAError(
                    McpErrorCode.UPSTREAM_UNAVAILABLE,
                    f"{name} is not set. Write 0 if the model costs nothing per token.",
                    status_code=503,
                )
            prices.append(price or 0.0)
        return cls(read=prices[0], written=prices[1])

    def cost(self, tokens_read: int, tokens_written: int) -> float:
        return (tokens_read * self.read + tokens_written * self.written) / 1000


@dataclass(frozen=True)
class Reservation:
    """The most that a call can cost. It counts in full until `settle` says what it really was."""

    day: str
    conversation: str
    tokens: int
    nano_usd: int


class DailySpending:
    """The money of all model calls and the tokens of each conversation, per day in Juba."""

    def __init__(
        self,
        state: SharedState,
        *,
        daily_usd_cap: float | None = None,
    ) -> None:
        cap = daily_usd_cap
        if cap is None:
            cap = _amount(
                "SSRA_GATEWAY_DAILY_USD_CAP", os.environ.get("SSRA_GATEWAY_DAILY_USD_CAP")
            )
        self.daily_usd_cap = DEFAULT_DAILY_USD_CAP if cap is None else cap
        limit = _amount(
            "SSRA_LLM_DAILY_TOKENS_PER_CONVERSATION",
            os.environ.get("SSRA_LLM_DAILY_TOKENS_PER_CONVERSATION"),
        )
        self.daily_tokens_per_conversation = int(
            DEFAULT_DAILY_TOKENS_PER_CONVERSATION if limit is None else limit
        )
        self._state = state
        self._cap_nano = round(self.daily_usd_cap * _NANO)
        self._known = (juba_date(), 0.0)
        self._asked_at: float | None = None
        self._publish(0)

    def _publish(self, nano_usd: int, day: str | None = None) -> float:
        usd = nano_usd / _NANO
        self._known = (day or juba_date(), usd)
        record_gateway_spend(daily_spend_usd=usd, daily_usd_cap=self.daily_usd_cap)
        return usd

    def _add(self, key: str, amount: int) -> int:
        return self._state.add_until_quiet(_NAMESPACE, key, amount, _KEPT_SECONDS)

    def spent_usd(self) -> float:
        """Return the sum of today, as far as this process can know it. It never fails."""
        day, now = juba_date(), time.monotonic()
        is_old = self._asked_at is None or now - self._asked_at >= _REREAD_SECONDS
        if is_old or self._known[0] != day:
            self._asked_at = now
            try:
                return self._publish(self._add(f"usd:{day}", 0), day)
            except SSRAError:
                if self._known[0] != day:
                    return self._publish(0, day)
        return self._known[1]

    def is_cap_reached(self) -> bool:
        return self.spent_usd() >= self.daily_usd_cap

    def reserve(self, usd: float, *, conversation: str = "", tokens: int = 0) -> Reservation:
        """Count the most that a call can cost, or refuse the call with `RATE_LIMITED`."""
        wanted = Reservation(juba_date(), conversation, tokens, round(usd * _NANO))
        after = self._add(f"usd:{wanted.day}", wanted.nano_usd)
        if after > self._cap_nano or after - wanted.nano_usd >= self._cap_nano:
            self._publish(self._add(f"usd:{wanted.day}", -wanted.nano_usd), wanted.day)
            raise SSRAError(
                McpErrorCode.RATE_LIMITED,
                f"Daily gateway spend cap ({self.daily_usd_cap} USD) exceeded",
                status_code=429,
            )
        self._publish(after, wanted.day)
        if tokens:
            try:
                total = self._add(f"tokens:{wanted.day}:{conversation}", tokens)
            except SSRAError:
                self.settle(replace(wanted, tokens=0), usd=0.0)
                raise
            if total > self.daily_tokens_per_conversation:
                self.settle(wanted, usd=0.0, tokens=0)
                raise SSRAError(
                    McpErrorCode.RATE_LIMITED,
                    "This conversation has used its model tokens for today",
                    status_code=429,
                )
        return wanted

    def settle(self, reserved: Reservation, *, usd: float, tokens: int = 0) -> None:
        """Replace the highest possible cost by the real one. A silent store keeps the highest."""
        try:
            spent = self._add(f"usd:{reserved.day}", round(usd * _NANO) - reserved.nano_usd)
            self._publish(spent, reserved.day)
            if reserved.tokens:
                key = f"tokens:{reserved.day}:{reserved.conversation}"
                self._add(key, tokens - reserved.tokens)
        except SSRAError as exc:
            _log.warning("spending_not_settled code=%s", exc.code.value)
