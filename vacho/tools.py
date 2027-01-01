"""Tool logic, independent of the MCP framework (easy to test)."""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from .analysis import blended_summary, check_utm_consistency
from .dates import parse_date_range
from .errors import VachoError
from .registry import Registry
from .schema import envelope
from .store import Syncer


def _dr(reg: Registry, s, date_range: str):
    return parse_date_range(date_range, tz=s.timezone)


def list_clients(reg: Registry) -> dict:
    clients = reg.configs.list_clients()
    return {"clients": clients or ["default"], "writes_enabled": reg.configs.enable_writes}


def meta_performance(reg: Registry, client=None, date_range="last_7d", level="campaign",
                     daily=False, max_rows=200) -> dict:
    s = reg.settings(client)
    dr = _dr(reg, s, date_range)
    rows = reg.meta(s).performance(dr, level, daily)
    return envelope("meta", dr, rows, max_rows, client=s.client, level=level, daily=daily,
                    result_definition=" + ".join(s.meta_result_actions),
                    notes=["Reach/frequency are deduplicated per row; never sum reach across rows."])


def ga4_performance(reg: Registry, client=None, date_range="last_7d", dimensions=None,
                    max_rows=200) -> dict:
    s = reg.settings(client)
    dr = _dr(reg, s, date_range)
    rows = reg.ga4(s).performance(dr, dimensions)
    out = envelope("ga4", dr, rows, max_rows, client=s.client, dimensions=dimensions or
                   ["source", "medium", "campaign"], result_definition="keyEvents")
    out["totals"]["sessions"] = sum(r.extra["sessions"] for r in rows)
    out["totals"]["users_sum_of_rows"] = sum(r.extra["users"] for r in rows)
    out["notes"] = ["users_sum_of_rows over-counts people who came from several sources.",
                    "GA4 has no cost data for Meta: spend/cost_per_result are null by design."]
    out["rows"] = sorted(out["rows"], key=lambda r: r["extra"]["sessions"], reverse=True)
    return out


def google_ads_performance(reg: Registry, client=None, date_range="last_7d", level="campaign",
                           daily=False, max_rows=200) -> dict:
    s = reg.settings(client)
    dr = _dr(reg, s, date_range)
    rows = reg.google_ads(s).performance(dr, level, daily)
    out = envelope("google_ads", dr, rows, max_rows, client=s.client, level=level, daily=daily,
                   result_definition="conversions (primary actions)")
    by_type: dict[str, float] = {}
    for r in rows:
        t = r.extra.get("channel_type") or "UNKNOWN"
        by_type[t] = round(by_type.get(t, 0) + (r.spend or 0), 2)
    out["spend_by_channel_type"] = by_type
    if level in ("ad_group", "ad"):
        out["notes"] = ["Performance Max has no ad groups/ads; use level='asset_group' for PMax."]
    return out


def _try(fn, errors: dict, key: str):
    try:
        return fn()
    except VachoError as exc:
        from .errlog import clean
        errors[key] = clean(str(exc))
        return None


def blended(reg: Registry, client=None, date_range="last_7d") -> dict:
    s = reg.settings(client)
    dr = _dr(reg, s, date_range)
    errors: dict[str, str] = {}
    platform_rows = {}
    meta = _try(lambda: reg.meta(s).performance(dr, "campaign"), errors, "meta")
    if meta is not None:
        platform_rows["meta"] = meta
    gads = _try(lambda: reg.google_ads(s).performance(dr, "campaign"), errors, "google_ads")
    if gads is not None:
        platform_rows["google_ads"] = gads
    ga4 = _try(lambda: reg.ga4(s).performance(dr, ["source", "medium"]), errors, "ga4")
    return {"client": s.client, "date_range": dr.as_dict(),
            **blended_summary(platform_rows, errors, ga4)}


def utm_consistency(reg: Registry, client=None, date_range="last_30d") -> dict:
    s = reg.settings(client)
    dr = _dr(reg, s, date_range)
    errors: dict[str, str] = {}
    ads = []
    for key, getter in (("meta", reg.meta), ("google_ads", reg.google_ads)):
        rows = _try(lambda g=getter: g(s).performance(dr, "campaign"), errors, key)
        ads.extend(rows or [])
    ga4 = reg.ga4(s).performance(dr, ["source", "medium", "campaign"])  # GA4 is mandatory here
    if not ads:
        return {"client": s.client, "date_range": dr.as_dict(), "errors": errors,
                "message": "No ad platform data available to compare."}
    return {"client": s.client, "date_range": dr.as_dict(), "skipped_platforms": errors,
            **check_utm_consistency(ads, ga4)}


def meta_set_status(reg: Registry, entity_type, entity_id, status, client=None, dry_run=True,
                    confirm=False, reason="") -> dict:
    s = reg.settings(client)
    return {"client": s.client, **reg.meta_writer(s).set_status(
        entity_type, entity_id, status, dry_run=dry_run, confirm=confirm, reason=reason)}


def meta_set_daily_budget(reg: Registry, entity_type, entity_id, new_daily_budget, client=None,
                          dry_run=True, confirm=False, reason="", override_limit=False,
                          confirm_high_risk=False) -> dict:
    s = reg.settings(client)
    return {"client": s.client, **reg.meta_writer(s).set_daily_budget(
        entity_type, entity_id, new_daily_budget, dry_run=dry_run, confirm=confirm, reason=reason,
        override_limit=override_limit, confirm_high_risk=confirm_high_risk)}


def meta_set_schedule(reg: Registry, adset_id, end=None, start=None, client=None, dry_run=True, confirm=False,
                      reason="", over_plan_ok=False) -> dict:
    s = reg.settings(client)
    return {"client": s.client, **reg.meta_writer(s).set_schedule(
        adset_id, end, start, dry_run=dry_run, confirm=confirm, reason=reason, over_plan_ok=over_plan_ok)}


def gads_add_keywords(reg: Registry, ad_group_id, keywords, match_type="EXACT", negative=False,
                      client=None, dry_run=True, confirm=False, reason="") -> dict:
    s = reg.settings(client)
    return {"client": s.client, **reg.google_ads_writer(s).add_keywords(
        ad_group_id, keywords, match_type, negative=negative, dry_run=dry_run, confirm=confirm, reason=reason)}


def gads_add_campaign_negatives(reg: Registry, campaign_id, keywords, match_type="PHRASE", client=None,
                                dry_run=True, confirm=False, reason="") -> dict:
    s = reg.settings(client)
    return {"client": s.client, **reg.google_ads_writer(s).add_campaign_negatives(
        campaign_id, keywords, match_type, dry_run=dry_run, confirm=confirm, reason=reason)}


def gads_set_keyword_status(reg: Registry, ad_group_id, criterion_id, status, client=None, dry_run=True,
                            confirm=False, reason="") -> dict:
    s = reg.settings(client)
    return {"client": s.client, **reg.google_ads_writer(s).set_keyword_status(
        ad_group_id, criterion_id, status, dry_run=dry_run, confirm=confirm, reason=reason)}


def gads_rsa_review(reg: Registry, campaign_id=None, ad_group_id=None, client=None, only_enabled=True,
                    limit=30) -> dict:
    from .rsa import review
    s = reg.settings(client)
    return {"client": s.client, **review(reg.google_ads(s), campaign_id, ad_group_id, only_enabled, limit)}


def gads_update_rsa_texts(reg: Registry, ad_group_id, ad_id, headlines=None, descriptions=None, replace_good=False,
                          client=None, dry_run=True, confirm=False, reason="") -> dict:
    s = reg.settings(client)
    return {"client": s.client, **reg.google_ads_text_writer(s).update_rsa_texts(
        ad_group_id, ad_id, headlines, descriptions, replace_good=replace_good, dry_run=dry_run, confirm=confirm,
        reason=reason)}


def set_media_plan(reg: Registry, month, lines, currency, client=None, notes="", context=None) -> dict:
    from .freeroam import save_plan
    s = reg.settings(client)
    return save_plan(reg.configs.root, s.client, month, lines, currency, notes, context)


def get_media_plan(reg: Registry, month=None, client=None) -> dict:
    from .freeroam import load_plan
    s = reg.settings(client)
    month = month or datetime.now(ZoneInfo(s.timezone)).strftime("%Y-%m")
    from .freeroam import _portal_plan
    portal, note = _portal_plan(reg, s.client, month)
    out = {"client": s.client, "month": month, "plan": load_plan(reg.configs.root, s.client, month),
           "portal_plan": portal}
    if note:
        out["portal_note"] = note
    return out


def health_check(reg: Registry, client=None) -> dict:
    from .health import check
    return check(reg, client)


def free_roam_run(reg: Registry, client=None, execute=False, platform=None) -> dict:
    from .freeroam import run
    return run(reg, client, execute, platforms=[platform] if platform else None)


def free_roam_report(reg: Registry, client=None) -> dict:
    from .freeroam import latest_report
    s = reg.settings(client)
    return {"client": s.client, "report": latest_report(reg.configs.root, s.client)}


# ---- local store (Phase 2A) -----------------------------------------------------------
def sync_data(reg: Registry, client=None, date_range=None, platforms=None) -> dict:
    return Syncer(reg).sync(client, date_range, platforms)


def data_status(reg: Registry, client=None) -> dict:
    name = reg.configs.resolve_name(client) if client else None
    return reg.store.status(name)


def stored_performance(reg: Registry, client=None, date_range="last_30d", level="campaign",
                       platform=None, max_rows=200) -> dict:
    s = reg.settings(client)
    dr = _dr(reg, s, date_range)
    out = reg.store.performance(s.client, dr.start, dr.end, level, platform, max_rows)
    out["date_range"] = dr.as_dict()
    out["source"] = "local store (run sync_data to refresh)"
    out["notes"] = ["Reach is not additive, so it is not summed here; query fact_daily per day.",
                    "results follow each platform's definition (result_type)."]
    return out



def quick_view(reg: Registry, client=None, level="campaign", platform=None, max_rows=30) -> dict:
    """How campaigns are doing: last 7, 15 and 30 days side by side from the local store, with the
    trend of the cost per result (last 7 days vs last 30)."""
    s = reg.settings(client)
    wins = (("7d", "last_7d"), ("15d", "last_15d"), ("30d", "last_30d"))
    data, out_rows, totals = {}, {}, {}
    for key, preset in wins:
        dr = _dr(reg, s, preset)
        data[key] = (dr, reg.store.performance(s.client, dr.start, dr.end, level, platform, 2000))
    for key, (dr, res) in data.items():
        for t in res["totals_by_platform"]:
            totals.setdefault(t["platform"], {})[key] = {
                "spend": t["spend"], "results": t["results"], "cost_per_result": t["cost_per_result"],
                **({"by_goal": t["by_goal"]} if t.get("by_goal") else {})}
        for r in res["rows"]:
            k = (r["platform"], r["entity_id"])
            g = r.get("goal")
            row = out_rows.setdefault(k, {"platform": r["platform"], "name": r["name"],
                                          "result_type": r.get("result_type")})
            if g:  # measured in its campaign's goal (ThruPlays, impressions…), not conversations
                row["result_type"] = g["unit"]
                row[key] = {"spend": r["spend"], "results": g["count"], "cost_per_result": g["cost_per"],
                            **({"per": 1000} if g.get("per") else {}),
                            **({"value": g["value"], "roas": g["roas"]} if "roas" in g else {})}
            else:
                row[key] = {"spend": r["spend"], "results": r["results"], "cost_per_result": r["cost_per_result"]}
    rows = []
    for row in out_rows.values():
        c7, c30 = (row.get("7d") or {}).get("cost_per_result"), (row.get("30d") or {}).get("cost_per_result")
        if c7 and c30:
            ch = round(100.0 * (c7 - c30) / c30, 1)
            row["cpr_7d_vs_30d_pct"] = ch
            row["trend"] = "empeora" if ch >= 20 else "mejora" if ch <= -20 else "estable"
        elif (row.get("30d") or {}).get("spend") and not (row.get("7d") or {}).get("spend"):
            row["trend"] = "sin gasto en 7 días"
        elif (row.get("7d") or {}).get("spend") and (row.get("7d") or {}).get("results") is None \
                and row.get("result_type") in ("thruplays", "video_views", "landing_page_views", "engagement",
                                               "link_clicks", "purchases"):
            row["trend"] = "sin datos de su objetivo: re-sincroniza Meta"
        elif (row.get("7d") or {}).get("spend") and not (row.get("7d") or {}).get("results"):
            row["trend"] = "gasta sin resultados en 7 días"
        rows.append(row)
    rows.sort(key=lambda r: -((r.get("30d") or {}).get("spend") or 0))
    last = max((t.get("last_date") for _, res in data.values() for t in res["totals_by_platform"]
                if t.get("last_date")), default=None)
    return {"client": s.client, "level": level,
            "windows": {k: dr.as_dict() for k, (dr, _) in data.items()},
            "totals_by_platform": totals, "rows": rows[:max_rows], "row_count": len(rows),
            "data_until": str(last) if last else None,
            "source": "local store (run sync_data to refresh)",
            "notes": ["trend: cost per result of the last 7 days vs the last 30 (±20%).",
                      "results follow each platform's definition; for business results use get_crm_funnel or get_real_cost.",
                      "Campaigns that sell directly show purchases, value and ROAS. "
                      "Meta campaigns that optimise for ThruPlays, views, reach/impressions, clicks or engagement "
                      "show that unit in result_type and its cost (impressions: CPM, per 1,000); the platform "
                      "totals' cost_per_result leaves their spend out and by_goal has them apart. Never add units."]}


def crm_funnel(reg: Registry, client=None, date_range="last_30d", level="campaign") -> dict:
    s = reg.settings(client)
    dr = _dr(reg, s, date_range)
    out = reg.store.crm_funnel(s.client, dr.start, dr.end, level, stages=outcome_stages(s))
    out["date_range"] = dr.as_dict()
    return out


def sales_by_route(reg: Registry, client=None, date_range="last_30d", level="campaign") -> dict:
    """0.60: direct purchases on one side, sales closed by a person (chat, form, call) on the other."""
    from .sales import read
    s = reg.settings(client)
    dr = _dr(reg, s, date_range)
    out = read(reg.store, s.client, dr.start, dr.end, level, outcome_stages(s))
    out["date_range"] = dr.as_dict()
    out["stage_names"] = stage_names(s)
    meta = [t for r in out["routes"].values() for t in r["by_platform"] if t["platform"] == "meta"]
    shop = next((t for t in out["routes"].get("direct", {}).get("by_platform", []) if t["platform"] == "meta"), None)
    if shop and shop["spend"] >= 0.8 * sum(t["spend"] for t in meta) \
            and not any("purchase" in a for a in s.meta_result_actions):
        out["setup_hint"] = ("Este cliente vende casi todo directo en Meta. Con META_RESULT_ACTIONS=omni_purchase en su "
                             "perfil, el parte, las alertas y el resumen también cuentan compras (re-sincroniza después).")
    return out


def outcome_stages(s) -> tuple[list[str], list[str]] | None:
    """CRM_BOOKED_STAGES / CRM_WON_STAGES: the CRM stages that count as the middle step and the final
    result for contacts the outcomes sheet doesn't have (or for every contact, with no sheet)."""
    if not (s.crm_booked_stages or s.crm_won_stages):
        return None
    return list(s.crm_booked_stages), list(s.crm_won_stages)


def stage_names(s) -> dict:
    """The client's own words for the middle and final step (CRM_STAGE_NAMES="Agendó|Asistió",
    "Visitó|Compró", "Se inscribió|Se matriculó"…); generic ones by default."""
    mid, _, last = (s.crm_stage_names or "").partition("|")
    return {"booked": mid.strip() or "Agendó", "won": last.strip() or "Concretó"}


def real_cost(reg: Registry, client=None, month=None, level="adset", horizon=60) -> dict:
    """Real cost per ad set (or campaign/ad): one month's leads and what those same people did
    afterwards (the middle step and the final result the business counts), with the previous month
    beside it and a verdict against the account's own average. Any business: the steps are named by
    CRM_STAGE_NAMES."""
    import calendar
    from datetime import date, timedelta
    from .errors import InputError
    s = reg.settings(client)
    if month:
        try:
            y, m = (int(x) for x in month.split("-"))
            first = date(y, m, 1)
        except ValueError:
            raise InputError("month must be YYYY-MM.") from None
    else:
        first = (date.today().replace(day=1) - timedelta(days=1)).replace(day=1)

    def bounds(d):
        return d, d.replace(day=calendar.monthrange(d.year, d.month)[1])

    start, end = bounds(first)
    st = outcome_stages(s)
    out = reg.store.crm_funnel(s.client, start, end, level, cohort=True, horizon=horizon, stages=st)
    p_start, p_end = bounds((first - timedelta(days=1)).replace(day=1))
    try:
        prev = reg.store.crm_funnel(s.client, p_start, p_end, level, cohort=True, horizon=horizon,
                                    stages=st)
    except Exception:  # noqa: BLE001 — no CRM data that month: just no comparison
        prev = None
    if prev:
        by_origin = {r["origin"]: r for r in prev["rows"]}
        for r in out["rows"]:
            p = by_origin.get(r["origin"])
            if p and p.get("cost_per_won") is not None:
                r["prev_cost_per_won"] = p["cost_per_won"]
        out["previous"] = {"month": p_start.strftime("%Y-%m"), "totals": prev["totals"],
                           "average_cost_per_won": prev.get("average_cost_per_won")}
    out["stage_names"] = stage_names(s)
    out["month"] = start.strftime("%Y-%m")
    out["date_range"] = {"start": str(start), "end": str(end)}
    return out


def query_data(reg: Registry, sql: str, max_rows=200) -> dict:
    return reg.store.query(sql, max_rows)


def export_data(reg: Registry, client=None, table="campaign", date_range="last_90d",
                fmt="csv") -> dict:
    s = reg.settings(client)
    dr = _dr(reg, s, date_range)
    return reg.store.export(s.client, table, dr.start, dr.end, fmt)


def publish_report(reg: Registry, client=None, days=None, dry_run=True, detail=None) -> dict:
    from .publish import publish
    return publish(reg, client, days, dry_run, detail)


def google_ads_audit(reg: Registry, client=None, date_range="last_30d", campaign_types=None,
                     campaign_id=None, only_enabled=False, by_campaign=False, min_spend=None) -> dict:
    from .gads_audit import CHANNELS, audit
    s = reg.settings(client)
    dr = _dr(reg, s, date_range)
    out = audit(reg.google_ads(s), dr, tuple(campaign_types or CHANNELS), campaign_id,
                only_enabled, by_campaign, min_spend)
    out["client"] = s.client
    out["date_range"] = dr.as_dict()
    return out
