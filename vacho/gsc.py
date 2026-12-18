"""Search Console analysis (0.59), from the local store only (0 API calls): what Google searches bring people to
the site for free, and where there is room.

- Totals come from gsc_totals (complete). The breakdown by query, page, country or device comes from gsc_daily,
  which leaves out the queries Google anonymises: it adds up to less, and the answer says how much is covered.
- Position is averaged weighted by impressions, as Search Console does.
- Brand / non-brand: with GSC_MARCA="marca,otra palabra" in the client's profile, searches that contain any of
  those words count as brand (people who already know the business); the rest is demand Vacho can grow.
- Opportunities: searches with real impressions on page 1-2 (position 4-20): small changes there move clicks.
"""
from __future__ import annotations

import unicodedata
from datetime import timedelta

from .dates import parse_date_range, today_in
from .errors import ConfigError, InputError

BY = ("query", "page", "country", "device", "date")
NEAR = (4.0, 20.0)        # positions worth pushing: just below the top 3, still on page 1-2
MIN_IMPR = 30             # impressions in the range for a query to count as an opportunity
LOW_CTR = 0.01            # a page seen a lot near the top with fewer than 1% clicks: title and description


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return " ".join(s.split())


def brand_terms(raw: str | None) -> list[str]:
    return [t for t in (_norm(x) for x in (raw or "").split(",")) if t]


def _agg(rows) -> dict:
    """rows of (clicks, impressions, position) → totals with CTR and impression-weighted position."""
    c = sum(r[0] or 0 for r in rows)
    i = sum(r[1] or 0 for r in rows)
    pos = sum((r[2] or 0) * (r[1] or 0) for r in rows) / i if i else None
    return {"clicks": round(c), "impressions": round(i), "ctr": round(c / i, 4) if i else None,
            "position": round(pos, 1) if pos is not None else None}


def _delta(now: dict, before: dict) -> dict:
    out = {}
    for k in ("clicks", "impressions"):
        out[k] = round(now[k] / before[k] - 1, 3) if before.get(k) else None
    out["position"] = (round(now["position"] - before["position"], 1)
                       if now.get("position") is not None and before.get("position") is not None else None)
    return out


def search_performance(reg, client: str | None, date_range: str = "last_28d", by: str = "query",
                       contains: str | None = None, max_rows: int = 50, today=None) -> dict:
    if by not in BY:
        raise InputError(f"by must be one of {', '.join(BY)}.")
    s = reg.settings(client)
    s.require_gsc()
    store = reg.store
    if not store.exists:
        raise ConfigError("The local store is empty.", platform="Search Console",
                          hint="Sync first: `vacho sync --client <c> --platform gsc`.")
    today = today or today_in(s.timezone)
    dr = parse_date_range(date_range, today=today, tz=s.timezone)
    prev_end = dr.start - timedelta(days=1)
    prev_start = prev_end - timedelta(days=dr.days - 1)
    site = s.gsc_site_url
    flt, params = "", [s.client, site, dr.start, dr.end]
    if contains:
        flt = f" AND lower({'query' if by != 'page' else 'page'}) LIKE ?"
        params.append(f"%{contains.strip().lower()}%")
    with store.connect() as con:
        last = con.execute("SELECT max(date) FROM gsc_totals WHERE client = ? AND site = ?",
                           [s.client, site]).fetchone()[0]
        if last is None:
            raise ConfigError("No Search Console data in the local store for this client yet.",
                              platform="Search Console",
                              hint="Run `vacho sync --client <c> --platform gsc` (or sync_data with platforms ['gsc']).")
        tot_rows = con.execute("SELECT clicks, impressions, position FROM gsc_totals WHERE client = ? AND site = ? "
                               "AND date BETWEEN ? AND ?", [s.client, site, dr.start, dr.end]).fetchall()
        prev_rows = con.execute("SELECT clicks, impressions, position FROM gsc_totals WHERE client = ? AND site = ? "
                                "AND date BETWEEN ? AND ?", [s.client, site, prev_start, prev_end]).fetchall()
        rows = con.execute(
            f"SELECT {by}, sum(clicks), sum(impressions), sum(position * impressions) / nullif(sum(impressions), 0) "
            f"FROM gsc_daily WHERE client = ? AND site = ? AND date BETWEEN ? AND ?{flt} GROUP BY 1 "
            "ORDER BY 2 DESC, 3 DESC", params).fetchall()
        queries = con.execute(
            "SELECT query, sum(clicks), sum(impressions), sum(position * impressions) / nullif(sum(impressions), 0) "
            "FROM gsc_daily WHERE client = ? AND site = ? AND date BETWEEN ? AND ? GROUP BY 1",
            [s.client, site, dr.start, dr.end]).fetchall()
        pages = con.execute(
            "SELECT page, sum(clicks), sum(impressions), sum(position * impressions) / nullif(sum(impressions), 0) "
            "FROM gsc_daily WHERE client = ? AND site = ? AND date BETWEEN ? AND ? GROUP BY 1",
            [s.client, site, dr.start, dr.end]).fetchall()
    totals, before = _agg(tot_rows), _agg(prev_rows)
    detail_clicks = sum(r[1] or 0 for r in queries)
    out = {"client": s.client, "site": site, "range": dr.as_dict(), "data_until": last.isoformat(),
           "totals": totals, "previous": {**before, "start": prev_start.isoformat(), "end": prev_end.isoformat()},
           "change": _delta(totals, before) if prev_rows else None,
           "detail_covers": round(detail_clicks / totals["clicks"], 2) if totals["clicks"] else None,
           "by": by, "rows": [{by: (r[0].isoformat() if hasattr(r[0], "isoformat") else r[0]),
                               **_agg([(r[1], r[2], r[3])])} for r in rows[:max_rows]],
           "row_count": len(rows)}
    terms = brand_terms(s.gsc_brand_terms)
    if terms:
        brand = [(c, i, p) for q, c, i, p in queries if any(t in _norm(q) for t in terms)]
        other = [(c, i, p) for q, c, i, p in queries if not any(t in _norm(q) for t in terms)]
        out["brand"] = {"terms": terms, "brand": _agg(brand), "non_brand": _agg(other)}
    else:
        out["brand_note"] = ("Sin GSC_MARCA no se separa marca de no marca: dile a Claude las palabras de la marca "
                             "y las guarda en el perfil del cliente.")
    near = [{"query": q, **_agg([(c, i, p)])} for q, c, i, p in queries
            if (i or 0) >= MIN_IMPR and p is not None and NEAR[0] <= p <= NEAR[1]
            and not any(t in _norm(q) for t in terms)]
    out["opportunities"] = sorted(near, key=lambda x: -x["impressions"])[:10]
    low = [{"page": pg, **_agg([(c, i, p)])} for pg, c, i, p in pages
           if (i or 0) >= 10 * MIN_IMPR and p is not None and p <= 10 and (c or 0) / i < LOW_CTR]
    out["low_ctr_pages"] = sorted(low, key=lambda x: -x["impressions"])[:5]
    out["notes"] = ("Totales completos; el desglose deja fuera las búsquedas que Google anonimiza (detail_covers = "
                    "parte de los clics que explica). Los últimos 2-3 días aún pueden cambiar. Posición promedio "
                    "ponderada por impresiones. opportunities: búsquedas sin marca en posición 4-20 con 30+ "
                    "impresiones; low_ctr_pages: páginas en el top 10 con muchas impresiones y menos de 1% de clics.")
    return out


def sites(reg, client: str | None) -> dict:
    """Live: the Search Console properties this Google login can see, and which one the client uses."""
    from .sources.gsc import GSCSource, build_gsc_session
    s = reg.settings(client)
    got = GSCSource(build_gsc_session(s), s.gsc_site_url or "").sites()
    return {"client": s.client, "configured": s.gsc_site_url,
            "sites": [{"site": x.get("siteUrl"), "permission": x.get("permissionLevel"),
                       "in_use": x.get("siteUrl") == s.gsc_site_url} for x in got],
            "how": "Guarda la del cliente como GSC_SITE_URL en clients/<cliente>.env, o en `vacho conectar` → Google."}


def save_settings(reg, client: str | None, site: str | None = None, brand: str | None = None,
                  confirm: bool = False) -> dict:
    """GSC_SITE_URL and GSC_MARCA in clients/<client>.env. Dry run unless confirm."""
    from .connect import gsc_site
    from .google_auth import upsert_env
    s = reg.settings(client)
    values = {}
    if site is not None:
        v = gsc_site(site)
        if v is False or not v:
            raise InputError("La propiedad va como sc-domain:tudominio.com o https://www.tudominio.com/.")
        values["GSC_SITE_URL"] = v
    if brand is not None:
        terms = [t.strip() for t in brand.split(",") if t.strip()]
        values["GSC_MARCA"] = ",".join(terms)
    if not values:
        raise InputError("Nada que guardar: da site o brand.")
    path = reg.configs.clients_dir / f"{s.client}.env"
    if not confirm:
        return {"dry_run": True, "file": str(path), "would_set": values,
                "note": "Muéstraselo al usuario y vuelve a llamar con confirm=true tras su «sí»."}
    upsert_env(path, values)
    return {"ok": True, "file": str(path), "set": values}
