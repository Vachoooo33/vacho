"""What a budget or date change does to the month, before making it (0.61).

month end = spent so far + everything else that is on, each until its own end + this one's daily budget x its days

Used by the Meta writer (bigger budget jumps, new dates) and by the agenda (stepped increases). Everything is the
platform's own spend, without local taxes. What cannot be read comes back as None and the caller decides: a jump over the daily
limit is never allowed on a guess."""
from __future__ import annotations

import calendar
import math
from datetime import date, datetime, time
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from .dates import ended, meta_time
from .errors import RateLimitError, VachoError


LIVE_FIELDS = ("id,effective_status,daily_budget,lifetime_budget,budget_remaining,account_id,start_time,end_time,"
               "campaign{id,effective_status,daily_budget,lifetime_budget,budget_remaining,start_time,stop_time}")


def _others(client, s, currency: str, skip: str, now: datetime, last: datetime) -> tuple[float, float] | None:
    """Everything else that is ON → (what it can spend a day now, what it can spend until the month's last minute), each
    thing until its own end. CBO campaigns count once, and only while one of their ad sets runs. A lifetime budget
    spends what it has left, spread over the days to its end. None if Meta does not answer."""
    from .brief import _money
    try:
        sets = client.get_all(f"{s.meta_account}/adsets", {"fields": LIVE_FIELDS, "limit": 500})
    except RateLimitError:
        raise
    except VachoError:
        return None
    acc, live = s.meta_account.removeprefix("act_"), {}
    for a in sets:
        if str(a.get("account_id", acc)) != acc or a.get("effective_status") != "ACTIVE" or ended(a.get("end_time"), now):
            continue
        camp = a.get("campaign") or {}
        shared = bool(_money(camp.get("daily_budget"), currency) or _money(camp.get("lifetime_budget"), currency))
        if shared and camp.get("effective_status", "ACTIVE") != "ACTIVE":
            continue
        payer = camp if shared else a
        end = meta_time(a.get("end_time")) or (meta_time(camp.get("stop_time")) if shared else None)
        if str(payer.get("id")) == str(skip):
            continue
        ends = live.setdefault(str(payer.get("id")), (payer, []))[1]
        ends.append(end)
    daily = total = 0.0
    for payer, ends in live.values():
        end = None if None in ends else max(ends)
        begin = max(now, meta_time(payer.get("start_time")) or now)
        until = min(end, last) if end else last
        days = max(0.0, (until - begin).total_seconds() / 86400)
        amount = _money(payer.get("daily_budget"), currency)
        if amount:
            total += amount * math.ceil(days - 1e-6)
        else:
            remaining = payer.get("budget_remaining")
            left = _money(payer.get("lifetime_budget") if remaining in (None, "") else remaining, currency) or 0.0
            span = max((end - begin).total_seconds() / 86400, 1.0) if end else max(days, 1.0)
            amount = left / span
            total += min(left, amount * days)
        daily += amount if begin <= now else 0.0
    return round(daily, 2), round(total, 2)


def project(reg, s, client, obj: dict, new_daily: float, currency: str, *, old_daily: float | None = None,
            end_time=None, steps: list[float] | None = None, own: float | None = None,
            now: datetime | None = None) -> dict:
    """`client`: a Meta reader (get/get_all). `obj`: the ad set or campaign as read. `end_time`: its end after the
    change (default: the one it has). `steps`: daily budgets of the next days, for a stepped increase. `own`: what this
    one will spend until the month ends, when it is not a daily budget.
    → {spent, other_daily, days, projection, plan, pct, over, plan_note}"""
    from .brief import _plan_meta, _spent
    tz = ZoneInfo(s.timezone)
    now = now or datetime.now(tz)
    today = now.astimezone(tz).date()
    last = date(today.year, today.month, calendar.monthrange(today.year, today.month)[1])
    month = today.strftime("%Y-%m")
    spent = _spent(SimpleNamespace(get=client.get, read=client), s.meta_account, month, today)
    others = _others(client, s, currency, obj.get("id"), now, datetime.combine(last, time(23, 59, 59), tzinfo=tz))
    plan, note = _plan_meta(reg, s.client, month)
    days = (last - today).days + 1
    until = meta_time(end_time if end_time is not None else obj.get("end_time"))
    begins = meta_time(obj.get("start_time"))
    first = max(today, begins.astimezone(tz).date()) if begins else today
    own_last = min(last, until.astimezone(tz).date()) if until else last
    own_days = max(0, (own_last - first).days + 1)
    amounts = list(steps or [new_daily])
    if own is None:
        own = sum(amounts[min(i, len(amounts) - 1)] for i in range(own_days))
    proj = None if spent is None or others is None else round(spent + others[1] + own, 2)
    return {"month": month, "spent": spent, "other_daily": others[0] if others else None, "days_left": days,
            "own_days": own_days, "projection": proj, "plan": plan,
            "pct": round(proj / plan * 100) if proj is not None and plan else None,
            "over": bool(plan is not None and proj is not None and proj > plan + 0.5),
            **({"plan_note": note} if plan is None and note else {})}


def words(p: dict, currency: str) -> str:
    """One line for the preview."""
    if p["projection"] is None:
        return "Month projection: could not read the account's spend."
    tail = "no plan saved for the month" if p["plan"] is None else \
        f"plan {currency} {p['plan']:.2f}" + (f" ({p['pct']}%)" if p["pct"] is not None else "")
    return f"Month projection: {currency} {p['projection']:.2f}, {tail}."
