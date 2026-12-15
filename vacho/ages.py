"""Spend by age vs the client's target ages (0.55): «el 30% del gasto se fue a 55+ y tu target es 25–45».

The daily sync stores spend and results per campaign, day and age (Meta: insights broken down by age; Google:
age_range_view). This module compares them with the client's target ages (EDADES_OBJETIVO=25-45 in the client
profile) and says how much went outside, and whether results there were cheaper or dearer, so the team can
decide: turn off Advantage+ audience, exclude ages in Google, or widen the target if those people do buy.

A bucket counts as outside only when it is entirely outside the target (45-54 against 25-45 is «en parte»).
Platform results are not sales: cheap results outside the target still need the CRM to say they sell.
"""
from __future__ import annotations

import re
from datetime import date, timedelta

SHARE_ALERT = 0.20   # outside share of the week's spend that goes into the parte
MIN_SPEND = 1.0      # ignore weeks with no real spend
ORDER = ["18-24", "25-34", "35-44", "45-54", "55-64", "65+", "desconocida"]
ADVICE = {
    "meta": ("Si el conjunto tiene Advantage+ audiencia prendido, Meta toma las edades como sugerencia: apágalo "
             "(o deja la edad mínima como límite) para que respete el rango."),
    "google_ads": ("En Google, excluye esos rangos en Demografía del grupo de anuncios o baja la puja para ellos "
                   "(Máximo rendimiento no permite excluir edades por campaña)."),
}
NAMES = {"meta": "Meta", "google_ads": "Google Ads"}


def target(raw: str | None) -> tuple[int, int] | None:
    """'25-45' → (25, 45); '25+', '25-65' or '25-65+' → (25, 200) (65 = 65 and over); anything else → None."""
    s = (raw or "").lower().replace(" ", "").replace("–", "-").replace("años", "")
    m = re.fullmatch(r"(\d{2})(?:-(\d{2}))?(\+?)", s)
    if not m or not (m.group(2) or m.group(3)):
        return None
    lo = int(m.group(1))
    hi = 200 if m.group(3) or not m.group(2) or int(m.group(2)) >= 65 else int(m.group(2))
    return (lo, hi) if 13 <= lo <= hi else None


def target_words(t: tuple[int, int]) -> str:
    return f"{t[0]}+" if t[1] >= 200 else f"{t[0]}–{t[1]}"


def bucket(raw: str | None) -> str:
    """Meta '25-34' / '65+' and Google 'AGE_RANGE_25_34' / 'AGE_RANGE_65_UP' → '25-34' / '65+'."""
    s = str(raw or "").upper().replace("AGE_RANGE_", "")
    if s in ("", "UNDETERMINED", "UNKNOWN", "UNSPECIFIED", "DESCONOCIDA"):
        return "desconocida"
    if s.endswith("_UP") or s.endswith("+"):
        return s.split("_")[0].rstrip("+") + "+"
    return s.replace("_", "-")


def _span(b: str) -> tuple[int, int] | None:
    if b == "desconocida":
        return None
    if b.endswith("+"):
        return int(b[:-1]), 200
    lo, hi = b.split("-")
    return int(lo), int(hi)


def where(b: str, t: tuple[int, int]) -> str | None:
    sp = _span(b)
    if not sp:
        return None
    if sp[0] >= t[0] and sp[1] <= t[1]:
        return "dentro"
    if sp[1] < t[0] or sp[0] > t[1]:
        return "fuera"
    return "en parte"


# ---------------------------------------------------------------- sync rows

def meta_rows(client: str, account: str, raw: list[dict], result_actions: list[str], synced) -> list[dict]:
    out: dict[tuple, dict] = {}
    for r in raw:
        acts = {a.get("action_type"): float(a.get("value") or 0) for a in r.get("actions") or []}
        k = (r.get("date_start"), str(r.get("campaign_id")), bucket(r.get("age")))
        row = out.setdefault(k, {"client": client, "platform": "meta", "account_id": account, "date": k[0],
                                 "campaign_id": k[1], "campaign_name": r.get("campaign_name"), "age": k[2],
                                 "spend": 0.0, "impressions": 0, "clicks": 0, "results": 0.0, "synced_at": synced})
        row["spend"] += float(r.get("spend") or 0)
        row["impressions"] += int(float(r.get("impressions") or 0))
        row["clicks"] += int(float(r.get("clicks") or 0))
        row["results"] += sum(acts.get(a, 0.0) for a in result_actions)
    return list(out.values())


def gads_rows(client: str, account: str, recs: list[dict], synced) -> list[dict]:
    """Google gives one row per ad group: add them up per campaign, day and age."""
    out: dict[tuple, dict] = {}
    for r in recs:
        k = (r.get("segments.date"), str(r.get("campaign.id")), bucket(r.get("ad_group_criterion.age_range.type")))
        row = out.setdefault(k, {"client": client, "platform": "google_ads", "account_id": account, "date": k[0],
                                 "campaign_id": k[1], "campaign_name": r.get("campaign.name"), "age": k[2],
                                 "spend": 0.0, "impressions": 0, "clicks": 0, "results": 0.0, "synced_at": synced})
        row["spend"] += (r.get("metrics.cost_micros") or 0) / 1_000_000
        row["impressions"] += int(r.get("metrics.impressions") or 0)
        row["clicks"] += int(r.get("metrics.clicks") or 0)
        row["results"] += float(r.get("metrics.conversions") or 0)
    return [r for r in out.values() if r["spend"] or r["impressions"] or r["results"]]


# ---------------------------------------------------------------- analysis

def _cpr(spend: float, results: float) -> float | None:
    return round(spend / results, 2) if results else None


def platform_ages(rows: list[tuple], t: tuple[int, int] | None) -> dict:
    """rows: (age, spend, results) for one platform and window → shares, cost per result, inside/outside."""
    by: dict[str, list[float]] = {}
    for age, sp, res in rows:
        a = by.setdefault(bucket(age), [0.0, 0.0])
        a[0] += float(sp or 0)
        a[1] += float(res or 0)
    total = sum(v[0] for v in by.values())
    known = sum(v[0] for k, v in by.items() if k != "desconocida")
    out_rows = []
    for k in sorted(by, key=lambda x: ORDER.index(x) if x in ORDER else 99):
        sp, res = by[k]
        out_rows.append({"age": k, "spend": round(sp, 2), "share": round(sp / known, 3) if known and k != "desconocida"
                         else None, "results": res, "cost_per_result": _cpr(sp, res),
                         **({"where": where(k, t)} if t else {})})
    out = {"total_spend": round(total, 2), "ages": out_rows}
    if total and by.get("desconocida"):
        out["unknown_share"] = round(by["desconocida"][0] / total, 3)
    if t and known:
        def part(kind):
            sp = sum(r["spend"] for r in out_rows if r.get("where") == kind)
            res = sum(r["results"] for r in out_rows if r.get("where") == kind)
            return sp, res
        osp, ores = part("fuera")
        isp, ires = part("dentro")
        out.update({"outside_spend": round(osp, 2), "outside_share": round(osp / known, 3),
                    "outside_results": ores, "outside_cpr": _cpr(osp, ores), "inside_cpr": _cpr(isp, ires),
                    "outside_ages": [r["age"] for r in out_rows if r.get("where") == "fuera" and r["spend"] > 0]})
    return out


def read(reg, client: str, start: date, end: date, platform: str | None = None) -> dict[str, list[tuple]]:
    store = reg.store
    if not store.exists:
        return {}
    sql = ("SELECT platform, age, SUM(spend), SUM(results) FROM fact_age WHERE client = ? AND date BETWEEN ? AND ?"
           + (" AND platform = ?" if platform else "") + " GROUP BY platform, age")
    with store.connect() as con:
        try:
            got = con.execute(sql, [client, start, end] + ([platform] if platform else [])).fetchall()
        except Exception:  # noqa: BLE001 - a store from before 0.55 has no table yet
            return {}
    out: dict[str, list[tuple]] = {}
    for p, age, sp, res in got:
        out.setdefault(p, []).append((age, sp, res))
    return out


def breakdown(reg, client: str | None = None, days: int = 7, platform: str | None = None,
              today: date | None = None) -> dict:
    """The last `days` days (to yesterday) by age per platform, against the client's target ages."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    s = reg.settings(client)
    today = today or datetime.now(ZoneInfo(s.timezone)).date()
    end = today - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    t = target(s.target_ages)
    data = read(reg, s.client, start, end, platform)
    out = {"client": s.client, "from": start.isoformat(), "to": end.isoformat(),
           "target": target_words(t) if t else None,
           "platforms": {p: platform_ages(rows, t) for p, rows in sorted(data.items())},
           "rule": ("Platform results are not sales: if results outside the target are cheaper, check in the CRM "
                    "whether they buy before cutting them. A bucket half inside the target is «en parte».")}
    if not t:
        out["ask"] = ("¿Cuál es el rango de edad del negocio? Guárdalo en el perfil del cliente (Bloc de notas: "
                      "EDADES_OBJETIVO=25-45) y Vacho avisa en el parte cuando el gasto se va fuera.")
    if not data:
        out["note"] = "No hay datos por edad todavía: llegan con el próximo sync (desde 0.55)."
    for p, b in out["platforms"].items():
        if t and b.get("outside_share", 0) >= SHARE_ALERT:
            b["advice"] = ADVICE.get(p)
    return out


def alert_line(platform: str, b: dict, t: tuple[int, int], money) -> str | None:
    """One «ojo» sentence for the parte, or None when the week stayed in target."""
    if not b.get("outside_share") or b["outside_share"] < SHARE_ALERT or b["total_spend"] < MIN_SPEND:
        return None
    ages = ", ".join(b["outside_ages"])
    line = (f"{NAMES.get(platform, platform)}: el {b['outside_share']:.0%} del gasto de los últimos 7 días "
            f"({money(b['outside_spend'])}) se fue a {ages}, fuera de tus edades ({target_words(t)}).")
    o, i = b.get("outside_cpr"), b.get("inside_cpr")
    if o and i and o <= i * 0.8:
        line += (f" Ojo: ahí cada resultado salió más barato ({money(o)} vs {money(i)}): revisa en el CRM si esos "
                 "resultados venden antes de cortarlos.")
    elif o and i:
        line += f" Y ahí cada resultado costó {money(o)} vs {money(i)} dentro."
    elif b.get("outside_results") == 0:
        line += " Sin ningún resultado ahí."
    return line + " " + ADVICE.get(platform, "")
