"""First steps: where this Vacho install stands and the one next step (`/vacho:empezar`).

Reads only file names, which variables are set (never their values), the local store's coverage,
whether this month has a plan and an approved proposal (0.53) and whether the daily task exists. Calls no ad platform.
"""

from __future__ import annotations

from datetime import date

from .config import ClientConfigs, Settings
from .errors import ConfigError
from .month import has_plan, proposal, this_month

# Platform -> (label, variables that must all be set). Values are never read back out.
PLATFORMS = {
    "meta": ("Meta Ads", ("meta_access_token", "meta_ad_account_id")),
    "google_ads": ("Google Ads", ("gads_client_id", "gads_client_secret", "gads_refresh_token",
                                  "gads_customer_id")),
    "ga4": ("GA4", ("ga4_property_id",)),
    "gsc": ("Search Console", ("gsc_site_url",)),
    "crm": ("CRM (Respond.io o hoja de resultados)", ()),
}


def connections(s: Settings) -> dict[str, bool]:
    """Which platforms have their credentials filled in for this client (booleans only)."""
    out = {k: all(getattr(s, f) for f in fields) for k, (_, fields) in PLATFORMS.items() if fields}
    out["crm"] = bool(s.respondio_api_token or s.crm_sheets)
    return out


def _step(key: str, done: bool, title: str, how: str, *, optional: bool = False, detail=None) -> dict:
    out = {"key": key, "done": done, "title": title, "how": how}
    if optional:
        out["optional"] = True
    if detail is not None:
        out["detail"] = detail
    return out


def first_steps(configs: ClientConfigs, coverage: list[dict] | None, schedule_time: str | None,
                version: dict | None = None, today: date | None = None) -> dict:
    """Checklist of the install, in order, with the first pending required step as `next`."""
    root = configs.root
    has_env = (root / ".env").is_file()
    tz = {}
    clients = []
    for n in configs.list_clients():  # lab profiles are test accounts, not clients
        try:
            s = configs.settings(n)
        except ConfigError:
            clients.append(n)
            continue
        if not s.is_lab:
            clients.append(n)
            tz[n] = s.timezone
    steps = [_step("carpeta", has_env, "Carpeta de Vacho con su .env",
                   "Corre /vacho:setup (o el autoinstalador de crowbar.pe/vacho) para crear la carpeta.",
                   detail=str(root))]

    per_client: dict[str, dict] = {}
    names = clients or (["default"] if has_env else [])
    for name in names:
        try:
            s = configs.settings(name)
            per_client[name] = connections(s)
            tz.setdefault(name, s.timezone)
        except ConfigError:
            per_client[name] = {k: False for k in PLATFORMS}
    any_conn = {n: [k for k, ok in c.items() if ok] for n, c in per_client.items()}
    steps.append(_step("cliente", bool(clients) or bool(any_conn.get("default")), "Un cliente configurado (clients/<nombre>.env)",
                       "En /vacho:setup dile el nombre del cliente, o créalo en `vacho conectar`.",
                       detail=clients or None))
    steps.append(_step("cuentas", any(any_conn.values()), "Al menos una cuenta conectada (Meta, Google Ads, GA4 o CRM)",
                       "Corre `vacho conectar`: una página en tu navegador donde pegas cada clave de solo lectura, se prueba y se guarda (nunca en el chat). Cómo crear cada clave: docs/CONECTAR.md.",
                       detail={n: c for n, c in per_client.items()} or None))

    synced = {}
    for r in coverage or []:
        synced.setdefault(r.get("client"), set()).add(r.get("platform"))
    missing_sync = {n: sorted(set(c) - synced.get(n, set())) for n, c in any_conn.items() if c}
    missing_sync = {n: p for n, p in missing_sync.items() if p}
    steps.append(_step("datos", bool(synced) and not missing_sync, "Primer sync: datos en tu base local",
                       "Pídele a Claude «sincroniza <cliente>» o en la terminal: vacho sync --client <cliente>",
                       detail={"pendiente": missing_sync} if missing_sync else None))
    no_ctx = [n for n in names if not (configs.clients_dir / f"{n}.contexto.md").is_file()]
    steps.append(_step("contexto", bool(names) and not no_ctx,
                       "Ficha de contexto de cada cliente (quién responde, sus reglas y los flujos que ya existen)",
                       "Corre /vacho:contexto: unas preguntas y Claude la guarda. Guía con ejemplos: docs/CONTEXTO.md.",
                       detail={"sin_ficha": no_ctx} if no_ctx else None))

    ads = [n for n in names if per_client.get(n, {}).get("meta") or per_client.get(n, {}).get("google_ads")]
    month = {n: this_month(tz.get(n) or "America/Lima", today) for n in ads}
    no_plan = [n for n in ads if not has_plan(root, n, month[n])]
    no_prop = [n for n in ads if not proposal(root, n, month[n])]
    when = sorted(set(month.values()))
    steps.append(_step("plan_mes", bool(ads) and not no_plan, "Plan del mes: presupuesto por plataforma",
                       "Si usas el portal de CROWBAR, cárgalo ahí. Si no, dile a Claude «el plan de <cliente> este "
                       "mes es X en Meta y Y en Google» y lo guarda en tu PC.",
                       optional=not ads, detail=({"mes": when[0] if len(when) == 1 else when, "sin_plan": no_plan}
                                                 if no_plan else None)))
    steps.append(_step("armar_mes", bool(ads) and not no_prop,
                       "Armar el mes: qué correr en cada plataforma, aprobado por ti",
                       "Pídele a Claude «arma el mes de <cliente>»: cruza el plan con lo que cuenta como resultado "
                       "en la ficha y propone objetivo y puja por plataforma. Con tu «sí» guarda la propuesta.",
                       optional=not ads, detail={"sin_propuesta": no_prop} if no_prop else None))
    steps.append(_step("sync_diario", bool(schedule_time), "Sync diario automático",
                       "En la terminal, desde tu carpeta de Vacho: vacho schedule install --at 07:00",
                       detail=schedule_time))

    no_aud = []
    for n in ads:
        try:
            s = configs.settings(n)
        except ConfigError:
            continue
        if not (s.target_ages or s.target_gender or s.target_places):
            no_aud.append(n)
    if ads:
        steps.append(_step("publico", not no_aud, "Público del negocio: edades, género y ubicaciones (opcional)",
                           "Dile a Claude a quién le vende cada cliente («mujeres de 25 a 45 en Lima»): lo guarda en "
                           "su perfil y el parte avisa cuando el gasto se va fuera de ese público.", optional=True,
                           detail={"sin_publico": no_aud} if no_aud else None))
    web = [n for n in names if per_client.get(n, {}).get("ga4") or per_client.get(n, {}).get("google_ads")]
    no_gsc = [n for n in web if not per_client.get(n, {}).get("gsc")]
    if web:
        steps.append(_step("search_console", not no_gsc, "Search Console: qué búsquedas de Google traen gente gratis (opcional)",
                           "Corre `vacho google-auth` otra vez (ahora pide también Search Console) y pon la propiedad en "
                           "`vacho conectar` → Google, o dile a Claude «conecta Search Console de <cliente>».",
                           optional=True, detail={"sin_search_console": no_gsc} if no_gsc else None))
    no_sheet = []
    for n in ads:
        try:
            s = configs.settings(n)
        except ConfigError:
            continue
        if not (s.crm_sheets or s.crm_won_stages):
            no_sheet.append(n)
    if ads:
        steps.append(_step("hoja_seguimiento", not no_sheet,
                           "Hoja de seguimiento: dónde anota el negocio sus citas, ventas o matrículas (opcional)",
                           "Si el negocio las anota en una Google Sheet, dile a Claude «esta es la hoja de seguimiento de "
                           "<cliente>» con su link, o pégalo en `vacho conectar`. Vacho reconoce las columnas y calcula "
                           "cuánto cuesta cada resultado real. Guía: docs/GUIA.md, sección CRM.",
                           optional=True, detail={"sin_hoja": no_sheet} if no_sheet else None))
    steps.append(_step("portal", bool(configs.base.get("VACHO_PUBLISH_KEY")), "Portal de clientes (opcional)",
                       "Solo si trabajas con CROWBAR: pide una llave de publicación y ponla en el .env de la carpeta.",
                       optional=True))
    if version:
        steps.append(_step("version", version.get("up_to_date") is not False,
                           f"Vacho al día (canal {version.get('channel', 'estable')})",
                           "En la terminal, desde tu carpeta de Vacho: vacho update",
                           optional=True, detail={k: version.get(k) for k in ("installed", "latest")}))

    pending = [s for s in steps if not s["done"] and not s.get("optional")]
    done = sum(1 for s in steps if s["done"] and not s.get("optional"))
    total = sum(1 for s in steps if not s.get("optional"))
    out = {"progress": f"{done}/{total}", "ready": not pending, "steps": steps,
           "next": pending[0] if pending else None}
    if not pending:
        first = clients[0] if clients else "tu cliente"
        out["try"] = [f"¿Cómo van las campañas de {first}?", f"Reporte semanal de {first}",
                      f"Audita las UTMs de {first}", "¿Qué anuncios tienen fatiga creativa?"]
    return out
