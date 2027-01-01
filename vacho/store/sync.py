"""Pull ad platform data into the local store (daily, at campaign, ad set and ad level).

Decisions:
- Without a date range, sync is incremental per platform: from the last stored day minus
  VACHO_SYNC_LOOKBACK_DAYS (default 7, Meta's click attribution window) to yesterday.
  An empty store backfills VACHO_BACKFILL_DAYS (default 180). Today is never synced by
  default: it is incomplete and would bias spend and CPA.
- Large pulls are split into windows (31 days; 14 at ad level) so a big account stays
  under Meta's pagination cap and a failure only loses one window.
- Platforms without credentials are skipped, not failed: a client with only Meta works.
- One platform failing does not stop the others; every run is logged in sync_runs.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from ..dates import DateRange, parse_date_range, today_in
from ..errlog import clean
from ..errors import BusyError, ConfigError, InputError, VachoError
from ..sources.meta import SPARE_FIELDS, normalize_meta_row
from .db import Store, now, to_json

PLATFORMS = ("meta", "google_ads", "ga4", "gsc", "crm")
META_LEVELS = ("campaign", "adset", "ad")
# Google Ads resource → (stored level, entity kind)
GADS_LEVELS = {"campaign": ("campaign", "campaign"), "ad_group": ("adset", "ad_group"),
               "asset_group": ("adset", "asset_group"), "ad": ("ad", "ad")}
GA4_DIMS = ["date", "sessionSource", "sessionMedium", "sessionCampaignName", "sessionCampaignId"]


def windows(start: date, end: date, days: int) -> list[DateRange]:
    out, cur = [], start
    while cur <= end:
        stop = min(end, cur + timedelta(days=days - 1))
        out.append(DateRange(cur, stop, "sync"))
        cur = stop + timedelta(days=1)
    return out


def spans(w: DateRange, skip) -> list[tuple[date, date]]:
    """The window without the days in `skip`: what is stored for those days must stay as it was."""
    out, start = [], w.start
    for d in sorted(set(skip)):
        if start < d:
            out.append((start, d - timedelta(days=1)))
        start = d + timedelta(days=1)
    return out + ([(start, w.end)] if start <= w.end else [])


def _s(v) -> str | None:
    return None if v in (None, "") else str(v)


# ---- normalisers ----------------------------------------------------------------------
def meta_fact(client: str, account: str, level: str, raw: dict, result_actions: list[str],
              dr: DateRange, synced, events: dict | None = None, values: bool = True, refused=()) -> dict:
    p = normalize_meta_row(raw, level, result_actions, dr, daily=True, values=values)
    if "video_thruplay_watched_actions" in refused:
        p.extra["thruplays"] = None  # not asked: unknown, not zero
    event = (events or {}).get(str(raw.get("adset_id")))  # what the ad set optimises for (0.60)
    return {
        "client": client, "platform": "meta", "account_id": account, "level": level,
        "entity_kind": level, "date": raw.get("date_start"), "entity_id": _s(p.entity_id),
        "entity_name": p.entity_name, "campaign_id": _s(raw.get("campaign_id")),
        "campaign_name": raw.get("campaign_name"), "adset_id": _s(raw.get("adset_id")),
        "adset_name": raw.get("adset_name"), "ad_id": _s(raw.get("ad_id")),
        "ad_name": raw.get("ad_name"), "currency": p.currency, "spend": p.spend,
        "impressions": p.impressions, "clicks": p.clicks, "reach": p.extra.get("reach"),
        "results": p.results, "result_type": p.result_type,
        "conversions_value": p.extra.get("purchase_value"),  # Meta: what its purchases were worth
        "extra": to_json({**{k: p.extra.get(k) for k in ("link_clicks", "frequency", "leads",
                                                         "messaging_conversations_started", "thruplays", "purchases",
                                                         "purchase_value", "actions", "objective",
                                                         "optimization_goal")},
                          **({"event": event} if event else {})}),
        "synced_at": synced,
    }


def gads_fact(client: str, account: str, resource: str, payload: dict, perf, synced,
              bought: tuple[float, float] | None = None) -> dict:
    """bought: (purchases, value) of that day, None when Google did not say which conversions are purchases."""
    level, kind = GADS_LEVELS[resource]
    adset_id = payload.get("ad_group.id") or payload.get("asset_group.id")
    adset_name = payload.get("ad_group.name") or payload.get("asset_group.name")
    return {
        "client": client, "platform": "google_ads", "account_id": account, "level": level,
        "entity_kind": kind, "date": payload.get("segments.date"), "entity_id": _s(perf.entity_id),
        "entity_name": perf.entity_name, "campaign_id": _s(payload.get("campaign.id")),
        "campaign_name": payload.get("campaign.name"), "adset_id": _s(adset_id),
        "adset_name": adset_name, "ad_id": _s(payload.get("ad_group_ad.ad.id")),
        "ad_name": payload.get("ad_group_ad.ad.name"), "currency": perf.currency,
        "spend": perf.spend, "impressions": perf.impressions, "clicks": perf.clicks,
        "reach": None, "results": perf.results, "result_type": perf.result_type,
        "conversions_value": perf.extra.get("conversions_value"),
        "extra": to_json({"channel_type": perf.extra.get("channel_type"),
                          "campaign_status": perf.extra.get("campaign_status"),
                          **({"purchases": round(bought[0], 2), "purchase_value": round(bought[1], 2)}
                             if bought is not None else {})}),
        "synced_at": synced,
    }


def ga4_row(client: str, prop: str, rec: dict, synced) -> dict:
    d = rec.get("date") or ""
    return {
        "client": client, "property_id": prop, "date": f"{d[:4]}-{d[4:6]}-{d[6:]}",
        "source": rec.get("sessionSource") or "(not set)",
        "medium": rec.get("sessionMedium") or "(not set)",
        "campaign": rec.get("sessionCampaignName") or "(not set)",
        "campaign_id": rec.get("sessionCampaignId") or "(not set)",
        "sessions": int(rec.get("sessions", 0)), "users": int(rec.get("totalUsers", 0)),
        "key_events": rec.get("keyEvents", 0.0),
        "extra": to_json({k: v for k, v in rec.items() if k.startswith("keyEvents:")}),
        "synced_at": synced,
    }


# ---- sync ---------------------------------------------------------------------------------
class Syncer:
    def __init__(self, reg, store: Store | None = None, today: date | None = None):
        self.reg = reg
        self.store = store or Store(reg.configs.data_dir)
        self._today = today
        self.backfill = reg.configs.int_setting("VACHO_BACKFILL_DAYS", 180)
        self.lookback = reg.configs.int_setting("VACHO_SYNC_LOOKBACK_DAYS", 7)

    def _range(self, con, s, platform: str, account: str, date_range: str | None) -> DateRange | None:
        today = self._today or today_in(s.timezone)
        if date_range:
            return parse_date_range(date_range, today=today, tz=s.timezone)
        end = today - timedelta(days=1)
        if platform == "ga4":
            last = con.execute("SELECT max(date) FROM ga4_daily WHERE client=? AND property_id=?",
                               [s.client, account]).fetchall()[0][0]
        elif platform == "gsc":
            last = con.execute("SELECT max(date) FROM gsc_totals WHERE client=? AND site=?",
                               [s.client, account]).fetchall()[0][0]
        else:
            last = con.execute("SELECT max(date) FROM fact_daily WHERE client=? AND platform=? "
                               "AND account_id=?", [s.client, platform, account]).fetchall()[0][0]
        start = (last - timedelta(days=self.lookback - 1) if last
                 else end - timedelta(days=self.backfill - 1))
        start = min(start, end)
        return DateRange(start, end, "incremental" if last else "backfill")

    def sync(self, client: str | None = None, date_range: str | None = None,
             platforms: list[str] | None = None) -> dict:
        s = self.reg.settings(client)
        wanted = platforms or list(PLATFORMS)
        bad = [p for p in wanted if p not in PLATFORMS]
        if bad:
            raise InputError(f"Unknown platform(s) {bad}. Use {list(PLATFORMS)}.")
        report = {"client": s.client, "store": str(self.store.path), "platforms": {}}
        with self.store.connect() as con:
            for platform in wanted:
                report["platforms"][platform] = (self._crm(con, s) if platform == "crm"
                                                 else self._one(con, s, platform, date_range))
        gads = report["platforms"].get("google_ads", {})
        if gads.get("status") == "ok":  # for team notes: when a conversion action stops counting
            from ..notes import snapshot_conversions
            try:
                gads["conversion_actions"] = snapshot_conversions(self.reg, s, self._today or today_in(s.timezone))
            except Exception as exc:  # noqa: BLE001 — never fail a sync for this
                gads["conversion_actions"] = {"status": "error", "error": clean(f"{type(exc).__name__}: {exc}")[:200]}
        return report

    def _one(self, con, s, platform: str, date_range: str | None) -> dict:
        try:
            if platform == "meta":
                src, account = self.reg.meta(s), s.meta_account
            elif platform == "google_ads":
                src = self.reg.google_ads(s)
                account = s.gads_customer_id.replace("-", "").strip()
            elif platform == "gsc":
                src, account = self.reg.gsc(s), s.gsc_site_url
            else:
                src, account = self.reg.ga4(s), str(s.ga4_property_id).removeprefix("properties/")
        except ConfigError as exc:
            return {"status": "skipped", "reason": str(exc)}

        dr = self._range(con, s, platform, account, date_range)
        started, counts, saved = now(), {}, None
        missed: dict[str, list] = {}
        if hasattr(src, "missed"):
            src.missed = missed
        try:
            for w in windows(dr.start, dr.end, 31):
                pulled = (self._meta(src, s, account, w) if platform == "meta"
                          else self._gads(src, s, account, w) if platform == "google_ads"
                          else (src.totals(w), src.detail(w)) if platform == "gsc"
                          else self._ga4(src, s, account, w))
                con.execute("BEGIN")
                try:
                    if platform == "gsc":
                        totals, detail = pulled
                        self.store.replace_gsc(con, s.client, account, w.start, w.end, totals, detail, now())
                        counts["days"] = counts.get("days", 0) + len(totals)
                        counts["query_page_rows"] = counts.get("query_page_rows", 0) + len(detail)
                    elif platform == "ga4":
                        self.store.replace_ga4(con, s.client, account, w.start, w.end, pulled)
                        counts["source_medium_campaign"] = counts.get("source_medium_campaign", 0) + len(pulled)
                    else:
                        for kinds, raw, facts in pulled:
                            for a, b in spans(w, [d for d in missed.get(kinds[0], []) if w.start <= d <= w.end]):
                                lo, hi = a.isoformat(), b.isoformat()
                                self.store.replace_window(
                                    con, platform, s.client, account, kinds, a, b,
                                    [r for r in raw if lo <= str(r[4]) <= hi], [f for f in facts if lo <= str(f["date"]) <= hi])
                            for f in facts:
                                counts[f["entity_kind"]] = counts.get(f["entity_kind"], 0) + 1
                    con.execute("COMMIT")
                    saved = w.end
                except Exception:
                    con.execute("ROLLBACK")
                    raise
        except VachoError as exc:
            if missed and saved:
                self.store.log_missing(con, s.client, platform, dr.start, saved, missed, started)
            self.store.log_run(con, s.client, platform, dr.start, dr.end, sum(counts.values()),
                               "error", str(exc), started)
            out = {"status": "error", "error": clean(str(exc)), "range": dr.as_dict(), "rows": counts}
            if isinstance(exc, BusyError) and hasattr(src, "client"):
                from ..meta_probe import probe
                out["diagnosis"] = probe(src, w.end)
            if saved and any(counts.values()):  # the next run starts at the last saved day; asked dates do not
                out["saved_until"] = saved.isoformat()
                again = (f"vacho sync --client {s.client} --platform {platform} --from {saved + timedelta(days=1)} --to {dr.end}"
                         if date_range else "")
                out["note"] = (f"Saved up to {saved.isoformat()}. Run {'this' if again else 'the same command'} to go on from "
                               f"there. / Se guardó hasta ese día. Corre {'esto' if again else 'el mismo comando otra vez'} y "
                               f"sigue desde ahí{': ' + again if again else '.'}")
            return out
        finally:
            if hasattr(src, "missed"):
                src.missed = None  # only a sync may leave a day out
        out = {"status": "partial" if missed else "ok", "range": dr.as_dict(), "rows": counts}
        if given_up := sorted(getattr(src, "refused", set()) & {f for g in SPARE_FIELDS for f in g}):
            out["without_fields"] = given_up  # Meta breaks on them today; the rest is complete
        if missed:
            days = sorted({d.isoformat() for ds in missed.values() for d in ds})
            self.store.log_missing(con, s.client, platform, dr.start, dr.end, missed, started, sum(counts.values()))
            out["missing_days"] = days
            if hasattr(src, "client"):
                from ..meta_probe import probe
                out["diagnosis"] = probe(src, date.fromisoformat(days[-1]))
            out["note"] = ("Meta would not hand over these days; the rest is saved. Ask for them again later: / Meta no "
                           "entregó estos días; lo demás quedó guardado. Pídelos otra vez más tarde: "
                           f"vacho sync --client {s.client} --platform {platform} --from {days[0]} --to {days[-1]}")
        else:
            self.store.log_run(con, s.client, platform, dr.start, dr.end, sum(counts.values()), "ok", None, started)
        if platform in ("meta", "google_ads"):
            out["ages"] = self._ages(con, s, platform, src, account, dr)
            for dim in ("gender", "region"):
                out[dim] = self._segment(con, s, platform, src, account, dr, dim)
            out["funds"] = self._funds(con, s, platform, src, account)
        if platform == "meta":
            out["dates"] = self._dates(con, s, src, account)
        return out

    def _dates(self, con, s, src, account: str) -> dict:
        """0.61: which ad sets are on and when they end, so the daily note can say «on but past its end date».
        Never fails the sync."""
        fetch = getattr(src, "adset_dates_raw", None)
        if fetch is None:
            return {"status": "skipped"}
        try:
            rows = fetch()
            self.store.save_adset_dates(con, s.client, account, rows, now())
        except Exception as exc:  # noqa: BLE001 - extra data: the sync already worked
            msg = str(exc) if isinstance(exc, VachoError) else f"{type(exc).__name__}: {str(exc)[:200]}"
            return {"status": "error", "error": clean(msg)[:200]}
        return {"status": "ok", "with_end_date": len(rows)}

    def _funds(self, con, s, platform: str, src, account: str) -> dict:
        """0.58.6: what is left to spend in the account (prepaid balance, spending limit or account budget).
        Never fails the sync."""
        from ..funds import from_gads, from_meta
        fetch = getattr(src, "funds_raw" if platform == "meta" else "funds_records", None)
        if fetch is None:
            return {"status": "skipped"}
        try:
            if platform == "meta":
                f = from_meta(fetch())
            else:
                recs, cur = fetch()
                f = from_gads(recs, cur, datetime.now(ZoneInfo(s.timezone)))
            self.store.save_funds(con, s.client, platform, account, f, now())
        except Exception as exc:  # noqa: BLE001 - extra data: the sync already worked
            msg = str(exc) if isinstance(exc, VachoError) else f"{type(exc).__name__}: {str(exc)[:200]}"
            return {"status": "error", "error": clean(msg)[:200]}
        return {"status": "ok", "kind": f["kind"], "remaining": f["remaining"], "currency": f["currency"]}

    def _segment(self, con, s, platform: str, src, account: str, dr: DateRange, dim: str) -> dict:
        """0.56: spend and results by gender or region, last 35 days at most. Never fails the sync."""
        from ..segments import gads_rows, meta_rows
        fetch = getattr(src, "segment_raw" if platform == "meta" else "segment_records", None)
        if fetch is None:
            return {"status": "skipped"}
        w = DateRange(max(dr.start, dr.end - timedelta(days=34)), dr.end, dim)
        try:
            got = fetch(w, dim)
            synced = now()
            if platform == "meta":
                rows = meta_rows(s.client, account, dim, got, s.meta_result_actions, synced)
            else:
                recs, names = got
                rows = gads_rows(s.client, account, dim, recs, synced, names)
            con.execute("BEGIN")
            try:
                self.store.replace_segment(con, platform, s.client, account, dim, w.start, w.end, rows)
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
        except Exception as exc:  # noqa: BLE001 - extra data: the sync already worked
            msg = str(exc) if isinstance(exc, VachoError) else f"{type(exc).__name__}: {str(exc)[:200]}"
            return {"status": "error", "error": clean(msg)[:200]}
        return {"status": "ok", "rows": len(rows)}

    def _ages(self, con, s, platform: str, src, account: str, dr: DateRange) -> dict:
        """0.55: spend and results by age, last 35 days of the window at most. Never fails the sync."""
        from ..ages import gads_rows, meta_rows
        fetch = getattr(src, "age_raw" if platform == "meta" else "age_records", None)
        if fetch is None:
            return {"status": "skipped"}
        w = DateRange(max(dr.start, dr.end - timedelta(days=34)), dr.end, "ages")
        try:
            raw = fetch(w)
            synced = now()
            rows = (meta_rows(s.client, account, raw, s.meta_result_actions, synced) if platform == "meta"
                    else gads_rows(s.client, account, raw, synced))
            con.execute("BEGIN")
            try:
                self.store.replace_age(con, platform, s.client, account, w.start, w.end, rows)
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
        except Exception as exc:  # noqa: BLE001 - ages are extra: the sync already worked
            msg = str(exc) if isinstance(exc, VachoError) else f"{type(exc).__name__}: {str(exc)[:200]}"
            return {"status": "error", "error": clean(msg)[:200]}
        return {"status": "ok", "rows": len(rows)}

    def _meta(self, src, s, account: str, w: DateRange) -> list[tuple]:
        out, synced = [], now()
        read_events = getattr(src, "adset_events", None)
        events = read_events() if read_events else {}
        for level in META_LEVELS:
            raw_rows, facts = [], []
            for sub in windows(w.start, w.end, 14 if level == "ad" else 31):
                for r in src.raw(sub, level, daily=True):
                    f = meta_fact(s.client, account, level, r, s.meta_result_actions, sub, synced, events,
                                  getattr(src, "has_values", True), getattr(src, "refused", ()))
                    facts.append(f)
                    raw_rows.append((s.client, "meta", account, level, f["date"], f["entity_id"],
                                     to_json(r), synced))
            out.append(([level], raw_rows, facts))
        return out

    def _gads(self, src, s, account: str, w: DateRange) -> list[tuple]:
        out, synced = [], now()
        pulled = {r: src.raw(w, r, daily=True) for r in GADS_LEVELS}
        # which conversions are purchases, and their value. An account with none is asked once, not once per level
        bought = {"campaign": self._bought(src, w, "campaign")}
        for r in GADS_LEVELS:
            bought.setdefault(r, self._bought(src, w, r) if bought["campaign"] else bought["campaign"])
        for resource, (_, kind) in GADS_LEVELS.items():
            raw_rows, facts = [], []
            for payload, perf in pulled[resource]:
                got = (None if bought[resource] is None else
                       bought[resource].get((str(payload.get("segments.date")), str(perf.entity_id)), (0.0, 0.0)))
                f = gads_fact(s.client, account, resource, payload, perf, synced, got)
                facts.append(f)
                raw_rows.append((s.client, "google_ads", account, kind, f["date"], f["entity_id"],
                                 to_json(payload), synced))
            out.append(([kind], raw_rows, facts))
        return out

    @staticmethod
    def _bought(src, w: DateRange, resource: str) -> dict | None:
        """(day, id) → (purchases, value). None if Google does not answer it: extra data, never fails the sync."""
        from ..sales import google_purchases
        fetch = getattr(src, "purchase_records", None)
        try:
            return google_purchases(*fetch(w, resource)) if fetch else None
        except Exception:  # noqa: BLE001 - the conversions themselves are already in
            return None

    def _ga4(self, src, s, prop: str, w: DateRange) -> list[dict]:
        synced = now()
        return [ga4_row(s.client, prop, rec, synced) for rec in src.raw_report(w, GA4_DIMS)]

    # ---- CRM (Phase 2E): ignores date_range ------------------------------------------------
    def _crm_since(self, con, s):
        """Respond.io incremental start: 30 days before the last good contacts sync. None = read
        everything (no previous sync, or Sunday: weekly full refresh of old contacts' lifecycle)."""
        today = self._today or today_in(s.timezone)
        if today.weekday() == 6:
            return None
        if con.execute("SELECT count(*) FROM crm_contacts WHERE client = ? AND contact_key IS NULL",
                       [s.client]).fetchone()[0]:
            return None  # stored before 0.60, when a contact with no phone had no key: read them once more
        last = con.execute("SELECT max(finished_at) FROM sync_runs WHERE client = ? AND platform = "
                           "'crm_respondio' AND status = 'ok'", [s.client]).fetchone()[0]
        return (last.date() - timedelta(days=30)) if last else None

    def _crm(self, con, s) -> dict:
        """Respond.io contacts + the outcomes sheet, always together so both sides are
        hashed with the same local key. Either one may be missing (it is then skipped)."""
        from ..sources.crm import norm_phone, read_sheets, respondio_row

        out: dict = {}
        partial = False
        secret = self.store.crm_secret()
        started, synced = now(), now()
        for part in ("respondio", "sheet"):
            try:
                if part == "respondio":
                    src = self.reg.respondio(s)
                else:
                    s.require_crm_sheet()
                    src = [(self.reg.crm_sheet(s, conf).values, conf) for conf in s.crm_sheets]
            except ConfigError as exc:
                out[part] = {"status": "skipped", "reason": str(exc)}
                continue
            try:
                if part == "respondio":
                    stop = self._crm_since(con, s)
                    items = src.contacts(stop) if stop else src.contacts()
                    partial = bool(stop) and getattr(src, "partial", False)
                    rows = [respondio_row(s.client, c, src, s.respondio_origin_fields, secret,
                                          synced) for c in items]
                    table, info = "crm_contacts", {
                        "mode": f"incremental (desde {stop.isoformat()})" if partial else "completo",
                        "with_origin": sum(1 for r in rows if r["campaign_name"] or r["ad_name"]),
                        "with_phone": sum(1 for c in items if norm_phone(c.get("phone")))}
                else:
                    by_id = dict(con.execute("SELECT contact_id, contact_key FROM crm_contacts WHERE client = ? "
                                             "AND contact_key IS NOT NULL", [s.client]).fetchall())
                    rows, info = read_sheets(s.client, src, secret, synced, by_id)
                    info.pop("rows", None)  # set below from what is stored
                    table = "crm_outcomes"
                con.execute("BEGIN")
                try:
                    if part == "respondio" and partial:
                        self.store.upsert_crm(con, table, s.client, rows)
                    else:
                        self.store.replace_crm(con, table, s.client, rows)
                    con.execute("COMMIT")
                except Exception:
                    con.execute("ROLLBACK")
                    raise
            except Exception as exc:  # noqa: BLE001  one failing part must never hide the other
                msg = str(exc) if isinstance(exc, VachoError) else f"{type(exc).__name__}: {str(exc)[:200]}"
                self.store.log_run(con, s.client, f"crm_{part}", None, None, 0, "error", msg, started)
                out[part] = {"status": "error", "error": clean(msg)}
                continue
            self.store.log_run(con, s.client, f"crm_{part}", None, None, len(rows), "ok", None,
                               started)
            out[part] = {"status": "ok", "rows": len(rows), **info}
        statuses = {v["status"] for v in out.values()}
        # partial: one source worked and another failed (e.g. Respond.io ok, bookings Sheet without access)
        status = ("partial" if {"error", "ok"} <= statuses else "error" if "error" in statuses
                  else "ok" if "ok" in statuses else "skipped")
        return {"status": status, **out}
