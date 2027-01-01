"""What a budget or date change does to the month, before making it (0.61).

month end = spent so far + days left x what else is on + this one's daily budget x the days it will still run

Used by the Meta writer (bigger budget jumps, new dates) and by the agenda (stepped increases). Everything is the
platform's own spend, without local taxes. What cannot be read comes back as None and the caller decides: a jump over the daily
limit is never allowed on a guess."""
from __future__ import annotations

import calendar
from datetime import date, datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from .dates import ended, meta_time


def project(reg, s, client, obj: dict, new_daily: float, currency: str, *, old_daily: float | None = None,
            end_time=None, steps: list[float] | None = None, now: datetime | None = None) -> dict:
    """`client`: a Meta reader (get/get_all). `obj`: the ad set or campaign as read. `end_time`: its end after the
    change (default: the one it has). `steps`: daily budgets of the next days, for a stepped increase.
    → {spent, other_daily, days, projection, plan, pct, over, plan_note}"""
    from .brief import _committed, _plan_meta, _spent
    tz = ZoneInfo(s.timezone)
    now = now or datetime.now(tz)
    today = now.astimezone(tz).date()
    last = date(today.year, today.month, calendar.monthrange(today.year, today.month)[1])
    month = today.strftime("%Y-%m")
    meta = SimpleNamespace(get=client.get, read=client)
    spent, on = _spent(meta, s.meta_account, month, today), _committed(meta, s, currency)
    plan, note = _plan_meta(reg, s.client, month)
    days = (last - today).days + 1
    counted = obj.get("effective_status") == "ACTIVE" and not ended(obj.get("end_time"), now)
    other = None if on is None else max(0.0, round(on - ((old_daily or 0.0) if counted else 0.0), 2))
    until = meta_time(end_time if end_time is not None else obj.get("end_time"))
    own_days = days if not until else max(0, min(days, (until.astimezone(tz).date() - today).days + 1))
    amounts = list(steps or [new_daily])
    own = sum(amounts[min(i, len(amounts) - 1)] for i in range(own_days))
    proj = None if spent is None or other is None else round(spent + days * other + own, 2)
    return {"month": month, "spent": spent, "other_daily": other, "days_left": days, "own_days": own_days,
            "projection": proj, "plan": plan, "pct": round(proj / plan * 100) if proj is not None and plan else None,
            "over": bool(plan is not None and proj is not None and proj > plan + 0.5),
            **({"plan_note": note} if plan is None and note else {})}


def words(p: dict, currency: str) -> str:
    """One line for the preview."""
    if p["projection"] is None:
        return "Month projection: could not read the account's spend."
    tail = "no plan saved for the month" if p["plan"] is None else \
        f"plan {currency} {p['plan']:.2f}" + (f" ({p['pct']}%)" if p["pct"] is not None else "")
    return f"Month projection: {currency} {p['projection']:.2f}, {tail}."
