"""Free Roam ***** EXPERIMENTAL ***** — it can make mistakes.

Once a day (after the scheduled sync) it manages the client's campaigns on its own, inside the
monthly media plan the user gave it, and leaves a report with every change and its reason.

Rules of the game:
- The portal's media plan (0.21, portal_plan.py) is a second ceiling per platform: the lower of the
  portal and the lines wins; lines are scaled down to fit, never raised.
- No plan for the month → it does nothing and asks for one. The plan is the ceiling: monthly
  spend per line (platform + campaign type, optionally exact campaign ids) and the target CPL
  (a number, or "since_launch": the average CPL since the campaigns started, from the local store).
- Budget pacing: the daily budget can never exceed what is left of the line's plan divided by the
  days left (half of that in the last two days, because Google may spend up to 2x a daily budget).
  Plan used up → the campaigns are paused; it re-enables only what it paused itself, once a new
  month's plan exists.
- Each plan line picks a mode. "deliver" (default):
  deliver the plan (the analyst's two rules: never overspend, and spend what was approved —
  efficiency is discussed with planning next month). The daily budget moves toward the plan's
  pace, up to +20% a day vs the budget at the start of the day; cuts to stay inside the plan are
  immediate. CPL does not cut spend; it only stops a raise when something looks broken (CPL over
  2 × target with ≥ MIN_CONV conversions, or no conversions at all).
  "efficiency": best CPL inside the plan (raise only when CPL ≤ target and budget-limited, cut when
  CPL > 1.3 × target); it may leave part of the plan unspent and says so, pointing to the audit.
- The report projects the month (last 7 days' pace) and, when the plan will not be spent and
  budget is not what limits delivery, says what to explore (coverage, rank, new lines).
- Keywords (Search, last 30 days): exact negatives for terms with spend ≥ 1.5 × target and no
  conversions, exact keywords for terms with ≥ 2 conversions, pause keywords with spend ≥ 2 ×
  target and no conversions (never the last two enabled ones of an ad group). Few per run.
- Negative words (plan context `negative_words`, curated by the user, e.g. empleo, gratis, essalud):
  added as PHRASE campaign negatives by intent, whatever they spent, when a search term with that
  word appeared in 30 days. Never when a term with it converted or brought GA4 contacts, never a
  `protect` word. The report also SUGGESTS words (repeated in terms with spend and no results);
  suggestions are never applied: the user adds them to `negative_words`.
- GA4 contacts (optional, plan context `contact_events`, e.g. {"tmwhatsapp_click": 0.3}): key events
  Google Ads does not count (WhatsApp clicks, calls) are read from GA4 per Google Ads campaign,
  keyword and search term (needs GA4 linked to Google Ads), weighted, and shown as cost per
  contact. They only PROTECT: a term or keyword with weighted contacts is never negated or paused.
  They never raise budgets or add keywords (a click is not a customer; the CRM will say how many are).
- Health alerts (vacho.health) of high severity on Google Ads stop raises, like broken tracking.
- Brakes: 0 conversions in 7 days with spend → possible broken tracking, no raises.
  Shared budgets, currency mismatches, campaigns in two lines → questions, not actions.
- Never: remove anything, touch bids, bid strategies, ads, or campaigns outside the plan.

Meta lines are stored in the plan but not run yet (needs META_WRITE_ACCESS_TOKEN and its engine).
"""

from __future__ import annotations

import calendar
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .errors import ConfigError, InputError, VachoError
from . import portal_plan
from .gads_audit import _norm

BANNER = "Free Roam ***** EXPERIMENTAL ***** — puede cometer errores. Revisa el changelog."
PLATFORMS = ("google_ads", "meta")
GADS_CHANNELS = ("SEARCH", "PERFORMANCE_MAX", "DEMAND_GEN", "DISPLAY", "VIDEO", "SHOPPING")
MIN_CONV = 5
UP, DOWN, BAD, LOST_IS_MIN = 1.20, 0.80, 1.30, 0.10
MODES = ("deliver", "efficiency")
EFFICIENCY_NOTE = ("Modo eficiencia: Free Roam prioriza el CPL y puede no gastar todo el plan. Para aprovechar "
                   "el saldo, corre la auditoría (/vacho:auditoria-google-ads): propone pruebas para crecer.")
BRAKE = 2.0  # CPL over BRAKE × target stops raises (likely broken), never cuts
MAX_KW_OPS = {"negative": 5, "add": 5, "pause": 3, "negative_word": 5}
MAX_SUGGEST = 8
# Words never suggested as negatives: too generic to say anything about intent.
STOPWORDS = {"de", "la", "el", "en", "y", "a", "los", "las", "del", "para", "por", "con", "un", "una", "que",
             "se", "es", "al", "lo", "mi", "me", "su", "o", "the", "of", "for", "and", "to", "in", "near",
             "lima", "peru", "cerca"}
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
EVENT_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,39}$")
MAX_CONTACT_EVENTS = 6
NOT_SET = {"", "(not set)", "(not provided)", "(none)"}


# ---------------------------------------------------------------- media plan -----------

def plan_path(root: Path, client: str) -> Path:
    return Path(root) / "plans" / f"{client}.json"


def _validate_line(i: int, ln: dict) -> dict:
    if not isinstance(ln, dict):
        raise InputError(f"Plan line {i + 1} must be an object.")
    platform = str(ln.get("platform", "")).lower()
    if platform not in PLATFORMS:
        raise InputError(f"Line {i + 1}: platform must be one of {PLATFORMS}.")
    channel = str(ln.get("channel") or "").upper() or None
    if platform == "google_ads" and channel not in GADS_CHANNELS:
        raise InputError(f"Line {i + 1}: channel must be one of {GADS_CHANNELS}.")
    try:
        budget = float(ln.get("budget"))
    except (TypeError, ValueError):
        raise InputError(f"Line {i + 1}: budget (monthly max) is required.") from None
    if budget <= 0:
        raise InputError(f"Line {i + 1}: budget must be positive.")
    target = ln.get("target_cpl", "since_launch")
    if target != "since_launch":
        try:
            target = float(target)
        except (TypeError, ValueError):
            raise InputError(f"Line {i + 1}: target_cpl must be a number or 'since_launch'.") from None
        if target <= 0:
            raise InputError(f"Line {i + 1}: target_cpl must be positive.")
    ids = [re.sub(r"\D", "", str(x)) for x in (ln.get("campaign_ids") or [])]
    if any(not x for x in ids):
        raise InputError(f"Line {i + 1}: campaign_ids must be numeric.")
    mode = str(ln.get("mode") or "deliver").lower()
    if mode not in MODES:
        raise InputError(f"Line {i + 1}: mode must be 'deliver' (spend the plan) or 'efficiency' (best CPL).")
    name = str(ln.get("name") or f"{platform} {channel or ''}").strip()[:80]
    return {"name": name, "platform": platform, "channel": channel, "campaign_ids": ids,
            "budget": round(budget, 2), "target_cpl": target, "mode": mode}


def clean_context(ctx: dict | None) -> dict:
    """Business context Free Roam follows: what the client sells, terms it must never negate or
    pause (`protect`), terms it must never add (`block`) and words it negates by intent
    (`negative_words`)."""
    ctx = ctx or {}
    if not isinstance(ctx, dict):
        raise InputError("context must be an object: {about, protect: [...], block: [...], "
                         "negative_words: [...]}.")

    def terms(k):
        v = ctx.get(k) or []
        if isinstance(v, str):
            v = [x for x in re.split(r"[,\n]", v)]
        return sorted({_norm(x)[:80] for x in v if _norm(x)})[:200]
    return {"about": str(ctx.get("about") or "").strip()[:3000], "protect": terms("protect"),
            "block": terms("block"), "negative_words": terms("negative_words")[:100],
            "contact_events": clean_contact_events(ctx.get("contact_events"))}


def clean_contact_events(v) -> dict[str, float]:
    """GA4 key events that Google Ads does not count as conversions, with a weight 0–1 = how much
    one of them is worth vs one Google Ads conversion (e.g. WhatsApp click 0.3). Never list the event
    Google Ads already imports (e.g. generate_lead): it would be counted twice."""
    if not v:
        return {}
    if not isinstance(v, dict):
        raise InputError('contact_events must be an object: {"tmwhatsapp_click": 0.3}.')
    out = {}
    for name, w in v.items():
        name = str(name).strip()
        if not EVENT_RE.match(name):
            raise InputError(f"contact_events: '{name}' is not a GA4 event name.")
        try:
            w = float(w)
        except (TypeError, ValueError):
            raise InputError(f"contact_events: the weight of {name} must be a number 0–1.") from None
        if not 0 < w <= 1:
            raise InputError(f"contact_events: the weight of {name} must be > 0 and ≤ 1.")
        out[name] = round(w, 3)
    if len(out) > MAX_CONTACT_EVENTS:
        raise InputError(f"contact_events: at most {MAX_CONTACT_EVENTS} events.")
    return out


def save_plan(root: Path, client: str, month: str, lines: list[dict], currency: str,
              notes: str = "", context: dict | None = None) -> dict:
    if not MONTH_RE.match(month or ""):
        raise InputError("month must be YYYY-MM.")
    if not lines or len(lines) > 30:
        raise InputError("Send 1 to 30 plan lines.")
    clean = [_validate_line(i, ln) for i, ln in enumerate(lines)]
    p = plan_path(root, client)
    data = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"months": {}}
    data["months"][month] = {"currency": str(currency or "").upper()[:3], "lines": clean,
                             "notes": str(notes or "")[:2000], "context": clean_context(context),
                             "saved_at": datetime.now().isoformat(timespec="seconds")}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"client": client, "month": month, "path": str(p), **data["months"][month]}


def load_plan(root: Path, client: str, month: str) -> dict | None:
    p = plan_path(root, client)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8")).get("months", {}).get(month)


# ---------------------------------------------------------------- pure decisions -------

def days_left(today: date) -> int:
    return calendar.monthrange(today.year, today.month)[1] - today.day + 1


def pacing_cap(plan_budget: float, mtd_spend: float, today: date) -> float:
    """Max total daily budget for a line today so the month cannot pass the plan."""
    left, d = plan_budget - mtd_spend, days_left(today)
    cap = max(0.0, left) / d
    return cap / 2 if d <= 2 else cap


def budget_decision(c: dict, target: float | None, cap: float, start_of_day: float | None,
                    tracking_ok: bool, mode: str = "deliver") -> tuple[float, str]:
    if mode == "efficiency":
        return efficiency_decision(c, target, cap, start_of_day, tracking_ok)
    return deliver_decision(c, target, cap, start_of_day, tracking_ok)


def efficiency_decision(c: dict, target: float | None, cap: float, start_of_day: float | None,
                        tracking_ok: bool) -> tuple[float, str]:
    """Best CPL inside the plan: raise only when CPL ≤ target and budget-limited; cut when CPL is
    over BAD × target. Max ±20%/day; the plan cap always wins. May leave part of the plan unspent."""
    b = c["budget"]
    base = start_of_day or b
    cpl = c["spend14"] / c["conv14"] if c["conv14"] else None
    want = b
    if target is None:
        why = "sin CPL objetivo: solo respeta el plan"
    elif c["conv14"] < MIN_CONV:
        why = f"menos de {MIN_CONV} conversiones en 14 días: datos insuficientes, mantener"
    elif cpl > target * BAD:
        want, why = max(base * DOWN, b * DOWN), f"CPL 14d {cpl:.2f} > {BAD:g} × objetivo {target:.2f}: bajar"
    elif cpl <= target and (c.get("lost_budget") or 0) >= LOST_IS_MIN:
        if tracking_ok:
            want = min(base * UP, b * UP)
            why = (f"CPL 14d {cpl:.2f} ≤ objetivo {target:.2f} y pierde {c['lost_budget']:.0%} "
                   "por presupuesto: subir")
        else:
            why = "rinde bien pero 7 días sin conversiones (¿tracking?): no subir"
    else:
        why = f"CPL 14d {cpl:.2f} vs objetivo {target:.2f}: mantener"
    want = min(want, base * UP)
    if want > cap:
        want, why = cap, why + f" · tope del plan hoy {cap:.2f}"
    return round(max(want, 0), 2), why


def deliver_decision(c: dict, target: float | None, cap: float, start_of_day: float | None,
                     tracking_ok: bool) -> tuple[float, str]:
    """→ (new daily budget, why). Pacing first: the plan is the budget to deliver, not a ceiling to
    stay far from. `cap` = what is left of the plan / days left (never exceeded). Raises go in steps
    of at most +20% a day; cuts to stay inside the plan are immediate. CPL only brakes a raise when
    something looks broken (no conversions, or CPL over BRAKE × target)."""
    b = c["budget"]
    base = start_of_day or b
    cpl = c["spend14"] / c["conv14"] if c["conv14"] else None
    if b > cap:
        return round(max(cap, 0), 2), f"bajar al ritmo del plan: hoy caben {cap:.2f} al día"
    if cap - b < max(0.01 * b, 1.0):
        return round(b, 2), f"al ritmo del plan ({cap:.2f} al día)"
    if not tracking_ok:
        return round(b, 2), "faltan {:.2f} al día para gastar el plan, pero 7 días sin conversiones " \
                            "(¿tracking?): no subo".format(cap - b)
    if target and c["conv14"] >= MIN_CONV and cpl > target * BRAKE:
        return round(b, 2), (f"faltan {cap - b:.2f} al día para el plan, pero el CPL 14d {cpl:.2f} pasa "
                             f"{BRAKE:g} × el objetivo {target:.2f}: no subo, revisar")
    want = min(cap, base * UP)
    why = f"ritmo del plan: hacen falta {cap:.2f} al día para gastarlo; subo hasta +20% hoy"
    if cpl is not None:
        why += f" · CPL 14d {cpl:.2f}" + (f" (objetivo {target:.2f})" if target else "")
    return round(want, 2), why


def projection(mtd: float, spend7: float, today: date) -> float:
    """Month spend if the last 7 days' pace continues (today's partial spend is in mtd)."""
    return round(mtd + spend7 / 7 * (days_left(today) - 1), 2)


def explore(campaigns: list[dict]) -> list[str]:
    """When the plan will not be spent and budget is not what limits delivery."""
    out = []
    for c in campaigns:
        rank, share = c.get("lost_rank"), c.get("impression_share")
        if rank is not None and rank >= 0.3:
            out.append(f"{c['name']}: pierde {rank:.0%} por ranking. Más cobertura con la misma plata: "
                       "mejorar anuncio ↔ keyword ↔ landing o subir el CPA objetivo / la puja (a mano).")
        if share is not None and share >= 0.7:
            out.append(f"{c['name']}: ya aparece en {share:.0%} de sus búsquedas. Para gastar más hace falta "
                       "demanda nueva: keywords de servicios y sedes que no cubre, concordancia de frase o "
                       "amplia con negativas, u otra línea en el plan (Demand Gen, Meta).")
    return out or ["El presupuesto no es el límite. Revisa con la auditoría (/vacho:auditoria-google-ads) "
                   "qué ampliar: keywords nuevas, concordancias o una línea nueva en el plan."]


def split_cap(cap: float, campaigns: list[dict]) -> dict[str, float]:
    total = sum(c["budget"] for c in campaigns) or 1
    return {c["id"]: cap * c["budget"] / total for c in campaigns}


# ---------------------------------------------------------------- Google Ads data ------

def _q(src, query: str) -> list[dict]:
    return src.records(query)


def _gads_snapshot(src, ids: list[str] | None = None) -> dict:
    base = _q(src, "SELECT campaign.id, campaign.name, campaign.status, campaign.advertising_channel_type, "
                   "campaign.campaign_budget, campaign_budget.amount_micros, campaign_budget.explicitly_shared "
                   "FROM campaign WHERE campaign.status != 'REMOVED'")
    camps = {}
    for r in base:
        cid = str(r.get("campaign.id"))
        camps[cid] = {"id": cid, "name": r.get("campaign.name"), "status": r.get("campaign.status"),
                      "channel": r.get("campaign.advertising_channel_type"),
                      "budget_resource": r.get("campaign.campaign_budget"),
                      "budget": (r.get("campaign_budget.amount_micros") or 0) / 1e6,
                      "shared": bool(r.get("campaign_budget.explicitly_shared")),
                      "spend14": 0.0, "conv14": 0.0, "spend7": 0.0, "conv7": 0.0, "mtd": 0.0,
                      "spend30": 0.0, "conv30": 0.0,
                      "lost_budget": None, "lost_rank": None, "impression_share": None}
    m = "metrics.cost_micros, metrics.conversions"
    try:
        r14 = _q(src, f"SELECT campaign.id, {m}, metrics.search_budget_lost_impression_share, "
                      "metrics.search_rank_lost_impression_share, metrics.search_impression_share FROM campaign "
                      "WHERE segments.date DURING LAST_14_DAYS AND campaign.status != 'REMOVED'")
    except Exception:  # noqa: BLE001  some campaign types reject the share metric
        r14 = _q(src, f"SELECT campaign.id, {m} FROM campaign "
                      "WHERE segments.date DURING LAST_14_DAYS AND campaign.status != 'REMOVED'")
    for r in r14:
        c = camps.get(str(r.get("campaign.id")))
        if c:
            c["spend14"] += (r.get("metrics.cost_micros") or 0) / 1e6
            c["conv14"] += float(r.get("metrics.conversions") or 0)
            for key, field in (("lost_budget", "metrics.search_budget_lost_impression_share"),
                               ("lost_rank", "metrics.search_rank_lost_impression_share"),
                               ("impression_share", "metrics.search_impression_share")):
                if r.get(field) is not None:
                    c[key] = float(r[field])
    for r in _q(src, f"SELECT campaign.id, {m} FROM campaign WHERE segments.date DURING LAST_7_DAYS "
                     "AND campaign.status != 'REMOVED'"):
        c = camps.get(str(r.get("campaign.id")))
        if c:
            c["spend7"] += (r.get("metrics.cost_micros") or 0) / 1e6
            c["conv7"] += float(r.get("metrics.conversions") or 0)
    for r in _q(src, f"SELECT campaign.id, {m} FROM campaign WHERE segments.date DURING LAST_30_DAYS "
                     "AND campaign.status != 'REMOVED'"):
        c = camps.get(str(r.get("campaign.id")))
        if c:
            c["spend30"] += (r.get("metrics.cost_micros") or 0) / 1e6
            c["conv30"] += float(r.get("metrics.conversions") or 0)
    for r in _q(src, "SELECT campaign.id, metrics.cost_micros FROM campaign WHERE segments.date DURING "
                     "THIS_MONTH AND campaign.status != 'REMOVED'"):
        c = camps.get(str(r.get("campaign.id")))
        if c:
            c["mtd"] += (r.get("metrics.cost_micros") or 0) / 1e6
    cur = _q(src, "SELECT customer.currency_code FROM customer")
    return {"currency": cur[0].get("customer.currency_code") if cur else None, "campaigns": camps}


def _keyword_data(src, ids: list[str]) -> dict:
    inn = ", ".join(ids)
    terms = _q(src, "SELECT campaign.id, ad_group.id, search_term_view.search_term, search_term_view.status, "
                    "metrics.cost_micros, metrics.conversions FROM search_term_view WHERE segments.date "
                    f"DURING LAST_30_DAYS AND campaign.id IN ({inn})")
    kws = _q(src, "SELECT campaign.id, ad_group.id, ad_group_criterion.criterion_id, "
                  "ad_group_criterion.keyword.text, ad_group_criterion.keyword.match_type, "
                  "ad_group_criterion.status, metrics.cost_micros, metrics.conversions FROM keyword_view "
                  f"WHERE segments.date DURING LAST_30_DAYS AND campaign.id IN ({inn}) "
                  "AND ad_group_criterion.negative = FALSE")
    existing = _q(src, "SELECT ad_group.id, ad_group_criterion.criterion_id, ad_group_criterion.keyword.text, "
                       "ad_group_criterion.status, ad_group_criterion.negative FROM ad_group_criterion WHERE "
                       f"campaign.id IN ({inn}) AND ad_group_criterion.type = 'KEYWORD' AND "
                       "ad_group_criterion.status != 'REMOVED'")
    return {"terms": terms, "keywords": kws, "existing": existing}


def _has(text: str, word: str) -> bool:
    return f" {word} " in f" {_norm(text)} "


def word_decisions(data: dict, target: float, context: dict | None = None,
                   contacts: dict | None = None) -> list[dict]:
    """Negative words by intent (context.negative_words) and suggestions for new ones.
    Types: 'negative_word' (PHRASE campaign negative), 'keep_word' (not negated, says why),
    'suggest_word' (report only, never applied)."""
    ctx = context or {}
    words = ctx.get("negative_words") or []
    protect = ctx.get("protect") or []
    by_term = (contacts or {}).get("by_term") or {}
    terms: dict[str, dict] = {}
    for r in data.get("terms") or []:
        t = _norm(r.get("search_term_view.search_term"))
        if not t:
            continue
        a = terms.setdefault(t, {"cost": 0.0, "conv": 0.0, "where": {}})
        cost = (r.get("metrics.cost_micros") or 0) / 1e6
        a["cost"] += cost
        a["conv"] += float(r.get("metrics.conversions") or 0)
        camp = str(r.get("campaign.id"))
        a["where"][camp] = a["where"].get(camp, 0) + cost
    out: list[dict] = []
    n = 0
    for w in words:
        if any(_has(w, p) or _has(p, w) for p in protect):
            out.append({"type": "keep_word", "text": w, "why": "choca con una palabra protegida: no la niego"})
            continue
        # A term with a protected word is never evidence (the business wants those searches)
        hits = {t: a for t, a in terms.items() if _has(t, w) and not any(_has(t, p) for p in protect)}
        if not hits:
            continue  # no evidence in 30 days: nothing to do (and no API call)
        conv = sum(a["conv"] for a in hits.values())
        ga4 = sum((by_term.get(t) or {}).get("weighted", 0) for t in hits)
        if conv or ga4:
            out.append({"type": "keep_word", "text": w,
                        "why": f"búsquedas con «{w}» trajeron {conv:g} conversiones y {ga4:g} contactos en GA4: "
                               "no la niego"})
            continue
        if n >= MAX_KW_OPS["negative_word"]:
            break
        n += 1
        where: dict[str, float] = {}
        for a in hits.values():
            for c, v in a["where"].items():
                where[c] = where.get(c, 0) + v
        cost = sum(a["cost"] for a in hits.values())
        for camp in sorted(where, key=where.get, reverse=True):
            out.append({"type": "negative_word", "campaign_id": camp, "text": w,
                        "why": f"palabra negativa del contexto: {len(hits)} búsquedas con «{w}» gastaron "
                               f"{cost:.2f} en 30 días sin conversiones ni contactos"})
    # Suggestions: words repeated in ≥ 2 terms with spend and no results, never in a term with results
    good = {x for t, a in terms.items() if a["conv"] or (by_term.get(t) or {}).get("weighted")
            for x in t.split()}
    cand: dict[str, dict] = {}
    for t, a in terms.items():
        if a["conv"] or (by_term.get(t) or {}).get("weighted") or not a["cost"]:
            continue
        for x in set(t.split()):
            if len(x) < 3 or x in STOPWORDS or x in good or x.isdigit() or x in words:
                continue
            if any(_has(x, p) or _has(p, x) for p in protect):
                continue
            c = cand.setdefault(x, {"terms": 0, "cost": 0.0})
            c["terms"] += 1
            c["cost"] += a["cost"]
    floor = 0.5 * target if target else 0
    best = sorted(((x, c) for x, c in cand.items() if c["terms"] >= 2 and c["cost"] >= floor),
                  key=lambda xc: -xc[1]["cost"])[:MAX_SUGGEST]
    for x, c in best:
        out.append({"type": "suggest_word", "text": x,
                    "why": f"{c['terms']} búsquedas con «{x}» gastaron {c['cost']:.2f} en 30 días sin resultados. "
                           "Si no es tu público, agrégala a negative_words"})
    return out


def keyword_decisions(data: dict, target: float, context: dict | None = None,
                      contacts: dict | None = None) -> list[dict]:
    """`contacts` (from _ga4_contacts): weighted GA4 contacts by search term and by (campaign, keyword).
    A candidate negative or pause with contacts there is kept and reported as type 'keep'."""
    ctx = context or {}
    by_term = (contacts or {}).get("by_term") or {}
    by_kw = (contacts or {}).get("by_keyword") or {}

    def keep(text, extra, detail):
        return {"type": "keep", "text": text,
                "why": f"0 conversiones en Google Ads, pero {extra:g} contactos ponderados en GA4 ({detail}): "
                       "no lo toco"}
    protect, block = ctx.get("protect") or [], ctx.get("block") or []
    hit = lambda text, words: any(w and w in _norm(text) for w in words)  # noqa: E731
    existing = data.get("existing") or []
    have = {_norm(r.get("ad_group_criterion.keyword.text")) for r in existing}
    terms: dict[str, dict] = {}
    for r in data["terms"]:
        t = str(r.get("search_term_view.search_term") or "").strip().lower()
        if not t:
            continue
        a = terms.setdefault(t, {"cost": 0.0, "conv": 0.0, "status": r.get("search_term_view.status"),
                                 "where": {}})
        cost = (r.get("metrics.cost_micros") or 0) / 1e6
        a["cost"] += cost
        a["conv"] += float(r.get("metrics.conversions") or 0)
        key = (str(r.get("campaign.id")), str(r.get("ad_group.id")))
        a["where"][key] = a["where"].get(key, 0) + cost
    out, kept = [], []
    neg = [(t, a) for t, a in terms.items() if a["conv"] == 0 and a["cost"] >= 1.5 * target
           and a["status"] not in ("EXCLUDED", "ADDED_EXCLUDED") and len(t.split()) <= 10
           and not hit(t, protect)]
    n_neg = 0
    for t, a in sorted(neg, key=lambda x: -x[1]["cost"]):
        if n_neg >= MAX_KW_OPS["negative"]:
            break
        extra = by_term.get(_norm(t))
        if extra:
            kept.append(keep(t, round(extra["weighted"], 2), _detail(extra)))
            continue
        n_neg += 1
        camp = max(a["where"], key=a["where"].get)[0]
        out.append({"type": "negative", "campaign_id": camp, "text": t,
                    "why": f"gastó {a['cost']:.2f} en 30 días sin conversiones (≥ 1,5 × CPL objetivo)"})
    add = [(t, a) for t, a in terms.items() if a["conv"] >= 2 and a["status"] in ("NONE", None, "UNKNOWN")
           and len(t.split()) <= 10 and len(t) <= 80 and _norm(t) not in have and not hit(t, block)]
    for t, a in sorted(add, key=lambda x: -x[1]["conv"])[:MAX_KW_OPS["add"]]:
        camp, ag = max(a["where"], key=a["where"].get)
        out.append({"type": "add", "campaign_id": camp, "ad_group_id": ag, "text": t,
                    "why": f"{a['conv']:.0f} conversiones en 30 días y aún no es keyword"})
    enabled: dict[str, int] = {}
    for r in existing:
        if r.get("ad_group_criterion.status") == "ENABLED" and not r.get("ad_group_criterion.negative"):
            g = str(r.get("ad_group.id"))
            enabled[g] = enabled.get(g, 0) + 1
    kw: dict[tuple, dict] = {}
    for r in data["keywords"]:
        if r.get("ad_group_criterion.status") != "ENABLED":
            continue
        k = (str(r.get("ad_group.id")), str(r.get("ad_group_criterion.criterion_id")))
        a = kw.setdefault(k, {"cost": 0.0, "conv": 0.0, "text": r.get("ad_group_criterion.keyword.text"),
                              "match": r.get("ad_group_criterion.keyword.match_type"),
                              "campaign": str(r.get("campaign.id"))})
        a["cost"] += (r.get("metrics.cost_micros") or 0) / 1e6
        a["conv"] += float(r.get("metrics.conversions") or 0)
    n = 0
    for (ag, crit), a in sorted(kw.items(), key=lambda x: -x[1]["cost"]):
        if n >= MAX_KW_OPS["pause"]:
            break
        if a["conv"] == 0 and a["cost"] >= 2 * target and enabled.get(ag, 0) > 2 and not hit(a["text"], protect):
            extra = by_kw.get((a["campaign"], _norm(a["text"])))
            if extra:
                kept.append(keep(f"{a['text']} [{a['match']}]", round(extra["weighted"], 2), _detail(extra)))
                continue
            enabled[ag] -= 1
            n += 1
            out.append({"type": "pause", "ad_group_id": ag, "criterion_id": crit,
                        "text": f"{a['text']} [{a['match']}]",
                        "why": f"gastó {a['cost']:.2f} en 30 días sin conversiones (≥ 2 × CPL objetivo)"})
    return out + kept


def _detail(extra: dict) -> str:
    return ", ".join(f"{v:g} {k}" for k, v in sorted(extra["events"].items()) if v)


# ---------------------------------------------------------------- GA4 contacts ---------

GA4_ADS_DIMS = ["sessionGoogleAdsCampaignId", "sessionGoogleAdsKeyword", "sessionGoogleAdsQuery"]


def aggregate_contacts(rows: list[dict], weights: dict[str, float]) -> dict:
    """GA4 rows (dims GA4_ADS_DIMS + keyEvents:<event>) → weighted contacts by campaign, by
    (campaign, keyword) and by search term. Keys are normalised like the rest of Free Roam."""
    out = {"by_campaign": {}, "by_keyword": {}, "by_term": {}, "rows": len(rows), "linked_rows": 0}

    def add(bucket, key, counts, w):
        a = bucket.setdefault(key, {"weighted": 0.0, "events": {}})
        a["weighted"] += w
        for e, n in counts.items():
            a["events"][e] = a["events"].get(e, 0) + n

    for r in rows:
        counts = {e: float(r.get(f"keyEvents:{e}") or 0) for e in weights}
        w = sum(weights[e] * n for e, n in counts.items())
        cid = str(r.get("sessionGoogleAdsCampaignId") or "").strip()
        if cid.lower() in NOT_SET:
            continue
        out["linked_rows"] += 1
        if not w:
            continue
        add(out["by_campaign"], cid, counts, w)
        kw, q = _norm(r.get("sessionGoogleAdsKeyword") or ""), _norm(r.get("sessionGoogleAdsQuery") or "")
        if kw and kw not in NOT_SET:
            add(out["by_keyword"], (cid, kw), counts, w)
        if q and q not in NOT_SET:
            add(out["by_term"], q, counts, w)
    return out


def _ga4_contacts(reg, s, weights: dict[str, float], today: date) -> dict:
    """Last 30 full days, same window as the Google Ads keyword data."""
    from .dates import DateRange
    from .sources.ga4 import GA4Source
    base = reg.ga4(s)
    src = GA4Source(base.client, s.ga4_property_id, list(weights))
    dr = DateRange(today - timedelta(days=30), today - timedelta(days=1), "last_30d")
    return aggregate_contacts(src.raw_report(dr, GA4_ADS_DIMS), weights)


def line_contacts(campaigns: list[dict], contacts: dict, weights: dict[str, float]) -> dict:
    """30 days: Google Ads conversions + GA4 contact events of the line's campaigns."""
    spend = sum(c["spend30"] for c in campaigns)
    conv = sum(c["conv30"] for c in campaigns)
    events: dict[str, float] = {e: 0.0 for e in weights}
    weighted = 0.0
    for c in campaigns:
        a = contacts["by_campaign"].get(c["id"])
        if a:
            weighted += a["weighted"]
            for e, n in a["events"].items():
                events[e] = events.get(e, 0) + n
    raw_total = conv + sum(events.values())
    return {"spend": round(spend, 2), "ads_conversions": round(conv, 2),
            "ga4_events": {e: round(n, 2) for e, n in events.items()}, "weights": weights,
            "weighted_contacts": round(conv + weighted, 2),
            "cost_per_conversion": round(spend / conv, 2) if conv else None,
            "cost_per_weighted_contact": round(spend / (conv + weighted), 2) if conv + weighted else None,
            "cost_per_raw_contact_floor": round(spend / raw_total, 2) if raw_total else None}


# ---------------------------------------------------------------- engine ---------------

def _since_launch_cpl(reg, client: str, ids: list[str], today: date) -> float | None:
    store = reg.store
    if not ids or not store.exists:  # property, not a method
        return None
    with store.connect() as con:
        ph = ", ".join("?" * len(ids))
        row = con.execute(
            f"""WITH d AS (SELECT date, SUM(spend) s, SUM(results) r FROM fact_daily
                 WHERE client = ? AND platform = 'google_ads' AND level = 'campaign'
                   AND campaign_id IN ({ph}) AND date < ? GROUP BY date)
                SELECT SUM(s), SUM(r) FROM d WHERE date >= (SELECT MIN(date) FROM d WHERE s > 0)""",
            [client, *ids, today]).fetchone()
    spend, res = (row or (None, None))
    return round(spend / res, 2) if spend and res else None


def _paused_by_us(log, client: str, campaign_id: str) -> bool:
    last = None
    for r in log.rows():
        if (r["client"] == client and r["entity_id"] == campaign_id and r["status"] == "executed"
                and r["action"] in ("freeroam_campaign_paused", "freeroam_campaign_enabled")):
            last = r["action"]
    return last == "freeroam_campaign_paused"


def _portal_plan(reg, client: str, month: str):
    """The portal's plan for the month, or (None, None) when this Vacho does not publish."""
    from .publish import publish_configured
    if not publish_configured(reg):
        return None, None
    try:
        return portal_plan.current(reg, client, month)
    except Exception as exc:  # noqa: BLE001  the portal must never stop Free Roam; its own lines still cap
        return None, f"No pude leer el plan del portal ({type(exc).__name__})."


PLATFORM_NAMES = {"google_ads": "Google Ads", "meta": "Meta"}


def run(reg, client: str | None = None, execute: bool = False, today: date | None = None,
        platforms: list[str] | None = None) -> dict:
    s = reg.settings(client)
    if not s.free_roam:
        raise ConfigError(f"Free Roam is off for '{s.client}'.", platform="Free Roam",
                          hint=f"Add FREE_ROAM_ENABLED=true to clients/{s.client}.env (EXPERIMENTAL).")
    today = today or datetime.now(ZoneInfo(s.timezone)).date()
    month = today.strftime("%Y-%m")
    root = reg.configs.root
    bad = [p for p in platforms or [] if p not in PLATFORM_NAMES]
    if bad:
        raise InputError(f"Unknown platform {bad}; use {sorted(PLATFORM_NAMES)}.", platform="Free Roam")
    report = {"banner": BANNER, "client": s.client, "date": today.isoformat(), "month": month,
              "title": "Free Roam · " + " + ".join(PLATFORM_NAMES[p] for p in (platforms or PLATFORM_NAMES)),
              "mode": "execute" if execute else "dry_run", "lines": [], "actions": [], "questions": [],
              "skipped": []}
    plan = load_plan(root, s.client, month)
    portal, pnote = _portal_plan(reg, s.client, month)
    if pnote:
        report["skipped"].append(pnote)
    if portal:
        report["portal_plan"] = {"total": portal.get("total"), "platforms": portal["platforms"],
                                 "source": portal["source"], "fetched_at": portal.get("fetched_at")}
    if not plan:
        extra = ""
        if portal and portal["platforms"].get("google_ads"):
            extra = (f" El portal ya tiene {portal['platforms']['google_ads']:.2f} para Google Ads este mes: "
                     "falta decirme qué campañas o tipo y el CPL objetivo.")
        report["questions"].append(f"No hay plan de medios para {month}. Pásamelo (plataforma, tipo de "
                                   "campaña, tope mensual y CPL objetivo) y lo guardo con set_media_plan." + extra)
        return _save(root, report)
    if portal:
        if portal.get("currency") and plan.get("currency") and portal["currency"] != plan["currency"]:
            report["questions"].append(f"El plan del portal está en {portal['currency']} y el de Free Roam en "
                                       f"{plan['currency']}: no lo uso como tope hasta aclararlo.")
        else:
            lines = plan["lines"]
            for platform in sorted({ln["platform"] for ln in lines}):
                lines, msg = portal_plan.apply_cap(lines, portal, platform)
                if msg:
                    report["skipped" if "manda la cifra" in msg or "solo tiene total" in msg
                           else "questions"].append(msg)
            plan = {**plan, "lines": lines}
    if platforms:
        kept = [ln for ln in plan["lines"] if ln["platform"] in platforms]
        if not kept:
            report["questions"].append(f"El plan de {month} no tiene líneas de "
                                       + " ni de ".join(PLATFORM_NAMES[p] for p in platforms) + ".")
        plan = {**plan, "lines": kept}
    report["context"] = plan.get("context") or {}
    try:
        from .health import check as health_check
        report["health"] = health_check(reg, s.client, today=today, save=False)["alerts"]
    except Exception:  # noqa: BLE001  health is advisory; Free Roam must still run
        report["health"] = []
    missed = missed_days(root, s.client, today) if execute else []
    if missed:
        days = ", ".join(str(d.day) for d in missed)
        report["missed_days"] = [d.isoformat() for d in missed]
        report["health"].insert(0, {
            "severity": "alta", "platform": "free_roam", "type": "free_roam_missed",
            "message": f"Free Roam no corrió el {days} de este mes (la PC estaba apagada o suspendida a la hora "
                       "programada): esos días no se ajustó el presupuesto. Desde 0.47.2 la tarea corre también "
                       "al iniciar sesión (lo activa `vacho update` o `vacho schedule install`)."})
    gads_lines = [ln for ln in plan["lines"] if ln["platform"] == "google_ads"]
    for ln in plan["lines"]:
        if ln["platform"] == "meta":
            report["skipped"].append(f"{ln['name']}: Meta Free Roam aún no corre (falta el token de "
                                     "escritura de Meta y su motor). El plan queda guardado.")
    if gads_lines:
        _run_gads(reg, s, plan, gads_lines, today, execute, report)
    return _save(root, report)


def _run_gads(reg, s, plan, lines, today, execute, report) -> None:
    src = reg.google_ads(s)
    writer = reg.free_roam_writer(s)
    snap = _gads_snapshot(src)
    if plan.get("currency") and snap["currency"] and plan["currency"] != snap["currency"]:
        report["questions"].append(f"El plan está en {plan['currency']} y la cuenta en {snap['currency']}. "
                                   "No muevo nada de Google Ads hasta aclararlo.")
        return
    camps = snap["campaigns"]
    matched, seen, dup = [], {}, set()
    for ln in lines:
        ids = ln["campaign_ids"] or [c["id"] for c in camps.values() if c["channel"] == ln["channel"]]
        mine = [camps[i] for i in ids if i in camps]
        for c in mine:
            if c["id"] in seen:
                dup.add(c["id"])
                report["questions"].append(f"La campaña {c['name']} cae en dos líneas del plan "
                                           f"({seen[c['id']]} y {ln['name']}). La dejo quieta.")
            seen.setdefault(c["id"], ln["name"])
        matched.append((ln, mine))
    tracking_ok = sum(c["conv7"] for c in camps.values()) > 0 or sum(c["spend7"] for c in camps.values()) == 0
    if not tracking_ok:
        report["questions"].append("0 conversiones en 7 días con gasto: ¿se rompió el tracking? No subo "
                                   "presupuestos hasta que vuelvan.")
    health_stop = [a for a in report.get("health", []) if a["severity"] == "alta"
                   and a["platform"] in ("google_ads", "ga4")]
    if health_stop and tracking_ok:
        tracking_ok = False
        report["questions"].append("Hay alertas de salud altas (ver arriba): no subo presupuestos hasta revisarlas.")
    weights = (plan.get("context") or {}).get("contact_events") or {}
    contacts = None
    if weights:
        try:
            contacts = _ga4_contacts(reg, s, weights, today)
            if contacts["rows"] and not contacts["linked_rows"]:
                report["skipped"].append("GA4 no trae campañas de Google Ads (¿está vinculada la propiedad con "
                                         "Google Ads?). Las decisiones usan solo conversiones de Ads.")
                contacts = None
        except VachoError as exc:
            report["skipped"].append(f"Contactos de GA4 no disponibles ({str(exc)[:160]}). Las decisiones usan "
                                     "solo conversiones de Ads.")
        except Exception as exc:  # noqa: BLE001  GA4 must never stop the budget work
            report["skipped"].append(f"Contactos de GA4 no disponibles ({str(exc)[:160]}).")
    reason = lambda why: f"free roam: {why}"[:300]  # noqa: E731

    def act(kind, detail, fn):
        try:
            res = fn()
            ok = res.get("ok", True) is not False
            report["actions"].append({"type": kind, **detail, "ok": ok,
                                      "google_says": res.get("google_says"), "note": res.get("note")})
        except Exception as exc:  # noqa: BLE001  one refused change must not stop the rest
            report["actions"].append({"type": kind, **detail, "ok": False, "google_says": str(exc)[:300]})

    for ln, mine in matched:
        mine = [c for c in mine if c["id"] not in dup]
        live = [c for c in mine if c["status"] == "ENABLED"]
        mtd = sum(c["mtd"] for c in mine)
        target = ln["target_cpl"]
        if target == "since_launch":
            target = _since_launch_cpl(reg, s.client, [c["id"] for c in mine], today)
            if target is None:
                report["questions"].append(f"{ln['name']}: no pude calcular el CPL desde el lanzamiento "
                                           "(¿falta `vacho sync`?). Solo aplico el tope del plan.")
        cap = pacing_cap(ln["budget"], mtd, today)
        proj = projection(mtd, sum(c["spend7"] for c in mine), today)
        pace = "bajo el plan" if proj < ln["budget"] * 0.95 else "sobre el plan" if proj > ln["budget"] else "en ritmo"
        info = {"line": ln["name"], "plan_budget": ln["budget"], "plan_budget_local": ln.get("budget_local"),
                "mtd_spend": round(mtd, 2),
                "left": round(ln["budget"] - mtd, 2), "days_left": days_left(today),
                "daily_cap_today": round(cap, 2), "target_cpl": target,
                "projected_month": proj, "pacing": pace, "explore": [], "mode": ln.get("mode", "deliver"),
                "mode_note": EFFICIENCY_NOTE if ln.get("mode") == "efficiency" else
                "Modo gastar el plan: sube hacia el ritmo del plan aunque el CPL no sea el mejor.",
                "campaigns": [{k: (round(v, 4) if isinstance(v, float) else v) for k, v in c.items()
                               if k != "budget_resource"} for c in mine]}
        if contacts is not None:
            info["contacts_30d"] = line_contacts(mine, contacts, weights)
        report["lines"].append(info)
        if not mine:
            report["questions"].append(f"{ln['name']}: no encontré campañas para esta línea.")
            continue
        exhausted = ln["budget"] - mtd <= ln["budget"] * 0.01
        if exhausted:
            for c in live:
                act("pause_campaign", {"campaign": c["name"], "why": "plan del mes agotado"},
                    lambda c=c: writer.set_campaign_status(c["id"], "PAUSED", dry_run=not execute,
                                                           reason=reason("plan del mes agotado")))
            continue
        for c in mine:
            if c["status"] == "PAUSED" and _paused_by_us(writer.log, s.client, c["id"]):
                act("enable_campaign", {"campaign": c["name"], "why": "hay plan nuevo y la pausó Free Roam"},
                    lambda c=c: writer.set_campaign_status(c["id"], "ENABLED", dry_run=not execute,
                                                           reason=reason("plan nuevo: reactivar")))
                live.append(c)
        shared = [c for c in live if c["shared"]]
        for c in shared:
            report["questions"].append(f"{c['name']} usa un presupuesto compartido: no lo muevo solo.")
        movable = [c for c in live if not c["shared"] and c["budget_resource"]]
        if pace == "bajo el plan" and ln.get("mode") == "efficiency":
            info["explore"] = explore(live)
            report["questions"].append(
                f"{ln['name']} (modo eficiencia): a este ritmo se gastan {proj:.2f} de {ln['budget']:.2f}. "
                "¿Corremos la auditoría para ver cómo aprovechar el saldo, o pasamos la línea a 'gastar el plan'?")
        since = (today - timedelta(days=7)).isoformat()
        changed = [d for c in live if (d := writer.log.last_change(s.client, c["id"], "campaign_budget", since))]
        if changed and pace == "bajo el plan":
            info["projection_note"] = (f"El presupuesto cambió el {max(changed)}: la proyección usa el ritmo de 7 "
                                       "días con el presupuesto anterior. Faltan días con el nuevo para juzgar.")
        # With a budget change in the last 7 days it is too early to say budget is not the limit.
        if pace == "bajo el plan" and not changed and ln.get("mode") != "efficiency":
            limited = any((c.get("lost_budget") or 0) >= 0.10 for c in live)
            spend_vs_budget = sum(c["spend7"] for c in live) / 7 / (sum(c["budget"] for c in live) or 1)
            if not limited and spend_vs_budget < 0.85:
                info["explore"] = explore(live)
                report["questions"].append(
                    f"{ln['name']}: a este ritmo se gastan {proj:.2f} de {ln['budget']:.2f} y el presupuesto "
                    "no es el límite (la campaña no llega a gastar lo que tiene). Subir presupuesto no basta: "
                    "mira 'Explorar' en el reporte.")
        caps = split_cap(cap - sum(c["budget"] for c in shared), movable)
        for c in movable:
            sod = writer.log.start_of_day_value(s.client, c["id"], "campaign_budget")
            new, why = budget_decision(c, target, caps[c["id"]], float(sod) if sod else None, tracking_ok,
                                       ln.get("mode", "deliver"))
            if abs(new - c["budget"]) < max(0.01 * c["budget"], 1.0) and new <= caps[c["id"]]:
                report["actions"].append({"type": "budget", "campaign": c["name"], "before": c["budget"],
                                          "after": c["budget"], "why": why, "ok": True, "note": "sin cambio"})
                continue
            if new < 1:
                act("pause_campaign", {"campaign": c["name"], "why": "el plan no deja presupuesto para hoy"},
                    lambda c=c: writer.set_campaign_status(c["id"], "PAUSED", dry_run=not execute,
                                                           reason=reason("sin saldo del plan hoy")))
                continue
            act("budget", {"campaign": c["name"], "before": round(c["budget"], 2), "after": new, "why": why},
                lambda c=c, new=new, why=why: writer.set_campaign_budget(
                    c["id"], c["budget_resource"], new, dry_run=not execute, reason=reason(why),
                    before=c["budget"]))
        if ln["channel"] == "SEARCH" and target and movable:
            ids = [c["id"] for c in movable]
            try:
                kdata = _keyword_data(src, ids)
                kd = keyword_decisions(kdata, target, plan.get("context"), contacts)
                kd += word_decisions(kdata, target, plan.get("context"), contacts)
            except Exception as exc:  # noqa: BLE001
                report["skipped"].append(f"{ln['name']}: keywords no disponibles ({str(exc)[:120]}).")
                kd = []
            for k in kd:
                if k["type"] == "keep":
                    report["actions"].append({"type": "kept_by_ga4", "keyword": k["text"], "why": k["why"],
                                              "ok": True, "note": "sin cambio"})
                elif k["type"] == "keep_word":
                    report["actions"].append({"type": "kept_word", "keyword": k["text"], "why": k["why"],
                                              "ok": True, "note": "sin cambio"})
                elif k["type"] == "suggest_word":
                    report.setdefault("suggested_negatives", []).append({"word": k["text"], "why": k["why"]})
                elif k["type"] == "negative_word":
                    act("negative_word", {"keyword": k["text"], "why": k["why"]},
                        lambda k=k: writer.add_campaign_negatives(
                            k["campaign_id"], [k["text"]], "PHRASE", dry_run=not execute, confirm=True,
                            reason=reason(k["why"])))
                elif k["type"] == "negative":
                    act("negative", {"keyword": k["text"], "why": k["why"]},
                        lambda k=k: writer.add_campaign_negatives(
                            k["campaign_id"], [k["text"]], "EXACT", dry_run=not execute, confirm=True,
                            reason=reason(k["why"])))
                elif k["type"] == "add":
                    act("add_keyword", {"keyword": k["text"], "why": k["why"]},
                        lambda k=k: writer.add_keywords(
                            k["ad_group_id"], [k["text"]], "EXACT", dry_run=not execute, confirm=True,
                            reason=reason(k["why"])))
                else:
                    act("pause_keyword", {"keyword": k["text"], "why": k["why"]},
                        lambda k=k: writer.set_keyword_status(
                            k["ad_group_id"], k["criterion_id"], "PAUSED", dry_run=not execute, confirm=True,
                            reason=reason(k["why"])))


# ---------------------------------------------------------------- report ---------------

def report_dir(root: Path, client: str) -> Path:
    return Path(root) / "reports" / "freeroam" / client


def executed_dates(root: Path, client: str) -> list[date]:
    """Days Free Roam ran with real changes (execute), from its saved reports."""
    out = []
    for p in report_dir(root, client).glob("*_execute.json"):
        try:
            out.append(date.fromisoformat(p.name.split("_")[0]))
        except ValueError:
            continue
    return sorted(out)


def missed_days(root: Path, client: str, today: date) -> list[date]:
    """Days of this month between the last real run and today when Free Roam did not run (PC off or asleep at the
    scheduled time). Nothing before the first run of the month counts."""
    before = [d for d in executed_dates(root, client) if d < today and (d.year, d.month) == (today.year, today.month)]
    if not before:
        return []
    return [before[-1] + timedelta(days=i) for i in range(1, (today - before[-1]).days)]


def _save(root: Path, report: dict) -> dict:
    d = report_dir(root, report["client"])
    d.mkdir(parents=True, exist_ok=True)
    stem = f"{report['date']}_{report['mode']}"
    (d / f"{stem}.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str),
                                    encoding="utf-8")
    # utf-8-sig: Windows PowerShell 5.1 (Get-Content) and Notepad read accents right only with the BOM
    (d / f"{stem}.md").write_text(to_markdown(report), encoding="utf-8-sig")
    report["saved_to"] = str(d / f"{stem}.md")
    return report


def to_markdown(r: dict) -> str:
    out = [f"# {r['banner']}", "", f"{r.get('title') or 'Free Roam'} · cliente: {r['client']} · {r['date']} · "
           f"modo: {r['mode']}", ""]
    if r.get("context", {}).get("protect") or r.get("context", {}).get("block") or \
            r.get("context", {}).get("negative_words"):
        out += [f"Contexto: protegidos {', '.join(r['context'].get('protect') or []) or '-'} · bloqueados "
                f"{', '.join(r['context'].get('block') or []) or '-'} · palabras negativas "
                f"{', '.join(r['context'].get('negative_words') or []) or '-'}", ""]
    if r.get("portal_plan"):
        pp = r["portal_plan"]
        parts = [f"{k} {v:.2f}" for k, v in sorted(pp["platforms"].items())]
        if pp.get("total") is not None:
            parts.insert(0, f"total {pp['total']:.2f}")
        out += [f"Plan del portal ({pp['source']}, {pp.get('fetched_at') or '-'}): {' · '.join(parts) or '-'}. "
                "Es tope: manda la cifra más baja entre el portal y las líneas de Free Roam.", ""]
    if r.get("health"):
        out += ["## Alertas de salud", ""] + [f"- [{a['severity']}] {a['message']}" for a in r["health"]] + [""]
    for ln in r["lines"]:
        out.append(f"## {ln['line']}")
        if ln.get("plan_budget_local"):
            out.append(f"Ajustada al plan del portal (la línea decía {ln['plan_budget_local']:.2f}).")
        out.append(f"Plan {ln['plan_budget']:.2f} · gastado en el mes {ln['mtd_spend']:.2f} · queda "
                   f"{ln['left']:.2f} en {ln['days_left']} días · tope diario hoy {ln['daily_cap_today']:.2f} · "
                   f"CPL objetivo {ln['target_cpl'] if ln['target_cpl'] is not None else 'sin definir'}")
        if ln.get("mode_note"):
            out.append(ln["mode_note"])
        if ln.get("projected_month") is not None:
            out.append(f"Proyección del mes al ritmo de los últimos 7 días: {ln['projected_month']:.2f} de "
                       f"{ln['plan_budget']:.2f} ({ln['pacing']})")
        if ln.get("projection_note"):
            out.append(ln["projection_note"])
        cc = ln.get("contacts_30d")
        if cc:
            ev = ", ".join(f"{n:g} {e} (peso {cc['weights'].get(e, 0):g})" for e, n in cc["ga4_events"].items())
            out.append(f"Contactos 30 días: {cc['ads_conversions']:g} conversiones de Ads + {ev} de GA4 → "
                       f"{cc['weighted_contacts']:g} ponderados. Costo por conversión "
                       f"{cc['cost_per_conversion'] or '-'} · por contacto ponderado "
                       f"{cc['cost_per_weighted_contact'] or '-'} · piso (todo clic = contacto) "
                       f"{cc['cost_per_raw_contact_floor'] or '-'}")
        if ln.get("explore"):
            out += ["", "Explorar para gastar el plan:"] + [f"- {x}" for x in ln["explore"]]
        out.append("")
    if r["actions"]:
        out += ["## Cambios", "", "| Tipo | Qué | Antes → después | Por qué | Resultado |", "|---|---|---|---|---|"]
        for a in r["actions"]:
            what = a.get("campaign") or a.get("keyword") or ""
            ba = f"{a['before']} → {a['after']}" if "before" in a else ""
            res = "ok" if a.get("ok") else f"rechazado: {a.get('google_says') or ''}"
            if a.get("note") == "sin cambio":
                res = "sin cambio"
            cell = lambda v: str(v).replace("|", "\\|").replace("\n", " ")  # noqa: E731  names like "TM | Search"
            out.append(f"| {cell(a['type'])} | {cell(what)} | {cell(ba)} | {cell(a.get('why', ''))} | {cell(res)} |")
        out.append("")
    if r.get("suggested_negatives"):
        out += ["## Palabras negativas sugeridas (no aplicadas)", ""] + [
            f"- **{x['word']}**: {x['why']}" for x in r["suggested_negatives"]] + [""]
    for title, key in (("Dudas para ti", "questions"), ("No corrió", "skipped")):
        if r[key]:
            out += [f"## {title}", ""] + [f"- {q}" for q in r[key]] + [""]
    return "\n".join(out)


def latest_report(root: Path, client: str) -> dict | None:
    d = report_dir(root, client)
    files = sorted(d.glob("*.json")) if d.exists() else []
    return json.loads(files[-1].read_text(encoding="utf-8")) if files else None


def enabled_clients(reg) -> list[str]:
    out = []
    for c in reg.configs.list_clients():
        try:
            if reg.settings(c).free_roam:
                out.append(c)
        except Exception:  # noqa: BLE001
            continue
    return out


__all__ = ["run", "save_plan", "load_plan", "latest_report", "enabled_clients", "pacing_cap",
           "budget_decision", "keyword_decisions", "BANNER"]
