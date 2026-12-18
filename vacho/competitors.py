"""Competencia asistida (0.58.7): who the client competes with, the links to see their ads, and what the team
saw there, so Claude can compare it with the client's own ads.

Why assisted and not automatic: outside Europe the ad libraries have no API for commercial ads (Meta's
ads_archive returns them only when they ran in the EU; Google's Transparency Center has no API and its public
BigQuery table covers the EEA and Turkey; TikTok's library covers Europe). Scraping the websites breaks their
terms. So Vacho builds the links, the user (or Claude reading the page the user asked for, one at a time) looks
at the ads, and Vacho keeps a structured record of each observation in the local store.

- The list lives on this PC: clients/<client>.competencia.csv (nombre, facebook, web, tiktok, notas), editable in
  Excel. facebook = the Page ID (digits, the most exact link) or the page name.
- Observations: table competitor_ads, one row per ad seen on a day. Seeing the same competitor and platform
  again the same day replaces that day's reading.
- Business-agnostic: nothing here assumes what the client sells.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import quote, urlparse

from .errors import InputError

COLUMNS = ["nombre", "facebook", "web", "tiktok", "notas"]
PLATFORMS = ("meta", "google", "tiktok")
FORMATS = ("imagen", "video", "carrusel", "texto", "otro")
DESTINATIONS = ("whatsapp", "mensaje", "web", "formulario", "llamada", "app", "tienda", "otro")
MAX_COMPETITORS = 30
MAX_ADS = 100
TEXT = {"hook": 300, "offer": 200, "price": 60, "cta": 60, "notes": 300, "ad_id": 40}
LONG_RUN = 30   # days running that usually means the ad works for them
NEW_DAYS = 14   # started in the last 14 days = a new test
SECRET = re.compile(r"(EAA[A-Za-z0-9]{20,}|sk-[A-Za-z0-9_-]{20,}|ya29\.|AIza[0-9A-Za-z_-]{30,}|"
                    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\b[A-Z0-9_]*(TOKEN|SECRET|PASSWORD|API_KEY)\s*=)")


# ------------------------------------------------------------------ the list
def list_path(configs, client: str) -> Path:
    return Path(configs.clients_dir) / f"{client}.competencia.csv"


def read_list(configs, client: str) -> list[dict]:
    p = list_path(configs, client)
    if not p.is_file():
        return []
    text = p.read_text(encoding="utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(text)))
    out = []
    for r in rows:
        row = {c: (r.get(c) or "").strip() for c in COLUMNS}
        if row["nombre"]:
            out.append(row)
    return out


def _write_list(configs, client: str, rows: list[dict]) -> Path:
    p = list_path(configs, client)
    buf = io.StringIO()
    w = csv.DictWriter(buf, fieldnames=COLUMNS, lineterminator="\n")
    w.writeheader()
    for r in rows:
        w.writerow({c: r.get(c, "") for c in COLUMNS})
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(buf.getvalue(), encoding="utf-8-sig")  # BOM: Excel opens accents right
    return p


def _clean(v: str | None, limit: int = 200) -> str:
    v = re.sub(r"\s+", " ", str(v if v is not None else "").strip())[:limit]
    if SECRET.search(v):
        raise InputError("Ese texto parece una credencial: no se guarda.")
    return v


def set_competitor(reg, client: str | None, name: str, facebook: str = "", web: str = "", tiktok: str = "",
                   notes: str = "", remove: bool = False) -> dict:
    """Add, update (same name, case ignored) or remove one competitor in the client's list."""
    s = reg.settings(client)
    name = _clean(name, 80)
    if not name:
        raise InputError("Falta el nombre del competidor.")
    rows = read_list(reg.configs, s.client)
    key = name.casefold()
    kept = [r for r in rows if r["nombre"].casefold() != key]
    if remove:
        if len(kept) == len(rows):
            raise InputError(f"«{name}» no está en la lista de competencia.")
        path = _write_list(reg.configs, s.client, kept)
        return {"client": s.client, "removed": name, "file": str(path), "competitors": len(kept)}
    old = next((r for r in rows if r["nombre"].casefold() == key), {})
    row = {"nombre": name,
           "facebook": _clean(facebook, 200) or old.get("facebook", ""),
           "web": _domain(_clean(web, 200)) or old.get("web", ""),
           "tiktok": _clean(tiktok, 60).lstrip("@") or old.get("tiktok", ""),
           "notas": _clean(notes, 300) or old.get("notas", "")}
    if not old and len(rows) >= MAX_COMPETITORS:
        raise InputError(f"La lista ya tiene {MAX_COMPETITORS} competidores: quita uno antes de sumar otro.")
    rows = [row if r["nombre"].casefold() == key else r for r in rows] if old else rows + [row]
    path = _write_list(reg.configs, s.client, rows)
    return {"client": s.client, "saved": row, "updated": bool(old), "file": str(path), "competitors": len(rows),
            "links": links(row, _country(s))}


# ------------------------------------------------------------------ links
def _domain(v: str) -> str:
    v = (v or "").strip()
    if not v:
        return ""
    host = urlparse(v if "://" in v else f"https://{v}").hostname or ""
    return host.removeprefix("www.")


def _page_id(v: str) -> str | None:
    v = (v or "").strip()
    if v.isdigit():
        return v
    m = re.search(r"(?:view_all_page_id|id)=(\d{5,})", v)
    return m.group(1) if m else None


def _country(s) -> str:
    return (getattr(s, "meta_lab_country", None) or "PE").upper()[:2]


def links(row: dict, country: str) -> dict:
    """Where to see the competitor's ads, already filtered to the country and to active ads."""
    base = (f"https://www.facebook.com/ads/library/?active_status=active&ad_type=all&country={country}"
            "&media_type=all")
    pid = _page_id(row.get("facebook", ""))
    meta = (f"{base}&search_type=page&view_all_page_id={pid}" if pid else
            f"{base}&search_type=keyword_unordered&q={quote(row.get('facebook') or row['nombre'])}")
    dom = _domain(row.get("web", ""))
    google = (f"https://adstransparency.google.com/?region={country}&domain={dom}" if dom else
              f"https://adstransparency.google.com/?region={country}")
    out = {"meta": meta, "google": google}
    if row.get("tiktok"):
        out["tiktok"] = f"https://www.tiktok.com/@{row['tiktok']}"  # organic profile: TikTok's ad library is Europe-only
    if not pid:
        out["meta_note"] = ("Búsqueda por nombre: puede traer otras páginas. Con el identificador de la página "
                            "(número) el link es exacto.")
    if not dom:
        out["google_note"] = "Sin dominio: busca el nombre del anunciante en la página."
    return out


# ------------------------------------------------------------------ observations
def _date(v, field: str) -> date | None:
    if v in (None, ""):
        return None
    try:
        return date.fromisoformat(str(v)[:10])
    except ValueError:
        raise InputError(f"{field} debe ser una fecha YYYY-MM-DD, llegó «{v}».") from None


def _pick(v, allowed: tuple, field: str) -> str | None:
    v = (v or "").strip().lower()
    if not v:
        return None
    if v not in allowed:
        raise InputError(f"{field} debe ser uno de {', '.join(allowed)}; llegó «{v}».")
    return v


def normalize_ad(ad: dict, seen_on: date) -> dict:
    out = {k: _clean(ad.get(k), n) or None for k, n in TEXT.items()}
    out["started"] = _date(ad.get("started"), "started")
    if out["started"] and out["started"] > seen_on:
        raise InputError(f"started ({out['started']}) es posterior al día que se vio ({seen_on}).")
    out["format"] = _pick(ad.get("format"), FORMATS, "format")
    out["destination"] = _pick(ad.get("destination"), DESTINATIONS, "destination")
    try:
        out["variants"] = int(ad["variants"]) if ad.get("variants") not in (None, "") else None
    except (TypeError, ValueError):
        raise InputError("variants debe ser un número entero.") from None
    if not (out["hook"] or out["ad_id"]):
        raise InputError("Cada anuncio necesita al menos el texto principal (hook) o su identificador (ad_id).")
    basis = out["ad_id"] or f"{out['hook']}|{out['started']}|{out['format']}"
    out["ad_key"] = hashlib.sha1(basis.encode()).hexdigest()[:16]
    return out


def save_ads(reg, client: str | None, competitor: str, platform: str, ads: list[dict],
             seen_on: str | None = None, today: date | None = None) -> dict:
    """Keep what was seen in one competitor's library page on one day (replaces that day's reading)."""
    s = reg.settings(client)
    names = {r["nombre"].casefold(): r["nombre"] for r in read_list(reg.configs, s.client)}
    name = names.get((competitor or "").strip().casefold())
    if not name:
        raise InputError(f"«{competitor}» no está en la lista de competencia.",
                         hint="Súmalo primero con competitor_set.")
    platform = _pick(platform, PLATFORMS, "platform")
    if not platform:
        raise InputError(f"platform debe ser uno de {', '.join(PLATFORMS)}.")
    day = _date(seen_on, "seen_on") or today or date.today()
    if len(ads) > MAX_ADS:
        raise InputError(f"Máximo {MAX_ADS} anuncios por lectura.")
    rows = {}
    for ad in ads:
        n = normalize_ad(ad, day)
        rows[n["ad_key"]] = n  # the same ad twice in one reading counts once
    from .store.db import now
    with reg.store.connect() as con:
        con.execute("BEGIN")
        try:
            con.execute("DELETE FROM competitor_ads WHERE client=? AND competitor=? AND platform=? AND seen_on=?",
                        [s.client, name, platform, day])
            cols = ("client", "competitor", "platform", "seen_on", "ad_key", "ad_id", "started", "format", "hook",
                    "offer", "price", "cta", "destination", "variants", "notes", "saved_at")
            stamp = now()
            if rows:
                con.executemany(
                    f"INSERT INTO competitor_ads ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                    [[s.client, name, platform, day] + [r[c] for c in cols[4:15]] + [stamp] for r in rows.values()])
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    return {"client": s.client, "competitor": name, "platform": platform, "seen_on": day.isoformat(),
            "saved": len(rows)}


# ------------------------------------------------------------------ summary
def _share(values: list) -> dict:
    vals = [v for v in values if v]
    if not vals:
        return {}
    c = Counter(vals)
    return {k: round(n / len(vals), 2) for k, n in c.most_common()}


def summarize(ads: list[dict], previous: list[dict], seen_on: date) -> dict:
    """One competitor and platform: the last reading against the one before."""
    running = [((seen_on - a["started"]).days, a) for a in ads if a.get("started")]
    long_runners = sorted([x for x in running if x[0] >= LONG_RUN], key=lambda x: -x[0])
    keys, prev_keys = {a["ad_key"] for a in ads}, {a["ad_key"] for a in previous}
    return {
        "seen_on": seen_on.isoformat(), "active": len(ads),
        "longest_running_days": max((d for d, _ in running), default=None),
        "long_runners": [{"days": d, "hook": a.get("hook"), "format": a.get("format"), "offer": a.get("offer"),
                          "destination": a.get("destination")} for d, a in long_runners[:3]],
        "new_last_14d": sum(1 for d, _ in running if d <= NEW_DAYS),
        "formats": _share([a.get("format") for a in ads]),
        "destinations": _share([a.get("destination") for a in ads]),
        "offers": [o for o, _ in Counter(a["offer"] for a in ads if a.get("offer")).most_common(5)],
        "prices": sorted({a["price"] for a in ads if a.get("price")})[:5],
        "vs_previous": ({"previous_seen_on": previous[0]["seen_on"].isoformat(), "new": len(keys - prev_keys),
                         "gone": len(prev_keys - keys)} if previous else None),
    }


def overview(reg, client: str | None, today: date | None = None) -> dict:
    """The list with links and, per competitor and platform, the summary of the last two readings."""
    s = reg.settings(client)
    country = _country(s)
    comps = read_list(reg.configs, s.client)
    stored: dict[tuple, dict[date, list]] = {}
    if comps and reg.store.exists:
        cols = ("competitor", "platform", "seen_on", "ad_key", "ad_id", "started", "format", "hook", "offer",
                "price", "cta", "destination", "variants")
        with reg.store.connect() as con:
            for r in con.execute(f"SELECT {', '.join(cols)} FROM competitor_ads WHERE client = ?",
                                 [s.client]).fetchall():
                a = dict(zip(cols, r))
                stored.setdefault((a["competitor"], a["platform"]), {}).setdefault(a["seen_on"], []).append(a)
    out = []
    for c in comps:
        seen = {}
        for p in PLATFORMS:
            days = sorted(stored.get((c["nombre"], p), {}), reverse=True)
            if days:
                last = stored[(c["nombre"], p)][days[0]]
                prev = stored[(c["nombre"], p)][days[1]] if len(days) > 1 else []
                seen[p] = summarize(last, prev, days[0])
        out.append({**c, "links": links(c, country), "seen": seen})
    stale = [c["nombre"] for c in out
             if not c["seen"] or max(v["seen_on"] for v in c["seen"].values()) <
             ((today or date.today()) - timedelta(days=30)).isoformat()]
    return {"client": s.client, "country": country, "file": str(list_path(reg.configs, s.client)),
            "competitors": out, "to_review": stale,
            "how": "Abre cada link (anuncios activos en el país). Anota por anuncio: texto principal (hook), fecha "
                   "«En circulación desde» (started), formato, oferta, precio, botón (cta) y destino. Guárdalo con "
                   "competitor_ads_save. Un anuncio que lleva 30+ días suele ser uno que les funciona."}
