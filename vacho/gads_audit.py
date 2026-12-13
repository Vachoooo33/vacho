"""Google Ads audit: read-only diagnosis with concrete, reviewable recommendations.

Scope (the skill asks the user first): the whole account, some campaign types (Search,
Performance Max, Demand Gen...), or one campaign; optionally only enabled campaigns; and
either one view or campaign by campaign.

What it reads (one GAQL search_stream each, about 6 to 10 quota operations per audit):
campaigns with impression share, budget and bidding; which conversion actions are primary;
device / hour / weekday splits; for Search, keywords with Quality Score, search terms and
ads (ad strength, policy); for Performance Max, asset groups (ad strength).

Decisions:
- Read-only. It never changes the account: it returns findings with evidence and a proposed
  action, and a person applies them in Google Ads (writes may come later, with guardrails).
- Each query runs on its own: if one field is not available for an account, that section
  reports its error and the rest still runs.
- The yardstick is the account's own CPA in the period (no invented targets). A term or
  segment is only flagged when it spent enough to matter (min_spend) so tiny samples do not
  drive changes; every finding carries its numbers so a human can judge.
- Search terms are the user's queries: they stay on this PC (nothing here is published).
"""

from __future__ import annotations

import re
import unicodedata

from .dates import DateRange
from .errors import InputError

TOP = 25
WEAK_QS = 4
# Queries that usually mean research, jobs or freebies, not a customer. Hints only.
INFO_HINTS = ("gratis", "trabajo", "empleo", "sueldo", "salario", "curso", "pdf", "que es",
              "definicion", "wikipedia", "casero", "remedio", "sintomas", "como se cura",
              "como curar", "tesis", "practicas", "convocatoria")
WEAK_CONVERSION = ("PAGE_VIEW", "ENGAGEMENT", "DEFAULT", "OUTBOUND_CLICK", "GET_DIRECTIONS", "STORE_VISIT")
WEAK_CONVERSION_NAMES = ("whatsapp", "click", "clic", "page view", "scroll", "visita",
                         "local actions", "acciones locales", "directions", "como llegar")


def weak_action(name, category) -> bool:
    """A primary action that signals interest, not a confirmed contact (heuristic, by name/category)."""
    return str(category) in WEAK_CONVERSION or any(w in _norm(name) for w in WEAK_CONVERSION_NAMES)


CHANNELS = ("SEARCH", "PERFORMANCE_MAX", "DEMAND_GEN", "DISPLAY", "VIDEO", "SHOPPING")


def _w(dr: DateRange, channels: tuple[str, ...], campaign_id: str | None, only_enabled: bool,
       channel: str | None = None) -> str:
    where = (f"segments.date BETWEEN '{dr.start.isoformat()}' AND '{dr.end.isoformat()}' "
             "AND campaign.status != 'REMOVED'")
    chans = (channel,) if channel else channels
    where += " AND campaign.advertising_channel_type IN (" + ", ".join(f"'{c}'" for c in chans) + ")"
    if only_enabled:
        where += " AND campaign.status = 'ENABLED'"
    if campaign_id:
        where += f" AND campaign.id = {int(campaign_id)}"
    return where


M = "metrics.cost_micros, metrics.impressions, metrics.clicks, metrics.conversions"


def queries(dr: DateRange, channels=CHANNELS, campaign_id: str | None = None,
            only_enabled: bool = False) -> dict[str, str]:
    if campaign_id is not None and not str(campaign_id).isdigit():
        raise InputError("campaign_id must be the numeric Google Ads campaign id.")
    channels = tuple(str(c).upper() for c in (channels or CHANNELS))
    bad = [c for c in channels if c not in CHANNELS]
    if bad:
        raise InputError(f"Unknown campaign types {bad}; use some of {list(CHANNELS)}.")
    w = _w(dr, channels, campaign_id, only_enabled)
    ws = _w(dr, channels, campaign_id, only_enabled, "SEARCH")
    q = {
        "campaigns": (
            "SELECT campaign.id, campaign.name, campaign.status, campaign.advertising_channel_type, "
            "campaign.bidding_strategy_type, "
            "campaign_budget.amount_micros, customer.currency_code, " + M + ", "
            "metrics.search_impression_share, metrics.search_budget_lost_impression_share, "
            "metrics.search_rank_lost_impression_share, metrics.search_top_impression_share, "
            "metrics.search_absolute_top_impression_share FROM campaign WHERE " + w),
        "device": "SELECT campaign.id, segments.device, " + M + " FROM campaign WHERE " + w,
        "hour": "SELECT campaign.id, segments.hour, " + M + " FROM campaign WHERE " + w,
        "weekday": "SELECT campaign.id, segments.day_of_week, " + M + " FROM campaign WHERE " + w,
        # Conversion segments only combine with conversion metrics (no cost here)
        "conversions_by_action": (
            "SELECT campaign.id, segments.conversion_action_name, segments.conversion_action_category, "
            "metrics.conversions, metrics.all_conversions FROM campaign WHERE " + w),
        "conversions": (
            "SELECT conversion_action.id, conversion_action.name, conversion_action.category, "
            "conversion_action.type, conversion_action.primary_for_goal, "
            "conversion_action.status FROM conversion_action "
            "WHERE conversion_action.status = 'ENABLED'"),
    }
    if "SEARCH" in channels:
        q["keywords"] = (
            "SELECT campaign.id, ad_group.id, ad_group.name, ad_group_criterion.criterion_id, "
            "ad_group_criterion.keyword.text, ad_group_criterion.keyword.match_type, "
            "ad_group_criterion.status, ad_group_criterion.quality_info.quality_score, "
            "ad_group_criterion.quality_info.creative_quality_score, "
            "ad_group_criterion.quality_info.post_click_quality_score, "
            "ad_group_criterion.quality_info.search_predicted_ctr, " + M + " FROM keyword_view "
            "WHERE " + ws + " AND ad_group_criterion.status != 'REMOVED'")
        # Every keyword that exists (no date: a keyword with no clicks in the period still exists)
        kw_where = ("campaign.status != 'REMOVED' AND campaign.advertising_channel_type = 'SEARCH' "
                    "AND ad_group_criterion.type = 'KEYWORD' AND ad_group_criterion.status != 'REMOVED'")
        if campaign_id:
            kw_where += f" AND campaign.id = {int(campaign_id)}"
        q["keyword_texts"] = ("SELECT ad_group.id, ad_group_criterion.keyword.text, "
                              "ad_group_criterion.negative FROM ad_group_criterion WHERE " + kw_where)
        q["search_terms"] = (
            "SELECT campaign.id, ad_group.id, ad_group.name, search_term_view.search_term, "
            "search_term_view.status, " + M + " FROM search_term_view WHERE " + ws)
    if any(c in channels for c in ("SEARCH", "DEMAND_GEN", "DISPLAY", "VIDEO")):
        q["ads"] = (
            "SELECT campaign.id, ad_group.name, ad_group_ad.ad.id, ad_group_ad.ad.type, "
            "ad_group_ad.ad_strength, ad_group_ad.status, "
            "ad_group_ad.policy_summary.approval_status, " + M + " FROM ad_group_ad WHERE " + w
            + " AND ad_group_ad.status != 'REMOVED'")
    if "PERFORMANCE_MAX" in channels:
        q["asset_groups"] = (
            "SELECT campaign.id, asset_group.id, asset_group.name, asset_group.status, "
            "asset_group.ad_strength, " + M + " FROM asset_group WHERE "
            + _w(dr, channels, campaign_id, only_enabled, "PERFORMANCE_MAX")
            + " AND asset_group.status != 'REMOVED'")
    return q


def collect(src, dr: DateRange, channels=CHANNELS, campaign_id: str | None = None,
            only_enabled: bool = False) -> dict:
    """{section: [records]} or {section: {"error": ...}} per section; never raises per section."""
    out = {}
    for name, q in queries(dr, channels, campaign_id, only_enabled).items():
        try:
            out[name] = src.records(q)
        except Exception as exc:  # noqa: BLE001  one unsupported field must not kill the audit
            out[name] = {"error": str(exc)[:300]}
    return out


# ---------------------------------------------------------------- analysis -------------

def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").lower())
    return re.sub(r"\s+", " ", "".join(c for c in s if not unicodedata.combining(c))).strip()


def _m(r: dict) -> dict:
    cost = (r.get("metrics.cost_micros") or 0) / 1_000_000
    imp = int(r.get("metrics.impressions") or 0)
    clk = int(r.get("metrics.clicks") or 0)
    conv = float(r.get("metrics.conversions") or 0)
    return {"cost": round(cost, 2), "impressions": imp, "clicks": clk, "conversions": round(conv, 2),
            "ctr": round(clk / imp, 4) if imp else None,
            "cpa": round(cost / conv, 2) if conv else None}


def _agg(rows: list[dict], key: str) -> dict[str, dict]:
    acc: dict[str, dict] = {}
    for r in rows:
        k = str(r.get(key))
        a = acc.setdefault(k, {"cost": 0.0, "impressions": 0, "clicks": 0, "conversions": 0.0})
        m = _m(r)
        for f in a:
            a[f] += m[f]
    for a in acc.values():
        a["cost"] = round(a["cost"], 2)
        a["conversions"] = round(a["conversions"], 2)
        a["cpa"] = round(a["cost"] / a["conversions"], 2) if a["conversions"] else None
        a["ctr"] = round(a["clicks"] / a["impressions"], 4) if a["impressions"] else None
    return acc


def _ok(data: dict, name: str) -> list[dict]:
    v = data.get(name)
    return v if isinstance(v, list) else []


def only_campaign(data: dict, cid: str) -> dict:
    """The same audit data restricted to one campaign (conversion actions are account-wide)."""
    out = {}
    for k, v in data.items():
        if k == "conversions" or not isinstance(v, list):
            out[k] = v
        else:
            out[k] = [r for r in v if str(r.get("campaign.id")) == str(cid)]
    return out


def analyze(data: dict, min_spend: float | None = None, top: int = TOP) -> dict:
    TOP = top  # noqa: N806  (lists shrink in campaign-by-campaign mode)
    camps = _ok(data, "campaigns")
    total = _agg(camps, "customer.currency_code")
    currency = next(iter(total), None)
    t = next(iter(total.values()), {"cost": 0, "conversions": 0, "cpa": None, "clicks": 0})
    cpa = t["cpa"]
    # A term or keyword "spent enough" to judge once it cost about one average Search conversion
    # (Search CPA, because another campaign type counting cheap clicks would make it tiny)
    st = _agg([c for c in camps if c.get("campaign.advertising_channel_type") == "SEARCH"],
              "customer.currency_code")
    search_cpa = next(iter(st.values()), {}).get("cpa")
    floor = min_spend if min_spend is not None else round(max(search_cpa or cpa or 0, 1.0), 2)
    findings: list[dict] = []

    def add(area, severity, title, evidence, action):
        findings.append({"area": area, "severity": severity, "title": title,
                         "evidence": evidence, "action": action})

    # Measurement first: optimizing toward a bad conversion makes everything worse
    conv = _ok(data, "conversions")
    primary = [c for c in conv if c.get("conversion_action.primary_for_goal")]
    weak = [c for c in primary if weak_action(c.get("conversion_action.name"), c.get("conversion_action.category"))]

    # How many of the counted conversions each action produced
    by_action: dict[str, dict] = {}
    for r in _ok(data, "conversions_by_action"):
        name = str(r.get("segments.conversion_action_name"))
        a = by_action.setdefault(name, {"action": name, "category": r.get("segments.conversion_action_category"),
                                        "conversions": 0.0, "all_conversions": 0.0})
        a["conversions"] += float(r.get("metrics.conversions") or 0)
        a["all_conversions"] += float(r.get("metrics.all_conversions") or 0)
    actions = sorted(by_action.values(), key=lambda a: -a["conversions"])
    for a in actions:
        a["conversions"] = round(a["conversions"], 2)
        a["all_conversions"] = round(a["all_conversions"], 2)
        a["looks_like_lead"] = not weak_action(a["action"], a["category"])
    counted = sum(a["conversions"] for a in actions)
    leads = sum(a["conversions"] for a in actions if a["looks_like_lead"])
    mix = None
    if counted:
        mix = {"counted": round(counted, 2), "lead_like": round(leads, 2),
               "lead_share": round(leads / counted, 3),
               "cpa_counted": round(t["cost"] / counted, 2) if t["cost"] else None,
               "cpa_lead_like": round(t["cost"] / leads, 2) if leads and t["cost"] else None}
    if weak or (mix and mix["lead_share"] < 0.8):
        add("medicion", "alta", "Conversiones principales que no son leads",
            {"actions": [{"name": c.get("conversion_action.name"),
                          "category": c.get("conversion_action.category")} for c in weak],
             "mix": mix, "by_action": [a for a in actions if a["conversions"]][:TOP]},
            "Deja como principales solo las acciones que son un contacto real y pasa el resto a "
            "secundarias. La puja inteligente optimiza hacia lo que marques como principal; mira "
            "cpa_lead_like, no el CPA de la plataforma.")

    # Campaign reach: budget vs rank
    for c in camps:
        m = _m(c)
        bud = c.get("metrics.search_budget_lost_impression_share")
        rank = c.get("metrics.search_rank_lost_impression_share")
        ev = {"campaign": c.get("campaign.name"), "cost": m["cost"], "conversions": m["conversions"],
              "cpa": m["cpa"], "impression_share": c.get("metrics.search_impression_share"),
              "lost_budget": bud, "lost_rank": rank,
              "daily_budget": round((c.get("campaign_budget.amount_micros") or 0) / 1_000_000, 2),
              "bidding": c.get("campaign.bidding_strategy_type")}
        if bud is not None and bud >= 0.2:
            add("alcance", "alta" if bud >= 0.4 else "media", "El presupuesto corta las impresiones",
                ev, "Si el CPA es aceptable para el negocio, sube el presupuesto diario o concentra "
                    "el gasto en los términos y horas que convierten. Si no, primero limpia términos.")
        if rank is not None and rank >= 0.3:
            add("alcance", "media", "Se pierden subastas por ranking", ev,
                "Mejora relevancia (anuncio ↔ keyword ↔ landing) antes de subir pujas.")
        share = c.get("metrics.search_impression_share")
        if (c.get("campaign.advertising_channel_type") == "SEARCH" and share is not None and share >= 0.7
                and (bud or 0) < 0.1):
            add("escala", "media", "Poco espacio para crecer con las keywords actuales", ev,
                "Ya aparece en casi todas sus búsquedas y el presupuesto no la limita: más presupuesto "
                "no trae más volumen. Para gastar el plan o crecer, explora demanda nueva: keywords de "
                "servicios y sedes que no cubre, concordancia de frase o amplia con negativas, otra "
                "línea (Demand Gen, Meta). Mide cada prueba en resultados del negocio (CRM), no en clics.")

    # Search terms: waste and opportunities
    terms = _ok(data, "search_terms")
    by_term = _agg(terms, "search_term_view.search_term")
    status = {str(r.get("search_term_view.search_term")): r.get("search_term_view.status") for r in terms}
    where: dict[str, dict] = {}
    for r in sorted(terms, key=lambda r: -(r.get("metrics.cost_micros") or 0)):
        where.setdefault(str(r.get("search_term_view.search_term")), {
            "campaign_id": str(r.get("campaign.id")), "ad_group_id": str(r.get("ad_group.id")),
            "ad_group": r.get("ad_group.name")})
    waste = sorted(([k, v] for k, v in by_term.items() if v["conversions"] == 0 and v["cost"] >= floor),
                   key=lambda x: -x[1]["cost"])
    if waste:
        add("terminos", "alta", "Términos con gasto y sin conversiones",
            {"floor": floor, "wasted": round(sum(v["cost"] for _, v in waste), 2),
             "terms": [{"term": k, **where.get(k, {}), **v} for k, v in waste[:TOP]]},
            "Revisa la intención de cada uno: los que no son tu cliente van como negativas "
            "(concordancia exacta o de frase).")
    info = sorted(([k, v] for k, v in by_term.items()
                   if v["cost"] > 0 and any(h in _norm(k) for h in INFO_HINTS)), key=lambda x: -x[1]["cost"])
    if info:
        add("terminos", "media", "Búsquedas que parecen informativas o de empleo",
            {"cost": round(sum(v["cost"] for _, v in info), 2),
             "terms": [{"term": k, **where.get(k, {}), **v} for k, v in info[:TOP]]},
            "Candidatas a negativas. Confirma el contexto: en salud, 'síntomas' a veces sí es un cliente.")
    existing = {_norm(r.get("ad_group_criterion.keyword.text")) for r in _ok(data, "keyword_texts")
                if not r.get("ad_group_criterion.negative")}
    winners = sorted(([k, v] for k, v in by_term.items()
                      if v["conversions"] >= 2 and status.get(k) not in ("ADDED", "ADDED_EXCLUDED")
                      and _norm(k) not in existing),
                     key=lambda x: -x[1]["conversions"])
    if winners:
        add("terminos", "media", "Términos que convierten y aún no son keyword",
            {"terms": [{"term": k, **where.get(k, {}), **v} for k, v in winners[:TOP]]},
            "Agrégalos como keyword de concordancia exacta en su grupo para controlar puja y anuncio.")

    # Keywords
    kws = _ok(data, "keywords")
    weak_qs, dead = [], []
    for k in kws:
        m = _m(k)
        qs = k.get("ad_group_criterion.quality_info.quality_score")
        item = {"keyword": k.get("ad_group_criterion.keyword.text"),
                "match": k.get("ad_group_criterion.keyword.match_type"), "ad_group": k.get("ad_group.name"),
                "ad_group_id": str(k.get("ad_group.id")), "criterion_id": str(k.get("ad_group_criterion.criterion_id")),
                "quality_score": qs,
                "expected_ctr": k.get("ad_group_criterion.quality_info.search_predicted_ctr"),
                "ad_relevance": k.get("ad_group_criterion.quality_info.creative_quality_score"),
                "landing": k.get("ad_group_criterion.quality_info.post_click_quality_score"), **m}
        if qs and qs <= WEAK_QS and m["cost"] > 0:
            weak_qs.append(item)
        if m["conversions"] == 0 and m["cost"] >= floor:
            dead.append(item)
    if weak_qs:
        add("keywords", "media", f"Keywords con Quality Score de {WEAK_QS} o menos",
            {"keywords": sorted(weak_qs, key=lambda x: -x["cost"])[:TOP]},
            "Mira qué componente está 'BELOW_AVERAGE' (CTR esperado, relevancia o landing) y corrige ese.")
    if dead:
        add("keywords", "media", "Keywords con gasto y sin conversiones",
            {"floor": floor, "keywords": sorted(dead, key=lambda x: -x["cost"])[:TOP]},
            "Pausa o baja la puja; si es amplia, revisa qué términos activa antes de decidir.")

    # Performance Max: asset groups
    weak_ag = [{"asset_group": a.get("asset_group.name"), "strength": a.get("asset_group.ad_strength"), **_m(a)}
               for a in _ok(data, "asset_groups") if a.get("asset_group.ad_strength") in ("POOR", "AVERAGE")]
    if weak_ag:
        add("pmax", "media", "Grupos de recursos con calidad Deficiente o Promedio",
            {"asset_groups": sorted(weak_ag, key=lambda x: -x["cost"])[:TOP]},
            "Completa recursos: más titulares y descripciones, imágenes en los 3 formatos y al menos un video.")

    # Ads
    ads = _ok(data, "ads")
    poor = [{"ad_group": a.get("ad_group.name"), "ad_id": a.get("ad_group_ad.ad.id"),
             "strength": a.get("ad_group_ad.ad_strength"), **_m(a)}
            for a in ads if a.get("ad_group_ad.ad_strength") in ("POOR", "AVERAGE")]
    if poor:
        add("anuncios", "baja", "Anuncios con calidad Deficiente o Promedio", {"ads": poor[:TOP]},
            "Suma titulares distintos (servicio, sede, diferenciador, llamada a la acción) hasta 'Buena'.")
    bad_policy = [{"ad_group": a.get("ad_group.name"), "ad_id": a.get("ad_group_ad.ad.id"),
                   "approval": a.get("ad_group_ad.policy_summary.approval_status")}
                  for a in ads if a.get("ad_group_ad.policy_summary.approval_status")
                  in ("DISAPPROVED", "APPROVED_LIMITED", "AREA_OF_INTEREST_ONLY")]
    if bad_policy:
        add("anuncios", "alta", "Anuncios rechazados o limitados por políticas", {"ads": bad_policy[:TOP]},
            "Revisa el motivo en Google Ads; en salud suelen ser términos médicos restringidos.")

    # Segments: device, hour, weekday
    segments = {}
    for name, key in (("device", "segments.device"), ("hour", "segments.hour"),
                      ("weekday", "segments.day_of_week")):
        seg = _agg(_ok(data, name), key)
        segments[name] = seg
        if not cpa:
            continue
        for k, v in seg.items():
            share = v["cost"] / t["cost"] if t["cost"] else 0
            if share < 0.1:
                continue
            if v["conversions"] == 0 or (v["cpa"] and v["cpa"] >= 1.5 * cpa):
                add("segmentos", "baja", f"{name} = {k}: caro frente al promedio",
                    {"segment": k, **v, "share_of_cost": round(share, 3), "account_cpa": cpa},
                    "Candidato a ajuste de puja o a excluir ese horario. Con puja inteligente solo "
                    "aplica excluir (-100 %); confirma con más semanas antes de cortar.")

    order = {"alta": 0, "media": 1, "baja": 2}
    findings.sort(key=lambda f: order[f["severity"]])
    errors = {k: v["error"] for k, v in data.items() if isinstance(v, dict) and "error" in v}
    notes = ["Solo lectura: nada se cambió en la cuenta.",
             "La meta final son resultados reales del negocio que dejan margen, no conversiones de plataforma: cruza "
             "con get_crm_funnel cuando el CRM esté conectado.",
             f"Umbral de gasto para marcar algo: {floor} {currency or ''}".strip() + "."]
    if t["conversions"] < 30:
        notes.append("Menos de 30 conversiones en el periodo: trata las conclusiones como hipótesis.")
    overview = sorted(({"campaign_id": str(c.get("campaign.id")), "campaign": c.get("campaign.name"),
                        "type": c.get("campaign.advertising_channel_type"),
                        "status": c.get("campaign.status"), **_m(c)} for c in camps),
                      key=lambda x: -x["cost"])
    return {"currency": currency, "totals": t, "floor": floor, "campaigns": overview,
            "findings": findings, "conversion_mix": mix, "conversions_by_action": actions[:TOP],
            "segments": segments, "conversion_actions": [
                {"name": c.get("conversion_action.name"), "category": c.get("conversion_action.category"),
                 "primary": bool(c.get("conversion_action.primary_for_goal"))} for c in conv],
            "errors": errors, "notes": notes}


def audit(src, dr: DateRange, channels=CHANNELS, campaign_id: str | None = None,
          only_enabled: bool = False, by_campaign: bool = False, min_spend: float | None = None) -> dict:
    data = collect(src, dr, channels, campaign_id, only_enabled)
    out = {"scope": {"date_range": dr.interval if hasattr(dr, "interval") else str(dr),
                     "channels": list(channels or CHANNELS), "campaign_id": campaign_id,
                     "only_enabled": only_enabled, "by_campaign": by_campaign},
           "account": analyze(data, min_spend)}
    if by_campaign and not campaign_id:
        per = []
        for c in out["account"]["campaigns"]:
            if not c["cost"]:
                continue
            a = analyze(only_campaign(data, c["campaign_id"]), min_spend, top=10)
            per.append({"campaign": c["campaign"], "type": c["type"], "totals": a["totals"],
                        "conversion_mix": a["conversion_mix"], "conversions_by_action": a["conversions_by_action"],
                        "findings": [f for f in a["findings"] if f["area"] != "medicion"]})
        out["by_campaign"] = per
        # the account view keeps only measurement + the summary to avoid repeating everything
        out["account"]["findings"] = [f for f in out["account"]["findings"] if f["area"] == "medicion"]
    return out
