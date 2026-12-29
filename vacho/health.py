"""Daily health check: catches what burns money quietly. Reads ONLY the local store (no API call).

Runs after every `vacho sync` (scheduled or by hand), feeds Free Roam (a high alert on Google Ads or
GA4 stops budget raises) and leaves reports/health/<client>/<date>.md + .json.

Checks, all on complete days (yesterday and before), per platform with data. Day checks run only
when a sync already covers yesterday (else a not-yet-synced day would read as zero):
- sync: the last sync of a platform failed, or its last good sync ended more than 2 days ago
  (the daily task is not running).
- tracking: clicks in the last 2 days but 0 conversions, when the 14 days before had ≥ 5.
- GA4 key events: an event in GA4_KEY_EVENTS stops arriving (0 in 2 days, ≥ 5 in the 14 before)
  while sessions keep coming.
- reconciliation: Google Ads conversions vs GA4 google / cpc sessions with the Ads conversion event
  (GA4_ADS_CONVERSION_EVENT, default the first of GA4_KEY_EVENTS), last 7 days: > 30% apart.
- spend: yesterday at 0 or under 30% of the 14-day daily average, or over 1.8×.
- CPC: yesterday over 1.8× the 14-day average CPC.
- purchases (0.60): 2 days without a purchase in a store that was selling every day and keeps spending.
- results sheet (0.60): no new rows for much longer than this business's usual gap, or its last read failed.
Thresholds are deliberately loose: an alert should mean "look today", not noise.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .errlog import clean
from .publish import campaign_types
from .sales import PURCHASES_SQL, store_campaigns
from .sources.crm import quiet_days

MIN_BASE_CONV = 5
MIN_CLICKS_2D = 20
MIN_BASE_SALES = 35  # purchases in 14 days: with 2.5 a day, two days at zero are not bad luck
SPIKE, DROP = 1.8, 0.30
MIN_AVG_SPEND = 5.0
RECON_GAP, RECON_MIN = 0.30, 5
STALE_DAYS = 2  # yesterday's sync covers up to the day before; 2+ days behind = not running
ADS_PLATFORMS = ("google_ads", "meta")
NAMES = {"google_ads": "Google Ads", "meta": "Meta", "ga4": "GA4", "crm_sheet": "Hoja de seguimiento",
         "crm_respondio": "Respond.io"}


def _alert(alerts, severity, check, platform, message, **evidence):
    alerts.append({"severity": severity, "check": check, "platform": platform, "message": message,
                   "evidence": {k: (round(v, 2) if isinstance(v, float) else v) for k, v in evidence.items()}})


def purchase_checks(days: dict[date, tuple[float, float]], platform: str, y: date, alerts: list) -> None:
    """`days`: date → (spend, purchases) of the campaigns that sell directly."""
    recent = [y, y - timedelta(days=1)]
    base = sum((days.get(y - timedelta(days=i)) or (0, 0))[1] for i in range(2, 16))
    if base >= MIN_BASE_SALES and all((days.get(d) or (0, 0))[0] > 0 for d in recent) \
            and not sum(days[d][1] for d in recent):
        _alert(alerts, "alta", "compras_cero", platform,
               f"{NAMES[platform]}: 2 días sin una sola compra (antes: {base:g} en 14 días) y la venta directa sigue "
               "gastando. ¿Se cayó el evento de compra, el pago o la tienda?", purchases_14d_before=base)


def ads_checks(days: dict[date, dict], platform: str, y: date, alerts: list) -> None:
    """`days`: date → {spend, clicks, results} for one ads platform (campaign level summed)."""
    name = NAMES[platform]
    if not days:
        return
    get = lambda d, k: (days.get(d) or {}).get(k) or 0.0  # noqa: E731
    recent = [y, y - timedelta(days=1)]
    base = [y - timedelta(days=i) for i in range(2, 16)]
    clicks2 = sum(get(d, "clicks") for d in recent)
    conv2 = sum(get(d, "results") for d in recent)
    conv_base = sum(get(d, "results") for d in base)
    if clicks2 >= MIN_CLICKS_2D and conv2 == 0 and conv_base >= MIN_BASE_CONV:
        _alert(alerts, "alta", "tracking", platform,
               f"{name}: {clicks2:.0f} clics en 2 días y 0 conversiones (antes: {conv_base:g} en 14 días). "
               "¿Se rompió el tracking o el formulario?", clicks_2d=clicks2, conversions_14d_before=conv_base)
    avg = sum(get(d, "spend") for d in base) / len(base)
    spend_y = get(y, "spend")
    if avg >= MIN_AVG_SPEND:
        if spend_y == 0:
            _alert(alerts, "alta", "gasto_cero", platform,
                   f"{name}: ayer no gastó nada (promedio {avg:.2f}/día). ¿Campaña pausada, rechazada, sin "
                   "saldo o pago fallido?", spend_yesterday=0.0, avg_14d=avg)
        elif spend_y < DROP * avg:
            _alert(alerts, "media", "gasto_bajo", platform,
                   f"{name}: ayer gastó {spend_y:.2f}, menos del {DROP:.0%} de su promedio ({avg:.2f}/día).",
                   spend_yesterday=spend_y, avg_14d=avg)
        elif spend_y > SPIKE * avg:
            _alert(alerts, "media", "gasto_alto", platform,
                   f"{name}: ayer gastó {spend_y:.2f}, {spend_y / avg:.1f} × su promedio ({avg:.2f}/día).",
                   spend_yesterday=spend_y, avg_14d=avg)
    clicks_base = sum(get(d, "clicks") for d in base)
    cpc_base = sum(get(d, "spend") for d in base) / clicks_base if clicks_base else None
    clicks_y = get(y, "clicks")
    if cpc_base and clicks_y >= 10 and spend_y / clicks_y > SPIKE * cpc_base:
        _alert(alerts, "media", "cpc_alto", platform,
               f"{name}: CPC de ayer {spend_y / clicks_y:.2f}, {spend_y / clicks_y / cpc_base:.1f} × el de los "
               f"14 días previos ({cpc_base:.2f}). ¿Más competencia o cambio de puja?",
               cpc_yesterday=spend_y / clicks_y, cpc_14d=cpc_base)


def ga4_checks(days: dict[date, dict], events: list[str], y: date, alerts: list) -> None:
    """`days`: date → {sessions, events: {name: n}} (all sources)."""
    if not days:
        return
    recent = [y, y - timedelta(days=1)]
    base = [y - timedelta(days=i) for i in range(2, 16)]
    ses = lambda ds: sum((days.get(d) or {}).get("sessions", 0) for d in ds)  # noqa: E731
    ev = lambda ds, e: sum(((days.get(d) or {}).get("events") or {}).get(e, 0) for d in ds)  # noqa: E731
    if ses(base) and ses(recent) < 0.5 * ses(base) / 7:  # 2 days under half of the usual
        _alert(alerts, "media", "sesiones_bajas", "ga4",
               f"GA4: {ses(recent):.0f} sesiones en 2 días, la mitad de lo normal "
               f"({ses(base) / 7:.0f} cada 2 días). ¿Cayó el tag o el sitio?",
               sessions_2d=float(ses(recent)), usual_2d=ses(base) / 7)
    for e in events:
        if ev(recent, e) == 0 and ev(base, e) >= MIN_BASE_CONV and ses(recent) > 0:
            _alert(alerts, "alta", "evento_caido", "ga4",
                   f"GA4: el evento {e} no llegó en 2 días (antes: {ev(base, e):g} en 14 días) aunque hay "
                   "sesiones. ¿Se rompió el tag, el formulario o el botón?", event=e,
                   before_14d=float(ev(base, e)))


def sync_checks(runs: list[tuple], y: date, alerts: list) -> None:
    """`runs`: (platform, status, end_date, error) newest first."""
    # freshness = the furthest day any good run reached: a backfill of old dates (run last) must not
    # look like the daily sync stopped
    best: dict[str, date] = {}
    for platform, status, end, _ in runs:
        if status in ("ok", "partial") and end and (platform not in best or end > best[platform]):
            best[platform] = end
    seen = set()
    for platform, status, end, error in runs:
        end = best.get(platform, end)
        if platform in seen:
            continue
        seen.add(platform)
        name = NAMES.get(platform, platform)
        if status not in ("ok", "partial"):
            _alert(alerts, "alta", "sync_fallo", platform,
                   f"{name}: el último sync falló ({clean(str(error or ''))[:140]}). Los datos no están al día.")
        elif end and (y - end).days >= STALE_DAYS:
            _alert(alerts, "alta", "datos_viejos", platform,
                   f"{name}: el último sync bueno llega hasta {end.isoformat()}. ¿Corre la tarea diaria?",
                   last_day=end.isoformat())


def missing_checks(client: str, missing: dict, alerts: list) -> None:
    """0.60.2: days a platform would not hand over. They would read as days without spend."""
    for platform, days in missing.items():
        first, last = min(days), max(days)
        _alert(alerts, "media", "dias_sin_datos", platform,
               f"{NAMES.get(platform, platform)} no entregó {len(days)} día(s): {', '.join(list(days)[:5])}. Los totales que "
               f"los incluyen salen cortos. Pídelos otra vez: vacho sync --client {client} --platform {platform} "
               f"--from {first} --to {last}", days=list(days))


def sheet_checks(days: list[date], today: date, alerts: list) -> None:
    """The results sheet went quiet for this business's own rhythm: not being filled in, or the team uses another."""
    n = quiet_days(days, today)
    if n:
        last = max(d for d in days if d <= today)
        _alert(alerts, "media", "hoja_sin_filas", "crm_sheet",
               f"Hoja de seguimiento: sin filas nuevas desde el {last.isoformat()} ({n} días). ¿Dejaron de llenarla o el "
               "equipo usa otra hoja? Si es otra, pásale el link a Claude: se suma y esta queda para la historia.",
               last_day=last.isoformat(), days=n)


def reconcile(ads_conv: float, ga4_paid: float, event: str, alerts: list) -> None:
    hi = max(ads_conv, ga4_paid)
    if hi >= RECON_MIN and abs(ads_conv - ga4_paid) / hi > RECON_GAP:
        _alert(alerts, "media", "conciliacion", "google_ads",
               f"7 días: Google Ads cuenta {ads_conv:g} conversiones y GA4 {ga4_paid:g} {event} desde "
               f"google / cpc ({abs(ads_conv - ga4_paid) / hi:.0%} de diferencia). Normal es ±30%: revisa "
               "duplicados, acciones de conversión nuevas o el tag.", ads=ads_conv, ga4=ga4_paid, event=event)


def check(reg, client: str | None = None, today: date | None = None, save: bool = True) -> dict:
    s = reg.settings(client)
    today = today or datetime.now(ZoneInfo(s.timezone)).date()
    y = today - timedelta(days=1)
    start = y - timedelta(days=20)
    alerts: list[dict] = []
    store = reg.store
    if store.exists:
        with store.connect() as con:
            # A day with no rows is spend 0 only if a sync already covered it. Published after midnight,
            # before the next sync, "yesterday" is not in the store yet: those checks wait (no false alarm).
            synced = dict(con.execute("SELECT platform, max(end_date) FROM sync_runs WHERE client = ? AND "
                                      "status = 'ok' GROUP BY platform", [s.client]).fetchall())

            def covered(platform: str, table: str, extra: str = "") -> bool:
                end = synced.get(platform)
                if end is None:  # no run logged (old stores, tests): fall back to the data itself
                    end = con.execute(f"SELECT max(date) FROM {table} WHERE client = ?{extra}",
                                      [s.client] + ([platform] if extra else [])).fetchone()[0]
                return end is not None and end >= y
            off = {k for k, on in (("crm_sheet", s.crm_sheets), ("crm_respondio", s.respondio_api_token)) if not on}
            runs = con.execute("SELECT platform, status, end_date, error FROM sync_runs WHERE client = ? "
                               "ORDER BY finished_at DESC LIMIT 50", [s.client]).fetchall()
            sync_checks([r for r in runs if r[0] not in off], y, alerts)
            missing_checks(s.client, store.missing_days(con, s.client), alerts)
            for platform in ADS_PLATFORMS:
                if not covered(platform, "fact_daily", " AND platform = ?"):
                    continue
                rows = con.execute(
                    "SELECT date, SUM(spend), SUM(clicks), SUM(results) FROM fact_daily WHERE client = ? AND "
                    "platform = ? AND level = 'campaign' AND date BETWEEN ? AND ? GROUP BY date",
                    [s.client, platform, start, y]).fetchall()
                ads_checks({d: {"spend": sp or 0, "clicks": c or 0, "results": r or 0} for d, sp, c, r in rows},
                           platform, y, alerts)
                shops = {k[1:] for k in store_campaigns(con, s.client, start, y, campaign_types(con, s.client, start, y))
                         if k[0] == platform}
                sold: dict[date, tuple[float, float]] = {}
                for d, acc, cid, sp, n in con.execute(
                        f"SELECT date, account_id, entity_id, coalesce(spend, 0), coalesce({PURCHASES_SQL}, 0) FROM "
                        "fact_daily WHERE client = ? AND platform = ? AND level = 'campaign' AND date BETWEEN ? AND ?",
                        [s.client, platform, start, y]).fetchall() if shops else []:
                    if (acc, str(cid)) in shops:
                        a, b = sold.get(d, (0.0, 0.0))
                        sold[d] = (a + sp, b + n)
                purchase_checks(sold, platform, y, alerts)
            ga4 = con.execute("SELECT date, source, medium, sessions, extra FROM ga4_daily WHERE client = ? "
                              "AND date BETWEEN ? AND ?", [s.client, start, y]).fetchall()
            days: dict[date, dict] = {}
            paid = 0.0
            event = (s.ga4_ads_conversion_event or (s.ga4_key_events[0] if s.ga4_key_events else None))
            week = y - timedelta(days=6)
            for d, src, med, sessions, extra in ga4:
                ex = json.loads(extra) if isinstance(extra, str) else (extra or {})
                a = days.setdefault(d, {"sessions": 0, "events": {}})
                a["sessions"] += sessions or 0
                for k, v in ex.items():
                    if k.startswith("keyEvents:"):
                        e = k.split(":", 1)[1]
                        a["events"][e] = a["events"].get(e, 0) + float(v or 0)
                if event and d >= week and src == "google" and med == "cpc":
                    paid += float(ex.get(f"keyEvents:{event}") or 0)
            if days and covered("ga4", "ga4_daily"):
                ga4_checks(days, s.ga4_key_events, y, alerts)
            if s.crm_sheets:
                sheet_checks([r[0] for r in con.execute("SELECT DISTINCT date FROM crm_outcomes WHERE client = ?",
                                                        [s.client]).fetchall()], today, alerts)
            if event and days and max(days) >= y - timedelta(days=1):
                ads = con.execute("SELECT SUM(results) FROM fact_daily WHERE client = ? AND platform = "
                                  "'google_ads' AND level = 'campaign' AND date BETWEEN ? AND ?",
                                  [s.client, week, y]).fetchone()[0]
                if ads is not None:
                    reconcile(float(ads), paid, event, alerts)
    order = {"alta": 0, "media": 1}
    alerts.sort(key=lambda a: order.get(a["severity"], 2))
    out = {"client": s.client, "date": today.isoformat(), "alerts": alerts,
           "ok": not any(a["severity"] == "alta" for a in alerts)}
    if save:
        out["saved_to"] = _save(reg.configs.root, out)
    return out


def _save(root: Path, out: dict) -> str:
    d = Path(root) / "reports" / "health" / out["client"]
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{out['date']}.json").write_text(json.dumps(out, ensure_ascii=False, indent=2, default=str),
                                           encoding="utf-8")
    lines = [f"# Salud de {out['client']} · {out['date']}", ""]
    lines += [f"- [{a['severity']}] {a['message']}" for a in out["alerts"]] or ["Todo en orden."]
    (d / f"{out['date']}.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return str(d / f"{out['date']}.md")
