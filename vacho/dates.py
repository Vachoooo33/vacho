"""Date range parsing.

Decision: we resolve every preset to explicit start/end dates ourselves instead
of passing platform presets (Meta 'last_7d', GAQL 'LAST_7_DAYS'...). Each
platform defines presets slightly differently; explicit dates guarantee that
Meta, GA4 and Google Ads are compared over exactly the same window.

Convention: last_Nd = the N full days ending yesterday (today is incomplete
and would bias spend/CPA downwards).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .errors import InputError

PRESET_DAYS = {"last_7d": 7, "last_14d": 14, "last_15d": 15, "last_28d": 28, "last_30d": 30, "last_90d": 90}
CUSTOM_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\s*(?:\.\.|:|/|,)\s*(\d{4}-\d{2}-\d{2})$")
SUPPORTED = sorted([*PRESET_DAYS, "today", "yesterday", "this_month", "last_month"]) + [
    "YYYY-MM-DD..YYYY-MM-DD"
]


@dataclass(frozen=True)
class DateRange:
    start: date
    end: date
    label: str

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def as_dict(self) -> dict:
        return {"start": self.start.isoformat(), "end": self.end.isoformat(),
                "label": self.label, "days": self.days}

    @property
    def interval(self) -> str:
        """ISO-8601 interval, used as `date` when rows are aggregated over the range."""
        return f"{self.start.isoformat()}/{self.end.isoformat()}"


def today_in(tz: str) -> date:
    return datetime.now(ZoneInfo(tz)).date()


def parse_date_range(value: str, today: date | None = None, tz: str = "America/Lima") -> DateRange:
    value = (value or "").strip().lower()
    today = today or today_in(tz)

    if value in PRESET_DAYS:
        end = today - timedelta(days=1)
        return DateRange(end - timedelta(days=PRESET_DAYS[value] - 1), end, value)
    if value == "today":
        return DateRange(today, today, value)
    if value == "yesterday":
        y = today - timedelta(days=1)
        return DateRange(y, y, value)
    if value == "this_month":
        return DateRange(today.replace(day=1), today, value)
    if value == "last_month":
        end = today.replace(day=1) - timedelta(days=1)
        return DateRange(end.replace(day=1), end, value)

    m = CUSTOM_RE.match(value)
    if m:
        try:
            start, end = date.fromisoformat(m.group(1)), date.fromisoformat(m.group(2))
        except ValueError as exc:
            raise InputError(f"Invalid date in '{value}': {exc}") from exc
        if start > end:
            raise InputError(f"Start date {start} is after end date {end}.")
        if end > today:
            raise InputError(f"End date {end} is in the future (today is {today}).")
        return DateRange(start, end, "custom")

    raise InputError(f"Unsupported date_range '{value}'. Use one of: {', '.join(SUPPORTED)}.")


def meta_time(v) -> datetime | None:
    """'2026-12-31T23:59:00-0500' as Meta sends it → aware datetime (None if empty or unreadable)."""
    if not v:
        return None
    try:
        t = datetime.fromisoformat(str(v))
    except ValueError:
        return None
    return t if t.tzinfo else None


def ended(end_time, now: datetime | None = None) -> bool:
    """An ad set past its end date: Meta still says ACTIVE, but it spends nothing (0.61)."""
    t = meta_time(end_time)
    return bool(t and t <= (now or datetime.now(t.tzinfo)))
