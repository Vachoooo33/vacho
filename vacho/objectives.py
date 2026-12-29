"""Meta objectives guide (0.45): which campaign objective, destination and optimization fits a business goal,
which KPI says it worked and which only diagnoses. For any kind of business: nothing here assumes a clinic.

The combinations below are a seed taken from the enums of Meta's official SDK (v27). Whether Meta accepts each
one is not assumed: every seed starts as "por validar" until the objectives lab (`vacho lab`, vacho/lab.py)
tries it on a test ad account and records what Meta answered. The guide then shows that answer.
"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

# From facebook-python-business-sdk (AdSet.DestinationType / OptimizationGoal, Campaign.Objective), v27.0.
OBJECTIVE_VALUES = {"OUTCOME_AWARENESS", "OUTCOME_TRAFFIC", "OUTCOME_ENGAGEMENT", "OUTCOME_LEADS",
                    "OUTCOME_SALES", "OUTCOME_APP_PROMOTION"}
DESTINATION_VALUES = {
    "APP", "APPLINKS_AUTOMATIC", "FACEBOOK", "FACEBOOK_LIVE", "FACEBOOK_PAGE", "IMAGINE", "INSTAGRAM_DIRECT",
    "INSTAGRAM_LIVE", "INSTAGRAM_PROFILE", "INSTAGRAM_PROFILE_AND_FACEBOOK_PAGE",
    "MESSAGING_INSTAGRAM_DIRECT_MESSENGER", "MESSAGING_INSTAGRAM_DIRECT_MESSENGER_WHATSAPP",
    "MESSAGING_INSTAGRAM_DIRECT_WHATSAPP", "MESSAGING_MESSENGER_WHATSAPP", "MESSENGER", "ON_AD", "ON_EVENT",
    "ON_PAGE", "ON_POST", "ON_VIDEO", "SHOP_AUTOMATIC", "WEBSITE", "WHATSAPP"}
OPTIMIZATION_VALUES = {
    "ADVERTISER_SILOED_VALUE", "AD_RECALL_LIFT", "APP_INSTALLS", "APP_INSTALLS_AND_OFFSITE_CONVERSIONS",
    "AUTOMATIC_OBJECTIVE", "CONVERSATIONS", "DERIVED_EVENTS", "ENGAGED_PAGE_VIEWS", "ENGAGED_USERS",
    "EVENT_RESPONSES", "IMPRESSIONS", "IN_APP_VALUE", "LANDING_PAGE_VIEWS", "LEAD_GENERATION", "LINK_CLICKS",
    "MEANINGFUL_CALL_ATTEMPT", "MESSAGING_APPOINTMENT_CONVERSION", "MESSAGING_DEEP_CONVERSATION_AND_FOLLOW",
    "MESSAGING_PURCHASE_CONVERSION", "NONE", "OFFSITE_CONVERSIONS", "PAGE_LIKES", "POST_ENGAGEMENT",
    "PROFILE_AND_PAGE_ENGAGEMENT", "PROFILE_VISIT", "QUALITY_CALL", "QUALITY_LEAD", "REACH", "REMINDERS_SET",
    "SUBSCRIBERS", "THRUPLAY", "VALUE", "VISIT_INSTAGRAM_PROFILE"}

# What each objective is for, in business words. success = the KPI that says it worked (platform side);
# diagnostic = metrics that explain why; business = what the business itself has to confirm (CRM, sales, GA4).
OBJECTIVES = {
    "OUTCOME_AWARENESS": {
        "es": "Reconocimiento", "en": "Awareness",
        "for_es": "Que la gente correcta vea la marca y la recuerde. No espera una respuesta inmediata.",
        "for_en": "Get the right people to see and remember the brand. No immediate response expected.",
        "success": ["Alcance", "Frecuencia", "Costo por 1.000 personas alcanzadas", "Recuerdo (Brand Lift)"],
        "diagnostic": ["CPM", "ThruPlays / VTR", "Frecuencia por semana"],
        "business": "Más búsquedas de la marca, tráfico directo y contactos que dicen «los vi en…». Lo mide el negocio, no Meta.",
    },
    "OUTCOME_TRAFFIC": {
        "es": "Tráfico", "en": "Traffic",
        "for_es": "Llevar gente a un lugar (web, perfil, chat). Meta busca clics o visitas, no resultados.",
        "for_en": "Send people somewhere (site, profile, chat). Meta looks for clicks or visits, not results.",
        "success": ["Visitas a la página de destino", "Costo por visita"],
        "diagnostic": ["CTR del enlace", "CPC", "Clic → visita"],
        "business": "Leads o ventas que esas visitas generan en GA4 o el CRM. Mucho tráfico barato puede no vender.",
    },
    "OUTCOME_ENGAGEMENT": {
        "es": "Interacción", "en": "Engagement",
        "for_es": "Conversaciones (WhatsApp, Messenger, Instagram) o interacción con publicaciones y videos.",
        "for_en": "Conversations (WhatsApp, Messenger, Instagram) or engagement with posts and videos.",
        "success": ["Conversaciones iniciadas", "Costo por conversación"],
        "diagnostic": ["CTR", "Tasa de respuesta del equipo", "Silencios (no contestan en 24 h)"],
        "business": "Cuántas conversaciones llegan al paso intermedio y al resultado final (costo real). Una conversación no es un cliente.",
    },
    "OUTCOME_LEADS": {
        "es": "Clientes potenciales", "en": "Leads",
        "for_es": "Datos de contacto: formulario instantáneo, formulario en la web o mensajes calificados.",
        "for_en": "Contact details: instant form, website form or qualified messages.",
        "success": ["Leads", "Costo por lead"],
        "diagnostic": ["Tasa de llenado del formulario", "% de leads contactables", "CTR"],
        "business": "Costo por resultado final del CRM. Formularios fáciles traen volumen y a veces poca calidad.",
    },
    "OUTCOME_SALES": {
        "es": "Ventas", "en": "Sales",
        "for_es": "Compras u otras acciones de valor en la web o por mensajes. Necesita píxel o API de conversiones.",
        "for_en": "Purchases or other valuable actions on the site or through messages. Needs pixel or Conversions API.",
        "success": ["Compras (o la conversión elegida)", "Costo por compra", "ROAS"],
        "diagnostic": ["Ver contenido", "Agregar al carrito", "Pago iniciado", "Tasa de conversión"],
        "business": "Ingreso y margen reales (MER), no solo el ROAS que reporta Meta.",
    },
    "OUTCOME_APP_PROMOTION": {
        "es": "Promoción de la app", "en": "App promotion",
        "for_es": "Instalaciones de una app y acciones dentro de ella. Necesita la app registrada con su SDK.",
        "for_en": "App installs and in-app actions. Needs the app registered with its SDK.",
        "success": ["Instalaciones", "Costo por instalación"],
        "diagnostic": ["CTR", "Conversión en la tienda"],
        "business": "Usuarios que siguen activos y compras dentro de la app.",
    },
}

# needs: page (META_PAGE_ID), ig (META_IG_USER_ID), whatsapp, pixel, link, catalog, app (META_LAB_* in the profile)
NEEDS = {"page": "META_PAGE_ID", "ig": "META_IG_USER_ID", "whatsapp": "META_LAB_WHATSAPP",
         "pixel": "META_LAB_PIXEL_ID", "link": "META_LAB_LINK", "app": "META_LAB_APP_ID + META_LAB_APP_URL",
         "catalog": "META_LAB_PRODUCT_SET_ID"}
NEED_WORDS = {"page": "Página de Facebook", "ig": "Cuenta de Instagram conectada a la cuenta publicitaria",
              "whatsapp": "Número de WhatsApp Business vinculado a la página", "pixel": "Píxel (dataset) con el evento",
              "link": "URL de destino", "catalog": "Catálogo de productos (un conjunto de productos)", "app": "App registrada en Meta, con su enlace de tienda"}


def _c(obj, dest, opt, needs, event=None, note="", variant=None, bid=None):
    """variant: tells apart two combos with the same objective, destination and optimization (another event, a
    catalog, a minimum ROAS). bid: extra bidding fields of the ad set."""
    short = obj.replace("OUTCOME_", "").lower()
    cid = f"{short}.{(dest or 'none').lower()}.{opt.lower()}" + (f".{variant}" if variant else "")
    return {"id": cid, "objective": obj, "destination": dest, "optimization": opt,
            "needs": ["page", *needs] if "app" not in needs else list(needs), "event": event, "note": note,
            **({"bid": bid} if bid else {})}


# Meta's scale for a minimum ROAS: 10000 = 1.0, so this asks for 2.0
MIN_ROAS = {"bid_strategy": "LOWEST_COST_WITH_MIN_ROAS", "bid_constraints": {"roas_average_floor": 20000}}


SEEDS = [
    _c("OUTCOME_AWARENESS", None, "REACH", []),
    _c("OUTCOME_AWARENESS", None, "IMPRESSIONS", []),
    _c("OUTCOME_AWARENESS", None, "AD_RECALL_LIFT", []),
    _c("OUTCOME_AWARENESS", None, "THRUPLAY", []),
    _c("OUTCOME_TRAFFIC", "WEBSITE", "LINK_CLICKS", ["link"]),
    _c("OUTCOME_TRAFFIC", "WEBSITE", "LANDING_PAGE_VIEWS", ["link", "pixel"]),
    _c("OUTCOME_TRAFFIC", "WHATSAPP", "LINK_CLICKS", ["whatsapp"]),
    _c("OUTCOME_TRAFFIC", "MESSENGER", "LINK_CLICKS", []),
    _c("OUTCOME_TRAFFIC", "INSTAGRAM_PROFILE", "VISIT_INSTAGRAM_PROFILE", ["ig"]),
    _c("OUTCOME_ENGAGEMENT", "WHATSAPP", "CONVERSATIONS", ["whatsapp"]),
    _c("OUTCOME_ENGAGEMENT", "MESSENGER", "CONVERSATIONS", []),
    _c("OUTCOME_ENGAGEMENT", "INSTAGRAM_DIRECT", "CONVERSATIONS", ["ig"]),
    _c("OUTCOME_ENGAGEMENT", "MESSAGING_INSTAGRAM_DIRECT_MESSENGER_WHATSAPP", "CONVERSATIONS", ["ig", "whatsapp"]),
    _c("OUTCOME_ENGAGEMENT", "ON_POST", "POST_ENGAGEMENT", []),
    _c("OUTCOME_ENGAGEMENT", "ON_VIDEO", "THRUPLAY", []),
    _c("OUTCOME_ENGAGEMENT", "ON_PAGE", "PAGE_LIKES", []),
    _c("OUTCOME_ENGAGEMENT", "INSTAGRAM_PROFILE_AND_FACEBOOK_PAGE", "PROFILE_AND_PAGE_ENGAGEMENT", ["ig"]),
    _c("OUTCOME_LEADS", "ON_AD", "LEAD_GENERATION", [], note="Formulario instantáneo"),
    _c("OUTCOME_LEADS", "ON_AD", "QUALITY_LEAD", [], note="Formulario instantáneo, leads de más calidad"),
    _c("OUTCOME_LEADS", "WEBSITE", "OFFSITE_CONVERSIONS", ["link", "pixel"], event="LEAD"),
    _c("OUTCOME_LEADS", "WHATSAPP", "CONVERSATIONS", ["whatsapp"]),
    _c("OUTCOME_LEADS", "WHATSAPP", "MESSAGING_APPOINTMENT_CONVERSION", ["whatsapp"], note="Citas o reservas por chat"),
    _c("OUTCOME_LEADS", "MESSENGER", "LEAD_GENERATION", [], note="Preguntas en Messenger"),
    _c("OUTCOME_SALES", "WEBSITE", "OFFSITE_CONVERSIONS", ["link", "pixel"], event="PURCHASE"),
    _c("OUTCOME_SALES", "WEBSITE", "VALUE", ["link", "pixel"], event="PURCHASE"),
    # 0.60, stores: an earlier step for whoever still has few purchases, a minimum ROAS and the product catalog
    _c("OUTCOME_SALES", "WEBSITE", "OFFSITE_CONVERSIONS", ["link", "pixel"], event="INITIATED_CHECKOUT",
       variant="checkout", note="Tienda con pocas compras: aprende con los pagos iniciados"),
    _c("OUTCOME_SALES", "WEBSITE", "OFFSITE_CONVERSIONS", ["link", "pixel"], event="ADD_TO_CART",
       variant="cart", note="Tienda nueva: aprende con los carritos"),
    _c("OUTCOME_SALES", "WEBSITE", "VALUE", ["link", "pixel"], event="PURCHASE", variant="min_roas", bid=MIN_ROAS,
       note="Pide un ROAS mínimo (2.0 en la prueba)"),
    _c("OUTCOME_SALES", "WEBSITE", "OFFSITE_CONVERSIONS", ["link", "pixel", "catalog"], event="PURCHASE",
       variant="catalog", note="Anuncios de catálogo: cada persona ve los productos que le interesan"),
    _c("OUTCOME_SALES", "WEBSITE", "VALUE", ["link", "pixel", "catalog"], event="PURCHASE", variant="catalog",
       note="Catálogo optimizado por valor de compra"),
    _c("OUTCOME_SALES", "WHATSAPP", "CONVERSATIONS", ["whatsapp"]),
    _c("OUTCOME_SALES", "WHATSAPP", "MESSAGING_PURCHASE_CONVERSION", ["whatsapp"]),
    _c("OUTCOME_APP_PROMOTION", None, "APP_INSTALLS", ["app"]),
]
SEED_IDS = {c["id"] for c in SEEDS}

# Plain words → objectives to consider first. Only a starting point: the skill asks before recommending.
KEYWORDS = [
    ("OUTCOME_AWARENESS", "marca conocer conozcan recuerdo alcance awareness brand reach lanzamiento"),
    ("OUTCOME_TRAFFIC", "visitas web trafico traffic pagina sitio perfil"),
    ("OUTCOME_ENGAGEMENT", "whatsapp mensajes conversaciones consultas chat messages conversations messenger "
                           "interaccion engagement video seguidores"),
    ("OUTCOME_LEADS", "leads datos formulario registros citas reservas cotizaciones contactos form signups "
                      "appointments whatsapp mensajes"),
    ("OUTCOME_SALES", "ventas compras ecommerce tienda carrito sales purchases shop roas"),
    ("OUTCOME_APP_PROMOTION", "app aplicacion instalaciones installs descargas"),
]

# Refusals that say nothing about the combo: the page or account lacks a one-time setup. The combo is
# recorded as "setup" (the guide says "requiere configuración") with the fix in plain words, not as rejected.
SETUP_SUBCODES = {
    1815089: "La página tiene que aceptar una vez las condiciones de anuncios para clientes potenciales de Meta "
             "(facebook.com/ads/leadgen/tos, elige la página). Después vuelve a correr el laboratorio. Si la web ya dice "
             "«Aceptadas» y Meta sigue rechazando, la aceptación no llegó a la API (leadgen_tos_acceptance_time "
             "vacío): crea un formulario en la página (Business Suite → Formularios instantáneos) y vuelve a "
             "probar más tarde; Meta puede tardar en registrarla.",
    2446885: "El número de WhatsApp vinculado a la página es de WhatsApp personal: Meta pide una cuenta de WhatsApp "
             "Business. Vincula a la página un número que use WhatsApp Business (app o plataforma) y vuelve a correr "
             "el laboratorio.",
    1487246: "Meta no ve el número de WhatsApp de la página desde esta cuenta publicitaria. Revisa que el número "
             "siga vinculado a la página (Configuración de la página → Cuentas vinculadas → WhatsApp) y que la "
             "página esté en el mismo portafolio que la cuenta publicitaria. Si recién cambiaste el token o los "
             "permisos, espera unos minutos y vuelve a correr el laboratorio.",
    2446146: "Optimizar por valor no está disponible en portafolios nuevos: Meta lo habilita tras unas semanas sin "
             "problemas de políticas, o antes si verificas el negocio (Configuración del negocio → Centro de "
             "seguridad → Verificación).",
    2016153: "Meta todavía no habilita los anuncios de visitas al perfil en esta cuenta publicitaria (pasa en "
             "cuentas nuevas o sin historial de gasto). Se habilita con el tiempo y el gasto, o pidiéndolo a la "
             "asistencia de Meta; mientras tanto usa visitas al perfil de Instagram o interacción con la publicación.",
}


STATUS_WORDS = {"ok": "arranca", "rejected": "rechazado", "setup": "requiere configuración", "skipped": "omitido",
                None: "por validar"}

RULE = ("Separate the platform metric from the business metric: a cheap click, conversation or lead is not a "
        "result until the CRM or the sales say so. Combos marked 'por validar' are not confirmed: say so, and "
        "offer the objectives lab (`vacho lab`) on a test ad account before using one in a real launch. "
        "'requiere configuración' means Meta accepts the combo once the page or account has a one-time setup: "
        "give the fix in plain words before a real launch.")


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


def suggest(goal: str | None) -> list[str]:
    words = set(_norm(goal).split())
    if not words:
        return []
    scored = [(len(words & set(kw.split())), obj) for obj, kw in KEYWORDS]
    return [obj for n, obj in sorted(scored, key=lambda x: -x[0]) if n]


def lab_dir(configs) -> Path:
    return Path(configs.data_dir) / "lab"


TESTED = ("ok", "rejected", "setup")
SOURCE_WORDS = {"vacho": "matriz de Vacho", "local": "tu laboratorio"}


def _better(new: dict, old: dict | None) -> bool:
    """A tested answer beats a skip (a skip only says this PC lacks a setting); among equals, the newest wins."""
    if old is None:
        return True
    tn, to = new.get("status") in TESTED, old.get("status") in TESTED
    return tn and not to or (tn == to and str(new.get("at") or "") > str(old.get("at") or ""))


def _setup(r: dict) -> dict:
    """Results saved before 0.45.2 recorded setup refusals as rejected: read them as setup."""
    if r.get("status") == "rejected" and r.get("subcode") in SETUP_SUBCODES:
        return {**r, "status": "setup", "fix": SETUP_SUBCODES[r["subcode"]]}
    if r.get("status") == "setup" and not r.get("fix") and r.get("subcode") in SETUP_SUBCODES:
        return {**r, "fix": SETUP_SUBCODES[r["subcode"]]}
    return r


def lab_results(configs, with_baseline: bool = True) -> dict[str, dict]:
    """Best lab answer per combo: Vacho's shipped matrix, then every lab client on this PC (newer wins)."""
    from .meta_matrix import baseline
    best: dict[str, dict] = {cid: _setup(r) for cid, r in baseline().items()} if with_baseline else {}
    d = lab_dir(configs)
    for p in sorted(d.glob("*.json")) if d.exists() else []:
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        for cid, r in (data.get("results") or {}).items():
            if isinstance(r, dict) and r.get("at"):
                r = _setup({**r, "source": "local", "lab_client": p.stem})
                if _better(r, best.get(cid)):
                    best[cid] = r
    return best


def _row(c: dict, r: dict | None) -> dict:
    out = {"id": c["id"], "destination": c["destination"], "optimization": c["optimization"],
           "needs": [NEED_WORDS[n] for n in c["needs"]], "status": STATUS_WORDS[(r or {}).get("status")]}
    if c.get("event"):
        out["event"] = c["event"]
    if c.get("note"):
        out["note"] = c["note"]
    if r:
        out["tested"] = {k: r[k] for k in ("at", "mode", "api_version", "code", "subcode", "message",
                                           "missing", "stored", "step", "fix") if r.get(k) not in (None, "", [], {})}
        if r.get("source") in SOURCE_WORDS:
            out["tested"]["source"] = SOURCE_WORDS[r["source"]]
    return out


def guide(reg, goal: str | None = None, client: str | None = None, objective: str | None = None) -> dict:
    """The objectives table with the lab's latest answer per combo, plus the client's context if any."""
    results = lab_results(reg.configs)
    objective = (objective or "").strip().upper() or None
    if objective and not objective.startswith("OUTCOME_"):
        objective = f"OUTCOME_{objective}"
    if objective and objective not in OBJECTIVES:
        from .errors import InputError
        raise InputError(f"Unknown objective '{objective}'. Use one of: {', '.join(OBJECTIVES)}.")
    objs = []
    for key, info in OBJECTIVES.items():
        if objective and key != objective:
            continue
        combos = [_row(c, results.get(c["id"])) for c in SEEDS if c["objective"] == key]
        objs.append({"objective": key, **info, "combos": combos})
    counts: dict[str, int] = {}
    for c in SEEDS:
        w = STATUS_WORDS[(results.get(c["id"]) or {}).get("status")]
        counts[w] = counts.get(w, 0) + 1
    out = {"objectives": objs, "counts": counts, "suggested": suggest(goal), "rule": RULE,
           "source": "Seed from Meta's official SDK enums (v27). Each answer comes from Vacho's matrix (tried on Vacho's own "
                     "test ad account, see vacho/meta_matrix.py) or from this PC's lab, whichever is newer; "
                     "'por validar' means nobody tried it yet."}
    if client is not None or goal:
        try:
            from .context import read_context
            ctx = read_context(reg, client)
            out["client_context"] = {k: ctx.get("sections", {}).get(k) for k in ("negocio", "canales", "resultado",
                                                                                  "restricciones")
                                     if ctx.get("sections", {}).get(k)}
            if not ctx.get("exists"):
                out["client_context_missing"] = "No context file: ask what the business sells and what counts as a result."
        except Exception:  # noqa: BLE001 - the guide works without a client
            pass
    return out
