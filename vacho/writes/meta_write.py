"""Guarded Meta writes: status (ACTIVE/PAUSED), daily budget and an ad set's dates only.

Guardrail layers (each one alone would block a bad write):
1. Tools are not registered unless VACHO_ENABLE_WRITES=true.
2. Separate write token (ads_management), must differ from the read token.
3. MetaWriteClient.post() accepts ONLY {status, daily_budget, start_time, end_time}, and
   status only ACTIVE/PAUSED. There is no delete method; DELETED/ARCHIVED are refused.
4. The entity must belong to the client's configured ad account.
5. dry_run=True by default (shows before/after); executing requires
   dry_run=False AND confirm=True AND a non-empty reason.
6. Budget increase capped at +N% a day (default 20) vs the start-of-day budget. Since 0.61 a cut is
   never stopped (it only warns), and one increase at a time can pass the cap with override_limit=True
   when the user says yes to that amount: never over the month's approved plan, never in an automatic
   run, and with a second confirmation above +50% or when there is no plan to compare with.
7. Every executed/failed write is logged to the CSV changelog, then read back
   from the API to report the real "after".
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta
from typing import Any, Callable
from zoneinfo import ZoneInfo

import requests

from ..dates import ended, meta_time
from ..errors import (APIError, GuardrailError, InputError, LostAnswer, RateLimitError, VachoError,
                      may_have_landed)
from ..retry import call_with_retry
from ..sources.meta_http import MetaReadClient, _Retryable, _retry_delay, parse_meta_error
from .changelog import Changelog

ENTITY_FIELDS = {
    "campaign": "id,name,status,effective_status,account_id,daily_budget,lifetime_budget,budget_remaining",
    "adset": "id,name,status,effective_status,account_id,campaign_id,daily_budget,lifetime_budget,budget_remaining,"
             "start_time,end_time",
    "ad": "id,name,status,effective_status,account_id,adset_id",
}
ALLOWED_STATUS = {"ACTIVE", "PAUSED"}
# Meta stores budgets in the currency's minimum unit. Most currencies → cents
# (offset 100); these have offset 1 (no decimals). Getting this wrong would
# multiply a COP/CLP budget by 100, so we read the account currency first.
OFFSET_1 = {"CLP", "COP", "CRC", "HUF", "ISK", "IDR", "JPY", "KRW", "PYG", "TWD", "VND"}
ALLOWED_PARAMS = {"status", "daily_budget", "start_time", "end_time"}
HIGH_RISK_PCT = 50.0  # an increase above this asks for a second confirmation
WHEN_RX = re.compile(r"^(\d{4}-\d{2}-\d{2})(?:[ T](\d{2}:\d{2}))?$")


def when(text: str, tz: ZoneInfo, end: bool) -> datetime:
    """'2027-01-15' or '2027-01-15 18:30' in the account's time zone. A day alone is its last minute for an end
    date and its first for a start date."""
    m = WHEN_RX.match((text or "").strip())
    try:
        d = date.fromisoformat(m.group(1))
        t = time.fromisoformat(m.group(2)) if m.group(2) else (time(23, 59) if end else time(0, 0))
    except (AttributeError, ValueError) as exc:
        raise InputError(f"Invalid date '{text}'. Use YYYY-MM-DD or YYYY-MM-DD HH:MM.", platform="Meta") from exc
    return datetime.combine(d, t, tzinfo=tz)


class MetaWriteClient(MetaReadClient):
    """Reads (for before/after) + a POST restricted to an allow-list. No DELETE."""

    def post(self, object_id: str, params: dict[str, Any]) -> dict:
        bad = set(params) - ALLOWED_PARAMS
        if bad:
            raise GuardrailError(f"Refusing to write fields {sorted(bad)}; allowed: "
                                 f"{sorted(ALLOWED_PARAMS)}.", platform="Meta")
        if "status" in params and params["status"] not in ALLOWED_STATUS:
            raise GuardrailError(f"Status '{params['status']}' not allowed (no delete/archive).",
                                 platform="Meta")
        if not object_id.isdigit():
            raise InputError(f"Invalid Meta object id '{object_id}'.", platform="Meta")
        url = f"{self.base}/{object_id}"

        def once() -> dict:
            try:
                resp = self._session.post(url, data={**params, **self._auth}, timeout=self._timeout)
            except requests.RequestException as exc:
                # Network errors on writes are NOT retried: the write may have landed.
                raise LostAnswer(f"Network error during write (state unknown, re-check entity): "
                                 f"{exc}", platform="Meta") from exc
            if resp.status_code >= 400:
                err = parse_meta_error(resp)
                if isinstance(err, RateLimitError):  # throttled = not applied, safe to retry
                    raise _Retryable(err, _retry_delay(resp))
                raise err
            return resp.json()

        try:
            return call_with_retry(once, lambda e: (isinstance(e, _Retryable), getattr(e, "delay", None)),
                                   max_attempts=3, sleep=self._sleep)
        except _Retryable as r:
            raise r.err from None


def real_budgets(obj: dict) -> dict:
    """Meta may send "0" for the kind of budget an object does not have: that is no budget."""
    return {**obj, **{f: None for f in ("daily_budget", "lifetime_budget") if str(obj.get(f) or "0") == "0" and f in obj}}


def _later(a: datetime | None, b: datetime | None) -> bool:
    """Does `a` end after `b`? None = no end."""
    return b is not None and (a is None or a > b)


class MetaWriter:
    """`month(client, obj, new_daily, currency, **how)`: the month's projection against the plan
    (month_guard.project). Without it (no registry behind) a jump over the cap is simply not possible."""

    def __init__(self, client: MetaWriteClient, account: str, changelog: Changelog, client_name: str,
                 max_budget_change_pct: float = 20.0, month: Callable[..., dict] | None = None):
        self.client, self.account, self.log = client, account, changelog
        self.client_name, self.max_pct, self.month = client_name, max_budget_change_pct, month

    # ------------------------------------------------------------------ helpers
    def _fetch(self, entity_type: str, entity_id: str) -> dict:
        if entity_type not in ENTITY_FIELDS:
            raise InputError(f"entity_type must be one of {sorted(ENTITY_FIELDS)}.", platform="Meta")
        if not str(entity_id).isdigit():
            raise InputError(f"Invalid Meta id '{entity_id}'.", platform="Meta")
        obj = self.client.get(str(entity_id), {"fields": ENTITY_FIELDS[entity_type]})
        expected = self.account.removeprefix("act_")
        if str(obj.get("account_id")) != expected:
            raise GuardrailError(f"{entity_type} {entity_id} belongs to ad account "
                                 f"{obj.get('account_id')}, not this client's ({expected}).",
                                 platform="Meta")
        return real_budgets(obj)

    @staticmethod
    def _gate(dry_run: bool, confirm: bool, reason: str) -> None:
        if not dry_run and not confirm:
            raise GuardrailError("Execution requires confirm=True. Run with dry_run=True first, "
                                 "review before/after, then call again with dry_run=False, "
                                 "confirm=True.", platform="Meta")
        if not dry_run and not (reason or "").strip():
            raise GuardrailError("A `reason` is required to execute a change (it goes to the "
                                 "changelog).", platform="Meta")

    def _execute(self, entity_type, obj, field, before, after, reason, params, action,
                 fmt=lambda v: v) -> dict:
        base = dict(client=self.client_name, platform="meta", entity_type=entity_type,
                    entity_id=obj["id"], entity_name=obj.get("name"), action=action, field=field,
                    before=before, reason=reason.strip())
        raw, lost = None, None
        try:
            self.client.post(obj["id"], params)
        except Exception as exc:
            if not may_have_landed(exc):
                self.log.append(**base, after=after, status="failed", error=str(exc))
                raise
            lost = exc
        try:
            raw = self.client.get(obj["id"], {"fields": ENTITY_FIELDS[entity_type]}).get(field)
        except VachoError:
            if lost:  # nobody knows: it counts for today's limit, just in case
                self.log.append(**base, after=after, status="unknown", error=str(lost))
                raise lost from None
            self.log.append(**base, after=after, status="executed", error="not read back")
            return {"executed": True, "verified_after": None, "logged_to": str(self.log.path),
                    "note": "Meta took it, but it could not be read back: look at it in a minute."}
        if lost and str(raw) != str(params[field]):
            self.log.append(**base, after=after, status="failed", error=str(lost))
            raise lost
        actual = fmt(raw)
        self.log.append(**base, after=actual, status="executed")
        return {"executed": True, "verified_after": actual, "logged_to": str(self.log.path)}

    # ------------------------------------------------------------------ actions
    def set_status(self, entity_type: str, entity_id: str, status: str, *, dry_run: bool = True,
                   confirm: bool = False, reason: str = "") -> dict:
        status = (status or "").strip().upper()
        if status not in ALLOWED_STATUS:
            raise GuardrailError(f"status must be ACTIVE or PAUSED, got '{status}'. Deleting or "
                                 "archiving is not allowed.", platform="Meta")
        self._gate(dry_run, confirm, reason)
        obj = self._fetch(entity_type, entity_id)
        preview = {"entity_type": entity_type, "entity_id": obj["id"], "name": obj.get("name"),
                   "field": "status", "before": obj.get("status"), "after": status,
                   "effective_status_now": obj.get("effective_status"), "dry_run": dry_run}
        past = self._ended_sets(entity_type, obj) if status == "ACTIVE" else []
        if past:
            preview["ended"] = past
            preview["ended_warning"] = (
                "ACTIVE but past its end date: " + "; ".join(f"{x['name']} ended {x['end_time']}" for x in past[:5])
                + ". Turning it on will not make it spend: change the date with meta_set_schedule.")
        if obj.get("status") == status:
            return {**preview, "no_op": True, "message": f"Already {status}; nothing to do."}
        if status == "ACTIVE" and obj.get("effective_status") not in (None, "PAUSED", "ACTIVE"):
            preview["warning"] = (f"Parent/review state is {obj.get('effective_status')}; activating "
                                  "this entity may not make it deliver.")
        if dry_run:
            return {**preview, "message": "Dry run. To apply: dry_run=False, confirm=True, reason=..."}
        action = "pause" if status == "PAUSED" else "activate"
        return {**preview, **self._execute(entity_type, obj, "status", obj.get("status"), status,
                                           reason, {"status": status}, action)}

    def _ended_sets(self, entity_type: str, obj: dict) -> list[dict]:
        """The ad sets of this entity whose end date passed: Meta says ACTIVE and they spend nothing (0.61)."""
        try:
            if entity_type == "adset":
                sets = [obj]
            elif entity_type == "ad":
                sets = [self.client.get(str(obj["adset_id"]), {"fields": "id,name,end_time"})] if obj.get("adset_id") else []
            else:
                sets = [a for a in self.client.get_all(f"{obj['id']}/adsets", {
                    "fields": "id,name,status,end_time", "limit": 200}) if a.get("status", "ACTIVE") == "ACTIVE"]
        except VachoError:
            return []  # a warning is a bonus: it never stops the change
        return [{"id": a.get("id"), "name": a.get("name"), "end_time": a.get("end_time")}
                for a in sets if ended(a.get("end_time"))]

    def _account(self) -> tuple[str, int, ZoneInfo | None]:
        """→ (currency, minor units per unit, the account's time zone)."""
        acc = self.client.get(self.account, {"fields": "currency,timezone_name"})
        currency = acc.get("currency") or ""
        try:
            tz = ZoneInfo(acc["timezone_name"]) if acc.get("timezone_name") else None
        except (KeyError, ValueError):
            tz = None
        return currency, 1 if currency.upper() in OFFSET_1 else 100, tz

    def set_daily_budget(self, entity_type: str, entity_id: str, new_daily_budget: float, *,
                         dry_run: bool = True, confirm: bool = False, reason: str = "",
                         override_limit: bool = False, confirm_high_risk: bool = False,
                         automatic: bool = False) -> dict:
        """new_daily_budget is in account currency major units (e.g. 150.50 PEN).
        Meta stores budgets in minor units (cents), converted here."""
        if entity_type not in ("campaign", "adset"):
            raise InputError("Budgets live on campaigns (CBO/Advantage+) or ad sets.", platform="Meta")
        if new_daily_budget is None or new_daily_budget <= 0:
            raise GuardrailError("Budget must be > 0. To stop spend, pause instead.", platform="Meta")
        if override_limit and automatic:
            raise GuardrailError("An automatic run never passes the daily limit.", platform="Meta")
        self._gate(dry_run, confirm, reason)
        obj = self._fetch(entity_type, entity_id)
        if not obj.get("daily_budget"):
            where = "a lifetime budget" if obj.get("lifetime_budget") else \
                "no budget at this level (CBO: budget is on the campaign; ABO: on the ad sets)"
            raise GuardrailError(f"{entity_type} {entity_id} has {where}; can't change daily budget.",
                                 platform="Meta")
        currency, k, _ = self._account()
        current = int(obj["daily_budget"])
        new = int(round(new_daily_budget * k))
        start_of_day = self.log.start_of_day_value(self.client_name, obj["id"], "daily_budget")
        baseline = int(round(float(start_of_day) * k)) if start_of_day else current
        change_pct = 100 * (new - baseline) / baseline
        hi = baseline * (1 + self.max_pct / 100)
        over_cap = change_pct > self.max_pct + 1e-9 and new > current
        preview = {
            "entity_type": entity_type, "entity_id": obj["id"], "name": obj.get("name"),
            "field": "daily_budget", "currency": currency, "before": current / k, "after": new / k,
            "start_of_day_budget": baseline / k, "change_vs_start_of_day_pct": round(change_pct, 1),
            "max_today_without_override": round(hi / k, 2), "dry_run": dry_run,
        }
        if new == current:
            return {**preview, "no_op": True, "message": "Budget unchanged; nothing to do."}
        warnings = []
        if entity_type == "adset" and ended(obj.get("end_time")):
            warnings.append(f"This ad set is past its end date ({obj.get('end_time')}): it spends nothing whatever its "
                            "budget. Change the date with meta_set_schedule.")
        if change_pct < -self.max_pct - 1e-9 and new < current:
            warnings.append(f"A cut of {change_pct:.0f}% applies at once and can restart Meta's learning. Today it can "
                            f"go back up to {baseline / k:.2f}; from tomorrow it goes up +{self.max_pct:g}% a day.")
        risk = None
        if over_cap:
            if not override_limit:
                raise GuardrailError(
                    f"Change of {change_pct:+.1f}% vs start-of-day budget {baseline / k:.2f} exceeds the "
                    f"+{self.max_pct:g}%/day limit. Allowed today: up to {hi / k:.2f}.",
                    platform="Meta", hint="Three ways: scale gradually (meta_ramp_budget does a step a day by itself), "
                                          "or, if the user says yes to this exact amount, override_limit=True. Big jumps "
                                          "also reset Meta's learning phase.")
            risk = self._jump_risk(obj, new / k, current / k, currency, change_pct)
            preview["risk"], preview["month"] = risk, risk.pop("month")
            if risk["second_confirmation"] and not dry_run and not confirm_high_risk:
                raise GuardrailError(f"{risk['why']} It needs the user's second yes to this exact amount: "
                                     "confirm_high_risk=True.", platform="Meta")
        if warnings:
            preview["warnings"] = warnings
        if dry_run:
            how = "dry_run=False, confirm=True, reason=..." + \
                (", override_limit=True" if risk else "") + \
                (", confirm_high_risk=True (ask the user twice)" if risk and risk["second_confirmation"] else "")
            return {**preview, "message": f"Dry run. To apply: {how}"}
        note = f"{reason.strip()} [override, {risk['level']} risk, {change_pct:+.0f}%]" if risk else reason
        return {**preview, **self._execute(entity_type, obj, "daily_budget", f"{current / k:.2f}",
                                           f"{new / k:.2f}", note, {"daily_budget": new},
                                           "change_daily_budget_override" if risk else "change_daily_budget",
                                           fmt=lambda v: f"{int(v) / k:.2f}" if v else v)}

    def _jump_risk(self, obj: dict, new: float, old: float, currency: str, pct: float) -> dict:
        """Medium up to +50%, high above. Blocked when it breaks the month's plan or that cannot be checked."""
        from ..month_guard import words
        m = self.month(self.client, obj, new, currency, old_daily=old) if self.month else None
        if not m or m["projection"] is None:
            raise GuardrailError("A jump over the daily limit needs the month's projection, and the account's spend "
                                 "could not be read. Try again in a few minutes.", platform="Meta")
        if m["over"]:
            raise GuardrailError(f"Not possible, not even with override: {words(m, currency)} Change the month's plan "
                                 "first if the client approved more.", platform="Meta")
        high, no_plan = pct > HIGH_RISK_PCT + 1e-9, m["plan"] is None
        why = (f"+{pct:.0f}% in one go: " + ("Meta very likely restarts learning and results can swing for days."
                                             if high else "Meta may restart learning."))
        if no_plan:
            why += " There is no plan saved for this month, so nothing tells whether this amount fits."
        return {"level": "high" if high else "medium", "why": f"{why} {words(m, currency)}",
                "second_confirmation": high or no_plan, "month": m}

    def _payer(self, obj: dict) -> tuple[dict, list[datetime | None]]:
        """Who pays for this ad set → (itself, []) or (its CBO campaign, the ends of the other ad sets that keep it
        spending)."""
        if obj.get("daily_budget") or obj.get("lifetime_budget") or not obj.get("campaign_id"):
            return obj, []
        camp = real_budgets(self.client.get(str(obj["campaign_id"]), {"fields": ENTITY_FIELDS["campaign"]}))
        others = self.client.get_all(f"{obj['campaign_id']}/adsets", {"fields": "id,status,end_time", "limit": 200})
        return camp, [meta_time(a.get("end_time")) for a in others if str(a.get("id")) != str(obj["id"])
                      and a.get("status") == "ACTIVE" and not ended(a.get("end_time"))]

    def _month_of_dates(self, obj: dict, payer: dict, ends: list, k: int, currency: str, now: datetime,
                        was: tuple, new: tuple) -> tuple[dict | None, bool]:
        """What the month would spend with the `new` (start, end) → (projection, does it spend more than with `was`)."""
        over = bool(was[1] and was[1] <= now)

        def until(end, gone=False) -> datetime | None:
            pool = [*ends, *([] if gone else [end])]
            return now if not pool else None if None in pool else max(pool)
        before, after = until(was[1], over), until(new[1])
        sooner = bool(new[0] and was[0] and new[0] < was[0])
        if payer.get("daily_budget"):
            daily = int(payer["daily_budget"]) / k
            if not self.month:
                return None, False
            m = self.month(self.client, {**payer, "start_time": new[0].isoformat() if new[0] else None}
                           if payer is obj else payer, daily, currency, old_daily=daily,
                           end_time=after.isoformat() if after else None)
            return m, _later(after, before) or sooner
        if not payer.get("lifetime_budget") or not self.month:
            return None, False
        remaining = payer.get("budget_remaining")
        left = int(payer["lifetime_budget"] if remaining in (None, "") else remaining) / k
        month_end = (now.replace(day=1, hour=0, minute=0, second=0, microsecond=0) + timedelta(days=32)).replace(day=1)

        def share(start, end) -> float:
            """The part of what is left that is spent before the month ends: all of it if nothing says when it stops."""
            begin = max(now, start or now)
            if begin >= month_end or (end and end <= begin):
                return 0.0
            return left if not end else left * min(1.0, (month_end - begin) / (end - begin))
        mine = share(new[0] if payer is obj else None, after)
        m = self.month(self.client, payer, 0, currency, own=mine)
        return m, mine > share(was[0] if payer is obj else None, before) + 0.5

    def set_schedule(self, adset_id: str, end: str | None = None, start: str | None = None, *, dry_run: bool = True,
                     confirm: bool = False, reason: str = "", over_plan_ok: bool = False) -> dict:
        """Dates of an ad set (0.61): its end, and its start only if it has not started. Times are the ad
        account's. Meta applies them on its own: an end date stops the spend even with this PC off."""
        from ..month_guard import words
        if not (end or start):
            raise InputError("Give end and/or start (YYYY-MM-DD or YYYY-MM-DD HH:MM).", platform="Meta")
        self._gate(dry_run, confirm, reason)
        obj = self._fetch("adset", adset_id)
        currency, k, tz = self._account()
        if tz is None:
            raise APIError("Could not read the ad account's time zone; not changing dates on a guess.", platform="Meta")
        now = datetime.now(tz)
        started, old_end = meta_time(obj.get("start_time")), meta_time(obj.get("end_time"))
        new_end = when(end, tz, True) if end else None
        new_start = when(start, tz, False) if start else None
        if new_end and new_end <= now:
            raise GuardrailError(f"The end date must be in the future ({end} already passed). To stop it now, pause it.",
                                 platform="Meta")
        if new_start:
            if started and started <= now:
                raise GuardrailError(f"This ad set already started ({obj.get('start_time')}): Meta keeps that date.",
                                     platform="Meta")
            if new_start <= now:
                raise GuardrailError("The start date must be in the future.", platform="Meta")
        first, last = new_start or started, new_end or old_end
        if first and last and first >= last:
            raise GuardrailError("The start must be before the end.", platform="Meta")
        was_over = ended(obj.get("end_time"), now)
        preview = {"entity_type": "adset", "entity_id": obj["id"], "name": obj.get("name"), "field": "schedule",
                   "status": obj.get("effective_status"), "timezone": str(tz),
                   "before": {"start": obj.get("start_time"), "end": obj.get("end_time")},
                   "after": {"start": new_start.isoformat() if new_start else obj.get("start_time"),
                             "end": new_end.isoformat() if new_end else obj.get("end_time")}, "dry_run": dry_run}
        if (not new_end or new_end == old_end) and (not new_start or new_start == started):
            return {**preview, "no_op": True, "message": "Same dates; nothing to do."}
        warnings = []
        payer, ends = self._payer(obj)
        daily = int(payer.get("daily_budget") or 0) / k
        if was_over and new_end and obj.get("effective_status") == "ACTIVE":
            warnings.append("It had ended and it is still ACTIVE: with the new date it starts spending again at once"
                            + (f" ({currency} {daily:.2f} a day{', the whole campaign' if payer is not obj else ''})."
                               if daily else "."))
        elif new_end and obj.get("effective_status") != "ACTIVE":
            warnings.append(f"It is {obj.get('effective_status')}: the date alone does not turn it on.")
        if payer.get("lifetime_budget"):
            left = str(payer.get("budget_remaining") or "")
            warnings.append("Lifetime budget: another end date spreads what is left"
                            + (f" ({currency} {int(left) / k:.2f})" if left.isdigit() else "")
                            + " over more or fewer days.")
        m, spends_more = self._month_of_dates(obj, payer, ends, k, currency, now, (started, old_end), (first, last))
        if m:
            preview["month"], preview["month_in_words"] = m, words(m, currency)
            if spends_more and m["over"]:
                warnings.append(f"Over the month's plan. {words(m, currency)}")
                if not dry_run and not over_plan_ok:
                    raise GuardrailError(f"With these dates the month goes over its plan. {words(m, currency)} Only with "
                                         "the user's yes to that: over_plan_ok=True.", platform="Meta")
            elif spends_more and m["projection"] is None:
                warnings.append("I could not check it against the month's plan.")
                if not dry_run and not over_plan_ok:
                    raise GuardrailError("The account's spend could not be read, so this cannot be checked against the "
                                         "month's plan. Try again in a few minutes, or over_plan_ok=True with the user's "
                                         "yes to going ahead without that check.", platform="Meta")
        if warnings:
            preview["warnings"] = warnings
        if dry_run:
            return {**preview, "message": "Dry run. To apply: dry_run=False, confirm=True, reason=..."}
        params = {**({"end_time": new_end.isoformat()} if new_end else {}),
                  **({"start_time": new_start.isoformat()} if new_start else {})}
        base = dict(client=self.client_name, platform="meta", entity_type="adset", entity_id=obj["id"],
                    entity_name=obj.get("name"), action="change_schedule", reason=reason.strip())
        lost = None
        try:
            self.client.post(obj["id"], params)
        except Exception as exc:
            lost = exc
        try:
            if lost and not may_have_landed(lost):
                raise lost
            stored = self.client.get(obj["id"], {"fields": ENTITY_FIELDS["adset"]})
            if lost and any(meta_time(stored.get(f)) != meta_time(v) for f, v in params.items()):
                raise lost
        except Exception as exc:
            for f, v in params.items():
                self.log.append(**base, field=f, before=obj.get(f), after=v, error=str(lost or exc),
                                status="executed" if not lost else "failed" if exc is lost else "unknown")
            if lost:
                raise lost from None
            return {**preview, "executed": True, "logged_to": str(self.log.path), "verified_after": None,
                    "note": "Meta took it, but it could not be read back: look at it in a minute."}
        for f in params:
            self.log.append(**base, field=f, before=obj.get(f), after=stored.get(f), status="executed")
        out = {**preview, "executed": True, "logged_to": str(self.log.path),
               "verified_after": {"start": stored.get("start_time"), "end": stored.get("end_time")}}
        off = [f for f, v in params.items() if meta_time(stored.get(f)) != meta_time(v)]
        if off:
            out["mismatch"] = f"Meta stored something else for {', '.join(off)}: check it in Ads Manager."
        return out
