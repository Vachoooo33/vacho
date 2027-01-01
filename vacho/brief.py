"""Implementation brief for the monthly Meta launch (0.24, phase 1).

Before launching, Vacho asks what a planner would ask, but prefilled from what it already knows:
the ad set it would copy (budget, ABO/CBO, objective, optimization), the media plan sent to the
portal, the month's Meta spend so far, the identities connected to the ad account and the tracker
rows. The user answers only what changes; the brief is saved per month and the launch uses it:
which ad set to copy (or use), its name, the copy's daily budget, dates and identity per row.

Contrast with the plan: projected month spend = spent so far + days left x (new daily budget
+ the previous ad set's budget if it keeps running). Saving a brief that passes the Meta plan by
more than 5% needs an explicit reason (the analyst's rule: never overspend without deciding it).

Phase 2 (not here): create a brand-new campaign from scratch (objective, ABO/CBO, targeting).
"""
from __future__ import annotations

import calendar
import json
import re
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .errors import GuardrailError, InputError, VachoError

OVER_PLAN = 1.05
OFFSET_1 = {"CLP", "COP", "CRC", "HUF", "ISK", "IDR", "JPY", "KRW", "PYG", "TWD", "VND"}
ADSET_FIELDS = ("id,name,account_id,campaign_id,effective_status,daily_budget,lifetime_budget,"
                "optimization_goal,destination_type,start_time,end_time,"
                "campaign{id,name,objective,daily_budget,lifetime_budget}")


def brief_path(root: Path, client: str, month: str) -> Path:
    return Path(root) / "launch" / client / f"{month}.brief.json"


def load(root: Path, client: str, month: str) -> dict | None:
    p = brief_path(root, client, month)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def _month_days(month: str, today: date) -> tuple[date, date, int]:
    y, m = int(month[:4]), int(month[5:7])
    first, last = date(y, m, 1), date(y, m, calendar.monthrange(y, m)[1])
    if today > last:
        raise InputError(f"{month} already ended.", platform="Meta")
    start = max(first, today)
    return start, last, (last - start).days + 1


def _money(minor, currency: str) -> float | None:
    if minor in (None, "", "0", 0):
        return None
    return round(float(minor) / (1 if currency in OFFSET_1 else 100), 2)


def to_minor(amount: float, currency: str) -> int:
    return int(round(float(amount))) if currency in OFFSET_1 else int(round(float(amount) * 100))


def _adset_info(meta, adset: dict, currency: str) -> dict:
    a = meta.get(adset["id"], {"fields": ADSET_FIELDS}) or {}
    camp = a.get("campaign") or {}
    cbo = bool(camp.get("daily_budget") or camp.get("lifetime_budget"))
    return {"id": adset["id"], "name": a.get("name") or adset.get("name"),
            "status": a.get("effective_status") or adset.get("effective_status"),
            "daily_budget": _money(a.get("daily_budget"), currency),
            "lifetime_budget": _money(a.get("lifetime_budget"), currency),
            "optimization_goal": a.get("optimization_goal"), "destination_type": a.get("destination_type"),
            "campaign": {"id": camp.get("id") or a.get("campaign_id"), "name": camp.get("name"),
                         "objective": camp.get("objective"),
                         "budget": "CBO" if cbo else "ABO",
                         "daily_budget": _money(camp.get("daily_budget"), currency)}}


def _spent(meta, account: str, month: str, today: date) -> float | None:
    y, m = int(month[:4]), int(month[5:7])
    first = date(y, m, 1)
    if today < first:
        return 0.0
    until = min(today, date(y, m, calendar.monthrange(y, m)[1]))
    try:
        r = meta.get(f"{account}/insights", {"fields": "spend", "level": "account",
                                             "time_range": json.dumps({"since": first.isoformat(),
                                                                       "until": until.isoformat()})})
    except VachoError:
        return None
    rows = (r or {}).get("data") or []
    return round(sum(float(x.get("spend") or 0) for x in rows), 2)


def _run_rate(meta, account: str, today: date) -> float | None:
    """What the account spends per day now: the last 7 full days. Everything already running keeps
    spending this unless someone pauses it, so it belongs in the projection, not just the copied ad set."""
    from datetime import timedelta
    until, since = today - timedelta(days=1), today - timedelta(days=7)
    try:
        r = meta.get(f"{account}/insights", {"fields": "spend", "level": "account",
                                             "time_range": json.dumps({"since": since.isoformat(),
                                                                       "until": until.isoformat()})})
    except VachoError:
        return None
    rows = (r or {}).get("data") or []
    return round(sum(float(x.get("spend") or 0) for x in rows) / 7, 2)


def _committed(meta, s, currency: str) -> float | None:
    """Daily budgets of what is ON right now: active ABO ad sets + active CBO campaigns (each once).
    Unlike the last 7 days' spend, this sees a pause made today. Lifetime budgets are left out, and so are ad
    sets whose end date passed (0.61): Meta keeps calling them ACTIVE but they spend nothing."""
    from .dates import ended
    try:
        sets = meta.read.get_all(f"{s.meta_account}/adsets", {
            "fields": "id,effective_status,daily_budget,account_id,end_time,"
                      "campaign{id,effective_status,daily_budget}", "limit": 500})
    except VachoError:
        return None
    acc, total, cbo = s.meta_account.removeprefix("act_"), 0.0, {}
    for a in sets:
        if str(a.get("account_id", acc)) != acc or a.get("effective_status") != "ACTIVE" or ended(a.get("end_time")):
            continue
        camp = a.get("campaign") or {}
        if _money(camp.get("daily_budget"), currency):  # Meta may send "0" for "none"
            if camp.get("effective_status", "ACTIVE") == "ACTIVE":
                cbo[camp.get("id")] = _money(camp["daily_budget"], currency) or 0.0
        else:
            total += _money(a.get("daily_budget"), currency) or 0.0
    return round(total + sum(cbo.values()), 2)


def _running(meta, s, currency: str, today: date) -> tuple[float | None, float | None]:
    """→ (daily budget on now, or spend rate if budgets can't be read; last 7 days' spend per day)."""
    spent7 = _run_rate(meta, s.meta_account, today)
    on = _committed(meta, s, currency)
    return (on if on is not None else spent7), spent7


def _identities(meta, s) -> list[dict]:
    out = []
    try:
        for r in meta.read.get_all(f"{s.meta_account}/instagram_accounts", {"fields": "id,username",
                                                                             "limit": 50}):
            out.append({"id": str(r.get("id")), "username": r.get("username")})
    except VachoError:
        pass
    if s.meta_ig_user_id and not any(o["id"] == str(s.meta_ig_user_id) for o in out):
        out.insert(0, {"id": str(s.meta_ig_user_id), "username": None})
    return out


def _plan_meta(reg, client: str, month: str) -> tuple[float | None, str | None]:
    from . import portal_plan
    from .month import local_plan
    try:
        plan, note = portal_plan.current(reg, client, month)
    except VachoError as exc:
        plan, note = None, str(exc)[:160]
    if not plan:  # 0.61: no portal, or nothing there for this month: the plan saved on this PC
        plan = local_plan(reg.configs.root, client, month)
    if not plan:
        return None, note or "No hay plan de medios del mes en el portal."
    meta = (plan.get("platforms") or {}).get("meta")
    return (float(meta) if meta is not None else None), (None if meta is not None else
                                                         "El plan del mes no tiene monto para Meta.")


def contrast(spent: float | None, days: int, new_daily: float | None, running: float | None,
             paused_daily: float, plan: float | None) -> dict:
    """Month close = spent + days x (what already runs, less what gets paused, + the new ad set)."""
    if spent is None or new_daily is None:
        return {"projection": None, "plan": plan, "pct": None}
    base = max(0.0, (running or 0.0) - (paused_daily or 0.0))
    proj = round(spent + days * (base + new_daily), 2)
    return {"projection": proj, "plan": plan, "pct": round(proj / plan * 100) if plan else None,
            "running_daily": running, "paused_daily": paused_daily or 0.0,
            "fit_daily": round(max(0.0, (plan - spent) / days - base), 2) if plan else None}


def draft(reg, client: str | None, month: str, google=None, meta=None, tab: str | None = None,
          today: date | None = None, source_adset_id: str | None = None) -> dict:
    """Prefilled brief: what Vacho knows, what it suggests, and the few questions left."""
    from . import launch as la
    s = reg.settings(client)
    s.require_meta_launch()
    today = today or datetime.now(ZoneInfo(s.timezone)).date()
    start, end, days = _month_days(month, today)
    meta = meta or la.LaunchClient(s.meta_write_access_token, s.meta_app_secret, s.meta_api_version,
                                   s.meta_account)
    currency = ((meta.get(s.meta_account, {"fields": "currency"}) or {}).get("currency") or "USD").upper()
    rep = la.run(reg, s.client, month, google=google, meta=meta, tab=tab, source_adset_id=source_adset_id)
    adset = rep.get("adset") or {}
    src = adset.get("copy_from") or adset.get("existing")
    if not src:
        # Not found by name: prefill with the newest active ad set, clearly marked as a guess
        guess = next((c for c in rep.get("adset_candidates") or [] if c.get("effective_status") == "ACTIVE"), None)
        if guess:
            src, adset = guess, {**adset, "chosen_by": "guess: el conjunto activo más nuevo"}
    info = _adset_info(meta, src, currency) if src else None
    spent = _spent(meta, s.meta_account, month, today)
    plan, plan_note = _plan_meta(reg, s.client, month)
    src_daily = info and (info["daily_budget"] or (info["campaign"]["daily_budget"]
                                                    if info["campaign"]["budget"] == "CBO" else None))
    running, spent7 = _running(meta, s, currency, today)
    prev_active = bool(info and info["status"] == "ACTIVE")
    room = (plan - spent) / days if plan is not None and spent is not None else None
    fit_keep = round(max(0.0, room - (running or 0)), 2) if room is not None else None
    fit_pause = round(max(0.0, room - max(0.0, (running or 0) - ((src_daily or 0) if prev_active else 0))), 2) \
        if room is not None else None
    fit = fit_keep
    suggested = fit_keep if fit_keep is not None else src_daily
    numbers = rep.get("wa_numbers") or []
    questions, warnings = [], []
    if adset.get("chosen_by", "").startswith("guess"):
        questions.append(f"No encontré el conjunto del mes pasado por su nombre; el activo más nuevo es "
                         f"«{info['name']}». ¿Copio ese? ¿Con qué nombre (mes, Wave, trimestre)?")
    if not src:
        questions.append("¿Qué conjunto copio o uso? (adset_candidates). ¿O es una campaña nueva? Desde la "
                         "propuesta del mes la arma launch_meta_structure (en pausa); si no hay propuesta, se arma "
                         "en Ads Manager y Vacho sube ahí los anuncios.")
    elif not adset.get("chosen_by", "").startswith("guess"):
        questions.append(f"¿Copio «{info['name']}» ({info['campaign']['budget']}, "
                         f"{info['campaign']['objective'] or 'objetivo ?'}, optimiza {info['optimization_goal']})"
                         f" o los anuncios van a otro conjunto / campaña?")
    if info and info["campaign"]["budget"] == "CBO":
        warnings.append("La campaña es CBO: el presupuesto es de la campaña, no del conjunto. Vacho no lo "
                        "cambia; ajústalo en Ads Manager si hace falta.")
    else:
        questions.append(f"¿Presupuesto diario del conjunto nuevo? Sugerido {currency} {suggested}"
                         + (f": lo que está prendido suma {currency} {running}/día y el plan deja {currency} "
                            f"{round(room, 2)}/día por {days} días" if room is not None and running is not None
                            else "")
                         + (f" (si pausas el anterior, caben {currency} {fit_pause})"
                            if prev_active and fit_pause is not None and fit_pause != fit_keep else ""))
        if fit_keep == 0 and room is not None:
            warnings.append(f"Lo que está prendido ({currency} {running}/día en presupuestos) agota el plan de Meta: cualquier "
                            "conjunto nuevo lo pasa salvo que se pause o baje algo.")
    if info and info["status"] == "ACTIVE":
        questions.append(f"«{info['name']}» sigue activo con {currency} {src_daily}/día: al prender el mes "
                         "nuevo, ¿lo pausas o conviven?")
    if len(numbers) > 1:
        warnings.append(f"El tracker tiene más de un número de conversión este mes: {', '.join(numbers)}.")
    ids = _identities(meta, s)
    if len(ids) > 1:
        questions.append("¿Todas las piezas salen con la cuenta de Instagram por defecto o alguna con otra "
                         f"({', '.join('@' + (i['username'] or i['id']) for i in ids)})?")
    if plan is None:
        warnings.append(plan_note or "Sin plan de Meta para comparar.")
    if spent is None or running is None:
        warnings.append("No pude leer el gasto de Meta: la proyección contra el plan no es confiable.")
    proj = contrast(spent, days, src_daily, running, 0.0, plan)
    if proj["pct"] and proj["pct"] > OVER_PLAN * 100:
        warnings.append(f"Si copias con el mismo presupuesto y todo lo demás sigue corriendo, el mes cierra en "
                        f"{currency} {proj['projection']} ({proj['pct']}% del plan).")
    return {"client": s.client, "month": month, "currency": currency, "today": today.isoformat(),
            "days_left": days,
            "structure": {"adset": info, "found_by": adset.get("chosen_by"),
                          "proposed_name": adset.get("new_name"), "existing_for_month": bool(adset.get("existing")),
                          "candidates": rep.get("adset_candidates")},
            "budget": {"plan_meta": plan, "spent_mtd": spent, "running_daily": running, "spent_daily_7d": spent7, "fit_daily": fit,
                       "fit_daily_if_previous_paused": fit_pause, "source_daily": src_daily,
                       "suggested_daily": suggested, "if_same_budget": proj},
            "identity": {"page_id": s.meta_page_id, "default_ig": s.meta_ig_user_id, "options": ids},
            "conversion": {"cta": s.meta_launch_cta, "numbers_in_tracker": numbers},
            "dates": {"start": start.isoformat(), "end": end.isoformat()},
            "ads": {"ready": sum(1 for r in rep["rows"] if r["ready"]), "rows": len(rep["rows"])},
            "questions": questions, "warnings": warnings + rep.get("questions", []),
            "saved": load(reg.configs.root, s.client, month)}


def save(reg, client: str | None, month: str, answers: dict, meta=None, today: date | None = None) -> dict:
    """Validate the answers, contrast them with the plan and save the month's brief."""
    from . import launch as la
    s = reg.settings(client)
    s.require_meta_launch()
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month or ""):
        raise InputError("month must be YYYY-MM.")
    today = today or datetime.now(ZoneInfo(s.timezone)).date()
    start, end, days = _month_days(month, today)
    meta = meta or la.LaunchClient(s.meta_write_access_token, s.meta_app_secret, s.meta_api_version,
                                   s.meta_account)
    a = dict(answers or {})
    mode = a.get("mode")
    if mode not in ("copy", "target"):
        raise InputError("mode must be 'copy' (copy an ad set) or 'target' (use an existing one).")
    key = "source_adset_id" if mode == "copy" else "target_adset_id"
    if not str(a.get(key) or "").isdigit():
        raise InputError(f"{key} is required for mode '{mode}'.")
    adset = la._own_adset(meta, s, str(a[key]))
    currency = ((meta.get(s.meta_account, {"fields": "currency"}) or {}).get("currency") or "USD").upper()
    info = _adset_info(meta, adset, currency)
    name = str(a.get("adset_name") or "").strip()[:300]
    if mode == "copy" and not name:
        raise InputError("adset_name is required when copying (the name of the new ad set).")
    daily = a.get("daily_budget")
    if daily is not None:
        daily = round(float(daily), 2)
        if daily <= 0:
            raise InputError("daily_budget must be > 0.")
        if mode == "target":
            raise InputError("daily_budget only applies to a copy; an existing ad set keeps its budget.")
        if info["campaign"]["budget"] == "CBO":
            raise InputError("The campaign is CBO: the budget lives in the campaign; leave daily_budget empty.")
        if info["daily_budget"] is None:
            raise InputError("The source ad set has a lifetime budget: Vacho only sets daily budgets.")
        if daily > 3 * info["daily_budget"] and _plan_meta(reg, s.client, month)[0] is None:
            # with a plan, the plan contrast below is the ceiling; without one, 3x the source
            raise GuardrailError(f"{daily} is more than 3x the source ad set's budget ({info['daily_budget']}).",
                                 platform="Meta")
    previous = a.get("previous") or "keep"
    if previous not in ("pause", "keep"):
        raise InputError("previous must be 'pause' or 'keep'.")
    ids = {i["id"] for i in _identities(meta, s)}
    ig = str(a.get("ig_user_id") or s.meta_ig_user_id or "")
    if ig and ids and ig not in ids:
        raise InputError(f"Instagram {ig} is not connected to the ad account.", platform="Meta")
    per_row = {}
    for row, val in (a.get("row_identity") or {}).items():
        if str(val) not in ids:
            raise InputError(f"Row {row}: Instagram {val} is not connected to the ad account.", platform="Meta")
        per_row[str(int(row))] = str(val)
    wa = re.sub(r"[^\d+]", "", str(a.get("whatsapp_number") or ""))
    if wa and not re.fullmatch(r"\+?\d{8,15}", wa):
        raise InputError("whatsapp_number must be a phone number like +51900500500.")
    d_end = a.get("end") or end.isoformat()
    try:
        d_end = date.fromisoformat(str(d_end))
    except ValueError as exc:
        raise InputError("end must be YYYY-MM-DD.") from exc
    if not (start <= d_end <= end):
        raise InputError(f"end must be between {start} and {end}.")
    spent = _spent(meta, s.meta_account, month, today)
    running, spent7 = _running(meta, s, currency, today)
    plan, plan_note = _plan_meta(reg, s.client, month)
    paused = (info["daily_budget"] or 0) if info["status"] == "ACTIVE" and previous == "pause" else 0.0
    new_daily = daily if daily is not None else (info["daily_budget"] if mode == "copy" else 0.0)
    c = contrast(spent, days, new_daily, running, paused, plan)
    reason = str(a.get("over_plan_reason") or "").strip()[:300]
    if c["pct"] and c["pct"] > OVER_PLAN * 100 and not reason:
        raise GuardrailError(f"Con estas respuestas Meta cierra el mes en {currency} {c['projection']} "
                             f"({c['pct']}% del plan de {currency} {plan}). Baja el presupuesto, pausa el "
                             "conjunto anterior o pasa over_plan_reason.", platform="Meta")
    brief = {"month": month, "mode": mode, "source_adset_id": adset["id"] if mode == "copy" else None,
             "target_adset_id": adset["id"] if mode == "target" else None,
             "source_name": info["name"], "adset_name": name or None, "daily_budget": daily,
             "currency": currency, "budget_type": info["campaign"]["budget"],
             "previous": previous, "ig_user_id": ig or None, "row_identity": per_row,
             "whatsapp_number": wa or None,
             "end": d_end.isoformat(), "contrast": c, "plan_note": plan_note,
             "over_plan_reason": reason or None, "notes": str(a.get("notes") or "").strip()[:500],
             "saved_at": datetime.now(ZoneInfo(s.timezone)).isoformat(timespec="seconds")}
    p = brief_path(reg.configs.root, s.client, month)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(brief, ensure_ascii=False, indent=2), encoding="utf-8")
    return {**brief, "saved_to": str(p)}
