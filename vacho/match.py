"""Plan + objectives match (0.52): the month's media plan (portal, or the local plan since 0.53) and the client's goal (context file or the
user's words) turned into what to run on each platform: Meta objective × destination × optimization and Google
campaign type × strategy, each with what the labs saw (arranca / requiere configuración / rechazado / por
validar), the KPI that says it worked and the checks to do before launching. Read-only: it changes nothing.
For any business: the words come from the client's context, never assumed.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

TAKE = 3  # suggestions per platform


def _goal_text(reg, client, goal: str | None) -> tuple[str | None, str | None, dict]:
    """→ (text to match, where it came from, context sections used)."""
    if goal and goal.strip():
        return goal.strip(), "lo que dijiste", {}
    try:
        from .context import read_context
        ctx = read_context(reg, client)
    except Exception:  # noqa: BLE001 - works without a context file
        return None, None, {}
    secs = {k: v for k, v in (ctx.get("sections") or {}).items() if k in ("negocio", "canales", "resultado")}
    text = " ".join(secs.get(k, "") for k in ("resultado", "canales", "negocio")).strip()
    return (text or None), ("ficha de contexto" if text else None), secs


def _plan(reg, client: str, month: str) -> tuple[dict | None, str | None]:
    """The portal's plan when it has the month, otherwise the plan saved on this PC (0.53)."""
    from .month import month_plan
    return month_plan(reg, client, month)


def _meta(reg, goal: str | None) -> dict:
    from .objectives import OBJECTIVES, guide
    g = guide(reg, goal)
    objective = (g.get("suggested") or [None])[0]
    if not objective:
        return {"objective": None, "suggestions": [],
                "ask": "No reconozco el objetivo: ¿buscan mensajes, formularios, visitas, ventas o que los conozcan?"}
    info = OBJECTIVES[objective]
    combos = next(o["combos"] for o in g["objectives"] if o["objective"] == objective)
    order = {"arranca": 0, "requiere configuración": 1, "por validar": 2, "rechazado": 3}
    combos = sorted(combos, key=lambda c: order.get(c["status"], 4))
    picks = [{"id": c["id"], "destination": c["destination"], "optimization": c["optimization"],
              "status": c["status"], **({"fix": c["tested"]["fix"]} if (c.get("tested") or {}).get("fix") else {}),
              **({"needs": c["needs"]} if c.get("needs") else {})}
             for c in combos if c["status"] != "rechazado"][:TAKE]
    return {"objective": objective, "label": info["es"], "success": info["success"], "business": info["business"],
            "suggestions": picks, "also": [o for o in g["suggested"][1:3]]}


def _google(goal: str | None) -> dict:
    from .gads_lab import GOALS, objectives_guide
    g = objectives_guide(goal)
    key = (g.get("suggested") or [None])[0]
    if not key:
        return {"goal": None, "suggestions": [],
                "ask": "No reconozco el objetivo: ¿buscan llamadas o formularios, visitas, ventas o que los conozcan?"}
    info = GOALS[key]
    goal_row = next(x for x in g["goals"] if x["goal"] == key)
    picks = [{"id": p["id"], "type": p["tipo"], "strategy": p["estrategia"], "status": p["status"],
              **({"fix": p["arreglo"]} if p.get("arreglo") else {}),
              **({"instead": p["en_su_lugar"]} if p.get("en_su_lugar") else {})}
             for p in goal_row["picks"] if p["status"] != "rechazado"][:TAKE]
    out = {"goal": key, "label": info["es"], "success": info["success"], "business": info["business"],
           "suggestions": picks, "also": g["suggested"][1:3]}
    if info.get("needs"):
        out["check_first"] = info["needs"]
    return out


def match(reg, client: str | None = None, goal: str | None = None, month: str | None = None) -> dict:
    s = reg.settings(client)
    month = month or datetime.now(ZoneInfo(s.timezone)).strftime("%Y-%m")
    text, source, ctx = _goal_text(reg, client, goal)
    plan, plan_note = _plan(reg, s.client, month)
    from .welcome import connections
    conn = connections(s)
    budgets = {k: float(v) for k, v in ((plan or {}).get("platforms") or {}).items() if v}
    total = float((plan or {}).get("total") or sum(budgets.values()) or 0)
    platforms = {}
    for key, fn in (("meta", lambda: _meta(reg, text)), ("google_ads", lambda: _google(text))):
        if not (conn.get(key) or budgets.get(key)):
            continue
        p = fn()
        if key in budgets:
            p["budget"] = budgets[key]
            if total:
                p["share"] = round(budgets[key] / total * 100)
        elif plan:
            p["budget_note"] = "El plan del mes no tiene monto para esta plataforma."
        if not conn.get(key):
            p["not_connected"] = "Hay plan pero la cuenta no está conectada en Vacho (/vacho:setup)."
        platforms[key] = p
    out = {"client": s.client, "month": month, "goal": text, "goal_source": source,
           "plan": ({"total": total, "currency": plan.get("currency"), "source": plan.get("source")} if plan else None),
           "platforms": platforms,
           "rule": ("Platform metric ≠ business metric: say which KPI proves it worked (business) and which only "
                    "diagnoses. 'arranca' = the lab saw the platform accept it; 'requiere configuración' = give the fix "
                    "before launching; 'por validar' = not confirmed yet. Nothing is created here: launching is "
                    "/vacho:lanzar-mes (Meta, paused) after the user's yes. Once the user approves the proposal, save it "
                    "with save_month_proposal (and the budgets with save_month_plan if there was no plan).")}
    if ctx:
        out["context_used"] = ctx
    if not text:
        out["ask"] = ("¿Qué cuenta como resultado para este negocio (mensajes, formularios, llamadas, ventas, que los "
                      "conozcan)? Con eso armo la propuesta; si quieres, lo guardo en su ficha (/vacho:contexto).")
    if plan_note:
        out["plan_note"] = plan_note
    from .month import proposal
    saved = proposal(reg.configs.root, s.client, month)
    if saved:
        out["saved_proposal"] = saved
    if not platforms:
        out["note"] = "No hay plataformas conectadas ni plan del mes para este cliente."
    return out
