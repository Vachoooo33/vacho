"""Spend by gender and by place vs the business's audience (0.56): «el 35% del gasto se fue a hombres y tu público
es mujeres», «el 25% se fue fuera de Lima y Arequipa (a Cusco, Piura…)». Same idea as ages.py (0.55).

The daily sync stores spend and results per campaign, day and value (Meta: insights broken down by gender and by
region; Google: gender_view and user_location_view by region). The business's audience lives in the client profile
(GENERO_OBJETIVO, UBICACIONES_OBJETIVO, next to EDADES_OBJETIVO) and is saved from the conversation with
save_audience_targets: Vacho asks, shows what changes and saves after the user's yes.

Unknown values (gender not known, region not reported) never count as outside. Platform results are not sales.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from .errors import InputError

DIMS = ("gender", "region")
SHARE_ALERT = 0.20
MIN_SPEND = 1.0
GENDERS = {"female": "mujeres", "male": "hombres", "FEMALE": "mujeres", "MALE": "hombres"}
GENDER_TARGETS = {"mujeres": {"mujeres"}, "hombres": {"hombres"}, "todos": None}
NAMES = {"meta": "Meta", "google_ads": "Google Ads"}
ADVICE = {
    ("gender", "meta"): ("Con Advantage+ audiencia prendido, Meta toma el género como sugerencia: apágalo para que lo "
                         "respete."),
    ("gender", "google_ads"): ("En Google, excluye ese género en Demografía del grupo de anuncios (Máximo rendimiento "
                               "no lo permite)."),
    ("region", "meta"): ("En Meta las ubicaciones son límite: revisa si la segmentación incluye esas zonas o si dice "
                         "«personas que viven o estuvieron recientemente»; deja solo las zonas del negocio."),
    ("region", "google_ads"): ("En la campaña de Google, en Ubicaciones → Opciones de ubicación, cambia «Presencia o "
                               "interés» por «Presencia» (personas que están o suelen estar en tus ubicaciones)."),
}
WORDS = {"gender": "géneros", "region": "ubicaciones"}


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    s = re.sub(r"\b(region|departamento|department|province|provincia|metropolitana|state|estado)\b", " ", s)
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def value(dim: str, raw) -> str:
    if dim == "gender":
        return GENDERS.get(str(raw or ""), GENDERS.get(str(raw or "").lower(), "desconocido"))
    v = str(raw or "").strip()
    return v if v and v.lower() not in ("unknown", "(not set)", "undetermined") else "desconocido"


# ---------------------------------------------------------------- targets

def gender_target(raw: str | None) -> set[str] | None:
    return GENDER_TARGETS.get((raw or "").strip().lower())


def places_target(raw: str | None) -> list[str] | None:
    out = [p.strip() for p in re.split(r"[,;]", raw or "") if p.strip()]
    return out or None


def _inside(dim: str, v: str, t) -> str | None:
    if v == "desconocido" or not t:
        return None
    if dim == "gender":
        return "dentro" if v in t else "fuera"
    nv = _norm(v)
    return "dentro" if any(_norm(p) and (_norm(p) == nv or _norm(p) in nv or nv in _norm(p)) for p in t) else "fuera"


def target_words(dim: str, t) -> str:
    return " y ".join(sorted(t)) if dim == "gender" else ", ".join(t)


# ---------------------------------------------------------------- sync rows

def meta_rows(client: str, account: str, dim: str, raw: list[dict], result_actions: list[str], synced) -> list[dict]:
    out: dict[tuple, dict] = {}
    for r in raw:
        acts = {a.get("action_type"): float(a.get("value") or 0) for a in r.get("actions") or []}
        k = (r.get("date_start"), str(r.get("campaign_id")), value(dim, r.get(dim)))
        row = out.setdefault(k, _blank(client, "meta", account, dim, k, r.get("campaign_name"), synced))
        row["spend"] += float(r.get("spend") or 0)
        row["impressions"] += int(float(r.get("impressions") or 0))
        row["clicks"] += int(float(r.get("clicks") or 0))
        row["results"] += sum(acts.get(a, 0.0) for a in result_actions)
    return list(out.values())


def gads_rows(client: str, account: str, dim: str, recs: list[dict], synced, names: dict | None = None) -> list[dict]:
    key = "ad_group_criterion.gender.type" if dim == "gender" else "segments.geo_target_region"
    out: dict[tuple, dict] = {}
    for r in recs:
        raw = r.get(key)
        if dim == "region":
            raw = (names or {}).get(raw) or raw
        k = (r.get("segments.date"), str(r.get("campaign.id")), value(dim, raw))
        row = out.setdefault(k, _blank(client, "google_ads", account, dim, k, r.get("campaign.name"), synced))
        row["spend"] += (r.get("metrics.cost_micros") or 0) / 1_000_000
        row["impressions"] += int(r.get("metrics.impressions") or 0)
        row["clicks"] += int(r.get("metrics.clicks") or 0)
        row["results"] += float(r.get("metrics.conversions") or 0)
    return [r for r in out.values() if r["spend"] or r["impressions"] or r["results"]]


def _blank(client, platform, account, dim, k, campaign_name, synced) -> dict:
    return {"client": client, "platform": platform, "account_id": account, "date": k[0], "campaign_id": k[1],
            "campaign_name": campaign_name, "dim": dim, "value": k[2], "spend": 0.0, "impressions": 0, "clicks": 0,
            "results": 0.0, "synced_at": synced}


# ---------------------------------------------------------------- analysis

def _cpr(spend: float, results: float) -> float | None:
    return round(spend / results, 2) if results else None


def platform_values(dim: str, rows: list[tuple], t) -> dict:
    """rows: (value, spend, results) for one platform → shares, cost per result, inside/outside."""
    by: dict[str, list[float]] = {}
    for v, sp, res in rows:
        a = by.setdefault(v or "desconocido", [0.0, 0.0])
        a[0] += float(sp or 0)
        a[1] += float(res or 0)
    total = sum(x[0] for x in by.values())
    known = sum(x[0] for k, x in by.items() if k != "desconocido")
    vals = [{"value": k, "spend": round(sp, 2), "share": round(sp / known, 3) if known and k != "desconocido" else None,
             "results": res, "cost_per_result": _cpr(sp, res), **({"where": _inside(dim, k, t)} if t else {})}
            for k, (sp, res) in sorted(by.items(), key=lambda x: -x[1][0])]
    out = {"total_spend": round(total, 2), "values": vals[:25]}
    if total and by.get("desconocido"):
        out["unknown_share"] = round(by["desconocido"][0] / total, 3)
    if t and known:
        osp = sum(v["spend"] for v in vals if v.get("where") == "fuera")
        ores = sum(v["results"] for v in vals if v.get("where") == "fuera")
        isp = sum(v["spend"] for v in vals if v.get("where") == "dentro")
        ires = sum(v["results"] for v in vals if v.get("where") == "dentro")
        out.update({"outside_spend": round(osp, 2), "outside_share": round(osp / known, 3), "outside_results": ores,
                    "outside_cpr": _cpr(osp, ores), "inside_cpr": _cpr(isp, ires),
                    "outside_values": [v["value"] for v in vals if v.get("where") == "fuera" and v["spend"] > 0][:5]})
    return out


def targets(s) -> dict:
    return {"gender": gender_target(s.target_gender), "region": places_target(s.target_places)}


def read(reg, client: str, dim: str, start: date, end: date, platform: str | None = None) -> dict[str, list[tuple]]:
    store = reg.store
    if not store.exists:
        return {}
    sql = ("SELECT platform, value, SUM(spend), SUM(results) FROM fact_segment WHERE client = ? AND dim = ? AND "
           "date BETWEEN ? AND ?" + (" AND platform = ?" if platform else "") + " GROUP BY platform, value")
    with store.connect() as con:
        try:
            got = con.execute(sql, [client, dim, start, end] + ([platform] if platform else [])).fetchall()
        except Exception:  # noqa: BLE001 - a store from before 0.56 has no table yet
            return {}
    out: dict[str, list[tuple]] = {}
    for p, v, sp, res in got:
        out.setdefault(p, []).append((v, sp, res))
    return out


def breakdown(reg, client: str | None, dim: str, days: int = 7, platform: str | None = None,
              today: date | None = None) -> dict:
    if dim not in DIMS:
        raise InputError(f"dimension must be one of {', '.join(DIMS)} (ages: age_breakdown).")
    s = reg.settings(client)
    today = today or datetime.now(ZoneInfo(s.timezone)).date()
    end = today - timedelta(days=1)
    start = end - timedelta(days=days - 1)
    t = targets(s)[dim]
    data = read(reg, s.client, dim, start, end, platform)
    out = {"client": s.client, "dimension": dim, "from": start.isoformat(), "to": end.isoformat(),
           "target": target_words(dim, t) if t else None, "target_raw": (sorted(t) if dim == "gender" else t) if t else None,
           "platforms": {p: platform_values(dim, rows, t) for p, rows in sorted(data.items())},
           "rule": ("Platform results are not sales: if results outside the audience are cheaper, check in the CRM "
                    "whether they buy before cutting them. Unknown values never count as outside.")}
    if not t:
        out["ask"] = ({"gender": "¿El negocio le habla a mujeres, a hombres o a todos?",
                       "region": "¿En qué ciudades o regiones vende el negocio?"}[dim]
                      + " Con tu respuesta lo guardo en su perfil (save_audience_targets) y el parte avisa cuando el "
                        "gasto se va fuera.")
    if not data:
        out["note"] = "No hay datos todavía: llegan con el próximo sync (desde 0.56)."
    for p, b in out["platforms"].items():
        if t and b.get("outside_share", 0) >= SHARE_ALERT:
            b["advice"] = ADVICE.get((dim, p))
    return out


def alert_line(dim: str, platform: str, b: dict, t, money) -> str | None:
    if not b.get("outside_share") or b["outside_share"] < SHARE_ALERT or b["total_spend"] < MIN_SPEND:
        return None
    nm = NAMES.get(platform, platform)
    if dim == "gender":
        line = (f"{nm}: el {b['outside_share']:.0%} del gasto de los últimos 7 días ({money(b['outside_spend'])}) se "
                f"fue a {' y '.join(b['outside_values'])}, y el público del negocio es {target_words(dim, t)}.")
    else:
        line = (f"{nm}: el {b['outside_share']:.0%} del gasto de los últimos 7 días ({money(b['outside_spend'])}) se "
                f"fue fuera de {target_words(dim, t)} (a {', '.join(b['outside_values'])}).")
    o, i = b.get("outside_cpr"), b.get("inside_cpr")
    if o and i and o <= i * 0.8:
        line += (f" Ojo: ahí cada resultado salió más barato ({money(o)} vs {money(i)}): revisa en el CRM si esos "
                 "resultados venden antes de cortarlos.")
    elif o and i:
        line += f" Y ahí cada resultado costó {money(o)} vs {money(i)}."
    elif b.get("outside_results") == 0:
        line += " Sin ningún resultado ahí."
    return line + " " + ADVICE.get((dim, platform), "")


# ---------------------------------------------------------------- saving the audience (always asked first)

def save_targets(reg, client: str | None, ages: str | None = None, gender: str | None = None,
                 places: list[str] | None = None, confirm: bool = False) -> dict:
    """Dry run by default: what changes in clients/<client>.env. Saved only with confirm, after the user's yes."""
    from pathlib import Path

    from .ages import target as age_target, target_words as age_words
    from .google_auth import upsert_env
    s = reg.settings(client)
    if s.client == "default" or s.client not in reg.configs.list_clients():
        raise InputError("Saving the audience needs a client profile (clients/<client>.env).")
    changes, shown = {}, {}
    if ages is not None:
        if ages.strip() and not age_target(ages):
            raise InputError("ages: a range like 25-45, or 25+ for 25 and over.")
        changes["EDADES_OBJETIVO"] = ages.strip().replace(" ", "")
        shown["edades"] = age_words(age_target(ages)) if ages.strip() else "(sin revisar)"
    if gender is not None:
        g = gender.strip().lower()
        if g not in GENDER_TARGETS:
            raise InputError("gender: mujeres, hombres or todos.")
        changes["GENERO_OBJETIVO"] = g
        shown["género"] = g
    if places is not None:
        clean = [re.sub(r"\s+", " ", p).strip() for p in places if p and p.strip()]
        if any(len(p) > 60 or "," in p or ";" in p for p in clean) or len(clean) > 30:
            raise InputError("places: up to 30 city or region names, without commas inside.")
        changes["UBICACIONES_OBJETIVO"] = ",".join(clean)
        shown["ubicaciones"] = ", ".join(clean) or "(sin revisar)"
    if not changes:
        raise InputError("Say at least one: ages, gender or places.")
    f = f"clients/{s.client}.env"
    out = {"client": s.client, "file": f, "changes": changes, "in_words": shown, "dry_run": not confirm}
    if confirm:
        upsert_env(Path(reg.configs.root) / f, changes)
        out["saved"] = True
        out["next"] = ("Desde el próximo sync el parte avisa cuando el gasto se va fuera de este público, y al armar "
                       "un cliente de cero lo propongo como audiencia.")
    else:
        out["next"] = "Muéstralo y, con su «sí», vuelve a llamar con confirm=true."
    return out
