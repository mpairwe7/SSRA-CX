"""Case & Handoff SLA timer evaluation in Africa/Juba business hours (Section 10.2, 17 & OQ-010)."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from ssra_core import JUBA_TZ, juba_now

SLA_HOURS_BY_PRIORITY: dict[str, int] = {
    "CRITICAL": 2,
    "HIGH": 4,
    "NORMAL": 24,
    "LOW": 48,
}

DEFAULT_OFFICE_OPEN_HOUR: int = 8
DEFAULT_OFFICE_CLOSE_HOUR: int = 17


@dataclass(frozen=True)
class CaseSlaEvaluation:
    case_id: str
    priority: str
    sla_due_eat: datetime
    is_breached: bool
    escalate_to_supervisor: bool


def _add_juba_business_hours(
    start_eat: datetime,
    hours: int,
    *,
    public_holidays: Collection[date] = (),
) -> datetime:
    holidays = frozenset(public_holidays)
    remaining = timedelta(hours=max(0, hours))
    cursor = start_eat

    def _next_workday_open(day: date) -> datetime:
        while day.weekday() >= 5 or day in holidays:
            day += timedelta(days=1)
        return datetime.combine(day, time(DEFAULT_OFFICE_OPEN_HOUR, 0), tzinfo=JUBA_TZ)

    while remaining > timedelta(0):
        if cursor.weekday() >= 5 or cursor.date() in holidays:
            cursor = _next_workday_open(cursor.date())
            continue
        day_open = datetime.combine(
            cursor.date(), time(DEFAULT_OFFICE_OPEN_HOUR, 0), tzinfo=JUBA_TZ
        )
        day_close = datetime.combine(
            cursor.date(), time(DEFAULT_OFFICE_CLOSE_HOUR, 0), tzinfo=JUBA_TZ
        )
        if cursor < day_open:
            cursor = day_open
        if cursor >= day_close:
            cursor = _next_workday_open(cursor.date() + timedelta(days=1))
            continue
        available_today = day_close - cursor
        if remaining <= available_today:
            return cursor + remaining
        remaining -= available_today
        cursor = _next_workday_open(cursor.date() + timedelta(days=1))
    return cursor


def evaluate_case_sla(
    *,
    case_id: str,
    priority: str,
    created_at_utc: datetime,
    now_utc: datetime | None = None,
    public_holidays: Collection[date] = (),
    business_hours_only: bool = True,
) -> CaseSlaEvaluation:
    created_eat = juba_now(created_at_utc)
    current_eat = juba_now(now_utc)
    hours = SLA_HOURS_BY_PRIORITY.get(priority.upper(), 24)
    due_eat = (
        _add_juba_business_hours(created_eat, hours, public_holidays=public_holidays)
        if business_hours_only
        else created_eat + timedelta(hours=hours)
    )
    breached = current_eat > due_eat
    return CaseSlaEvaluation(
        case_id=case_id,
        priority=priority.upper(),
        sla_due_eat=due_eat,
        is_breached=breached,
        escalate_to_supervisor=breached,
    )
