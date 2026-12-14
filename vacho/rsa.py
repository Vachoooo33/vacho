"""Responsive search ad texts (0.47): read every Search ad's headlines and descriptions with Google's rating of
each one (Mejor / Bueno / Bajo / Aprendiendo), the ad strength and the approval, and say which texts are worth
replacing. The write side (vacho/writes/gads_write.py, AdTextWriter) changes them through the API with a dry run
that Google itself validates (policies included), a reason, the changelog and the previous texts to undo.

Why through the API: driving the browser to edit ads costs many screenshots (credits) and skips every guard. Here
Claude reads and writes text only.

Ad strength is Google's guidance on variety, not a result: an "Excelente" ad can sell less than a "Buena" one.
Judge a change by CTR, conversions and, above all, the business result (contacts, sales, appointments).
"""
from __future__ import annotations

import re
import unicodedata

H_MAX, D_MAX = 30, 90          # characters per headline / description
H_MIN, H_LIMIT = 3, 15         # headlines per ad
D_MIN, D_LIMIT = 2, 4          # descriptions per ad
MAX_H_CHANGES, MAX_D_CHANGES = 5, 2   # per call: small steps, so Google's learning and the ad's history survive
H_PINS = ("HEADLINE_1", "HEADLINE_2", "HEADLINE_3")
D_PINS = ("DESCRIPTION_1", "DESCRIPTION_2")
LABEL_WORDS = {"BEST": "Mejor", "GOOD": "Bueno", "LOW": "Bajo", "LEARNING": "Aprendiendo", "PENDING": "Pendiente"}
STRENGTH_WORDS = {"EXCELLENT": "Excelente", "GOOD": "Buena", "AVERAGE": "Promedio", "POOR": "Deficiente",
                  "PENDING": "Pendiente", "NO_ADS": "Sin anuncios"}

RULE = ("Ad strength is Google's guidance on variety, not a result. Replace only texts Google rates LOW, exact or "
        "near duplicates, and fill free slots; keep BEST and GOOD ones. Put the ad group's top keywords that no "
        "headline uses into headlines. Use the client's context file and the sector's ad policies. Strength is "
        "only computed after saving: the API cannot rate a draft. Execute exactly the texts the user approved; "
        "any change, even one word, needs a new yes. Show a before/after table, run the dry run (Google "
        "validates it, policies included), and execute only after the user says yes. Judge the change in 2-3 weeks by CTR, conversions "
        "and the business result, not by the strength label.")


def _name(v) -> str | None:
    n = getattr(v, "name", None)
    return None if n in (None, "UNSPECIFIED", "UNKNOWN") else n


def norm(text: str) -> str:
    """Comparison key: no accents, case, punctuation or extra spaces ("¡Cita Hoy!" == "cita hoy")."""
    t = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def text_assets(seq) -> list[dict]:
    out = []
    for a in seq or []:
        row = {"text": a.text}
        if _name(getattr(a, "pinned_field", None)):
            row["pin"] = _name(a.pinned_field)
        label = _name(getattr(a, "asset_performance_label", None))
        if label and label != "NOT_APPLICABLE":
            row["label"] = label
            row["rating"] = LABEL_WORDS.get(label, label)
        approval = _name(getattr(getattr(a, "policy_summary_info", None), "approval_status", None))
        if approval and approval != "APPROVED":
            row["approval"] = approval
        out.append(row)
    return out


_STOP = {"de", "del", "la", "el", "los", "las", "en", "para", "por", "y", "con", "a", "al", "un", "una", "mi", "tu",
         "the", "of", "in", "for", "and", "to", "near", "me", "cerca"}


def _words(text: str) -> list[str]:
    out = []
    for w in norm(text).split():
        if w in _STOP:
            continue
        for end in ("es", "s"):  # plural ≈ singular ("electricistas" = "electricista")
            if len(w) > 4 and w.endswith(end):
                w = w[: -len(end)]
                break
        out.append(w)
    return out


def in_headlines(keyword: str, headlines: list[dict]) -> bool:
    """True if one headline holds every meaningful word of the keyword (accents, case, plurals and small words
    ignored). Google rates an ad higher when its headlines use the ad group's keywords."""
    need = set(_words(keyword))
    return bool(need) and any(need <= set(_words(h["text"])) for h in headlines)


def _dupes(texts: list[dict]) -> list[str]:
    seen, out = set(), []
    for t in texts:
        k = norm(t["text"])
        if k in seen:
            out.append(t["text"])
        seen.add(k)
    return out


def advice(ad: dict) -> dict:
    """What is worth doing on one ad, in plain words; no text is invented here (Claude proposes, the user picks)."""
    h, d = ad["headlines"], ad["descriptions"]
    low_h = [t["text"] for t in h if t.get("label") == "LOW"]
    low_d = [t["text"] for t in d if t.get("label") == "LOW"]
    notes = []
    if low_h or low_d:
        notes.append("Google califica como «Bajo» estos textos: son los primeros a reemplazar.")
    dup = _dupes(h) + _dupes(d)
    if dup:
        notes.append("Textos repetidos o casi iguales: Google no los cuenta como variedad.")
    if len(h) < 10:
        notes.append(f"Tiene {len(h)} títulos: con 10 a 15 distintos Google tiene más combinaciones para probar.")
    if len(d) < D_LIMIT:
        notes.append(f"Tiene {len(d)} descripciones de {D_LIMIT} posibles.")
    pins = sum(1 for t in h + d if t.get("pin"))
    if pins > 2:
        notes.append(f"{pins} textos fijados: fijar limita las combinaciones y baja la fuerza; fija solo lo "
                     "obligatorio (marca, aviso legal).")
    rejected = [t["text"] for t in h + d if t.get("approval") in ("DISAPPROVED", "AREA_OF_INTEREST_ONLY",
                                                                  "APPROVED_LIMITED")]
    if rejected:
        notes.append("Textos limitados o rechazados por políticas: reescríbelos sin la parte que la política marca.")
    kw = ad.get("keywords") or {}
    missing = [k["text"] for k in kw.get("top", []) if not k.get("in_headlines")]
    if missing:
        notes.append("Keywords con más impresiones del grupo que no aparecen en ningún título (Google lo pide para "
                     "subir la fuerza y la relevancia): " + ", ".join(missing) + ".")
    weak = [k["text"] for k in kw.get("top", []) if k.get("ad_relevance") == "BELOW_AVERAGE"]
    if weak:
        notes.append("Relevancia del anuncio «por debajo del promedio» en: " + ", ".join(weak)
                     + ". Un título con esas palabras suele arreglarlo.")
    for ask in ad.get("google_asks") or []:
        notes.append(f"Google pide agregar {ask['count']} {ask['add'].lower()}.")
    return {"replace_first": {"headlines": low_h, "descriptions": low_d}, "duplicates": dup,
            "free_slots": {"headlines": H_LIMIT - len(h), "descriptions": D_LIMIT - len(d)},
            "policy_issues": rejected, "keywords_missing_in_headlines": missing, "low_ad_relevance": weak,
            "notes": notes}


def _id(value, what: str) -> int:
    v = str(value).replace("-", "").strip()
    if not v.isdigit():
        from .errors import InputError
        raise InputError(f"{what} must be a numeric id, got '{value}'.", platform="Google Ads")
    return int(v)


def _where(campaign_id: str | None, ad_group_id: str | None) -> str:
    w = ("campaign.advertising_channel_type = 'SEARCH' AND campaign.status != 'REMOVED' "
         "AND ad_group.status != 'REMOVED' AND ad_group_ad.status != 'REMOVED' "
         "AND ad_group_ad.ad.type = 'RESPONSIVE_SEARCH_AD'")
    if campaign_id:
        w += f" AND campaign.id = {_id(campaign_id, 'campaign_id')}"
    if ad_group_id:
        w += f" AND ad_group.id = {_id(ad_group_id, 'ad_group_id')}"
    return w


def review(src, campaign_id: str | None = None, ad_group_id: str | None = None, only_enabled: bool = True,
           limit: int = 30) -> dict:
    """Read-only. Every Search RSA (or one campaign / ad group) with its texts rated by Google, last-30-day
    metrics and what is worth changing. `src` is a GoogleAdsSource (or anything with _stream(query))."""
    w = _where(campaign_id, ad_group_id)
    if only_enabled:
        w += " AND ad_group_ad.status = 'ENABLED' AND campaign.status = 'ENABLED'"
    rows = src._stream(
        "SELECT campaign.id, campaign.name, ad_group.id, ad_group.name, ad_group_ad.ad.id, ad_group_ad.status, "
        "ad_group_ad.ad_strength, ad_group_ad.policy_summary.approval_status, "
        "ad_group_ad.ad.responsive_search_ad.headlines, ad_group_ad.ad.responsive_search_ad.descriptions, "
        "ad_group_ad.ad.final_urls FROM ad_group_ad WHERE " + w)
    metrics: dict[str, dict] = {}
    try:
        for r in src._stream("SELECT ad_group_ad.ad.id, metrics.impressions, metrics.clicks, metrics.conversions, "
                             "metrics.cost_micros FROM ad_group_ad WHERE " + w
                             + " AND segments.date DURING LAST_30_DAYS"):
            m = r.metrics
            metrics[str(r.ad_group_ad.ad.id)] = {
                "impressions": int(m.impressions or 0), "clicks": int(m.clicks or 0),
                "ctr_pct": round(100 * (m.clicks or 0) / m.impressions, 2) if m.impressions else None,
                "conversions": round(float(m.conversions or 0), 2), "cost": round((m.cost_micros or 0) / 1e6, 2)}
    except Exception as exc:  # noqa: BLE001 — texts are still useful without the last-30-day numbers
        metrics = {"_error": {"message": str(exc)[:200]}}
    asks: dict[str, list] = {}
    try:  # what Google says is missing for a better strength ("add 3 headlines")
        for r in src._stream("SELECT ad_group_ad.ad.id, ad_group_ad.action_items FROM ad_group_ad WHERE " + w):
            items = [{"add": _name(i.add_asset_details.asset_field_type) or "ASSET",
                      "count": int(i.add_asset_details.asset_count or 0)}
                     for i in (r.ad_group_ad.action_items or []) if _name(i.action_item_type) == "ADD_ASSET"]
            if items:
                asks[str(r.ad_group_ad.ad.id)] = items
    except Exception:  # noqa: BLE001 — optional extra
        asks = {}
    kws: dict[str, list] = {}
    kw_where = ("campaign.advertising_channel_type = 'SEARCH' AND campaign.status != 'REMOVED' "
                "AND ad_group.status != 'REMOVED' AND ad_group_criterion.status = 'ENABLED' "
                "AND ad_group_criterion.negative = FALSE AND segments.date DURING LAST_30_DAYS")
    if campaign_id:
        kw_where += f" AND campaign.id = {_id(campaign_id, 'campaign_id')}"
    if ad_group_id:
        kw_where += f" AND ad_group.id = {_id(ad_group_id, 'ad_group_id')}"
    try:
        for r in src._stream("SELECT ad_group.id, ad_group_criterion.keyword.text, "
                             "ad_group_criterion.quality_info.creative_quality_score, metrics.impressions, "
                             "metrics.conversions FROM keyword_view WHERE " + kw_where):
            kws.setdefault(str(r.ad_group.id), []).append({
                "text": r.ad_group_criterion.keyword.text,
                "ad_relevance": _name(r.ad_group_criterion.quality_info.creative_quality_score),
                "impressions": int(r.metrics.impressions or 0),
                "conversions": round(float(r.metrics.conversions or 0), 2)})
    except Exception as exc:  # noqa: BLE001
        kws = {"_error": [str(exc)[:200]]}
    ads = []
    for r in rows:
        aid = str(r.ad_group_ad.ad.id)
        rsa = r.ad_group_ad.ad.responsive_search_ad
        strength = _name(r.ad_group_ad.ad_strength)
        ad = {"campaign_id": str(r.campaign.id), "campaign": r.campaign.name,
              "ad_group_id": str(r.ad_group.id), "ad_group": r.ad_group.name, "ad_id": aid,
              "status": _name(r.ad_group_ad.status),
              "strength": STRENGTH_WORDS.get(strength, strength), "strength_code": strength,
              "approval": _name(r.ad_group_ad.policy_summary.approval_status),
              "final_url": (list(r.ad_group_ad.ad.final_urls) or [None])[0],
              "headlines": text_assets(rsa.headlines), "descriptions": text_assets(rsa.descriptions),
              "last_30d": metrics.get(aid)}
        if aid in asks:
            ad["google_asks"] = asks[aid]
        top = sorted(kws.get(ad["ad_group_id"], []), key=lambda k: -k["impressions"])[:8]
        if top:
            ad["keywords"] = {"top": [{**k, "in_headlines": in_headlines(k["text"], ad["headlines"])} for k in top]}
        ad["advice"] = advice(ad)
        ads.append(ad)
    ads.sort(key=lambda a: -((a.get("last_30d") or {}).get("impressions") or 0))
    strengths: dict[str, int] = {}
    for a in ads:
        strengths[a["strength"] or "—"] = strengths.get(a["strength"] or "—", 0) + 1
    out = {"ads": ads[:limit], "total_ads": len(ads), "by_strength": strengths, "rule": RULE,
           "limits": {"headline_chars": H_MAX, "description_chars": D_MAX, "headlines": [H_MIN, H_LIMIT],
                      "descriptions": [D_MIN, D_LIMIT], "changes_per_call": {"headlines": MAX_H_CHANGES,
                                                                              "descriptions": MAX_D_CHANGES}}}
    if "_error" in metrics:
        out["metrics_error"] = metrics["_error"]["message"]
    if "_error" in kws:
        out["keywords_error"] = kws["_error"][0]
    return out
