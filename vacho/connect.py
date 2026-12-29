"""`vacho conectar`: connect the accounts in one local browser page, without pasting keys into a chat.

Decisions:
- A small web server on 127.0.0.1 only, with a random key in every path: other sites and other
  people on the network cannot reach it, and a page from another site cannot post to it (the key,
  the Host and the Origin are all checked).
- Keys go from the page straight into the .env files, the same ones `/vacho:setup` uses. The page and
  this command never show a key back: only whether it is saved and what the platform answered
  (account name, currency), so nothing ends up in a terminal log or in a chat with Claude.
- Every key is tried before it is saved. A Meta token that can change campaigns (ads_management) is
  refused: Vacho reads with a read-only token, and changes go through a separate token.
- Google uses the same login as `vacho google-auth` (a browser tab opens on Google's own page).
- It stops when the person clicks «Listo» or after 20 minutes without use.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qs

from .config import CLIENT_RE, ClientConfigs, env_values
from .errors import VachoError
from .google_auth import authorize, read_oauth_client, upsert_env

OAUTH_FILE = "secrets/google-oauth-client.json"
IDLE_SECONDS = 20 * 60
MAX_BODY = 64 * 1024
TOKEN_RE = re.compile(r"^[A-Za-z0-9_.\-|=:+/]{20,600}$")
SECRET_RE = re.compile(r"^[0-9a-fA-F]{32}$")  # a Meta app secret

# Where each key is created (also in docs/CONECTAR.md).
LINKS = {
    "meta": "https://business.facebook.com/latest/settings/system_users",
    "respondio": "https://app.respond.io/space/settings/integrations/developer-api",
    "ga4": "https://analytics.google.com/analytics/web/#/a/admin",
    "ads": "https://ads.google.com/aw/overview",
}


class ConnectError(Exception):
    """A message for the person, in their language (already translated)."""


# ---------------------------------------------------------------- checks (real calls, injectable)

def check_meta(token: str, account: str, app_secret: str | None = None, version: str = "v24.0") -> dict:
    """Reads the ad account's name with the token; refuses tokens that can change campaigns."""
    from .sources.meta_http import MetaReadClient
    c = MetaReadClient(token, app_secret, version)
    info = c.get(f"act_{account}", {"fields": "name,currency"})
    perms = None
    try:
        perms = {p.get("permission") for p in c.get("me/permissions").get("data", [])
                 if p.get("status") == "granted"}
    except Exception:  # some system-user tokens cannot list their permissions; the account read is enough
        perms = None
    return {"name": info.get("name") or f"act_{account}", "currency": info.get("currency"),
            "can_write": bool(perms and "ads_management" in perms)}


def check_respondio(token: str) -> dict:
    from .sources.crm import RespondioSource
    users = RespondioSource(token).users()
    return {"users": len(users)}


def check_sheet(root: Path, client: str, link: str) -> dict:
    """Looks at the results sheet, saves it if a tab can be read, and says which tabs count."""
    from .registry import Registry
    from .results_sheet import setup
    return setup(Registry(ClientConfigs(root)), client, link, confirm=True)


def check_google(client_id: str, client_secret: str, refresh_token: str) -> dict:
    """Asks Google for a fresh access token with the saved login (says nothing about which accounts it sees)."""
    import requests
    r = requests.post("https://oauth2.googleapis.com/token", timeout=30, data={
        "grant_type": "refresh_token", "client_id": client_id, "client_secret": client_secret,
        "refresh_token": refresh_token})
    if r.status_code != 200:
        try:
            err = r.json().get("error") or r.status_code
        except ValueError:
            err = r.status_code
        raise RuntimeError(f"Google: {err}")
    return {"ok": True}


def gsc_site(raw: str):
    """0.59: a Search Console property as Search Console writes it. '' = not given, False = not valid.
    «tudominio.com» alone becomes the domain property sc-domain:tudominio.com; a URL prefix keeps its final slash."""
    v = raw.strip()
    if not v:
        return ""
    if v.lower().startswith("sc-domain:"):
        dom = v.split(":", 1)[1].strip().lower()
        return f"sc-domain:{dom}" if re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", dom) else False
    if re.match(r"^https?://", v, re.I):
        return v if v.endswith("/") else v + "/"
    if re.fullmatch(r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}", v):
        return f"sc-domain:{v.lower().removeprefix('www.')}"
    return False


def _has_tracker(env: dict) -> bool:
    """The monthly launch reads (and writes) the tracker sheet and takes its pieces from Drive."""
    return bool((env.get("TRACKER_SHEET_ID") or "").strip()) or (
        (env.get("META_LAUNCH_ENABLED") or "").strip().lower() in ("1", "true", "yes", "on"))


def _has_sheet(env: dict) -> bool:
    return any((v or "").strip() for k, v in env.items() if re.fullmatch(r"CRM_SHEET_(\d_)?ID", k))


def _ads_id(v: str | None) -> str | None:
    d = re.sub(r"\D", "", v or "")
    return f"{d[:3]}-{d[3:6]}-{d[6:]}" if len(d) == 10 else (d or None)


# ---------------------------------------------------------------- texts

T = {
    "es": {
        "title": "Conectar cuentas", "lead": "Pega aquí tus claves: van directo a tu computadora, no al chat.",
        "client": "Cliente", "new_client": "Nuevo cliente (nombre corto: minúsculas, números, _ o -)",
        "create": "Crear", "saved": "Guardado", "missing": "Falta", "save": "Probar y guardar",
        "meta_h": "Meta Ads", "meta_p": "Token de solo lectura (permiso ads_read) y el ID de la cuenta publicitaria.",
        "meta_token": "Token", "meta_account": "ID de la cuenta publicitaria (act_… o solo números)",
        "meta_secret": "Clave secreta de la app (opcional; Configuración de la app → Básica)",
        "write_h": "Cambios desde Vacho (opcional)", "write_p": "Para pausar, prender o mover presupuestos. Va con otro token, con permiso ads_management, para que leer y cambiar usen llaves distintas. Vacho te muestra el antes y el después y espera tu «sí».",
        "write_token": "Token para hacer cambios",
        "e_secret": "La clave secreta guardada es de otra app. Pega la clave secreta de la app que creó este token (Configuración de la app → Básica).",
        "e_secret_bad": "Eso no parece una clave secreta: son 32 letras y números.",
        "e_write_first": "Primero guarda el token de lectura y la cuenta.", "e_write_same": "Es el mismo token de lectura. Para los cambios genera otro.",
        "e_write_perm": "No veo el permiso ads_management en este token: genera uno que lo tenga.",
        "ok_write": "Listo: Vacho puede proponer cambios en «{name}».", "write_off": " Falta encenderlos en esta computadora: pon VACHO_ENABLE_WRITES=true en el archivo .env de tu carpeta de Vacho y reinicia Claude.",
        "google_h": "Google Ads, GA4 y Search Console", "google_p": "Inicia sesión con tu correo de Google: se abre la página de Google en otra pestaña.",
        "google_file": "Archivo de la app de Google (.json)", "google_file_p": "Te lo da tu agencia, o lo creas con la guía docs/CONECTAR.md.",
        "google_login": "Conectar Google", "google_wait": "Esperando a Google en la otra pestaña…",
        "google_ok": "Google conectado", "ga4": "ID de la propiedad de GA4 (solo números)",
        "ads": "ID de la cuenta de Google Ads (123-456-7890)",
        "scopes": "Permisos", "s_ads": "Google Ads", "s_ga4": "GA4", "s_sheets": "Hoja de seguimiento (Sheets)", "s_drive": "Drive, solo lectura",
        "s_gsc": "Search Console", "gsc": "Propiedad de Search Console (sc-domain:tudominio.com o https://www.tudominio.com/)",
        "e_gsc": "La propiedad de Search Console va como sc-domain:tudominio.com o https://www.tudominio.com/",
        "rio_h": "Respond.io", "rio_p": "Token de la Developer API. Vacho solo lee contactos y etapas.",
        "rio_token": "Token",
        "sheet_h": "Hoja de seguimiento", "sheet_p": "Opcional. La Google Sheet donde el negocio anota qué pasó con cada contacto: citas, ventas, matrículas, lo que use. Vacho solo la lee y reconoce las columnas. Antes conecta Google con el permiso «Hoja de seguimiento».",
        "sheet_link": "Link de la hoja", "optional": "Opcional", "sheet_b": "Revisar y guardar",
        "ok_sheet": "Hoja conectada. Cuento: {tabs}.", "ok_sheet_kept": "La hoja anterior se queda para la historia.",
        "sheet_results": "resultado final", "sheet_rows": "filas", "sheet_unclear": "No conté {tabs}: dile a Claude si alguna cuenta.",
        "e_sheet": "No pude usar esa hoja", "t_sheet_ok": "Se puede leer.",
        "where": "Dónde se saca", "done": "Listo, cerrar",
        "closed": "Listo. Puedes cerrar esta pestaña y volver a Claude.",
        "e_client": "Elige o crea un cliente primero.", "e_name": "Nombre no válido: usa minúsculas, números, _ o -.",
        "e_token": "Eso no parece un token: revisa que lo copiaste completo.",
        "e_account": "El ID de la cuenta son solo números (con o sin act_).",
        "e_write": "Este token puede cambiar campañas (ads_management). Vacho necesita uno solo de lectura (ads_read): genera otro.",
        "e_meta": "Meta no aceptó el token o la cuenta", "e_rio": "Respond.io no aceptó el token",
        "e_file": "Ese archivo no es el de una app de escritorio de Google", "e_ids": "Revisa los números: solo dígitos.",
        "e_google": "Google no terminó la conexión", "e_busy": "Ya hay una conexión con Google en curso.",
        "ok_meta": "Cuenta «{name}» ({currency}) conectada.", "ok_rio": "Respond.io conectado ({users} usuarios en el espacio).",
        "ok_ids": "Guardado.", "ok_file": "Archivo de la app guardado.", "save_ids": "Guardar",
        "test": "Probar lo guardado", "testing": "Probando con cada plataforma…", "now": "Guardado ahora:",
        "t_ok": "Funciona", "t_bad": "No funciona", "t_warn": "Revisar",
        "t_meta_ok": "Cuenta «{name}» ({currency}), solo lectura.",
        "t_meta_write": "Cuenta «{name}»: este token puede cambiar campañas. Cámbialo por uno solo de lectura (ads_read).",
        "t_google_ok": "El inicio de sesión de Google sigue vigente.", "t_rio_ok": "Responde ({users} usuarios en el espacio).",
        "t_none": "Nada guardado todavía.",
        "in_use": "Ya en uso: {list}. Si desmarcas uno, esos clientes lo pierden al volver a conectar Google: el inicio de sesión es uno para todos.",
        "in": "en",
        "google_own": "Este cliente entra con su propio correo de Google. «Conectar Google» es el inicio de sesión de los demás clientes: no lo toques para este.",
    },
    "en": {
        "title": "Connect accounts", "lead": "Paste your keys here: they go straight to your computer, not to the chat.",
        "client": "Client", "new_client": "New client (short name: lowercase, numbers, _ or -)",
        "create": "Create", "saved": "Saved", "missing": "Missing", "save": "Test and save",
        "meta_h": "Meta Ads", "meta_p": "A read-only token (ads_read permission) and the ad account ID.",
        "meta_token": "Token", "meta_account": "Ad account ID (act_… or just the numbers)",
        "meta_secret": "App secret (optional; App settings → Basic)",
        "write_h": "Changes from Vacho (optional)", "write_p": "To pause, turn on or move budgets. It uses another token, with the ads_management permission, so reading and changing have separate keys. Vacho shows you the before and after and waits for your “yes”.",
        "write_token": "Token to make changes",
        "e_secret": "The saved app secret belongs to another app. Paste the secret of the app that created this token (App settings → Basic).",
        "e_secret_bad": "That doesn't look like an app secret: it has 32 letters and numbers.",
        "e_write_first": "Save the read token and the account first.", "e_write_same": "That is the same read token. Generate another one for changes.",
        "e_write_perm": "I can't see the ads_management permission in this token: generate one that has it.",
        "ok_write": "Done: Vacho can propose changes in «{name}».", "write_off": " They still need to be turned on on this computer: set VACHO_ENABLE_WRITES=true in the .env file of your Vacho folder and restart Claude.",
        "google_h": "Google Ads, GA4 and Search Console", "google_p": "Sign in with your Google account: Google's page opens in another tab.",
        "google_file": "Google app file (.json)", "google_file_p": "Your agency gives it to you, or you create it with docs/CONECTAR.md.",
        "google_login": "Connect Google", "google_wait": "Waiting for Google in the other tab…",
        "google_ok": "Google connected", "ga4": "GA4 property ID (numbers only)",
        "ads": "Google Ads account ID (123-456-7890)",
        "scopes": "Permissions", "s_ads": "Google Ads", "s_ga4": "GA4", "s_sheets": "Results sheet (Sheets)", "s_drive": "Drive, read-only",
        "s_gsc": "Search Console", "gsc": "Search Console property (sc-domain:yourdomain.com or https://www.yourdomain.com/)",
        "e_gsc": "The Search Console property is written sc-domain:yourdomain.com or https://www.yourdomain.com/",
        "rio_h": "Respond.io", "rio_p": "Developer API token. Vacho only reads contacts and stages.",
        "rio_token": "Token",
        "sheet_h": "Results sheet", "sheet_p": "Optional. The Google Sheet where the business writes down what happened with each contact: bookings, sales, enrolments, whatever it uses. Vacho only reads it and finds the columns. First connect Google with the «Results sheet» permission.",
        "sheet_link": "Sheet link", "optional": "Optional", "sheet_b": "Check and save",
        "ok_sheet": "Sheet connected. Counting: {tabs}.", "ok_sheet_kept": "The previous sheet stays for its history.",
        "sheet_results": "final result", "sheet_rows": "rows", "sheet_unclear": "Not counted: {tabs}. Tell Claude if any of them counts.",
        "e_sheet": "I could not use that sheet", "t_sheet_ok": "It can be read.",
        "where": "Where to get it", "done": "Done, close",
        "closed": "Done. You can close this tab and go back to Claude.",
        "e_client": "Choose or create a client first.", "e_name": "Invalid name: use lowercase, numbers, _ or -.",
        "e_token": "That doesn't look like a token: check you copied all of it.",
        "e_account": "The account ID is just numbers (with or without act_).",
        "e_write": "This token can change campaigns (ads_management). Vacho needs a read-only one (ads_read): create another.",
        "e_meta": "Meta did not accept the token or the account", "e_rio": "Respond.io did not accept the token",
        "e_file": "That file is not a Google desktop app file", "e_ids": "Check the numbers: digits only.",
        "e_google": "Google did not finish the connection", "e_busy": "A Google connection is already running.",
        "ok_meta": "Account «{name}» ({currency}) connected.", "ok_rio": "Respond.io connected ({users} users in the space).",
        "ok_ids": "Saved.", "ok_file": "App file saved.", "save_ids": "Save",
        "test": "Test what's saved", "testing": "Testing with each platform…", "now": "Saved now:",
        "t_ok": "Works", "t_bad": "Not working", "t_warn": "Check",
        "t_meta_ok": "Account «{name}» ({currency}), read-only.",
        "t_meta_write": "Account «{name}»: this token can change campaigns. Replace it with a read-only one (ads_read).",
        "t_google_ok": "The Google login is still valid.", "t_rio_ok": "It answers ({users} users in the space).",
        "t_none": "Nothing saved yet.",
        "in_use": "Already in use: {list}. If you untick one, those clients lose it when you connect Google again: there is one login for all of them.",
        "in": "for",
        "google_own": "This client signs in with its own Google user. “Connect Google” is the login of your other clients: leave it alone for this one.",
    },
}


def _private(path: Path) -> None:
    if os.name != "nt":
        try:
            path.chmod(0o600)
        except OSError:
            pass


def _clean_err(exc: Exception) -> str:
    """The platform's reason, without anything that looks like a key."""
    msg = str(getattr(exc, "message", None) or exc)
    msg = re.sub(r"[A-Za-z0-9_\-]{30,}", "…", msg)
    return msg[:240]


# ---------------------------------------------------------------- the app (no sockets: easy to test)

class ConnectApp:
    def __init__(self, root: Path, lang: str = "es", client: str | None = None,
                 meta_check: Callable = check_meta, respondio_check: Callable = check_respondio,
                 google_login: Callable | None = None, key: str | None = None,
                 google_check: Callable = check_google, sheet_check: Callable = check_sheet):
        self.root = Path(root).resolve()
        self.lang = lang if lang in T else "es"
        self.t = T[self.lang]
        self.key = key or secrets.token_urlsafe(24)
        self.client = client
        self.meta_check, self.respondio_check = meta_check, respondio_check
        self.google_check, self.sheet_check = google_check, sheet_check
        self.google_login = google_login or (lambda only: authorize(self.root, OAUTH_FILE, None, only=only))
        self.google = {"state": "idle", "error": None}
        self.done = threading.Event()
        self.touched = time.monotonic()
        self._lock = threading.Lock()

    # --- helpers
    def _configs(self) -> ClientConfigs:
        return ClientConfigs(self.root)

    def _client_file(self, name: str) -> Path:
        return self._configs().clients_dir / f"{name}.env"

    def _need_client(self, name: str | None) -> str:
        name = (name or self.client or "").strip().lower()
        if not name or not CLIENT_RE.match(name) or not self._client_file(name).is_file():
            raise ConnectError(self.t["e_client"])
        self.client = name
        return name

    def _save(self, path: Path, values: dict[str, str]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock:
            upsert_env(path, values)
        _private(path)

    def _in_use(self, clients: list[str]) -> dict[str, list[str]]:
        """Which clients use each Google permission. One login serves every client and a new one replaces it with
        only what is asked, so whatever any client already uses must be asked again. Drive has no box on the page:
        it goes along on its own when a client launches from a tracker (0.60.1)."""
        in_use: dict[str, list[str]] = {"ads": [], "ga4": [], "sheets": [], "gsc": [], "drive": []}
        for c in clients:
            cv = env_values(self._client_file(c))
            if (cv.get("GOOGLE_ADS_REFRESH_TOKEN") or "").strip():
                continue  # signs in with its own Google user (0.60.2): the shared login does not serve it
            for scope, key in (("ads", "GOOGLE_ADS_CUSTOMER_ID"), ("ga4", "GA4_PROPERTY_ID"), ("gsc", "GSC_SITE_URL")):
                if (cv.get(key) or "").strip():
                    in_use[scope].append(c)
            tracker = _has_tracker(cv)
            if _has_sheet(cv) or tracker:
                in_use["sheets"].append(c)
            if tracker:
                in_use["drive"].append(c)
        return in_use

    # --- state (booleans and names only, never a key)
    def state(self) -> dict:
        cfg = self._configs()
        clients = cfg.list_clients()
        name = self.client if self.client in clients else (clients[0] if len(clients) == 1 else None)
        self.client = name
        root_env = env_values(self.root / ".env")
        out = {"clients": clients, "client": name, "google": dict(self.google),
               "google_file": (self.root / OAUTH_FILE).is_file(),
               "google_login": bool(root_env.get("GOOGLE_ADS_REFRESH_TOKEN")),
               "links": LINKS}
        out["in_use"] = self._in_use(clients)
        if name:
            v = env_values(self._client_file(name))
            out["google_own"] = bool((v.get("GOOGLE_ADS_REFRESH_TOKEN") or "").strip())
            out["status"] = {
                "meta": bool(v.get("META_ACCESS_TOKEN") and v.get("META_AD_ACCOUNT_ID")),
                "write": bool(v.get("META_WRITE_ACCESS_TOKEN")),
                "respondio": bool(v.get("RESPONDIO_API_TOKEN")),
                "ga4": bool(v.get("GA4_PROPERTY_ID")),
                "ads": bool(v.get("GOOGLE_ADS_CUSTOMER_ID")),
                "sheet": _has_sheet(v),
                "gsc": bool(v.get("GSC_SITE_URL")),
            }
            acc = re.sub(r"^act_", "", (v.get("META_AD_ACCOUNT_ID") or "").strip())
            # IDs are not secrets: showing them tells the person which account is connected
            out["ids"] = {"meta": f"act_{acc}" if acc else None, "ga4": (v.get("GA4_PROPERTY_ID") or "").strip() or None,
                          "ads": _ads_id(v.get("GOOGLE_ADS_CUSTOMER_ID")),
                          "gsc": (v.get("GSC_SITE_URL") or "").strip() or None}
        return out

    # --- actions
    def new_client(self, body: dict) -> dict:
        name = str(body.get("name") or "").strip().lower()
        if not CLIENT_RE.match(name) or name == "default":
            raise ConnectError(self.t["e_name"])
        path = self._client_file(name)
        if not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# Perfil creado con `vacho conectar`. Todas las opciones: clients/_template.env.example\n",
                            encoding="utf-8")
            _private(path)
        self.client = name
        return {"ok": True}

    def meta(self, body: dict) -> dict:
        name = self._need_client(body.get("client"))
        token = str(body.get("token") or "").strip()
        account = re.sub(r"^act_", "", str(body.get("account") or "").strip())
        if not TOKEN_RE.match(token):
            raise ConnectError(self.t["e_token"])
        if not account.isdigit():
            raise ConnectError(self.t["e_account"])
        secret = str(body.get("secret") or "").strip()
        if secret and not SECRET_RE.match(secret):
            raise ConnectError(self.t["e_secret_bad"])
        info = self._try_meta(name, token, account, secret)
        if info.get("can_write"):
            raise ConnectError(self.t["e_write"])
        self._save(self._client_file(name), {"META_ACCESS_TOKEN": token, "META_AD_ACCOUNT_ID": account,
                                             **({"META_APP_SECRET": secret} if secret else {})})
        return {"ok": True, "message": self.t["ok_meta"].format(name=info.get("name"),
                                                                currency=info.get("currency") or "—")}

    def _try_meta(self, name: str, token: str, account: str, secret: str = "") -> dict:
        """The account behind a token. Each business has its own app: its secret goes in the client's profile, and
        the one in the root .env may belong to another client's app (Meta then refuses the token)."""
        s = self._configs().settings(name)
        try:
            return self.meta_check(token, account, secret or s.meta_app_secret or None, s.meta_api_version or "v24.0")
        except Exception as exc:
            if "appsecret_proof" in str(exc):
                raise ConnectError(self.t["e_secret"]) from None
            raise ConnectError(f"{self.t['e_meta']}: {_clean_err(exc)}") from None

    def meta_write(self, body: dict) -> dict:
        """0.60.1: the second key, the one that can change campaigns. Never the read one."""
        name = self._need_client(body.get("client"))
        token = str(body.get("token") or "").strip()
        if not TOKEN_RE.match(token):
            raise ConnectError(self.t["e_token"])
        s = self._configs().settings(name)
        if not (s.meta_access_token and s.meta_ad_account_id):
            raise ConnectError(self.t["e_write_first"])
        if token == s.meta_access_token:
            raise ConnectError(self.t["e_write_same"])
        info = self._try_meta(name, token, re.sub(r"^act_", "", s.meta_ad_account_id))
        if not info.get("can_write"):
            raise ConnectError(self.t["e_write_perm"])
        self._save(self._client_file(name), {"META_WRITE_ACCESS_TOKEN": token})
        return {"ok": True, "message": self.t["ok_write"].format(name=info.get("name")) +
                ("" if s.enable_writes else self.t["write_off"])}

    def respondio(self, body: dict) -> dict:
        name = self._need_client(body.get("client"))
        token = str(body.get("token") or "").strip()
        if not TOKEN_RE.match(token):
            raise ConnectError(self.t["e_token"])
        try:
            info = self.respondio_check(token)
        except Exception as exc:
            raise ConnectError(f"{self.t['e_rio']}: {_clean_err(exc)}") from None
        self._save(self._client_file(name), {"RESPONDIO_API_TOKEN": token})
        return {"ok": True, "message": self.t["ok_rio"].format(users=info.get("users", "?"))}

    def sheet(self, body: dict) -> dict:
        name = self._need_client(body.get("client"))
        try:
            info = self.sheet_check(self.root, name, str(body.get("link") or ""))
        except Exception as exc:
            raise ConnectError(f"{self.t['e_sheet']}: {_clean_err(exc)}") from None
        if not info.get("ok"):
            raise ConnectError(f"{self.t['e_sheet']}: {info.get('problem') or ''}")
        t = self.t
        used = [f"{x['tab']} ({t['sheet_results'] if x['use'] == 'results' else str(x['rows']) + ' ' + t['sheet_rows']})"
                for x in info["tabs"] if x["use"]]
        unclear = [x["tab"] for x in info["tabs"] if not x["use"] and "columns" in x]
        parts = [t["ok_sheet"].format(tabs=", ".join(used))]
        if unclear:
            parts.append(t["sheet_unclear"].format(tabs=", ".join(unclear)))
        if info.get("previous_sheets"):
            parts.append(t["ok_sheet_kept"])
        return {"ok": True, "message": " ".join(parts)}

    def google_file(self, body: dict) -> dict:
        text = str(body.get("json") or "")
        if len(text) > 20000:
            raise ConnectError(self.t["e_file"])
        path = self.root / OAUTH_FILE
        tmp = path.with_suffix(".tmp")
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text, encoding="utf-8")
        try:
            read_oauth_client(tmp)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise ConnectError(self.t["e_file"]) from None
        tmp.replace(path)
        _private(path)
        return {"ok": True, "message": self.t["ok_file"]}

    def google_start(self, body: dict) -> dict:
        only = ",".join(k for k in ("ads", "ga4", "sheets", "gsc") if body.get(k)) or "ads,ga4"
        if self._in_use(self._configs().list_clients())["drive"]:
            only += ",drive"
        if not (self.root / OAUTH_FILE).is_file():
            raise ConnectError(self.t["e_file"])
        with self._lock:
            if self.google["state"] == "waiting":
                raise ConnectError(self.t["e_busy"])
            self.google = {"state": "waiting", "error": None}

        def run():
            try:
                self.google_login(only)
                self.google = {"state": "ok", "error": None}
            except Exception as exc:
                self.google = {"state": "error", "error": f"{self.t['e_google']}: {_clean_err(exc)}"}
        threading.Thread(target=run, daemon=True).start()
        return {"ok": True, "message": self.t["google_wait"]}

    def google_ids(self, body: dict) -> dict:
        name = self._need_client(body.get("client"))
        ga4 = str(body.get("ga4") or "").strip()
        ads = re.sub(r"[\s-]", "", str(body.get("ads") or ""))
        gsc = gsc_site(str(body.get("gsc") or ""))
        if gsc is False:
            raise ConnectError(self.t["e_gsc"])
        if (ga4 and not ga4.isdigit()) or (ads and not ads.isdigit()) or not (ga4 or ads or gsc):
            raise ConnectError(self.t["e_ids"])
        values = {}
        if gsc:
            values["GSC_SITE_URL"] = gsc
        if ga4:
            values["GA4_PROPERTY_ID"] = ga4
        if ads:
            values["GOOGLE_ADS_CUSTOMER_ID"] = ads
            old = env_values(self._client_file(name))
            if (old.get("GOOGLE_ADS_REFRESH_TOKEN") or "").strip() and _ads_id(old.get("GOOGLE_ADS_LOGIN_CUSTOMER_ID")) == \
                    _ads_id(old.get("GOOGLE_ADS_CUSTOMER_ID")):
                values["GOOGLE_ADS_LOGIN_CUSTOMER_ID"] = ads  # its own login enters straight to the account
        self._save(self._client_file(name), values)
        return {"ok": True, "message": self.t["ok_ids"]}

    def test_saved(self, body: dict) -> dict:
        """Tries every saved key with its platform; answers only works / check / not working."""
        name = self._need_client(body.get("client"))
        s = self._configs().settings(name)
        t, res = self.t, {}
        if s.meta_access_token and s.meta_ad_account_id:
            try:
                info = self.meta_check(s.meta_access_token, re.sub(r"^act_", "", s.meta_ad_account_id),
                                       s.meta_app_secret or None, s.meta_api_version or "v24.0")
                warn = bool(info.get("can_write"))
                res["meta"] = {"ok": not warn, "warn": warn,
                               "message": (t["t_meta_write"] if warn else t["t_meta_ok"]).format(
                                   name=info.get("name"), currency=info.get("currency") or "—")}
            except Exception as exc:
                res["meta"] = {"ok": False, "message": f"{t['e_meta']}: {_clean_err(exc)}"}
        if s.meta_write_access_token and s.meta_ad_account_id:
            try:
                info = self.meta_check(s.meta_write_access_token, re.sub(r"^act_", "", s.meta_ad_account_id),
                                       s.meta_app_secret or None, s.meta_api_version or "v24.0")
                ok = bool(info.get("can_write"))
                res["write"] = {"ok": ok, "message": t["e_write_perm"] if not ok else t["ok_write"].format(
                    name=info.get("name")) + ("" if s.enable_writes else t["write_off"])}
            except Exception as exc:
                res["write"] = {"ok": False, "message": f"{t['e_meta']}: {_clean_err(exc)}"}
        if s.gads_client_id and s.gads_client_secret and s.gads_refresh_token:
            try:
                self.google_check(s.gads_client_id, s.gads_client_secret, s.gads_refresh_token)
                res["google"] = {"ok": True, "message": t["t_google_ok"]}
            except Exception as exc:
                res["google"] = {"ok": False, "message": f"{t['e_google']}: {_clean_err(exc)}"}
        if s.respondio_api_token:
            try:
                info = self.respondio_check(s.respondio_api_token)
                res["respondio"] = {"ok": True, "message": t["t_rio_ok"].format(users=info.get("users", "?"))}
            except Exception as exc:
                res["respondio"] = {"ok": False, "message": f"{t['e_rio']}: {_clean_err(exc)}"}
        if s.crm_sheets:
            try:
                for conf in s.crm_sheets:
                    self.sheet_tabs(s, conf)
                res["sheet"] = {"ok": True, "message": t["t_sheet_ok"]}
            except Exception as exc:
                res["sheet"] = {"ok": False, "message": f"{t['e_sheet']}: {_clean_err(exc)}"}
        return {"ok": True, "results": res, "message": "" if res else t["t_none"]}

    def sheet_tabs(self, s, conf) -> list[str]:
        from .registry import Registry
        return Registry(self._configs()).crm_sheet(s, conf).tabs()

    # --- HTTP, as a pure function
    def handle(self, method: str, path: str, headers: dict, body: bytes, port: int) -> tuple[int, str, bytes]:
        self.touched = time.monotonic()
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if (headers.get("host") or "").lower() not in hosts:
            return 403, "text/plain", b"forbidden"
        parts = path.split("?")[0].strip("/").split("/")
        if not parts or not secrets.compare_digest(parts[0].encode(), self.key.encode()):
            if method == "GET":  # someone typed the address without the long part: say so, never the key
                return 404, "text/html; charset=utf-8", lost_page(self.lang).encode()
            return 404, "text/plain", b"not found"
        action = parts[1] if len(parts) > 1 else ""
        if method == "GET" and action == "":
            return 200, "text/html; charset=utf-8", page(self.t, self.lang).encode()
        if method == "GET" and action == "state":
            want = (parse_qs(path.split("?", 1)[1]).get("client") or [""])[0] if "?" in path else ""
            if want and CLIENT_RE.match(want) and self._client_file(want).is_file():
                self.client = want
            return 200, "application/json", json.dumps(self.state()).encode()
        if method != "POST":
            return 405, "text/plain", b"method not allowed"
        origin = headers.get("origin")
        if origin and origin.lower() not in {f"http://{h}" for h in hosts}:
            return 403, "text/plain", b"forbidden"
        if "application/json" not in (headers.get("content-type") or ""):
            return 415, "text/plain", b"json only"
        if len(body) > MAX_BODY:
            return 413, "text/plain", b"too large"
        try:
            data = json.loads(body or b"{}")
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            return 400, "text/plain", b"bad json"
        routes = {"client": self.new_client, "meta": self.meta, "write": self.meta_write, "respondio": self.respondio,
                  "google-file": self.google_file, "google": self.google_start, "google-ids": self.google_ids,
                  "sheet": self.sheet,
                  "test": self.test_saved}
        if action == "done":
            self.done.set()
            return 200, "application/json", json.dumps({"ok": True, "message": self.t["closed"]}).encode()
        if action not in routes:
            return 404, "text/plain", b"not found"
        try:
            out = routes[action](data)
            return 200, "application/json", json.dumps(out).encode()
        except ConnectError as exc:
            return 400, "application/json", json.dumps({"ok": False, "message": str(exc)}).encode()
        except VachoError as exc:
            return 400, "application/json", json.dumps({"ok": False, "message": _clean_err(exc)}).encode()


# ---------------------------------------------------------------- page

def page(t: dict, lang: str) -> str:
    texts = json.dumps(t, ensure_ascii=False).replace("</", "<\\/")
    return PAGE.replace("{{lang}}", lang).replace("{{title}}", t["title"]).replace("{{T}}", texts)


PAGE = r"""<!DOCTYPE html>
<html lang="{{lang}}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer"><title>Vacho · {{title}}</title>
<style>
:root{--ink:#F2EFE8;--bg:#0F0F0F;--olive:#4D6040;--olive2:#8FA67A;--muted:#A6A29A;--line:#2A2A2A;--bad:#E0907A}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 Inter,system-ui,sans-serif}
main{max-width:720px;margin:0 auto;padding:32px 20px 64px}
h1,h2,h3{font-family:"Barlow Condensed","Arial Narrow",sans-serif;text-transform:uppercase;margin:0}
h1{font-size:44px;line-height:1}h1 em{color:var(--olive2);font-style:normal}h2{font-size:24px}h3{font-size:20px}
.k{font:12px/1.4 "JetBrains Mono",ui-monospace,monospace;letter-spacing:.1em;text-transform:uppercase;color:var(--muted)}
.lead{color:var(--muted);margin:8px 0 24px}
section{border:1px solid var(--line);padding:20px;margin:0 0 16px}
.top{display:flex;justify-content:space-between;align-items:baseline;gap:12px;flex-wrap:wrap}
.st{font:12px "JetBrains Mono",monospace;letter-spacing:.08em;text-transform:uppercase;padding:2px 8px;border:1px solid var(--line);color:var(--muted)}
.st.on{border-color:var(--olive2);color:var(--olive2)}
p{margin:8px 0}label{display:block;margin:12px 0 4px;font-size:14px;color:var(--muted)}
input[type=text],input[type=password],select{width:100%;min-height:44px;padding:10px 12px;background:#161616;color:var(--ink);border:1px solid var(--line);font:inherit}
input:focus-visible,select:focus-visible,button:focus-visible,a:focus-visible{outline:2px solid var(--olive2);outline-offset:2px}
button{min-height:44px;padding:10px 16px;margin-top:12px;border:1px solid var(--ink);background:var(--ink);color:var(--bg);font:13px "JetBrains Mono",monospace;letter-spacing:.1em;text-transform:uppercase;cursor:pointer}
button.ghost{background:transparent;color:var(--ink)}button:disabled{opacity:.5;cursor:wait}
a{color:var(--olive2)}.row{display:flex;gap:16px;flex-wrap:wrap}.row label{display:flex;gap:6px;align-items:center;margin:8px 0;color:var(--ink)}
.msg{min-height:1.5em;font-size:14px}.msg.ok{color:var(--olive2)}.msg.bad{color:var(--bad)}.msg.warn{color:#E6C36A}
.end{display:flex;justify-content:flex-end}
.sub{border-top:1px solid var(--line);margin-top:20px;padding-top:16px}
</style></head><body><main>
<p class="k">Vacho</p><h1><em>Vacho</em> · <span data-t="title"></span></h1><p class="lead" data-t="lead"></p>

<section><label for="client" class="k" data-t="client"></label><select id="client"></select>
<label for="newc" data-t="new_client"></label><input id="newc" type="text" autocomplete="off" spellcheck="false">
<button class="ghost" id="newc-b" data-t="create"></button><p class="msg" id="m-client" role="status"></p>
<button id="test-b" data-t="test"></button><p class="msg" id="m-test" role="status"></p></section>

<section id="s-meta"><div class="top"><h2 data-t="meta_h"></h2><span class="st" data-st="meta"></span></div>
<p class="msg" id="r-meta" role="status"></p><p data-t="meta_p"></p><p><a data-link="meta" target="_blank" rel="noopener" data-t="where"></a></p>
<label for="meta-token" data-t="meta_token"></label><input id="meta-token" type="password" autocomplete="off">
<label for="meta-acc" data-t="meta_account"></label><input id="meta-acc" type="text" autocomplete="off" inputmode="numeric">
<label for="meta-secret" data-t="meta_secret"></label><input id="meta-secret" type="password" autocomplete="off">
<button id="meta-b" data-t="save"></button><p class="msg" id="m-meta" role="status"></p>
<div class="sub"><div class="top"><h3 data-t="write_h"></h3><span class="st" data-st="write"></span></div>
<p class="msg" id="r-write" role="status"></p><p data-t="write_p"></p>
<label for="write-token" data-t="write_token"></label><input id="write-token" type="password" autocomplete="off">
<button class="ghost" id="write-b" data-t="save"></button><p class="msg" id="m-write" role="status"></p></div></section>

<section id="s-google"><div class="top"><h2 data-t="google_h"></h2><span class="st" data-st="google"></span></div>
<p class="msg" id="r-google" role="status"></p><p data-t="google_p"></p>
<div id="g-file"><label for="g-json" data-t="google_file"></label><p class="k" data-t="google_file_p"></p><input id="g-json" type="file" accept=".json,application/json"></div>
<fieldset style="border:0;padding:0;margin:8px 0"><legend class="k" data-t="scopes"></legend><div class="row">
<label><input type="checkbox" id="g-ads" checked> <span data-t="s_ads"></span></label>
<label><input type="checkbox" id="g-ga4" checked> <span data-t="s_ga4"></span></label>
<label><input type="checkbox" id="g-sheets"> <span data-t="s_sheets"></span></label>
<label><input type="checkbox" id="g-gsc" checked> <span data-t="s_gsc"></span></label></div></fieldset>
<p class="msg warn" id="g-use"></p>
<button id="g-b" data-t="google_login"></button><p class="msg" id="m-google" role="status"></p>
<label for="ga4" data-t="ga4"></label><input id="ga4" type="text" inputmode="numeric" autocomplete="off">
<label for="ads" data-t="ads"></label><input id="ads" type="text" inputmode="numeric" autocomplete="off">
<label for="gsc" data-t="gsc"></label><input id="gsc" type="text" autocomplete="off" spellcheck="false">
<button class="ghost" id="ids-b" data-t="save_ids"></button><p class="msg" id="m-ids" role="status"></p></section>

<section id="s-rio"><div class="top"><h2 data-t="rio_h"></h2><span class="st" data-st="respondio"></span></div>
<p class="msg" id="r-respondio" role="status"></p><p data-t="rio_p"></p><p><a data-link="respondio" target="_blank" rel="noopener" data-t="where"></a></p>
<label for="rio-token" data-t="rio_token"></label><input id="rio-token" type="password" autocomplete="off">
<button id="rio-b" data-t="save"></button><p class="msg" id="m-rio" role="status"></p></section>

<section id="s-sheet"><div class="top"><h2 data-t="sheet_h"></h2><span class="st" data-st="sheet"></span></div>
<p class="msg" id="r-sheet" role="status"></p><p data-t="sheet_p"></p>
<label for="sheet-link" data-t="sheet_link"></label><input id="sheet-link" type="text" autocomplete="off" spellcheck="false" placeholder="https://docs.google.com/spreadsheets/d/…">
<button id="sheet-b" data-t="sheet_b"></button><p class="msg" id="m-sheet" role="status"></p></section>

<div class="end"><button class="ghost" id="done-b" data-t="done"></button></div><p class="msg ok" id="m-done" role="status"></p>
</main>
<script>
(function(){
var T={{T}}, base=location.pathname.replace(/\/$/,''), S={}, ticked=false;
document.querySelectorAll('[data-t]').forEach(function(e){e.textContent=T[e.getAttribute('data-t')]||'';});
function $(id){return document.getElementById(id);}
function say(id,txt,ok){var m=$(id);m.textContent=txt||'';m.className='msg '+(ok?'ok':'bad');}
function post(a,body,msg,btn,after){if(btn)btn.disabled=true;
  fetch(base+'/'+a,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)})
  .then(function(r){return r.json().catch(function(){return {ok:false,message:r.status+''};});})
  .then(function(d){say(msg,d.message||'',d.ok);if(d.ok&&after)after();load();})
  .catch(function(e){say(msg,String(e),false);}).finally(function(){if(btn)btn.disabled=false;});}
function cl(){return $('client').value;}
function st(k,on){var e=document.querySelector('[data-st="'+k+'"]');e.textContent=on?T.saved:k==='sheet'||k==='write'?T.optional:T.missing;e.className='st'+(on?' on':'');}
function load(){fetch(base+'/state'+(cl()?'?client='+encodeURIComponent(cl()):'')).then(function(r){return r.json();}).then(function(s){S=s;
  var sel=$('client'),cur=sel.value||s.client;sel.innerHTML='';
  s.clients.forEach(function(c){var o=document.createElement('option');o.value=c;o.textContent=c;sel.appendChild(o);});
  if(cur&&s.clients.indexOf(cur)>=0)sel.value=cur;
  var x=s.status||{};st('meta',x.meta);st('write',x.write);st('respondio',x.respondio);st('sheet',x.sheet);st('google',(s.google_login||s.google_own)&&(x.ga4||x.ads||x.gsc));
  $('g-file').hidden=!!s.google_file;
  var u=s.in_use||{},parts=[];['ads','ga4','sheets','gsc','drive'].forEach(function(k){var c=u[k]||[];if(!c.length)return;
    if(!ticked&&$('g-'+k))$('g-'+k).checked=true;parts.push(T['s_'+k]+' '+T['in']+' '+c.join(', '));});
  ticked=true;$('g-use').textContent=(s.google_own?T.google_own+' ':'')+(parts.length?T.in_use.replace('{list}',parts.join(' · ')):'');
  var ids=s.ids||{};[['meta-acc','meta'],['ga4','ga4'],['ads','ads'],['gsc','gsc']].forEach(function(p){$(p[0]).placeholder=ids[p[1]]?T.now+' '+ids[p[1]]:'';});
  document.querySelectorAll('[data-link]').forEach(function(a){a.href=s.links[a.getAttribute('data-link')];});
  if(s.google.state==='waiting'){say('m-google',T.google_wait,true);setTimeout(load,2000);}
  else if(s.google.state==='ok')say('m-google',T.google_ok,true);
  else if(s.google.state==='error')say('m-google',s.google.error,false);
});}
$('client').onchange=load;
$('newc').oninput=function(){say('m-client','',true);};
$('newc-b').onclick=function(){if(!$('newc').value.trim()){say('m-client','',true);$('newc').focus();return;}post('client',{name:$('newc').value},'m-client',this,function(){$('client').value=$('newc').value.trim().toLowerCase();$('newc').value='';});};
$('meta-b').onclick=function(){post('meta',{client:cl(),token:$('meta-token').value,account:$('meta-acc').value,secret:$('meta-secret').value},'m-meta',this,function(){$('meta-token').value='';$('meta-secret').value='';});};
$('write-b').onclick=function(){post('write',{client:cl(),token:$('write-token').value},'m-write',this,function(){$('write-token').value='';});};
$('rio-b').onclick=function(){post('respondio',{client:cl(),token:$('rio-token').value},'m-rio',this,function(){$('rio-token').value='';});};
$('sheet-b').onclick=function(){post('sheet',{client:cl(),link:$('sheet-link').value},'m-sheet',this,function(){$('sheet-link').value='';});};
$('ids-b').onclick=function(){post('google-ids',{client:cl(),ga4:$('ga4').value,ads:$('ads').value,gsc:$('gsc').value},'m-ids',this);};
$('g-json').onchange=function(){var f=this.files[0];if(!f)return;f.text().then(function(t){post('google-file',{json:t},'m-google',null);});};
$('g-b').onclick=function(){post('google',{ads:$('g-ads').checked,ga4:$('g-ga4').checked,sheets:$('g-sheets').checked,gsc:$('g-gsc').checked},'m-google',this);};
$('test-b').onclick=function(){var b=this;b.disabled=true;say('m-test',T.testing,true);['meta','write','google','respondio','sheet'].forEach(function(k){say('r-'+k,'',true);});
  fetch(base+'/test',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({client:cl()})})
  .then(function(r){return r.json();}).then(function(d){say('m-test',d.message||'',d.ok);
    Object.keys(d.results||{}).forEach(function(k){var x=d.results[k],m=$('r-'+k);
      m.textContent=(x.warn?T.t_warn:x.ok?T.t_ok:T.t_bad)+' · '+x.message;m.className='msg '+(x.warn?'warn':x.ok?'ok':'bad');});})
  .catch(function(e){say('m-test',String(e),false);}).finally(function(){b.disabled=false;});};
$('done-b').onclick=function(){post('done',{},'m-done',this);};
load();
})();
</script></body></html>
"""


def lost_page(lang: str) -> str:
    es = lang == "es"
    title = "Falta la parte larga del link" if es else "The long part of the link is missing"
    text = ("Esta página solo abre con el link completo que te dio Vacho: termina en una parte larga "
            "de letras y números. Cópialo entero, o vuelve a correr <code>vacho conectar</code>."
            if es else
            "This page only opens with the full link Vacho gave you: it ends in a long run of letters "
            "and numbers. Copy all of it, or run <code>vacho conectar</code> again.")
    return (f'<!doctype html><html lang="{lang}"><head><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1"><title>Vacho</title>'
            '<style>body{margin:0;background:#0F0F0F;color:#F1EEE6;font:17px/1.6 system-ui,sans-serif}'
            'main{max-width:640px;margin:0 auto;padding:48px 20px}h1{font-size:28px;margin:0 0 12px}'
            'code{font-family:monospace;color:#A3B58A}</style></head>'
            f'<body><main><h1>{title}</h1><p>{text}</p></main></body></html>')


def _say(msg: str) -> None:
    # flush: when Claude runs this in the background, stdout is a pipe and would hold the link back
    print(msg, flush=True)


# ---------------------------------------------------------------- server

def serve(root: Path, client: str | None = None, lang: str = "es", port: int = 0,
          open_browser: bool = True, idle: int = IDLE_SECONDS, out=_say) -> dict:
    app = ConnectApp(root, lang, client)

    class Handler(BaseHTTPRequestHandler):
        def _go(self, method):
            n = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(min(n, MAX_BODY + 1)) if n else b""
            hdr = {k.lower(): v for k, v in self.headers.items()}
            code, ctype, data = app.handle(method, self.path, hdr, body, self.server.server_address[1])
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
                             "connect-src 'self'; form-action 'none'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._go("GET")

        def do_POST(self):
            self._go("POST")

        def log_message(self, *args):  # no request log: paths carry the key
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    url = f"http://127.0.0.1:{httpd.server_address[1]}/{app.key}/"
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    out(("Abre esta dirección si no se abrió sola (solo funciona en esta computadora):\n" if lang == "es" else
         "Open this address if it did not open by itself (it only works on this computer):\n") + url)
    if open_browser:
        import webbrowser
        webbrowser.open(url)
    try:
        while not app.done.wait(1):
            if time.monotonic() - app.touched > idle:
                break
    except KeyboardInterrupt:
        pass
    finally:
        time.sleep(0.3)  # let the last answer reach the page
        httpd.shutdown()
        httpd.server_close()
    st = app.state()
    return {"ok": True, "client": st.get("client"), "status": st.get("status", {}),
            "google_login": st["google_login"],
            "next": ("Prueba con `vacho sync --client <cliente>` o pregúntale a Claude cómo van las campañas."
                     if lang == "es" else
                     "Try `vacho sync --client <client>` or ask Claude how the campaigns are doing.")}
