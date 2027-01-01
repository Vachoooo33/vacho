"""Parte diario (0.48): one short email at the start of the day with what matters in every account.

Reads ONLY the local store (and the portal's media plan, already cached by Free Roam): 0 tokens,
no AI. Order, so it can be read in 30 seconds:

1. «Ojo hoy»: the health check's high alerts (tracking broke, spend at 0, sync failed...).
2. «Oportunidades»: last 7 days, per platform, campaigns clearly cheaper than the platform's average
   (candidates for more budget) and those clearly costlier with real spend (to review).
3. «Lo técnico»: yesterday per platform (spend, results, cost per result against its reference) and
   the month's pacing against the portal plan.

Cost per result reference, per platform: the average of the 30 days before yesterday, or the
ceiling the user sets per client in PARTE_CPL_MAX ("12" for every platform, or
"meta=2.5,google_ads=20"). A platform's units are never mixed with another's.

Sending (root .env only; the password never in clients/*.env, chat or git):
    PARTE=correo                 off by default
    PARTE_PARA=a@x.com,b@x.com   recipients
    PARTE_SMTP_USER=...          the account that sends (Gmail / Google Workspace: an app password)
    PARTE_SMTP_PASSWORD=...
    PARTE_SMTP_HOST=smtp.gmail.com  PARTE_SMTP_PORT=465 (465 SSL, 587 STARTTLS)
    PARTE_FINDE=true             also on Saturday and Sunday (default: weekdays only)

The scheduled sync sends it once per day after the last client syncs (and after Free Roam).
`vacho parte` shows it without sending; `--enviar` sends it now.
"""
from __future__ import annotations

import json
import smtplib
import ssl
from calendar import monthrange
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from .config import _bool
from .errors import ConfigError

NAMES = {"google_ads": "Google Ads", "meta": "Meta", "tiktok": "TikTok"}
REF_DAYS = 30
CHEAP, COSTLY = 0.75, 1.5      # opportunity / review thresholds against the platform's 7-day average
SPIKE = 1.5                    # yesterday's cost per result over 1.5× the 30-day average = disparado
MIN_RESULTS = 5                # a campaign needs 5+ results in 7 days to be called cheaper
MIN_SHARE_CHEAP, MIN_SHARE_COSTLY = 0.05, 0.15
PACE_BAND = 0.10               # ±10% = en línea, like the portal
PACE_ALERT = 0.10              # projected month end 10%+ away from the plan = «Ojo hoy», with the daily fix
MONTHS = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]
DAYS = ["lun", "mar", "mié", "jue", "vie", "sáb", "dom"]


# ------------------------------------------------------------------ reading the settings
def cpl_ceilings(raw: str | None) -> dict[str, float]:
    """"12" -> {"*": 12.0}; "meta=2.5,google_ads=20" -> per platform. Anything unreadable is ignored."""
    out: dict[str, float] = {}
    for part in (raw or "").split(","):
        k, sep, v = part.partition("=")
        key, val = (k.strip().lower().replace("-", "_"), v) if sep else ("*", k)
        try:
            n = float(val.strip().replace(",", "."))
        except ValueError:
            continue
        if n > 0 and key:
            out[key] = n
    return out


def mail_config(base: dict) -> dict:
    """Root .env → sending settings. Never returns or prints the password itself."""
    port = (base.get("PARTE_SMTP_PORT") or "465").strip()
    return {"mode": (base.get("PARTE") or "off").strip().lower(),
            "to": [x.strip() for x in (base.get("PARTE_PARA") or "").split(",") if "@" in x],
            "host": (base.get("PARTE_SMTP_HOST") or "smtp.gmail.com").strip(),
            "port": int(port) if port.isdigit() else 465,
            "user": (base.get("PARTE_SMTP_USER") or "").strip(),
            "password_set": bool((base.get("PARTE_SMTP_PASSWORD") or "").strip()),
            "weekends": _bool(base.get("PARTE_FINDE"))}


def due(cfg: dict, today: date) -> tuple[bool, str | None]:
    """Whether the scheduled run should send today, and why not."""
    if cfg["mode"] != "correo":
        return False, "PARTE no está en «correo»"
    if today.weekday() >= 5 and not cfg["weekends"]:
        return False, "fin de semana (PARTE_FINDE=true para recibirlo también sábado y domingo)"
    return True, None


# ------------------------------------------------------------------ the numbers (pure)
def _cpr(spend: float, results: float) -> float | None:
    return spend / results if results > 0 else None


def why(now: list[float], ref: list[float]) -> dict | None:
    """Why the cost per result moved: cost per result = CPM/1000 × 1/CTR × 1/(click → result), so in logs
    each factor adds its share. `now`/`ref` = [spend, results, impressions, clicks]. → the factor that
    pushed the cost up the most, or None without impressions and clicks on both sides."""
    import math
    sp, r, im, cl = now
    sp0, r0, im0, cl0 = ref
    if not (im and cl and r and im0 and cl0 and r0 and sp and sp0):
        return None
    parts = {"cpm": math.log((sp / im) / (sp0 / im0)), "ctr": -math.log((cl / im) / (cl0 / im0)),
             "cvr": -math.log((r / cl) / (r0 / cl0))}
    k = max(parts, key=parts.get)
    if parts[k] < math.log(1.1):  # nothing moved 10%+ on its own: no single culprit to name
        return None
    ratio = {"cpm": (sp / im) / (sp0 / im0), "ctr": (cl / im) / (cl0 / im0), "cvr": (r / cl) / (r0 / cl0)}[k]
    return {"factor": k, "ratio": ratio}


def platform_block(rows: list[tuple], platform: str, y: date, ceiling: float | None,
                   plan_amount: float | None, month_days: tuple[int, int]) -> dict:
    """`rows`: (date, campaign, spend, results[, impressions, clicks]) campaign level for one platform,
    from y-37 (or the 1st of the month, whichever is earlier) to y. → yesterday, reference, alerts,
    pacing, campaigns."""
    by_day: dict[date, list[float]] = {}
    for row in rows:
        t = by_day.setdefault(row[0], [0.0, 0.0, 0.0, 0.0])
        for i, v in enumerate(row[2:6]):
            t[i] += v or 0.0
    sp_y, r_y = by_day.get(y, [0.0, 0.0])[:2]
    avg7_day = sum(by_day.get(y - timedelta(days=i), [0.0])[0] for i in range(7)) / 7
    ref_days = [y - timedelta(days=i) for i in range(1, REF_DAYS + 1)]
    ref_tot = [sum(by_day.get(d, [0.0] * 4)[i] for d in ref_days) for i in range(4)]
    sp_ref, r_ref = ref_tot[:2]
    avg = _cpr(sp_ref, r_ref)
    ref, ref_kind = (ceiling, "tope") if ceiling else (avg, "promedio")
    out = {"platform": platform, "name": NAMES.get(platform, platform), "spend": sp_y, "results": r_y,
           "cpr": _cpr(sp_y, r_y), "ref": ref, "ref_kind": ref_kind, "alerts": [], "pace": None,
           "opportunities": [], "reviews": [], "avg7_day": avg7_day}
    cpr_y = out["cpr"]
    now = by_day.get(y, [0.0] * 4)
    if ref:
        if cpr_y is not None and cpr_y > (ref if ref_kind == "tope" else SPIKE * ref):
            out["alerts"].append(("cpr_alto", cpr_y / ref))
            out["why"] = why(now, ref_tot)
        elif cpr_y is None and sp_y >= 2 * ref:
            out["alerts"].append(("sin_resultados", sp_y / ref))
            out["clicks"] = now[3]
    # pacing: month to date against the plan, pro rata of the days gone
    elapsed, length = month_days
    if plan_amount:
        mtd = sum(v[0] for d, v in by_day.items() if d.year == y.year and d.month == y.month and d <= y)
        expected = plan_amount * elapsed / length
        proj = mtd / elapsed * length if elapsed else 0.0
        state = ("en_linea" if expected and abs(mtd - expected) <= PACE_BAND * expected
                 else "arriba" if mtd > expected else "abajo")
        left = length - elapsed  # today included: yesterday is the last day counted
        out["pace"] = {"plan": plan_amount, "mtd": mtd, "expected": expected, "projection": proj,
                       "state": state, "days_left": left, "avg_day": mtd / elapsed if elapsed else 0.0,
                       "need_day": max(plan_amount - mtd, 0.0) / left if left else None,
                       "off": bool(left) and abs(proj - plan_amount) > PACE_ALERT * plan_amount}
    # campaigns, last 7 days against the platform's own 7-day average
    week = {y - timedelta(days=i) for i in range(7)}
    camps: dict[str, list[float]] = {}
    for d, name, sp, r, *_ in rows:
        if d in week:
            c = camps.setdefault(name or "(sin nombre)", [0.0, 0.0])
            c[0] += sp or 0.0
            c[1] += r or 0.0
    total_sp = sum(c[0] for c in camps.values())
    avg7 = _cpr(total_sp, sum(c[1] for c in camps.values()))
    if avg7 and total_sp and len([c for c in camps.values() if c[0] > 0]) >= 2:
        for name, (sp, r) in sorted(camps.items(), key=lambda kv: -kv[1][0]):
            share, cpr = sp / total_sp, _cpr(sp, r)
            if cpr and r >= MIN_RESULTS and share >= MIN_SHARE_CHEAP and cpr <= CHEAP * avg7:
                out["opportunities"].append({"campaign": name, "cpr": cpr, "avg": avg7, "share": share,
                                             "results": r})
            elif share >= MIN_SHARE_COSTLY and ((cpr and cpr >= COSTLY * avg7) or (not r and sp >= 2 * avg7)):
                out["reviews"].append({"campaign": name, "cpr": cpr, "avg": avg7, "share": share,
                                       "spend": sp})
    out["opportunities"] = out["opportunities"][:2]
    out["reviews"] = out["reviews"][:2]
    return out


# ------------------------------------------------------------------ reading the store
def client_parte(reg, client: str | None, today: date | None = None) -> dict:
    s = reg.settings(client)
    today = today or datetime.now(ZoneInfo(s.timezone)).date()
    y = today - timedelta(days=1)
    start = min(y - timedelta(days=REF_DAYS + 7), y.replace(day=1))
    ceilings = cpl_ceilings(s.parte_cpl_max)
    month = y.strftime("%Y-%m")
    plan = _plan(reg, s.client, month)
    month_days = (y.day, monthrange(y.year, y.month)[1])
    blocks, currency, last_day, funds_rows, dates = [], None, None, [], []
    store = reg.store
    if store.exists:
        with store.connect() as con:
            last_day = con.execute("SELECT max(date) FROM fact_daily WHERE client = ? AND level = 'campaign'",
                                   [s.client]).fetchone()[0]
            plats = [p for (p,) in con.execute(
                "SELECT DISTINCT platform FROM fact_daily WHERE client = ? AND level = 'campaign' AND date "
                "BETWEEN ? AND ? AND spend > 0", [s.client, y - timedelta(days=6), y]).fetchall()]
            for p in sorted(plats):
                rows = con.execute(
                    "SELECT date, campaign_name, SUM(spend), SUM(results), SUM(impressions), SUM(clicks) "
                    "FROM fact_daily WHERE client = ? AND "
                    "platform = ? AND level = 'campaign' AND date BETWEEN ? AND ? GROUP BY date, campaign_name",
                    [s.client, p, start, y]).fetchall()
                amount = ((plan or {}).get("platforms") or {}).get(p)
                blocks.append(platform_block(rows, p, y, ceilings.get(p) or ceilings.get("*"), amount, month_days))
            funds_rows = store.funds(con, s.client)
            dates = store.adset_dates(con, s.client)
            currency = (con.execute("SELECT any_value(currency) FROM fact_daily WHERE client = ? AND currency "
                                    "IS NOT NULL", [s.client]).fetchone() or [None])[0]
    try:
        from .health import check
        alerts = [a["message"] for a in check(reg, client, today=today, save=False)["alerts"]
                  if a["severity"] == "alta"]
    except Exception:  # noqa: BLE001 - the parte must not fail because health could not run
        alerts = []
    ages = None
    try:
        from .ages import breakdown, target
        if target(s.target_ages):
            ages = breakdown(reg, client, 7, today=today)
    except Exception:  # noqa: BLE001 - the parte must not fail because of the age check
        ages = None
    segs = {}
    try:
        from .segments import breakdown as seg_breakdown, targets
        for dim, tg in targets(s).items():
            if tg:
                segs[dim] = seg_breakdown(reg, client, dim, 7, today=today)
    except Exception:  # noqa: BLE001 - the parte must not fail because of these checks
        segs = {}
    return {"client": s.client, "name": s.client_name or s.client, "date": today.isoformat(),
            "ages": ages, "segments": segs,
            "yesterday": y.isoformat(), "currency": currency or (plan or {}).get("currency") or "",
            "stale": bool(last_day and last_day < y) or not last_day,
            "last_day": last_day.isoformat() if last_day else None,
            "dates": dates_view(dates, today, ZoneInfo(s.timezone)),
            "agenda": agenda_news(reg.configs.root, s.client, y.isoformat()),
            "alerts": alerts[:3], "platforms": blocks, "funds": funds_view(funds_rows, blocks, today)}


ENDED_DAYS, ENDING_DAYS = 7, 2  # an ad set that ended long ago was left on purpose: not news any more


def dates_view(rows: list[dict], today: date, tz: ZoneInfo) -> dict:
    """0.61: {ended: on but past the end date (spends nothing), ending: the ones about to}."""
    out: dict = {"ended": [], "ending": []}
    for r in rows:
        end = r["end"].astimezone(tz)
        days = (end.date() - today).days
        item = {"name": r["name"], "end": end.date().isoformat(), "daily_budget": r["daily_budget"]}
        if end <= datetime.now(tz) and -ENDED_DAYS <= days <= 0:
            out["ended"].append(item)
        elif end > datetime.now(tz) and 0 <= days <= ENDING_DAYS:
            out["ending"].append(item)
    return out


def dates_lines(d: dict) -> list[str]:
    def names(rows):
        some = ", ".join(f"«{r['name']}»" for r in rows[:3])
        return some + (f" y {len(rows) - 3} más" if len(rows) > 3 else "")

    def day(iso):
        x = date.fromisoformat(iso)
        return f"{x.day} {MONTHS[x.month - 1]}"
    out = []
    if d.get("ended"):
        one, rows = len(d["ended"]) == 1, d["ended"]
        out.append(f"Meta: {names(rows)} {'sigue prendido' if one else 'siguen prendidos'} pero "
                   f"{'terminó' if one else 'terminaron'} el {day(rows[-1]['end'])}: ya no "
                   f"{'gasta' if one else 'gastan'}. Cambia la fecha de fin si {'debe' if one else 'deben'} seguir.")
    if d.get("ending"):
        one, rows = len(d["ending"]) == 1, d["ending"]
        out.append(f"Meta: {names(rows)} {'termina' if one else 'terminan'} el {day(rows[0]['end'])}. Si "
                   f"{'sigue' if one else 'siguen'} el próximo mes, cambia la fecha antes.")
    return out


def agenda_news(root, client: str, since: str) -> list[str]:
    from .agenda import news
    return news(root, client, since)


def funds_view(rows: list[dict], blocks: list[dict], today: date) -> list[dict]:
    """0.58.6: each account's money left (last sync's reading) with how many days it lasts at the last 7 days'
    spend, and what the month's plan still needs."""
    from .funds import lasts
    by = {b["platform"]: b for b in blocks}
    out = []
    for r in rows:
        b = by.get(r["platform"]) or {}
        avg = b.get("avg7_day") or 0.0
        pc = b.get("pace")
        checked = r.get("checked_at")
        out.append({**r, "name": NAMES.get(r["platform"], r["platform"]), "avg_day": avg,
                    "days": lasts(r.get("remaining"), avg),
                    "plan_left": max(pc["plan"] - pc["mtd"], 0.0) if pc else None,
                    "checked": checked.date().isoformat() if checked else None,
                    "old": bool(checked and (today - checked.date()).days > 2)})
    return out


def _plan(reg, client: str, month: str) -> dict | None:
    """The portal plan's last copy (Free Roam refreshes it every morning). No network call here."""
    from .portal_plan import cached
    data = cached(reg.configs.root, client) or {}
    p = (data.get("months") or {}).get(month)
    return {**p, "currency": data.get("currency")} if p else None


# ------------------------------------------------------------------ words
def _m(v: float | None, cur: str) -> str:
    if v is None:
        return "—"
    sym = {"PEN": "S/ ", "USD": "US$ ", "EUR": "€", "GBP": "£", "MXN": "MX$ ", "COP": "COL$ "}.get(cur, "")
    return f"{sym}{v:,.2f}" if sym else f"{v:,.2f} {cur}".strip()


def _n(v: float) -> str:
    return f"{v:,.0f}" if float(v).is_integer() else f"{v:,.1f}"


def _pct(x: float) -> str:
    return f"{abs(x - 1):.0%}"


def _dearer(ratio: float) -> str:
    """1.5 → «50% más caro»; 4.7 → «4,7 veces»: past 2× a percentage reads badly (371% más caro)."""
    return f"{ratio:.1f}".replace(".", ",") + " veces" if ratio >= 2 else f"{_pct(ratio)} más caro"


WHY = {
    ("cpm", True): "mostrar los anuncios costó {p} más (CPM)",
    ("ctr", False): "menos gente hizo clic (CTR −{p})",
    ("cvr", False): "menos clics terminaron en resultado (clic → resultado −{p})",
}


def why_line(w: dict | None) -> str:
    """' Lo que más pesó: …' for a cost-per-result spike, or ''."""
    if not w:
        return ""
    up = w["ratio"] > 1
    text = WHY.get((w["factor"], up))
    return f" Lo que más pesó: {text.format(p=_pct(w['ratio']))}." if text else ""


def lines(p: dict) -> dict:
    """One client → {ojo, oportunidades, tecnico} as short plain sentences."""
    cur, ojo, opp, tec = p["currency"], list(p["alerts"]), [], []
    if p["stale"]:
        ojo.insert(0, "Los datos llegan hasta " + (p["last_day"] or "ningún día")
                   + ": el sync de hoy no trajo ayer. Corre `vacho sync` y luego `vacho parte --enviar`.")
    ojo += dates_lines(p.get("dates") or {}) + list(p.get("agenda") or [])
    for b in p["platforms"]:
        nm = b["name"]
        for kind, ratio in b["alerts"]:
            if kind == "cpr_alto":
                ref = "tu tope" if b["ref_kind"] == "tope" else "el promedio de 30 días"
                more = _dearer(ratio).replace("más caro", "más")
                ojo.append(f"{nm}: ayer cada resultado costó {_m(b['cpr'], cur)}, {more} {'que ' if 'más' in more else ''}"
                           f"{ref} ({_m(b['ref'], cur)})." + why_line(b.get("why")))
            else:
                clicks = b.get("clicks") or 0
                tail = (f" Tuvo {clicks:,.0f} clics y ningún resultado: revisa el formulario, el WhatsApp o el "
                        "tracking." if clicks >= 10 else "")
                ojo.append(f"{nm}: ayer gastó {_m(b['spend'], cur)} y no trajo resultados "
                           f"(normalmente cada uno cuesta {_m(b['ref'], cur)})." + tail)
        for o in b["opportunities"]:
            opp.append(f"{nm} · {o['campaign']}: cada resultado sale {_pct(o['cpr'] / o['avg'])} más barato que el "
                       f"promedio ({_m(o['cpr'], cur)} vs {_m(o['avg'], cur)}, {_n(o['results'])} en 7 días). "
                       "Candidata a más presupuesto.")
        for r in b["reviews"]:
            d = _dearer(r["cpr"] / r["avg"]) if r["cpr"] else ""
            why = (f"cada resultado sale {d}{' el promedio' if 'veces' in d else ''} ({_m(r['cpr'], cur)} vs "
                   f"{_m(r['avg'], cur)})" if r["cpr"] else f"gastó {_m(r['spend'], cur)} en 7 días sin resultados")
            opp.append(f"{nm} · {r['campaign']}: por revisar, {why} y se lleva el {r['share']:.0%} de la inversión.")
        cpr = f", {_m(b['cpr'], cur)} c/u" if b["cpr"] is not None else ""
        ref = (f" (tope {_m(b['ref'], cur)})" if b["ref_kind"] == "tope" and b["ref"] else
               f" (promedio 30 días {_m(b['ref'], cur)})" if b["ref"] else "")
        tec.append(f"{nm}, ayer: {_m(b['spend'], cur)} · {_n(b['results'])} resultados{cpr}{ref}.")
        pc = b["pace"]
        if pc and pc["off"]:
            if pc["mtd"] >= pc["plan"]:
                ojo.append(f"{nm} ya gastó {_m(pc['mtd'], cur)}, todo el plan del mes ({_m(pc['plan'], cur)}), y "
                           f"quedan {pc['days_left']} días.")
            else:
                down = pc["projection"] < pc["plan"]
                ojo.append(f"{nm} va por {'debajo' if down else 'encima'} del plan: a este ritmo cierra en "
                           f"{_m(pc['projection'], cur)} de {_m(pc['plan'], cur)}. Para "
                           f"{'llegar' if down else 'cerrar en el plan'}, "
                           f"{'necesita' if down else 'baja a'} {_m(pc['need_day'], cur)}/día los "
                           f"{pc['days_left']} días que quedan (hoy promedia {_m(pc['avg_day'], cur)}/día).")
        if pc:
            st = {"en_linea": "en línea", "arriba": "por encima", "abajo": "por debajo"}[pc["state"]]
            tec.append(f"{nm}, ritmo del mes: {_m(pc['mtd'], cur)} de {_m(pc['plan'], cur)} ({st}; a este ritmo "
                       f"cierra en {_m(pc['projection'], cur)}).")
    for f in p.get("funds") or []:
        ojo_line, tec_line = funds_lines(f)
        if ojo_line:
            ojo.append(ojo_line)
        if tec_line:
            tec.append(tec_line)
    ag = p.get("ages")
    if ag and ag.get("target"):
        from .ages import NAMES, alert_line, target
        tg = target(ag["target"].replace("–", "-"))
        for plat, b in (ag.get("platforms") or {}).items():
            line = alert_line(plat, b, tg, lambda v: _m(v, cur))
            if line:
                ojo.append(line)
            if b.get("outside_share") is not None and b.get("total_spend"):
                tec.append(f"{NAMES.get(plat, plat)}, edades (7 días): "
                           f"{1 - b['outside_share']:.0%} del gasto en tu rango o cerca ({ag['target']}).")
    if p.get("segments"):
        from .segments import NAMES as SN, alert_line as seg_line
        for dim, sg in p["segments"].items():
            tg = sg.get("target_raw")
            for plat, b in (sg.get("platforms") or {}).items():
                line = seg_line(dim, plat, b, tg, lambda v: _m(v, cur))
                if line:
                    ojo.append(line)
                if b.get("outside_share") is not None and b.get("total_spend"):
                    what = "género" if dim == "gender" else "ubicaciones"
                    tec.append(f"{SN.get(plat, plat)}, {what} (7 días): {1 - b['outside_share']:.0%} del gasto en tu "
                               f"público ({sg['target']}).")
    return {"ojo": ojo, "oportunidades": opp, "tecnico": tec}


def funds_lines(f: dict) -> tuple[str | None, str | None]:
    """One account's money left → («Ojo hoy» line or None, «Lo técnico» line or None)."""
    from .funds import KINDS, LOW_DAYS
    nm, cur, rem, kind = f["name"], f.get("currency") or "", f.get("remaining"), f.get("kind")
    what = KINDS.get(kind, "saldo")
    when = f" (dato del {f['checked']})" if f.get("old") else ""
    if kind in ("sin_limite", "no_disponible"):
        return None, None
    if rem is None:
        shown = f": {f['detail']}" if f.get("detail") else ""
        return None, f"{nm}, saldo: no se pudo leer el {what}{shown}{when}."
    if rem <= 0:
        return (f"{nm}: el {what} llegó a {_m(0, cur)}{when}. Los anuncios se detienen hasta que recargues o subas "
                "el límite.", None)
    days, avg = f.get("days"), f.get("avg_day") or 0.0
    if days is not None and days <= LOW_DAYS:
        return (f"{nm}: quedan {_m(rem, cur)} de {what}{when}; con el gasto de los últimos 7 días ({_m(avg, cur)}/día) "
                f"alcanza para ~{max(days, 0):.1f} días. Recarga o sube el límite para que no se detengan los "
                "anuncios.".replace(".0 días", " días"), None)
    line = f"{nm}, saldo: {_m(rem, cur)} ({what}{', alcanza ~' + f'{days:.0f} días con el gasto de 7 días' if days else ''})"
    gap = (f["plan_left"] or 0.0) - rem
    if f.get("plan_left") and gap > 0:
        line += f"; para terminar el plan del mes faltan {_m(f['plan_left'], cur)}: carga {_m(gap, cur)} más"
    return None, line + f"{when}."


GLOSSARY = [  # 0.57, level principiante: only the terms that appear in that day's parte
    ("costo por resultado", "Costo por resultado: lo invertido dividido entre los resultados que cuenta la plataforma "
                            "(mensajes, formularios, compras…). No es lo mismo que una venta."),
    ("CPM", "CPM: lo que cuesta mostrar el anuncio mil veces. Si sube, todo lo demás sale más caro."),
    ("CTR", "CTR: de cada 100 personas que ven el anuncio, cuántas hacen clic."),
    ("saldo", "Saldo: la plata que le queda a la cuenta publicitaria (prepago, límite de gasto o presupuesto de la "
              "cuenta). Si llega a cero, los anuncios se detienen aunque el plan del mes tenga presupuesto."),
    ("ritmo", "Ritmo del mes: lo gastado hasta ayer contra lo que debería llevar según el plan."),
    ("Advantage+", "Advantage+ audiencia: Meta puede salir de tus edades, género e intereses si cree que encuentra "
                   "resultados más baratos. Apagado, respeta tu segmentación al pie de la letra."),
    ("promedio de 30 días", "Promedio de 30 días: el costo por resultado normal de la cuenta, para comparar el de "
                            "ayer."),
    ("Presencia", "Presencia (Google): mostrar anuncios solo a quien está o suele estar en tus ubicaciones, no a quien "
                  "solo se interesa en ellas."),
]


def render(partes: list[dict], today: date, level: str | None = None) -> dict:
    """→ {subject, text, html} for one email with every client. level (0.57): avanzado leaves out «Lo técnico»;
    principiante adds what each term means at the end."""
    blocks = [(p, lines(p)) for p in partes]
    n = sum(len(x["ojo"]) + len(x["oportunidades"]) for _, x in blocks)
    when = f"{DAYS[today.weekday()]} {today.day} {MONTHS[today.month - 1]}"
    subject = f"Vacho · parte del {when}" + (f" · {n} cosa{'s' if n != 1 else ''} para mirar" if n else " · todo en orden")
    text, html = [f"Parte de Vacho · {when}", ""], []
    for p, x in blocks:
        text += [f"== {p['name']} ==", ""]
        html.append(f'<h2 style="font:800 20px/1.2 \'Barlow Condensed\',Arial,sans-serif;text-transform:uppercase;'
                    f'letter-spacing:.04em;margin:24px 0 8px;color:#0F0F0F">{escape(p["name"])}</h2>')
        for key, title in (("ojo", "Ojo hoy"), ("oportunidades", "Oportunidades"), ("tecnico", "Lo técnico")):
            if key == "tecnico" and level == "avanzado":
                continue
            items = x[key] or (["Nada raro: todo dentro de lo normal."] if key == "ojo" else
                               ["Nada que destaque en los últimos 7 días."] if key == "oportunidades" else [])
            if not items:
                continue
            text += [title.upper()] + [f"- {i}" for i in items] + [""]
            color = "#4D6040" if key != "tecnico" else "#55584F"
            html.append(f'<p style="font:600 11px/1.4 \'JetBrains Mono\',monospace;letter-spacing:.14em;'
                        f'text-transform:uppercase;color:{color};margin:16px 0 6px">{title}</p><ul style="margin:0;'
                        f'padding-left:18px">' + "".join(
                            f'<li style="margin:0 0 6px;{"color:#55584F;font-size:13px" if key == "tecnico" else ""}">'
                            f"{escape(i)}</li>" for i in items) + "</ul>")
    if level == "principiante":
        said = "\n".join(text)
        terms = [d for k, d in GLOSSARY if k.lower() in said.lower()]
        if terms:
            text += ["CÓMO LEERLO"] + [f"- {d}" for d in terms] + [""]
            html.append('<p style="font:600 11px/1.4 \'JetBrains Mono\',monospace;letter-spacing:.14em;'
                        'text-transform:uppercase;color:#55584F;margin:20px 0 6px">Cómo leerlo</p><ul style="margin:0;'
                        'padding-left:18px">' + "".join(f'<li style="margin:0 0 6px;color:#55584F;font-size:13px">'
                                                        f"{escape(d)}</li>" for d in terms) + "</ul>")
    foot = "Lo arma Vacho en tu computadora con los datos de ayer, sin IA. Para apagarlo: PARTE=off en el .env."
    text += ["—", foot]
    body = ('<div style="max-width:600px;margin:0 auto;padding:24px;background:#F2EFE8;color:#0F0F0F;'
            'font:15px/1.5 Inter,Arial,sans-serif"><p style="font:600 11px/1.4 \'JetBrains Mono\',monospace;'
            f'letter-spacing:.14em;text-transform:uppercase;color:#4D6040;margin:0">Parte de Vacho · {escape(when)}</p>'
            + "".join(html) + f'<p style="margin:28px 0 0;font-size:12px;color:#55584F">{escape(foot)}</p></div>')
    return {"subject": subject, "text": "\n".join(text) + "\n", "html": body}


# ------------------------------------------------------------------ sending
def send_mail(base: dict, msg: dict) -> dict:
    cfg = mail_config(base)
    missing = [k for k, ok in (("PARTE_PARA", cfg["to"]), ("PARTE_SMTP_USER", cfg["user"]),
                               ("PARTE_SMTP_PASSWORD", cfg["password_set"])) if not ok]
    if missing:
        raise ConfigError(f"Falta {', '.join(missing)} en el .env de la carpeta de Vacho.",
                          hint="Gmail o Google Workspace: crea una contraseña de aplicación en "
                               "https://myaccount.google.com/apppasswords y ponla en PARTE_SMTP_PASSWORD.")
    m = EmailMessage()
    m["Subject"], m["From"], m["To"] = msg["subject"], formataddr(("Vacho", cfg["user"])), ", ".join(cfg["to"])
    m.set_content(msg["text"])
    m.add_alternative(msg["html"], subtype="html")
    pw = base.get("PARTE_SMTP_PASSWORD", "").strip()
    ctx = ssl.create_default_context()
    try:
        if cfg["port"] == 465:
            with smtplib.SMTP_SSL(cfg["host"], 465, context=ctx, timeout=30) as s:
                s.login(cfg["user"], pw)
                s.send_message(m)
        else:
            with smtplib.SMTP(cfg["host"], cfg["port"], timeout=30) as s:
                s.starttls(context=ctx)
                s.login(cfg["user"], pw)
                s.send_message(m)
    except smtplib.SMTPAuthenticationError as exc:
        raise ConfigError("El servidor de correo rechazó el usuario o la contraseña.",
                          hint="En Gmail usa una contraseña de aplicación, no la de tu cuenta.") from exc
    except (smtplib.SMTPException, OSError) as exc:
        raise ConfigError(f"No pude enviar el parte: {type(exc).__name__}.") from exc
    return {"sent_to": len(cfg["to"])}


SETUP_KEYS = {"to": "PARTE_PARA", "sender": "PARTE_SMTP_USER", "host": "PARTE_SMTP_HOST", "port": "PARTE_SMTP_PORT"}


def _fresh(reg) -> dict:
    """The root .env as it is now: `vacho parte --clave` or parte_setup may have changed it while the
    server kept running, and the parte must see that without a restart."""
    from .config import env_values
    base = reg.configs.base
    for k, v in env_values(Path(reg.configs.root) / ".env").items():
        if (k.startswith("PARTE") or k == "VACHO_NIVEL") and v is not None:
            base[k] = v
    return base


def status(reg) -> dict:
    """Where the parte stands on this PC: settings (never the password, only whether it is set), each
    client's ceiling, what is missing and the last one sent."""
    cfg = mail_config(_fresh(reg))
    ceilings = {}
    for c in reg.configs.list_clients():
        try:
            ceilings[c] = reg.settings(c).parte_cpl_max or "promedio de 30 días"
        except Exception:  # noqa: BLE001 - a broken profile is not the parte's business
            continue
    missing = [k for k, ok in (("PARTE_PARA", cfg["to"]), ("PARTE_SMTP_USER", cfg["user"]),
                               ("PARTE_SMTP_PASSWORD", cfg["password_set"])) if not ok]
    sent = sorted((Path(reg.configs.root) / "reports" / "parte").glob("*.json"))
    return {"mode": cfg["mode"], "to": cfg["to"], "sender": cfg["user"], "host": cfg["host"], "port": cfg["port"],
            "password_set": cfg["password_set"], "weekends": cfg["weekends"], "ceilings": ceilings,
            "missing": missing, "ready": cfg["mode"] == "correo" and not missing,
            "last_sent": sent[-1].stem if sent else None,
            "password_how": "En PowerShell, desde la carpeta de Vacho: vacho parte --clave (la pide sin mostrarla). "
                            "Contraseña de aplicación de Google: https://myaccount.google.com/apppasswords"}


def configure(reg, to: list[str] | None = None, sender: str | None = None, weekends: bool | None = None,
              on: bool | None = None, ceilings: dict[str, str] | None = None, host: str | None = None,
              port: int | None = None, confirm: bool = False) -> dict:
    """Dry run by default: what would change in .env (root) and clients/<c>.env. Never the password."""
    import re

    from .google_auth import upsert_env
    root, changes, errors = Path(reg.configs.root), {}, []
    if to is not None:
        bad = [x for x in to if not re.fullmatch(r"[^@\s,]+@[^@\s,]+\.[^@\s,]+", x.strip())]
        if bad or not to:
            errors.append(f"Correo no válido: {', '.join(bad) or '(vacío)'}")
        changes.setdefault(".env", {})["PARTE_PARA"] = ",".join(x.strip() for x in to)
    if sender is not None:
        if not re.fullmatch(r"[^@\s,]+@[^@\s,]+\.[^@\s,]+", sender.strip()):
            errors.append(f"Correo que envía no válido: {sender}")
        changes.setdefault(".env", {})["PARTE_SMTP_USER"] = sender.strip()
    if host is not None:
        changes.setdefault(".env", {})["PARTE_SMTP_HOST"] = host.strip()
    if port is not None:
        changes.setdefault(".env", {})["PARTE_SMTP_PORT"] = str(int(port))
    if weekends is not None:
        changes.setdefault(".env", {})["PARTE_FINDE"] = "true" if weekends else "false"
    if on is not None:
        changes.setdefault(".env", {})["PARTE"] = "correo" if on else "off"
    known = set(reg.configs.list_clients())
    for c, v in (ceilings or {}).items():
        if c not in known:
            errors.append(f"Cliente desconocido: {c}")
            continue
        v = (v or "").strip()
        if v and not cpl_ceilings(v):
            errors.append(f"Tope no válido para {c}: «{v}» (usa 12, o meta=2.5,google_ads=20)")
            continue
        changes.setdefault(f"clients/{c}.env", {})["PARTE_CPL_MAX"] = v
    if any("PASSWORD" in k for f in changes.values() for k in f):
        raise ConfigError("La contraseña no se guarda por aquí.", hint="vacho parte --clave")
    out = {"dry_run": not confirm, "changes": changes, "errors": errors}
    if confirm and not errors:
        for f, vals in changes.items():
            upsert_env(root / f, vals)
        out["saved"] = sorted(changes)
    return out


def save_password(reg, password: str) -> dict:
    """`vacho parte --clave`: the app password typed in the terminal (hidden) goes to the root .env."""
    from .google_auth import upsert_env
    pw = "".join(password.split())  # Google shows it in 4 groups with spaces
    if len(pw) < 8:
        raise ConfigError("Esa contraseña es muy corta.", hint="La de aplicación de Google tiene 16 letras.")
    upsert_env(Path(reg.configs.root) / ".env", {"PARTE_SMTP_PASSWORD": pw})
    return {"saved": "PARTE_SMTP_PASSWORD", "file": ".env"}


def _sent_path(root: Path, day: date) -> Path:
    return Path(root) / "reports" / "parte" / f"{day.isoformat()}.json"


def run(reg, clients: list[str], send: bool = False, force: bool = False, today: date | None = None,
        scheduled: bool = False) -> dict:
    """Build the parte for `clients`; save it in reports/parte/; send it if asked (once per day)."""
    base = _fresh(reg)
    cfg = mail_config(base)
    tz = reg.settings(clients[0] if clients else None).timezone
    today = today or datetime.now(ZoneInfo(tz)).date()
    if scheduled:
        ok, why = due(cfg, today)
        if not ok:
            return {"parte": "no se envía", "why": why}
    marker = _sent_path(reg.configs.root, today)
    if send and marker.exists() and not force:
        return {"parte": "ya se envió hoy", "file": str(marker.with_suffix(".md"))}
    partes = [client_parte(reg, c, today) for c in clients]
    from .level import normalize
    msg = render(partes, today, normalize(base.get("VACHO_NIVEL")))
    marker.parent.mkdir(parents=True, exist_ok=True)
    md = marker.with_suffix(".md")
    md.write_text(msg["text"], encoding="utf-8-sig")
    out = {"parte": "vista previa", "subject": msg["subject"], "file": str(md), "text": msg["text"]}
    if send:
        out.update(send_mail(base, msg), parte="enviado")
        marker.write_text(json.dumps({"sent_at": datetime.now().isoformat(timespec="seconds"),
                                      "subject": msg["subject"], "clients": [p["client"] for p in partes]},
                                     ensure_ascii=False), encoding="utf-8")
    return out
