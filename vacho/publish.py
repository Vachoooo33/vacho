"""Publish a client's daily totals from the local store to the CROWBAR client portal.

What leaves this PC: one "workspace" per client with, for each ad account and GA4 property,
daily spend / impressions / clicks / results for the last N days. With detail (default "ad")
it also sends the same four numbers per campaign, ad set / ad group and ad, with their names
and ids, so the client can drill down in the portal. Never tokens, never raw API records,
never CRM data. The portal shows it behind Google login.

Decisions:
- Built only from the local store (v_account_daily + ga4_daily), never from the APIs:
  publish is cheap, repeatable and works offline-first; run `vacho sync` before it.
- The window ends on the last day the store holds for this client, so a late sync does not
  show yesterday as a fake zero. VACHO_PUBLISH_START (per client) cuts it from the start, for
  every publish (manual or scheduled): use it when older data was measured differently.
- Detail is sparse and capped so one publish stays small (KV and bandwidth are the cost):
  only entity-days with activity are sent, as [entity, day, spend, impr, clicks, results]
  rows; entities are ranked by spend and capped per level (an ad whose ad set was cut is
  cut too). The portal fetches detail only when someone opens the breakdown.
- VACHO_PUBLISH_KEY is a secret: it lives in the root .env only (never in clients/*.env and
  never in the process environment), and it is sent only as a Bearer header over HTTPS.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from collections import Counter
from datetime import date, timedelta

import requests

from .errors import ConfigError, InputError
from . import notes as team_notes
from . import sales
from .dates import today_in
from .notes import MAX_NOTES, NOTE_CHARS

DEFAULT_URL = "https://crowbar.pe/api/publish"
MAX_ACCOUNTS = 20
DETAIL_LEVELS = ("campaign", "adset", "ad")
LEVEL_CODE = {"campaign": "c", "adset": "s", "ad": "a"}
# Per level, across the whole client. Typical SMB accounts are far below; this only bounds
# the worst case (~60k rows is ~2 MB of JSON, the portal's limit is 5 MB).
MAX_ENTITIES = {"campaign": 300, "adset": 800, "ad": 1500}
MAX_ROWS = 60_000
MAX_EVENTS = 8
MAX_STAGES = 12
PAID_MEDIUMS = {"cpc", "ppc", "paid", "paidsocial", "paid_social", "paid-social", "cpm", "display"}
# Health checks a client should see. Sync problems are the operator's to fix, not the client's.
CLIENT_ALERTS = {"tracking", "gasto_cero", "gasto_bajo", "gasto_alto", "cpc_alto", "sesiones_bajas",
                 "evento_caido", "conciliacion"}
PLATFORM_LABEL = {"meta": "Meta Ads", "google_ads": "Google Ads", "ga4": "GA4"}


def _result_kind(platform: str, result_type: str | None) -> str:
    if platform == "google_ads":
        return "conversions"
    if platform == "ga4":
        return "key_events"
    actions = [a for a in (result_type or "").split("+") if a]
    if actions and all("messaging" in a for a in actions):
        return "messages"
    if actions and all("lead" in a for a in actions):
        return "leads"
    if actions and all("purchase" in a for a in actions):
        return "purchases"  # 0.60; an older portal reads it as "results"
    if actions and all("messaging" in a or "lead" in a for a in actions):
        return "messages_leads"  # the portal reads "mensajes y formularios" (crowbar-web 2026-12)
    return "results"


def _series(rows: dict[date, dict], start: date, days: int, cols: list[str]) -> dict:
    out = {c: [] for c in cols}
    for i in range(days):
        r = rows.get(start + timedelta(days=i), {})
        for c in cols:
            v = r.get(c) or 0
            out[c].append(round(float(v), 2))
    return out


def _labels(keys: list[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """'Meta Ads', or 'Meta Ads 1/2' when a client has several accounts on one platform."""
    per = Counter(p for p, _ in keys)
    seen: Counter = Counter()
    out = {}
    for p, acc in keys:
        seen[p] += 1
        base = PLATFORM_LABEL.get(p, p)
        out[(p, acc)] = base if per[p] == 1 else f"{base} {seen[p]}"
    return out


def _num(v, digits=2):
    v = float(v or 0)
    return int(v) if v.is_integer() else round(v, digits)


CODE = re.compile(r"^[A-Z0-9_]{1,40}$")  # what the portal accepts as a campaign type


def campaign_types(con, client: str, start: date, last: date) -> dict[tuple, str]:
    """(platform, account_id, campaign_id) -> campaign type code for the portal's filter.
    Google: the channel type (SEARCH, PERFORMANCE_MAX…). Meta: the optimisation goal that got
    most of the campaign's spend across its ad sets (CONVERSATIONS, THRUPLAY…), else the
    campaign's objective. Missing (data synced before 0.18) → no type."""
    rows = con.execute(
        "SELECT platform, account_id, campaign_id, level, "
        "json_extract_string(extra, '$.channel_type'), json_extract_string(extra, '$.optimization_goal'), "
        "json_extract_string(extra, '$.objective'), sum(coalesce(spend, 0)) FROM fact_daily "
        "WHERE client = ? AND date BETWEEN ? AND ? AND campaign_id IS NOT NULL AND extra IS NOT NULL "
        "GROUP BY ALL", [client, start, last]).fetchall()
    goals: dict[tuple, dict] = {}
    out: dict[tuple, str] = {}
    objective: dict[tuple, str] = {}
    for plat, acc, cid, lvl, chan, goal, obj, sp in rows:
        k = (plat, acc, str(cid))
        if plat == "google_ads":
            if chan and CODE.match(chan) and chan not in ("UNKNOWN", "UNSPECIFIED"):
                out[k] = chan
            continue
        if obj and CODE.match(obj) and lvl == "campaign":
            objective[k] = obj
        if goal and CODE.match(goal) and goal not in ("NONE", "UNKNOWN"):  # Meta: "Unknown Optimization Goal" on ABO
            # ad-set rows say what each ad set optimises for (by spend); campaign rows only break ties
            w = goals.setdefault(k, {}).setdefault(goal, [0.0, 0.0])
            w[0 if lvl == "adset" else 1] += (sp or 0) + 1e-9
    for k, g in goals.items():
        out[k] = max(sorted(g), key=g.get)
    for k, obj in objective.items():
        out.setdefault(k, obj)
    return {k: v[:40] for k, v in out.items()}


# What a campaign is for, by its type: the portal measures each campaign by its own goal when the
# user filters by type (a ThruPlay campaign in ThruPlays, cost per ThruPlay and VTR; an awareness
# one in impressions and CPM). Meta only; anything else keeps the account's result.
OBJECTIVE_UNIT = {
    "THRUPLAY": "thruplays",
    "TWO_SECOND_CONTINUOUS_VIDEO_VIEWS": "video_views", "VIDEO_VIEWS": "video_views",
    "REACH": "impressions", "IMPRESSIONS": "impressions", "AD_RECALL_LIFT": "impressions",
    "BRAND_AWARENESS": "impressions", "OUTCOME_AWARENESS": "impressions",
    "LINK_CLICKS": "link_clicks", "OUTCOME_TRAFFIC": "link_clicks",
    "LANDING_PAGE_VIEWS": "landing_page_views",
    "POST_ENGAGEMENT": "engagement",
}


def _objective_value(unit: str, imp, thru, vv, lpv, eng, link, bought, has_extra: bool):
    """The row's count in its campaign's unit; None when the store doesn't have it (ThruPlays
    synced before 0.37: a re-sync of those days fills them in)."""
    if unit == "impressions":
        return float(imp or 0)
    if not has_extra:
        return None
    if unit == "thruplays":
        return None if thru is None else float(thru)
    return float({"video_views": vv, "landing_page_views": lpv, "engagement": eng,
                  "link_clicks": link, "purchases": bought}[unit] or 0)


def build_sales(store, s, start: date, last: date, days: int, currency: str) -> dict | None:
    """0.60: the two ways of selling as daily series, so the portal can show them side by side for any range:
    {"direct": [{platform, spend, purchases, value, steps?: {views, carts, checkouts}}], "message": [{platform,
    spend, conversations}]}. None when nothing sells directly (the portal already shows conversations)."""
    if not store.exists:
        return None
    steps = ", ".join(f"sum({sales.action_sql(names)})" for _, names in sales.STEPS)
    with store.connect() as con:
        types = campaign_types(con, s.client, start, last)
        unit = sales.units(con, s.client, start, last, types)
        if "purchases" not in unit.values():
            return None
        rows = con.execute(
            f"SELECT platform, account_id, CAST(entity_id AS VARCHAR), date, any_value(currency), sum(coalesce(spend, 0)), "
            f"sum(coalesce(results, 0)), sum({sales.PURCHASES_SQL}), sum({sales.VALUE_SQL}), "
            f"sum({sales.num('messaging_conversations_started')}), sum({sales.num('leads')}), {steps} FROM fact_daily "
            "WHERE client = ? AND level = 'campaign' AND date BETWEEN ? AND ? GROUP BY 1, 2, 3, 4",
            [s.client, start, last]).fetchall()
    chats: dict[tuple, list] = {}
    for plat, acc, cid, _d, _c, _sp, res, _n, _v, msg, lead, *_ in rows:
        t = chats.setdefault((plat, acc, cid), [0.0, 0.0, 0.0])
        t[0], t[1], t[2] = t[0] + (msg or 0), t[1] + (lead or 0), t[2] + (res or 0)
    got: dict[str, dict[str, dict]] = {"direct": {}, "message": {}}
    cols = {"direct": ("spend", "purchases", "value", *[n for n, _ in sales.STEPS]), "message": ("spend", "conversations")}
    for plat, acc, cid, d, cur, sp, _res, n, value, msg, _lead, *steps_ in rows:
        k = (plat, acc, cid)
        way = sales.route(plat, types.get(k), unit.get(k), *chats[k])
        if way not in got or (cur or currency) != currency:
            continue
        line = got[way].setdefault(plat, {c: [0.0] * days for c in cols[way]})
        for c, v in zip(cols[way], (sp, n, value, *steps_) if way == "direct" else (sp, msg)):
            line[c][(d - start).days] += float(v or 0)
    out: dict = {}
    for way, plats in got.items():
        lines = []
        for plat, line in sorted(plats.items(), key=lambda x: -sum(x[1]["spend"])):
            row = {c: [round(v, 2) for v in vals] for c, vals in line.items()}
            if way == "direct":
                steps_ = {n: row.pop(n) for n, _ in sales.STEPS}
                if any(any(v) for v in steps_.values()):
                    row["steps"] = steps_
            lines.append({"platform": plat, **row})
        if lines:
            out[way] = lines
    return out if out.get("direct") else None


def split_accounts(con, client: str, start: date, last: date, by_acc: dict) -> dict[tuple, dict]:
    """0.60: {(platform, account_id): {date: spend, impressions, clicks, results = purchases}} with only the campaigns
    that sell directly. An account that sells both ways is published as two lines: with one, the store's spend would
    raise the cost of every conversation, and its purchases would not show at all."""
    direct = {k: v for k, v in sales.units(con, client, start, last).items() if v == "purchases"}
    out: dict[tuple, dict] = {}
    if not direct:
        return out
    for plat, acc, cid, d, sp, imp, clk, res, bought in con.execute(
            "SELECT platform, account_id, CAST(entity_id AS VARCHAR), date, sum(coalesce(spend, 0)), "
            "sum(coalesce(impressions, 0)), sum(coalesce(clicks, 0)), sum(coalesce(results, 0)), "
            f"sum(coalesce({sales.PURCHASES_SQL}, 0)) FROM fact_daily WHERE client = ? AND level = 'campaign' "
            "AND date BETWEEN ? AND ? GROUP BY 1, 2, 3, 4", [client, start, last]).fetchall():
        k = (plat, acc)
        # the client's own result already is the purchase (META_RESULT_ACTIONS): nothing to separate
        if (plat, acc, cid) not in direct or k not in by_acc or _result_kind(plat, by_acc[k]["rtype"]) == "purchases":
            continue
        r = out.setdefault(k, {}).setdefault(d, {"spend": 0.0, "impressions": 0, "clicks": 0, "results": 0.0, "own": 0.0})
        for c, v in zip(r, (sp, imp, clk, bought, res)):
            r[c] += v
    return out


def _without(rows: dict[date, dict], part: dict[date, dict]) -> dict[date, dict]:
    """The account's days without its direct sales (`own` = what those campaigns added to the account's result)."""
    return {d: {c: max(0.0, float(r.get(c) or 0) - float(part[d]["own" if c == "results" else c])) if d in part else r.get(c)
                for c in ("spend", "impressions", "clicks", "results")} for d, r in rows.items()}


def build_detail(con, client: str, account_index: dict, start: date, last: date,
                 level: str = "ad", direct_index: dict | None = None) -> dict | None:
    """Campaign / ad set / ad breakdown for the accounts in account_index ({(platform,
    account_id): index in workspace.accounts}). direct_index: the same for the line of an account that holds only its
    direct sales (split_accounts). None when level is "none" or nothing ran."""
    direct_index = direct_index or {}
    if level == "none":
        return None
    if level not in DETAIL_LEVELS:
        raise InputError("detail must be one of: none, campaign, adset, ad.")
    levels = DETAIL_LEVELS[:DETAIL_LEVELS.index(level) + 1]
    rows = con.execute(
        "SELECT platform, account_id, level, entity_kind, entity_id, entity_name, campaign_id, "
        "adset_id, date, spend, impressions, clicks, results, "
        "TRY_CAST(json_extract_string(extra, '$.thruplays') AS DOUBLE), "
        "TRY_CAST(json_extract_string(extra, '$.actions.video_view') AS DOUBLE), "
        "TRY_CAST(json_extract_string(extra, '$.actions.landing_page_view') AS DOUBLE), "
        "TRY_CAST(json_extract_string(extra, '$.actions.post_engagement') AS DOUBLE), "
        "TRY_CAST(json_extract_string(extra, '$.link_clicks') AS DOUBLE), "
        f"{sales.PURCHASES_SQL}, {sales.KNOWN_SQL} FROM fact_daily "
        "WHERE client = ? AND date BETWEEN ? AND ? AND level IN (SELECT unnest(?)) "
        "AND (coalesce(spend,0) > 0 OR coalesce(impressions,0) > 0 OR coalesce(clicks,0) > 0 "
        "OR coalesce(results,0) > 0) ORDER BY date",
        [client, start, last, list(levels)]).fetchall()
    ents: dict[tuple, dict] = {}
    types = campaign_types(con, client, start, last)
    units = sales.units(con, client, start, last, types)
    missing: set[tuple] = set()  # campaigns with a day the store can't measure in their unit
    for (plat, acc, lvl, kind, eid, name, cid, sid, d, sp, imp, clk, res,
         thru, vv, lpv, eng, link, bought, has_extra) in rows:
        if (plat, acc) not in account_index or not eid:
            continue
        k = (plat, acc, lvl, str(eid))
        e = ents.setdefault(k, {"level": lvl, "name": None, "campaign": cid, "adset": sid,
                                "spend": 0.0, "imp": 0, "rows": []})
        e["name"] = name or e["name"]  # latest non-empty name wins (rows come by date)
        e["spend"] += sp or 0
        e["imp"] += imp or 0
        ck = (plat, acc, str(cid if lvl != "campaign" else eid))
        obj = None
        if ck in units:
            obj = _objective_value(units[ck], imp, thru, vv, lpv, eng, link, bought, has_extra)
            if obj is None:
                missing.add(ck)
        e["rows"].append(((d - start).days, sp, imp, clk, res, obj))

    kept: set[tuple] = set()
    omitted = {}
    for lvl in levels:
        cand = [k for k, e in ents.items() if e["level"] == lvl]
        if lvl != "campaign":  # an orphan (its parent was cut or never synced) has no place
            parent_lvl = "campaign" if lvl == "adset" else "adset"
            key = "campaign" if lvl == "adset" else "adset"
            cand = [k for k in cand if (k[0], k[1], parent_lvl, str(ents[k][key])) in kept]
        cand.sort(key=lambda k: (-ents[k]["spend"], -ents[k]["imp"], k[3]))
        kept.update(cand[:MAX_ENTITIES[lvl]])
        if len(cand) > MAX_ENTITIES[lvl]:
            omitted[lvl] = len(cand) - MAX_ENTITIES[lvl]

    def in_store(k) -> bool:  # its campaign sells directly
        return units.get((k[0], k[1], k[3] if k[2] == "campaign" else str(ents[k]["campaign"]))) == "purchases"

    store_ents = {k for k in kept if in_store(k)}
    units = {k: u for k, u in units.items() if k not in missing}
    out_accounts, total_rows = [], 0
    lines = [(i, k, False) for k, i in account_index.items()] + [(i, k, True) for k, i in direct_index.items()]
    for idx, (plat, acc), only_store in sorted(lines):
        order = [k for lvl in levels for k in sorted(
            (k for k in kept if k[:2] == (plat, acc) and k[2] == lvl
             and ((plat, acc) not in direct_index or (k in store_ents) == only_store)),
            key=lambda k: (-ents[k]["spend"], k[3]))]
        pos = {k: i for i, k in enumerate(order)}
        entities, drows = [], []
        for k in order:
            e = ents[k]
            parent = -1
            if e["level"] == "adset":
                parent = pos.get((plat, acc, "campaign", str(e["campaign"])), -1)
            elif e["level"] == "ad":
                parent = pos.get((plat, acc, "adset", str(e["adset"])), -1)
            ent = [LEVEL_CODE[e["level"]], parent, (e["name"] or k[3])[:120], k[3][:40]]
            ck = (plat, acc, k[3] if e["level"] == "campaign" else str(e["campaign"]))
            if e["level"] == "campaign" and types.get(ck):
                ent.append(types[ck])  # campaign type, for the portal's filter
                if ck in units:
                    ent.append(units[ck])  # what it's measured in (0.37)
            entities.append(ent)
            for day, sp, imp, clk, res, obj in e["rows"]:
                row = [pos[k], day, _num(sp), int(imp or 0), int(clk or 0), _num(res)]
                if ck in units:
                    row.append(_num(obj))  # the day's count in the campaign's own unit
                drows.append(row)
        if entities:
            total_rows += len(drows)
            out_accounts.append({"account": idx, "entities": entities, "rows": drows})
    if not out_accounts:
        return None
    if total_rows > MAX_ROWS:
        raise InputError(f"The breakdown has {total_rows} rows (max {MAX_ROWS}).",
                         hint="Publish fewer days or detail='adset'.")
    resync = sorted({ents[k]["name"] or k[3] for k in kept if k[2] == "campaign" and k[:2] + (k[3],) in missing})
    return {"level": level, "accounts": out_accounts, "omitted": omitted,
            "by_goal": {"campaigns": len({k for k in units if (k[0], k[1]) in account_index}),
                        "needs_resync": resync[:10]}}


class NothingToPublish(InputError):
    """The client has nothing the portal shows (e.g. only Search Console). The daily run skips it."""


class PortalOff(NothingToPublish):
    """VACHO_PUBLISH=false in the client's profile: its data stays on this PC. The daily run skips it."""


def require_portal(s) -> None:
    """Every door that sends a client's data to the portal goes through here."""
    if not s.publish_on:
        raise PortalOff(f"'{s.client}' stays on this PC: it is set not to go to the portal.",
                        hint=f"To send it: vacho publish --client {s.client} --on")


def set_portal(reg, client: str | None, on: bool) -> dict:
    """`vacho publish --client X --off|--on`: writes VACHO_PUBLISH in that client's profile, nothing else."""
    from .google_auth import upsert_env
    path = reg.configs.clients_dir / f"{client}.env" if client else None
    if not path or client not in reg.configs.list_clients():
        raise InputError("Say which client: --client NAME (its profile must exist in clients/).")
    upsert_env(path, {"VACHO_PUBLISH": "true" if on else "false"})
    return {"client": client, "portal": "on" if on else "off", "file": str(path),
            "note": ("The daily run and `vacho publish` send this client to the portal again." if on else
                     "From now on nothing of this client goes to the portal: not the daily run, not a manual "
                     "publish. It keeps syncing on this PC. What was already sent stays in the portal until you "
                     "delete that space there.")}


def build_workspace(reg, client: str | None = None, days: int = 180, detail: str = "ad") -> dict:
    if not 1 <= int(days) <= 400:
        raise InputError("days must be between 1 and 400.")
    days = int(days)
    s = reg.settings(client)
    store = reg.store
    if not store.exists:
        raise InputError("The local store is empty.", hint="Run `vacho sync` first.")
    with store.connect() as con:
        last = con.execute(
            "SELECT max(d) FROM (SELECT max(date) AS d FROM v_account_daily WHERE client = ? "
            "UNION ALL SELECT max(date) FROM ga4_daily WHERE client = ?)",
            [s.client, s.client]).fetchall()[0][0]
        if last is None:
            raise NothingToPublish(f"No stored ads or GA4 data for client '{s.client}'.",
                                   hint="The portal shows ads and GA4. If this client has them, run "
                                        f"`vacho sync --client {s.client}` first.")
        start = last - timedelta(days=days - 1)
        if s.publish_start:  # e.g. a period whose conversions were measured differently
            try:
                floor = date.fromisoformat(s.publish_start)
            except ValueError as exc:
                raise InputError("VACHO_PUBLISH_START must be YYYY-MM-DD.") from exc
            if floor > last:
                raise InputError(f"VACHO_PUBLISH_START ({floor}) is after the last stored day ({last}).")
            if floor > start:
                start = floor
                days = (last - start).days + 1
        ads = con.execute(
            "SELECT platform, account_id, date, currency, spend, impressions, clicks, results, "
            "result_type FROM v_account_daily WHERE client = ? AND date BETWEEN ? AND ? "
            "ORDER BY platform, account_id, date", [s.client, start, last]).fetchall()
        ga4 = con.execute(
            "SELECT property_id, date, sum(key_events) FROM ga4_daily WHERE client = ? "
            "AND date BETWEEN ? AND ? GROUP BY ALL ORDER BY 1, 2",
            [s.client, start, last]).fetchall()

    by_acc: dict[tuple[str, str], dict] = {}
    for platform, acc, d, cur, spend, imp, clk, res, rtype in ads:
        a = by_acc.setdefault((platform, acc), {"rows": {}, "currency": Counter(), "rtype": rtype})
        a["rows"][d] = {"spend": spend, "impressions": imp, "clicks": clk, "results": res}
        if cur:
            a["currency"][cur] += 1
    with store.connect() as con:
        shop = split_accounts(con, s.client, start, last, by_acc)
    by_prop: dict[str, dict] = {}
    for prop, d, ke in ga4:
        by_prop.setdefault(prop, {})[d] = {"results": ke}

    currencies = Counter()
    for a in by_acc.values():
        currencies.update(a["currency"])
    currency = currencies.most_common(1)[0][0] if currencies else "USD"

    labels = _labels(list(by_acc) + [("ga4", p) for p in by_prop])
    accounts = []
    skipped = []
    account_index, direct_index = {}, {}
    cols = ["spend", "impressions", "clicks", "results"]
    for key, a in by_acc.items():
        acc_cur = a["currency"].most_common(1)[0][0] if a["currency"] else currency
        if acc_cur != currency:  # the portal sums in one currency; never mix silently
            skipped.append({"platform": key[0], "reason": f"currency {acc_cur} != {currency}"})
            continue
        account_index[key] = len(accounts)
        line = {"platform": key[0], "label": labels[key], "result": _result_kind(key[0], a["rtype"])}
        part = shop.get(key)
        rest = _without(a["rows"], part) if part else a["rows"]
        if part and not any(r["results"] for r in rest.values()):  # it only sells directly: one line, in purchases
            line["result"] = "purchases"
            rest, part = {d: {**r, "results": part.get(d, {}).get("results", 0)} for d, r in a["rows"].items()}, None
        accounts.append({**line, "daily": _series(rest, start, days, cols)})
        if part:
            direct_index[key] = len(accounts)
            accounts.append({**line, "label": f"{labels[key]} · web", "result": "purchases",
                             "daily": _series(part, start, days, cols)})
    for prop, rows in by_prop.items():
        accounts.append({"platform": "ga4", "label": labels[("ga4", prop)], "result": "key_events",
                         "daily": _series(rows, start, days, ["results"])})
    if not accounts:
        raise InputError("Nothing to publish for this client.")
    if len(accounts) > MAX_ACCOUNTS:
        raise InputError(f"The portal takes at most {MAX_ACCOUNTS} accounts per client.")

    name = (s.client_name or s.client.replace("_", " ").replace("-", " ").title())[:80]
    ws = {"id": s.client, "name": name, "currency": currency, "start": start.isoformat(),
          "days": days, "updated": last.isoformat(), "utm_gaps": None, "accounts": accounts}
    # Days after yesterday (client's timezone) are still running: the portal marks them as partial
    complete = today_in(s.timezone) - timedelta(days=1)
    if start <= complete < last:
        ws["complete_to"] = complete.isoformat()
    with store.connect() as con:
        det = build_detail(con, s.client, account_index, start, last, detail, direct_index)
        events = build_events(con, s, start, last, days)
        crm = build_crm(con, s, start, last, days)
    if events:
        ws["events"] = events
    if crm:
        marks, bad = crm_markers(s, start, last)
        if marks:
            crm["markers"] = marks
        skipped += [{"platform": "crm", "reason": f"CRM_MARKERS: {x}"} for x in bad]
        ws["crm"] = crm
    ways = build_sales(store, s, start, last, days, currency)
    if ways:
        ws["sales"] = ways
    bookings = build_bookings(store, s, min(last, complete))
    if bookings:
        ws["bookings"] = bookings
    real = build_real_cost(store, s, min(last, complete))
    if real:
        ws["real_cost"] = real
    attention = build_attention(store, s)
    if attention:
        ws["attention"] = attention
    ws["alerts"] = build_alerts(reg, s)
    notes, bad = build_notes(reg, s, start, last)
    if notes:
        ws["notes"] = notes
    skipped += [{"platform": "notes", "reason": x} for x in bad]
    out = {"workspace": ws, "skipped": skipped}
    if det:
        out["detail"] = det
    return out


def build_events(con, s, start: date, last: date, days: int) -> list[dict]:
    """GA4 key events per event (GA4_KEY_EVENTS), daily: all traffic and paid mediums."""
    rows = con.execute("SELECT date, lower(medium), extra FROM ga4_daily WHERE client = ? "
                       "AND date BETWEEN ? AND ? AND extra IS NOT NULL", [s.client, start, last]).fetchall()
    total: dict[str, dict] = {}
    paid: dict[str, dict] = {}
    for d, med, extra in rows:
        ex = json.loads(extra) if isinstance(extra, str) else (extra or {})
        for k, v in ex.items():
            if not k.startswith("keyEvents:") or not v:
                continue
            e = k.split(":", 1)[1]
            t = total.setdefault(e, {})
            t[d] = {"v": t.get(d, {"v": 0.0})["v"] + float(v)}
            if med in PAID_MEDIUMS:
                p = paid.setdefault(e, {})
                p[d] = {"v": p.get(d, {"v": 0.0})["v"] + float(v)}
    order = [e for e in s.ga4_key_events if e in total] + sorted(
        (e for e in total if e not in s.ga4_key_events), key=lambda e: -sum(x["v"] for x in total[e].values()))
    out = []
    for e in order[:MAX_EVENTS]:
        out.append({"name": e[:40], "label": (s.ga4_event_labels.get(e) or e)[:40],
                    "total": _series(total[e], start, days, ["v"])["v"],
                    "paid": _series(paid.get(e, {}), start, days, ["v"])["v"]})
    return out


def build_crm(con, s, start: date, last: date, days: int) -> dict | None:
    """Counts only, per day of creation: contacts by current lifecycle stage, new, and new with an ad
    origin. Contacts without a stage count in `new` but in no stage."""
    rows = con.execute(
        "SELECT created_date, coalesce(nullif(trim(lifecycle), ''), '-'), campaign_name IS NOT NULL "
        "AND trim(campaign_name) <> '', count(*) FROM crm_contacts WHERE client = ? AND created_date "
        "BETWEEN ? AND ? GROUP BY ALL", [s.client, start, last]).fetchall()
    if not rows:
        return None
    stages: Counter = Counter()
    per_stage: dict[str, dict] = {}
    new: dict = {}
    ads: dict = {}
    for d, lc, from_ad, n in rows:
        stages[lc] += n
        st = per_stage.setdefault(lc, {})
        st[d] = {"v": st.get(d, {"v": 0})["v"] + n}
        new[d] = {"v": new.get(d, {"v": 0})["v"] + n}
        if from_ad:
            ads[d] = {"v": ads.get(d, {"v": 0})["v"] + n}
    funnel = [x for x in s.crm_funnel if x in stages]
    rest = [x for x, _ in stages.most_common() if x not in funnel and x != "-"]
    names = (funnel + rest)[:MAX_STAGES]
    # ordered = how many of the first stages are the funnel (cumulative in the portal); the rest
    # (lost, recurring…) are listed apart, by count.
    return {"ordered": len(funnel),
            "stages": [{"name": n[:40], "daily": _series(per_stage[n], start, days, ["v"])["v"]}
                       for n in names],
            "new": _series(new, start, days, ["v"])["v"],
            "from_ads": _series(ads, start, days, ["v"])["v"]}


MAX_MARKERS = 10
BOOKING_WEEKS = 8
BOOKING_ROWS = 25
BOOKING_PARENTS = 200


def build_bookings(store, s, ref: date) -> dict | None:
    """Cost per booking (the middle step) per Meta ad set (or campaign, when the CRM origin only has campaigns), by week (Monday to Sunday), the last BOOKING_WEEKS weeks
    that end on or before `ref` (the last complete day). One row per ad set with spend or bookings:
    [name, spend, leads, booked, won] (the portal reads it by position). Leads by contact creation date and bookings by the sheet
    date, as in get_crm_funnel; names are matched to the CRM origin (case and accents ignored).
    Bookings without an ad origin, or not found in Respond.io, go apart as `other`."""
    from .errors import VachoError
    from .tools import outcome_stages
    end = ref - timedelta(days=(ref.weekday() + 1) % 7)  # last Sunday on or before ref
    try:
        level = store.crm_origin_level(s.client) or "adset"
    except Exception:  # noqa: BLE001 - no store yet
        return None
    weeks, parents = [], {}
    for i in range(BOOKING_WEEKS):
        b = end - timedelta(days=7 * i)
        a = b - timedelta(days=6)
        try:
            f = store.crm_funnel(s.client, a, b, level=level, stages=outcome_stages(s))
        except VachoError:
            return None  # no CRM data for this client
        rows, other = [], 0
        for r in f["rows"]:
            if r["origin"].startswith("("):  # (sin origen de anuncio) / (fila sin contacto en Respond.io)
                other += r["booked"]
                continue
            if r["spend"] or r["booked"]:
                rows.append([r["origin"][:120], round(r["spend"], 2), r["leads"], r["booked"], r["won"]])
                if r.get("parent") and r["spend"]:  # only ad sets Meta knows: their campaign is Meta's
                    parents[r["origin"][:120]] = r["parent"][:120]
        rows.sort(key=lambda x: (-x[1], -x[3]))
        weeks.append({"end": b.isoformat(), "rows": rows[:BOOKING_ROWS], "other": other})
    if not any(w["rows"] for w in weeks):
        return None
    from .tools import stage_names
    names = stage_names(s)
    out = {"level": level, "weeks": weeks, "stages": [names["booked"][:30], names["won"][:30]]}
    shown = {r[0] for w in weeks for r in w["rows"]}
    pairs = sorted([k, v] for k, v in parents.items() if k in shown)
    if pairs:  # campaign of each ad set: the portal groups the rows by it (rows stay 5 long)
        out["parents"] = pairs[:BOOKING_PARENTS]
    return out


REAL_MONTHS = 3
REAL_ROWS = 25
REAL_HORIZON = 60
VERDICT_CODES = ("better", "in_line", "costlier", "no_wins", "small_sample")


def build_real_cost(store, s, ref: date) -> dict | None:
    """Real cost per ad set (or campaign, as the CRM origin allows) for the last REAL_MONTHS complete
    months, newest first: each month's leads and what those same people did within REAL_HORIZON days
    (cohort, as get_real_cost). Aggregates only. Rows: [name, spend, leads, booked, won, revenue|None,
    verdict|None]; totals: [spend, leads, booked, won, revenue|None]. `stages` = the business's own
    words for booked and won (CRM_STAGE_NAMES), so the portal never assumes a kind of business."""
    from .errors import VachoError
    from .tools import outcome_stages, stage_names
    try:
        level = store.crm_origin_level(s.client) or "adset"
    except Exception:  # noqa: BLE001 - no store yet
        return None
    # the month of `ref` counts only when ref is its last day
    first = ref.replace(day=1)
    if (ref + timedelta(days=1)).month == ref.month:
        first = (first - timedelta(days=1)).replace(day=1)
    months = []
    for _ in range(REAL_MONTHS):
        start = first
        end = (start.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
        try:
            f = store.crm_funnel(s.client, start, end, level=level, cohort=True, horizon=REAL_HORIZON,
                                 stages=outcome_stages(s))
        except VachoError:
            f = None
        if f and f["totals"]["leads"]:
            has_rev = "revenue" in f["totals"]
            rows, other = [], 0
            for r in f["rows"]:
                if r["origin"].startswith("("):  # no ad origin / not found in Respond.io
                    other += r["won"]
                    continue
                if r["spend"] or r["won"]:
                    v = r.get("verdict")
                    rows.append([r["origin"][:120], round(r["spend"], 2), r["leads"], r["booked"], r["won"],
                                 round(r["revenue"], 2) if has_rev else None,
                                 v if v in VERDICT_CODES else None])
            rows.sort(key=lambda x: (-x[1], -x[4]))
            t = f["totals"]
            mat = f.get("maturing")
            months.append({"month": start.strftime("%Y-%m"),
                           "complete_on": mat["complete_on"] if mat else None,
                           "avg": f.get("average_cost_per_won"),
                           "totals": [t["spend"], t["leads"], t["booked"], t["won"],
                                      t["revenue"] if has_rev else None],
                           "rows": rows[:REAL_ROWS], "other": other})
        first = (first - timedelta(days=1)).replace(day=1)
    if not any(m["rows"] for m in months):
        return None
    names = stage_names(s)
    return {"level": level, "horizon": REAL_HORIZON, "stages": [names["booked"][:30], names["won"][:30]],
            "months": months}


def build_attention(store, s) -> dict | None:
    """Weekly attention board from `vacho atencion --semanal` (team aggregates, no contacts or agents).
    Each week: [end, final, contacts, first_reply_pct, handoffs, handoff_median, handoff_over1h_pct,
    silences, followed_pct, unanswered]; None marks a value with nothing to measure. `recontact`:
    [re-contacted, reactivated_pct] per week, same order (0.35)."""
    from .attention import WEEKLY_MAX
    rows = store.attention_weeks(s.client, WEEKLY_MAX)
    if not rows:
        return None
    num = lambda v: None if v is None else round(float(v), 1)
    out = {"weeks": [[r["week_end"].isoformat(), bool(r["final"])] +
                     [num(r[k]) for k in ("contacts", "first_reply_pct", "handoffs", "handoff_median",
                                          "handoff_over1h_pct", "silences", "followed_pct", "unanswered")]
                     for r in rows]}
    # 0.35: re-contacts, aligned with `weeks` and apart so a portal that expects 10 columns still takes it
    if any(r.get("recontacted") is not None for r in rows):
        out["recontact"] = [[num(r.get("recontacted")), num(r.get("reactivated_pct"))] for r in rows]
    return out


def crm_markers(s, start: date, last: date) -> tuple[list[dict], list[str]]:
    """CRM_MARKERS=2026-12-15=Capacitación,2027-01-05=Seguimiento 24/72 h: the days a workflow
    changed, drawn on the portal's stage-rate chart. Only days inside the published window."""
    out, bad = [], []
    for k, label in sorted(s.crm_markers.items()):
        try:
            d = date.fromisoformat(k)
        except ValueError:
            bad.append(f"{k} is not YYYY-MM-DD")
            continue
        if start <= d <= last:
            out.append({"date": d.isoformat(), "label": label[:40]})
    if len(out) > MAX_MARKERS:
        bad.append(f"only the last {MAX_MARKERS} are sent")
    return out[-MAX_MARKERS:], bad




def notes_path(reg, s) -> Path:
    return team_notes.notes_path(reg.configs.root, s.client)


def build_notes(reg, s, start: date, last: date) -> tuple[list[dict], list[str]]:
    """Team notes for everyone who sees the report, from notes/<client>.txt (one per line):

        2025-12-01..2026-10-08 | Google Ads: hasta el 8/10 PMax contaba clics a WhatsApp…
        2026-10-09.. | Desde hoy Google Ads cuenta solo formularios.
        2026-12-15 | Capacitación de asesoras.
        * | Nota que vale para cualquier rango.

    "A..B" applies to those days, "A.." from A on, "..B" up to B, one date to that day only, "*"
    always. The portal shows the notes whose days touch the chosen range. Lines starting with #
    are comments. Only notes that touch the published window are sent (max 10, 600 characters).
    `vacho notes suggest` proposes them from the data and the accounts' change history."""
    notes, bad = team_notes.read_notes(notes_path(reg, s))
    out = []
    for n, a, b, text in notes:
        if (a and a > last) or (b and b < start):
            continue  # outside what is published
        if len(text) > NOTE_CHARS:
            bad.append(f"notes line {n}: cut to {NOTE_CHARS} characters")
        out.append({"from": a.isoformat() if a else None, "to": b.isoformat() if b else None,
                    "text": text[:NOTE_CHARS]})
    if len(out) > MAX_NOTES:
        bad.append(f"only the first {MAX_NOTES} notes are sent")
    return out[:MAX_NOTES], bad


def build_alerts(reg, s) -> list[dict]:
    """Today's health alerts the client should see, as codes (the portal words them in ES/EN)."""
    from . import health
    try:
        out = health.check(reg, s.client, save=False)
    except Exception:  # a health bug must never block a publish
        return []
    alerts = []
    for a in out.get("alerts", []):
        if a.get("check") not in CLIENT_ALERTS:
            continue
        item = {"level": "high" if a.get("severity") == "alta" else "medium", "check": a["check"],
                "platform": a.get("platform") if a.get("platform") in PLATFORM_LABEL else None}
        ev = (a.get("evidence") or {}).get("event")
        if ev:
            item["event"] = (s.ga4_event_labels.get(ev) or ev)[:40]
        alerts.append(item)
    return alerts[:10]


def _target(reg) -> tuple[str, str]:
    base = reg.configs.base
    url = (base.get("VACHO_PUBLISH_URL") or DEFAULT_URL).strip()
    key = (base.get("VACHO_PUBLISH_KEY") or "").strip()
    if not url.startswith("https://") and not url.startswith("http://localhost"):
        raise ConfigError("VACHO_PUBLISH_URL must use https://.")
    if not key.startswith("vch_"):
        raise ConfigError("VACHO_PUBLISH_KEY is not set.",
                          hint="Ask the portal admin for a key and add VACHO_PUBLISH_KEY=... "
                               "to the .env in your Vacho folder (not in clients/*.env).")
    return url, key


def publish_configured(reg) -> bool:
    try:
        _target(reg)
        return True
    except ConfigError:
        return False


def publish(reg, client: str | None = None, days: int | None = None, dry_run: bool = False,
            detail: str | None = None) -> dict:
    """days/detail default to the client's VACHO_PUBLISH_DAYS / VACHO_PUBLISH_DETAIL (180 / ad), so the
    scheduled publish keeps the same window as a manual one (e.g. 365 days for a yearly view)."""
    s = reg.settings(client)
    if not dry_run:
        require_portal(s)
    days = days if days is not None else s.publish_days
    detail = detail or s.publish_detail
    built = build_workspace(reg, client, days, detail)
    ws = built["workspace"]
    summary = {"client": ws["id"], "name": ws["name"], "start": ws["start"],
               "updated": ws["updated"], "days": ws["days"], "currency": ws["currency"],
               "accounts": [{"platform": a["platform"], "label": a["label"], "result": a["result"],
                             "spend": round(sum(a["daily"].get("spend", [])), 2),
                             "results": round(sum(a["daily"]["results"]), 2)}
                            for a in ws["accounts"]],
               "skipped": built["skipped"],
               "events": [e["label"] for e in ws.get("events", [])],
               "alerts": len(ws.get("alerts", [])),
               "notes": len(ws.get("notes", [])),
               "sales": None if not ws.get("sales") else {
                   way: [{"platform": x["platform"], **{c: round(sum(x[c]), 2) for c in x if c not in ("platform", "steps")}}
                         for x in lines] for way, lines in ws["sales"].items()},
               "bookings": None if not ws.get("bookings") else {
                   "weeks": len(ws["bookings"]["weeks"]), "last_week_end": ws["bookings"]["weeks"][0]["end"],
                   "adsets": len(ws["bookings"]["weeks"][0]["rows"])},
               "real_cost": None if not ws.get("real_cost") else {
                   "months": [m["month"] for m in ws["real_cost"]["months"]],
                   "rows": len(ws["real_cost"]["months"][0]["rows"]), "stages": ws["real_cost"]["stages"]},
               "attention": None if not ws.get("attention") else {
                   "weeks": len(ws["attention"]["weeks"]), "last_week_end": ws["attention"]["weeks"][0][0]},
               "crm": None if not ws.get("crm") else {
                   "contacts": round(sum(ws["crm"]["new"])), "stages": len(ws["crm"]["stages"])}}
    det = built.get("detail")
    summary["detail"] = None if not det else {
        "level": det["level"],
        "entities": {lvl: sum(1 for a in det["accounts"] for e in a["entities"] if e[0] == code)
                     for lvl, code in LEVEL_CODE.items() if lvl in DETAIL_LEVELS[
                         :DETAIL_LEVELS.index(det["level"]) + 1]},
        "rows": sum(len(a["rows"]) for a in det["accounts"]),
        "omitted": det["omitted"],
        "by_goal": det.get("by_goal"),
    }
    if det and det.get("by_goal", {}).get("needs_resync"):
        summary["hint"] = ("Some ThruPlay campaigns were synced before Vacho 0.37 and have no ThruPlays "
                           "stored: run `vacho sync --range <their dates>` and publish again to see them "
                           "measured in ThruPlays in the portal.")
    summary["payload_kb"] = round(len(json.dumps(built, separators=(",", ":"))) / 1024, 1)
    if dry_run:
        return {"dry_run": True, **({} if s.publish_on else {"portal": "off: this client is set to stay on this PC"}), **summary}
    url, key = _target(reg)
    try:
        r = requests.post(url, data=json.dumps(built, separators=(",", ":")).encode("utf-8"), timeout=60,
                          headers={"Authorization": f"Bearer {key}", "User-Agent": "vacho",
                                   "Content-Type": "application/json"})
    except requests.RequestException as exc:
        raise ConfigError(f"Could not reach the portal: {type(exc).__name__}.") from exc
    try:
        body = r.json()
    except ValueError:
        body = {}
    if r.status_code == 401:
        raise ConfigError("The portal rejected the publishing key (revoked or mistyped).",
                          hint="Ask the admin for a new key and update VACHO_PUBLISH_KEY.")
    if r.status_code == 503:
        raise ConfigError("The portal storage is not set up yet (503).")
    if not r.ok:
        raise InputError(f"The portal refused the report ({r.status_code}): "
                         f"{body.get('detail') or body.get('error') or 'unknown error'}.")
    return {"published": True, "portal_id": body.get("id"), "published_at": body.get("published_at"),
            **summary}
