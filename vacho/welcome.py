"""First steps: where this Vacho install stands and the one next step (`/vacho:empezar`).

Reads only file names, which variables are set (never their values), the local store's coverage
and whether the daily task exists. Calls no ad platform.
"""

from __future__ import annotations

from .config import ClientConfigs, Settings
from .errors import ConfigError

# Platform -> (label, variables that must all be set). Values are never read back out.
PLATFORMS = {
    "meta": ("Meta Ads", ("meta_access_token", "meta_ad_account_id")),
    "google_ads": ("Google Ads", ("gads_client_id", "gads_client_secret", "gads_refresh_token",
                                  "gads_customer_id")),
    "ga4": ("GA4", ("ga4_property_id",)),
    "crm": ("CRM (Respond.io o hoja de resultados)", ()),
}


def connections(s: Settings) -> dict[str, bool]:
    """Which platforms have their credentials filled in for this client (booleans only)."""
    out = {k: all(getattr(s, f) for f in fields) for k, (_, fields) in PLATFORMS.items() if fields}
    out["crm"] = bool(s.respondio_api_token or s.crm_sheet_id)
    return out


def _step(key: str, done: bool, title: str, how: str, *, optional: bool = False, detail=None) -> dict:
    out = {"key": key, "done": done, "title": title, "how": how}
    if optional:
        out["optional"] = True
    if detail is not None:
        out["detail"] = detail
    return out


def first_steps(configs: ClientConfigs, coverage: list[dict] | None, schedule_time: str | None,
                version: dict | None = None) -> dict:
    """Checklist of the install, in order, with the first pending required step as `next`."""
    root = configs.root
    has_env = (root / ".env").is_file()
    clients = configs.list_clients()
    steps = [_step("carpeta", has_env, "Carpeta de Vacho con su .env",
                   "Corre /vacho:setup (o el autoinstalador de crowbar.pe/vacho) para crear la carpeta.",
                   detail=str(root))]

    per_client: dict[str, dict] = {}
    names = clients or (["default"] if has_env else [])
    for name in names:
        try:
            per_client[name] = connections(configs.settings(name))
        except ConfigError:
            per_client[name] = {k: False for k in PLATFORMS}
    any_conn = {n: [k for k, ok in c.items() if ok] for n, c in per_client.items()}
    steps.append(_step("cliente", bool(clients) or bool(any_conn.get("default")), "Un cliente configurado (clients/<nombre>.env)",
                       "En /vacho:setup, dile el nombre del cliente: crea su perfil.",
                       detail=clients or None))
    steps.append(_step("cuentas", any(any_conn.values()), "Al menos una cuenta conectada (Meta, Google Ads, GA4 o CRM)",
                       "Sigue /vacho:setup o docs/CONECTAR.md: credenciales de solo lectura, nunca en el chat.",
                       detail={n: c for n, c in per_client.items()} or None))

    synced = {}
    for r in coverage or []:
        synced.setdefault(r.get("client"), set()).add(r.get("platform"))
    missing_sync = {n: sorted(set(c) - synced.get(n, set())) for n, c in any_conn.items() if c}
    missing_sync = {n: p for n, p in missing_sync.items() if p}
    steps.append(_step("datos", bool(synced) and not missing_sync, "Primer sync: datos en tu base local",
                       "Pídele a Claude «sincroniza <cliente>» o en la terminal: vacho sync --client <cliente>",
                       detail={"pendiente": missing_sync} if missing_sync else None))
    steps.append(_step("sync_diario", bool(schedule_time), "Sync diario automático",
                       "En la terminal, desde tu carpeta de Vacho: vacho schedule install --at 07:00",
                       detail=schedule_time))
    no_ctx = [n for n in names if not (configs.clients_dir / f"{n}.contexto.md").is_file()]
    steps.append(_step("contexto", bool(names) and not no_ctx,
                       "Ficha de contexto de cada cliente (quién responde, sus reglas y los flujos que ya existen)",
                       "Corre /vacho:contexto: unas preguntas y Claude la guarda. Guía con ejemplos: docs/CONTEXTO.md.",
                       detail={"sin_ficha": no_ctx} if no_ctx else None))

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
