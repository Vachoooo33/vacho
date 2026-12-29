"""0.60: the two ways a business sells with ads, read apart.

- direct: the ad takes people to a store (web, app or Shopping) and the purchase closes there. It is measured in
  purchases, cost per purchase, value and ROAS.
- message: the ad opens a chat and a person closes the sale. The platform only knows about conversations; the sale
  is in the CRM or the results sheet (see vacho.results_sheet).
- lead: a form or a call, closed later by a person too.
- other: brand, video and traffic campaigns; they do not sell by themselves.

A conversation and a purchase are never added nor compared by cost: they are different steps of a sale.
Business-agnostic: a store, a school that sells its courses online or a clinic that sells vouchers read the same.
"""
from __future__ import annotations

from datetime import date

# The same purchase comes back under several names (the total, the website pixel, the app…): the first one present is
# used and they are never added, because the total already holds the others.
PURCHASE = ("omni_purchase", "purchase", "offsite_conversion.fb_pixel_purchase", "app_custom_event.fb_mobile_purchase",
            "onsite_conversion.purchase")
STEPS = (
    ("views", ("omni_view_content", "view_content", "offsite_conversion.fb_pixel_view_content")),
    ("carts", ("omni_add_to_cart", "add_to_cart", "offsite_conversion.fb_pixel_add_to_cart")),
    ("checkouts", ("omni_initiated_checkout", "initiate_checkout", "offsite_conversion.fb_pixel_initiate_checkout")),
)
# Meta: what an ad set of a store optimises for. Someone with few purchases often starts from the cart or the checkout.
SHOP_EVENTS = {"PURCHASE", "ADD_TO_CART", "INITIATED_CHECKOUT", "ADD_PAYMENT_INFO"}
SITE_GOALS = {"OFFSITE_CONVERSIONS", "VALUE", "IN_APP_VALUE", "OUTCOME_SALES", "CONVERSIONS", "PRODUCT_CATALOG_SALES"}
SALES_OBJECTIVES = {"OUTCOME_SALES", "CONVERSIONS", "PRODUCT_CATALOG_SALES"}
MESSAGE_GOALS = {"CONVERSATIONS", "REPLIES", "MESSAGES", "MESSAGING_PURCHASE_CONVERSION",
                 "MESSAGING_APPOINTMENT_CONVERSION", "MESSAGING_DEEP_CONVERSATION_AND_FOLLOW"}
ROUTES = ("direct", "message", "lead", "other")
ROUTE_WORDS = {
    "direct": ("Compra directa", "El anuncio lleva a la tienda y la compra se cierra ahí. Se mide en compras, costo por "
                                 "compra, valor y ROAS."),
    "message": ("Venta por mensaje", "El anuncio abre un chat y la venta la cierra una persona. La plataforma solo ve "
                                     "conversaciones; la venta está en el CRM o en la hoja de seguimiento."),
    "lead": ("Venta por formulario o llamada", "El anuncio trae un dato de contacto o una llamada y la venta se cierra "
                                               "después. Se mide en leads y luego en ventas cerradas."),
    "other": ("Marca y tráfico", "Campañas que buscan que te vean o te visiten. No se les pide venta directa."),
}
FEW = 10  # fewer purchases than this: too few to compare campaigns


def pick(actions: dict | None, names=PURCHASE) -> tuple[str | None, float]:
    """(name used, count) of the first of these actions Meta sent; (None, 0) if there is none."""
    for n in names:
        if n in (actions or {}):
            return n, float(actions[n] or 0)
    return None, 0.0


def meta_purchases(actions: dict, values: dict) -> tuple[float, float]:
    """(purchases, their value): the value of the same action that was counted."""
    name, n = pick(actions)
    return n, float(values[name]) if name in (values or {}) else pick(values)[1]


def num(path: str) -> str:
    return f"TRY_CAST(json_extract_string(extra, '$.{path}') AS DOUBLE)"


def action_sql(names) -> str:
    return "coalesce(" + ", ".join(num(f'actions."{n}"') for n in names) + ")"


# Meta days synced before 0.60 have no `purchases`, but their stored actions do hold them (not their value)
PURCHASES_SQL = f"coalesce({num('purchases')}, {action_sql(PURCHASE)})"
VALUE_SQL = num("purchase_value")
KNOWN_SQL = "(json_extract(extra, '$.purchases') IS NOT NULL OR json_extract(extra, '$.actions') IS NOT NULL)"


def google_purchases(records: list[dict], id_field: str) -> dict[tuple[str, str], list[float]]:
    """(day, entity id) → [purchases, value] from conversions split by category (only the ones Google counts)."""
    out: dict[tuple[str, str], list[float]] = {}
    for r in records:
        if str(r.get("segments.conversion_action_category")) != "PURCHASE":
            continue
        t = out.setdefault((str(r.get("segments.date")), str(r.get(id_field))), [0.0, 0.0])
        t[0] += float(r.get("metrics.conversions") or 0)
        t[1] += float(r.get("metrics.conversions_value") or 0)
    return out


def store_campaigns(con, client: str, start: date, end: date, types: dict) -> dict[tuple, str | None]:
    """(platform, account, campaign id) → the event its ad sets optimise for (None if unknown), only for campaigns
    that sell directly. `types` comes from publish.campaign_types."""
    out: dict[tuple, str | None] = {}
    rows = con.execute(f"""
        SELECT platform, account_id, campaign_id, json_extract_string(extra, '$.event'),
               any_value(json_extract_string(extra, '$.objective')), sum(coalesce(spend, 0)),
               sum(CASE WHEN level = 'campaign' THEN {PURCHASES_SQL} END),
               sum(CASE WHEN level = 'campaign' THEN results END)
        FROM fact_daily WHERE client = ? AND date BETWEEN ? AND ? AND level IN ('campaign', 'adset')
          AND campaign_id IS NOT NULL GROUP BY ALL""", [client, start, end]).fetchall()
    camps: dict[tuple, dict] = {}
    for plat, acc, cid, event, objective, spend, bought, results in rows:
        c = camps.setdefault((plat, acc, str(cid)), {"events": {}, "objective": None, "bought": 0.0, "results": 0.0})
        c["objective"] = c["objective"] or objective
        c["bought"] += bought or 0
        c["results"] += results or 0
        if event:
            c["events"][event] = c["events"].get(event, 0.0) + (spend or 0) + 1e-9
    for k, c in camps.items():
        kind = types.get(k)
        if k[0] == "google_ads":
            if kind == "SHOPPING" or (c["bought"] > 0 and c["bought"] >= 0.5 * c["results"]):
                out[k] = "PURCHASE"
        elif k[0] == "meta" and (kind in SITE_GOALS or (kind is None and c["objective"] in SALES_OBJECTIVES)):
            if c["events"]:
                event = max(sorted(c["events"]), key=c["events"].get)
                if event in SHOP_EVENTS:
                    out[k] = event
            elif kind in ("VALUE", "IN_APP_VALUE") or (c["bought"] > 0 and (c["objective"] or kind) in SALES_OBJECTIVES):
                out[k] = None
    return out


def units(con, client: str, start: date, end: date, types: dict | None = None) -> dict[tuple, str]:
    """(platform, account, campaign id) → what the campaign is measured in, when it is not the platform's result:
    purchases for the ones that sell directly; ThruPlays, impressions, clicks… for the rest of Meta's goals."""
    from .publish import OBJECTIVE_UNIT, campaign_types
    types = campaign_types(con, client, start, end) if types is None else types
    out = {k: OBJECTIVE_UNIT[t] for k, t in types.items() if k[0] == "meta" and t in OBJECTIVE_UNIT}
    out.update(dict.fromkeys(store_campaigns(con, client, start, end, types), "purchases"))
    return out


def route(platform: str, kind: str | None, unit: str | None, chats: float, leads: float, results: float) -> str:
    if unit == "purchases":
        return "direct"
    if unit:
        return "other"
    if platform != "meta":
        return "lead" if results else "other"
    if kind in MESSAGE_GOALS or chats > leads:
        return "message"
    return "lead" if leads or kind in ("LEAD_GENERATION", "QUALITY_LEAD", "OFFSITE_CONVERSIONS") else "other"


def div(a, b, digits=2):
    return round(a / b, digits) if a is not None and b else None


def read(store, client: str, start: date, end: date, level: str = "campaign", stages=None,
         today: date | None = None) -> dict:
    """Both ways of selling in the range, from the local store. Never adds a conversation to a purchase."""
    from .errors import ConfigError
    from .publish import campaign_types
    from .sources.crm import norm_text

    if not store.exists:
        raise ConfigError("The local store is empty.", hint="Run sync_data first.")
    steps = ", ".join(f"sum({action_sql(names)})" for _, names in STEPS)
    with store.connect() as con:
        types = campaign_types(con, client, start, end)
        shops = store_campaigns(con, client, start, end, types)
        unit = units(con, client, start, end, types)
        rows = con.execute(f"""
            SELECT platform, account_id, entity_kind, entity_id,
                   CAST(any_value(CASE WHEN level = 'campaign' THEN entity_id ELSE campaign_id END) AS VARCHAR),
                   arg_max(entity_name, date), arg_max(campaign_name, date), any_value(currency),
                   sum(coalesce(spend, 0)), sum(coalesce(results, 0)), sum({PURCHASES_SQL}), sum({VALUE_SQL}),
                   count(*) FILTER (WHERE {PURCHASES_SQL} > 0 AND {VALUE_SQL} IS NULL),
                   sum({num('messaging_conversations_started')}), sum({num('leads')}), {steps}
            FROM fact_daily WHERE client = ? AND level = ? AND date BETWEEN ? AND ? GROUP BY 1, 2, 3, 4""",
            [client, level, start, end]).fetchall()
    if not rows:
        raise ConfigError(f"No stored campaigns for client '{client}' in that range.", hint="Run sync_data first.")

    closed, crm_note = {}, None
    try:
        got = store.crm_funnel(client, start, end, level, stages=stages, today=today)
        closed = {norm_text(r["origin"]): r for r in got["rows"]}
        if "no rows after" in (got["notes"] or [""])[0]:
            crm_note = got["notes"][0]
    except ConfigError:
        crm_note = ("Sin CRM ni hoja de seguimiento, aquí solo se ven conversaciones y leads, no ventas cerradas. "
                    "Con el link de tu hoja (results_sheet_setup) Vacho las une con su anuncio.")

    parts: dict[str, dict] = {r: {"rows": [], "by_platform": {}} for r in ROUTES}
    old_days = 0
    for (plat, acc, _kind, eid, cid, name, camp, cur, spend, results, bought, value, no_value, chats, leads,
         *counts) in rows:
        k = (plat, acc, str(cid))
        where = route(plat, types.get(k), unit.get(k), chats or 0, leads or 0, results or 0)
        r = {"platform": plat, "name": name or str(eid), "spend": round(spend, 2)}
        if level != "campaign":
            r["campaign"] = camp
        t = parts[where]["by_platform"].setdefault((plat, cur), {"platform": plat, "currency": cur, "spend": 0.0,
                                                                 "_n": 0.0, "_v": 0.0, "_steps": [0.0] * len(STEPS)})
        t["spend"] += spend
        if where == "direct":
            old_days += no_value
            r.update(purchases=round(bought or 0, 2), cost_per_purchase=div(spend, bought),
                     value=None if no_value else round(value or 0, 2),
                     roas=None if no_value or not value else div(value, spend))
            if shops.get(k) not in (None, "PURCHASE"):
                r["optimizes_for"] = shops[k]
            t["_n"] += bought or 0
            t["_v"] = None if no_value or t["_v"] is None else t["_v"] + (value or 0)
            t["_steps"] = [a + (b or 0) for a, b in zip(t["_steps"], counts)]
        elif where in ("message", "lead"):
            n = (chats if where == "message" else leads) if plat == "meta" else results
            word = "conversations" if where == "message" else "leads"
            r.update({word: round(n or 0, 2), "cost_per_" + word[:-1]: div(spend, n)})
            t["_n"] += n or 0
            c = closed.get(norm_text(name)) if plat == "meta" else None
            if c:
                r.update(won=c["won"], cost_per_won=div(spend, c["won"]),
                         **({"revenue": c["revenue"], "roas_closed": div(c["revenue"], spend)} if "revenue" in c else {}))
                t["_won"] = t.get("_won", 0) + c["won"]
                if "revenue" in c:
                    t["_rev"] = t.get("_rev", 0.0) + c["revenue"]
        parts[where]["rows"].append(r)

    total = sum(t["spend"] for p in parts.values() for t in p["by_platform"].values())
    one_currency = len({cur for p in parts.values() for _, cur in p["by_platform"]}) == 1
    out: dict = {"client": client, "level": level, "routes": {}}
    for where, p in parts.items():
        if not p["rows"]:
            continue
        plats = []
        for t in p["by_platform"].values():
            n, v, steps_, won, rev = t.pop("_n"), t.pop("_v"), t.pop("_steps"), t.pop("_won", None), t.pop("_rev", None)
            t["spend"] = round(t["spend"], 2)
            if where == "direct":
                t.update(purchases=round(n, 2), cost_per_purchase=div(t["spend"], n),
                         value=None if v is None else round(v, 2), roas=div(v, t["spend"]) if v else None,
                         average_order=div(v, n) if v else None)
                if any(steps_):
                    t["steps"] = {**{s: round(x) for (s, _), x in zip(STEPS, steps_)}, "purchases": round(n, 2)}
            elif where in ("message", "lead"):
                word = "conversations" if where == "message" else "leads"
                t.update({word: round(n, 2), "cost_per_" + word[:-1]: div(t["spend"], n)})
                if won is not None:
                    t.update(won=won, cost_per_won=div(t["spend"], won))
                    if rev is not None:
                        t.update(revenue=round(rev, 2), roas_closed=div(rev, t["spend"]))
            plats.append(t)
        label, what = ROUTE_WORDS[where]
        spend = sum(t["spend"] for t in plats)
        out["routes"][where] = {"label": label, "what": what,
                                **({"spend": round(spend, 2), "spend_share_pct": div(100 * spend, total, 1)}
                                   if one_currency else {}),
                                "by_platform": sorted(plats, key=lambda t: -t["spend"]),
                                "rows": sorted(p["rows"], key=lambda r: -r["spend"])[:50], "row_count": len(p["rows"])}
    out["warnings"] = _warnings(out["routes"], old_days)
    out["notes"] = [
        "A conversation is not a sale and a purchase is: never add them, and never compare cost per conversation with "
        "cost per purchase. To compare both ways use the cost per closed sale and what each sale leaves.",
        "Each platform claims the purchases it attributes to itself: do not add Meta's and Google's. The real number is "
        "the store's own orders.",
        "ROAS here is ad value over spend, not profit: with a 30% margin it takes about 3.3 to break even. Ask for the "
        "business's margin before judging it."]
    if crm_note and any(w in out["routes"] for w in ("message", "lead")):
        out["notes"].insert(0, crm_note)
    return out


def _warnings(routes: dict, old_days: int) -> list[str]:
    out = []
    if old_days:
        out.append("Hay días guardados antes de la 0.60 con compras pero sin su valor: re-sincroniza Meta en esas fechas "
                   "(vacho sync --platform meta --from AAAA-MM-DD) para ver el ROAS.")
    names = {"meta": "Meta", "google_ads": "Google Ads"}
    for t in routes.get("direct", {}).get("by_platform", []):
        p, who = t.get("purchases") or 0, names.get(t["platform"], t["platform"])
        steps = t.get("steps") or {}
        if p and t["value"] == 0:
            out.append(f"{who} recibe compras sin monto: falta enviar el valor y la moneda en el evento de compra. Sin eso "
                       "no hay ROAS ni se puede optimizar por valor.")
        if not p and t["spend"]:
            tail = (f" Sí llegan {steps['checkouts']} pagos iniciados: revisa primero que el evento de compra se dispare "
                    "en la página de gracias." if steps.get("checkouts") else "")
            out.append(f"{who} invirtió en venta directa y no registra ninguna compra.{tail}")
        elif 0 < p < FEW:
            out.append(f"{who} tiene {p:g} compras en el rango: muy pocas para comparar campañas entre sí.")
    return out
