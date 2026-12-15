"""The month (0.53): the monthly plan saved on this PC and the approved proposal.

- Local plan (plans/<client>.mes.json): budget per platform for a month, for whoever does not use the
  CROWBAR portal. The portal stays the source when it has the month; the local plan fills the gap.
- Proposal (plans/<client>.propuesta.json): what the user approved to run that month on each platform,
  as lab combo ids (Meta objective.destination.optimization, Google type.strategy) with a budget each.
  It is what `/vacho:lanzar-mes` will build from later; saving it changes nothing in any ad account.

Both are written only with text the user approved in the conversation. Free Roam's own file
(plans/<client>.json) and the portal copy (plans/<client>.portal.json) are not touched.
"""
from __future__ import annotations

import json
import shutil
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .errors import InputError
from .portal_plan import MONTH_RE, PLATFORM_RE

PLATFORMS = ("meta", "google_ads")
MAX_LINES = 12
MAX_NOTE = 300


def plan_path(root: Path, client: str) -> Path:
    return Path(root) / "plans" / f"{client}.mes.json"


def proposal_path(root: Path, client: str) -> Path:
    return Path(root) / "plans" / f"{client}.propuesta.json"


def this_month(tz: str, today: date | None = None) -> str:
    return (today or datetime.now(ZoneInfo(tz)).date()).strftime("%Y-%m")


def _read(p: Path) -> dict:
    if not p.exists():
        return {}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _write(p: Path, data: dict) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.exists():
        shutil.copyfile(p, p.with_suffix(p.suffix + ".bak"))
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _month(month: str | None, tz: str) -> str:
    month = month or this_month(tz)
    if not MONTH_RE.match(month):
        raise InputError(f"Month '{month}' must be YYYY-MM.")
    return month


def _note(text: str | None) -> str | None:
    if not text or not text.strip():
        return None
    from .context import SECRET
    text = text.strip()
    if SECRET.search(text):
        raise InputError("Nothing saved: the note looks like it holds a credential (token, key or password).",
                         hint="Take it out. If it was shown in a chat, revoke it and create a new one.")
    if len(text) > MAX_NOTE:
        raise InputError(f"Nothing saved: note of {len(text)} characters, max {MAX_NOTE}.")
    return text


# ---------------------------------------------------------------- local plan

def local_plan(root: Path, client: str, month: str) -> dict | None:
    data = _read(plan_path(root, client))
    p = (data.get("months") or {}).get(month)
    if not p:
        return None
    return {**p, "currency": data.get("currency"), "source": "plan local"}


def save_plan(reg, client: str | None, platforms: dict[str, float], month: str | None = None,
              total: float | None = None, currency: str | None = None) -> dict:
    s = reg.settings(client)
    month = _month(month, s.timezone)
    plats = {}
    for k, v in (platforms or {}).items():
        if not PLATFORM_RE.match(str(k)):
            raise InputError(f"Platform '{k}' is not valid (lowercase letters, digits and _).")
        if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
            raise InputError(f"The budget for '{k}' must be a number ≥ 0.")
        plats[k] = round(float(v), 2)
    if total is not None and (not isinstance(total, (int, float)) or total < 0):
        raise InputError("total must be a number ≥ 0.")
    if not plats and total is None:
        raise InputError("Nothing saved: give the budget per platform (or at least the month's total).")
    total = round(float(total), 2) if total is not None else round(sum(plats.values()), 2)
    if currency is not None and (not currency.isalpha() or len(currency) != 3):
        raise InputError("currency must be a 3-letter code (PEN, USD, EUR...).")
    p = plan_path(reg.configs.root, s.client)
    data = _read(p)
    data.setdefault("months", {})[month] = {"total": total, "platforms": plats,
                                           "at": datetime.now().isoformat(timespec="seconds")}
    if currency:
        data["currency"] = currency.upper()
    data["months"] = dict(sorted(data["months"].items()))
    _write(p, data)
    return {"client": s.client, "month": month, "saved": data["months"][month],
            "currency": data.get("currency"), "path": str(p)}


def month_plan(reg, client: str, month: str) -> tuple[dict | None, str | None]:
    """→ (plan, note). The portal when it has the month; otherwise the local plan."""
    from .publish import publish_configured
    note = None
    if publish_configured(reg):
        try:
            from .portal_plan import current
            plan, note = current(reg, client, month)
        except Exception as exc:  # noqa: BLE001 - the portal is optional
            plan, note = None, f"No pude leer el plan del portal ({str(exc)[:120]})."
        if plan:
            return plan, note
    plan = local_plan(reg.configs.root, client, month)
    if plan:
        return plan, note
    ask = "No hay plan de este mes: dime el presupuesto por plataforma y lo guardo (save_month_plan)."
    return None, f"{note} {ask}" if note else ask


def has_plan(root: Path, client: str, month: str) -> bool:
    """Offline check for the checklist: the portal copy or the local plan has this month."""
    from .portal_plan import cached
    portal = cached(root, client) or {}
    return bool((portal.get("months") or {}).get(month)) or local_plan(root, client, month) is not None


# ---------------------------------------------------------------- proposal

def _known(platform: str) -> set[str]:
    if platform == "meta":
        from .objectives import SEED_IDS
        return SEED_IDS
    from .gads_lab import COMBO_IDS
    return COMBO_IDS


def proposal(root: Path, client: str, month: str) -> dict | None:
    return (_read(proposal_path(root, client)).get("months") or {}).get(month)


def save_proposal(reg, client: str | None, lines: list[dict], month: str | None = None,
                  goal: str | None = None) -> dict:
    s = reg.settings(client)
    month = _month(month, s.timezone)
    if not lines:
        raise InputError("Nothing saved: the proposal needs at least one line.")
    if len(lines) > MAX_LINES:
        raise InputError(f"Nothing saved: {len(lines)} lines, max {MAX_LINES}.")
    clean = []
    for i, ln in enumerate(lines, 1):
        if not isinstance(ln, dict):
            raise InputError(f"Line {i} must be an object with platform and combo.")
        plat, combo = ln.get("platform"), ln.get("combo")
        if plat not in PLATFORMS:
            raise InputError(f"Line {i}: platform must be one of {', '.join(PLATFORMS)}.")
        if combo not in _known(plat):
            raise InputError(f"Line {i}: '{combo}' is not a known {plat} combination.",
                             hint="Use the ids objectives_plan_match returned (suggestions[].id).")
        out = {"platform": plat, "combo": combo}
        b = ln.get("budget")
        if b is not None:
            if not isinstance(b, (int, float)) or isinstance(b, bool) or b < 0:
                raise InputError(f"Line {i}: budget must be a number ≥ 0.")
            out["budget"] = round(float(b), 2)
        n = _note(ln.get("note"))
        if n:
            out["note"] = n
        clean.append(out)
    p = proposal_path(reg.configs.root, s.client)
    data = _read(p)
    entry = {"at": datetime.now().isoformat(timespec="seconds"), "status": "aprobada", "lines": clean}
    g = _note(goal)
    if g:
        entry["goal"] = g
    data.setdefault("months", {})[month] = entry
    data["months"] = dict(sorted(data["months"].items()))
    _write(p, data)
    out = {"client": s.client, "month": month, "saved": entry, "path": str(p),
           "next": "Nada se creó en las cuentas. Lanzar es otro paso, con ensayo y tu «sí»."}
    plan = local_plan(reg.configs.root, s.client, month)
    if plan and plan.get("platforms"):
        for plat in PLATFORMS:
            want = plan["platforms"].get(plat)
            got = round(sum(x.get("budget", 0) for x in clean if x["platform"] == plat), 2)
            if want is not None and got and abs(got - want) > 0.01:
                out.setdefault("warnings", []).append(
                    f"{plat}: las líneas suman {got:.2f} y el plan del mes dice {want:.2f}.")
    return out
