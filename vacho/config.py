"""Configuration: one base .env + one profile per client.

Layout:
    .env                     global settings (timezone, write flag, changelog...)
    clients/<client>.env     credentials and account IDs for that client

Decisions:
- Multi-client: each tool takes `client`. Client files are read with
  dotenv_values() into an isolated dict and NEVER loaded into os.environ,
  so one client's token can't leak into another client's call.
- Client names are validated (a-z, 0-9, _ and -) to block path traversal.
- Validation is lazy *per source*: missing GA4 credentials must not stop you
  from querying Meta. Each `require_*` raises a ConfigError naming the
  exact missing variables.
- Read and write credentials are separate variables. The write token is only
  read when VACHO_ENABLE_WRITES=true (Phase 2, see vacho/writes).
"""

from __future__ import annotations

import io
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

from .errors import ConfigError


def read_env_text(path: str | os.PathLike) -> str:
    """Text of a .env file in whatever encoding Windows left it.

    UTF-8 with or without BOM (Notepad), UTF-16 (PowerShell 5.1 `>` and Out-File) or the old ANSI
    code page (cp1252). Reading only UTF-8 broke a profile with accents (e.g. CRM_STAGE_NAMES=Agendó)
    saved by PowerShell, and a BOM glued itself to the first key's name.
    """
    raw = Path(path).read_bytes()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def env_values(path: str | os.PathLike) -> dict[str, str | None]:
    """dotenv_values() over read_env_text(): {} if the file does not exist."""
    p = Path(path)
    return dotenv_values(stream=io.StringIO(read_env_text(p))) if p.is_file() else {}

DEFAULT_META_RESULT_ACTIONS = "onsite_conversion.messaging_conversation_started_7d,lead"


def _tristate(v: str | None) -> bool | None:
    """true / false, or None when unset or unclear (then Vacho asks)."""
    v = (v or "").strip().lower()
    return True if v in ("true", "1", "si", "sí", "yes", "on") else False if v in ("false", "0", "no", "off") else None


def _bool(v: str | None) -> bool:
    return (v or "").strip().lower() in {"1", "true", "yes", "on"}


def _money(v: str | None) -> float | None:
    """A positive amount like "50" or "50,5"; anything else is None (= not set)."""
    try:
        x = float((v or "").strip().replace(",", "."))
    except ValueError:
        return None
    return x if x > 0 else None


def _csv(v: str | None) -> list[str]:
    return [x.strip() for x in (v or "").split(",") if x.strip()]


CLIENT_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
GLOBAL_KEYS = {"VACHO_TIMEZONE", "VACHO_ENABLE_WRITES", "VACHO_MAX_BUDGET_CHANGE_PCT",
               "VACHO_CHANGELOG_PATH", "VACHO_CLIENTS_DIR", "VACHO_DEFAULT_CLIENT",
               "VACHO_DATA_DIR", "VACHO_BACKFILL_DAYS", "VACHO_SYNC_LOOKBACK_DAYS",
               "VACHO_PUBLISH_URL"}
# Read only from the root .env (never clients/*.env, never the process environment).
ROOT_ONLY_KEYS = {"VACHO_PUBLISH_KEY",
                  # 0.48 parte diario: one email for every client, sent with the agency's account
                  "PARTE", "PARTE_PARA", "PARTE_FINDE", "PARTE_SMTP_HOST", "PARTE_SMTP_PORT",
                  "PARTE_SMTP_USER", "PARTE_SMTP_PASSWORD"}
# Read only from clients/<name>.env: switching on writes is a decision per client account.
CLIENT_ONLY_KEYS = {"GOOGLE_ADS_ENABLE_WRITES", "GOOGLE_ADS_MAX_DAILY_WRITES", "FREE_ROAM_ENABLED",
                    "META_LAUNCH_ENABLED", "TRACKER_WRITE", "META_LAB_ENABLED", "META_LAB_LIVE_CAP",
                    "GOOGLE_ADS_LAB_ENABLED"}


def _old_col(k: str) -> str:
    from .sources.crm import OLD_SHEET_COL_KEYS
    return OLD_SHEET_COL_KEYS.get(k, k)


MAX_SHEETS = 5


def _crm_sheets(g) -> list:
    """0.60: the client's sheets. CRM_SHEET_* is the first; CRM_SHEET_2_* … CRM_SHEET_5_* the others (for
    example the one used before, kept for its history). Each has its own tabs and headers."""
    from .sources.crm import DEFAULT_SHEET_COLS, SheetConf, sheet_id_from, sheet_ranges
    out = []
    for n in range(1, MAX_SHEETS + 1):
        pre = "CRM_SHEET_" if n == 1 else f"CRM_SHEET_{n}_"
        sid = sheet_id_from(g(f"{pre}ID"))
        if not sid:
            continue
        cols = {k: g(f"{pre}COL_{k.upper()}", (g(f"{pre}COL_{_old_col(k).upper()}", d) if n == 1 else d))
                for k, d in DEFAULT_SHEET_COLS.items()}
        out.append(SheetConf(sid, sheet_ranges(g(f"{pre}RANGE")), sheet_ranges(g(f"{pre}RESULT_RANGE"), None), cols,
                             (g(f"{pre}DATE_ORDER") or "").strip().lower() or None, n))
    return out


def _origin_fields() -> dict:
    from .sources.crm import DEFAULT_ORIGIN_FIELDS
    return DEFAULT_ORIGIN_FIELDS


@dataclass
class Settings:
    client: str = "default"
    timezone: str = "America/Lima"
    client_name: str | None = None  # VACHO_CLIENT_NAME: display name in the client portal
    # Meta (read)
    meta_access_token: str | None = None
    meta_app_secret: str | None = None
    meta_ad_account_id: str | None = None
    meta_api_version: str = "v24.0"
    meta_result_actions: list[str] = field(default_factory=lambda: _csv(DEFAULT_META_RESULT_ACTIONS))
    # GA4
    ga4_property_id: str | None = None
    ga4_credentials_file: str | None = None
    gsc_site_url: str | None = None      # 0.59: Search Console property (sc-domain:x.com or https://www.x.com/)
    gsc_brand_terms: str | None = None   # 0.59: words of the brand, to split brand / non-brand searches
    ga4_key_events: list[str] = field(default_factory=list)
    ga4_ads_conversion_event: str | None = None  # GA4 event Google Ads imports (health reconciliation)
    ga4_event_labels: dict = field(default_factory=dict)  # event -> name the client sees in the portal
    crm_funnel: list[str] = field(default_factory=list)  # CRM lifecycle stages in funnel order
    crm_markers: dict = field(default_factory=dict)  # YYYY-MM-DD -> change shown on the portal's rate chart
    crm_stage_names: str | None = None  # "Agendó|Asistió": the client's words for the last two steps
    crm_booked_stages: list[str] = field(default_factory=list)  # CRM stages that count as the middle step
    crm_won_stages: list[str] = field(default_factory=list)  # CRM stages that count as the final result
    crm_handoff_text: str = "en breve le brindamos"  # AI hand-off phrase for `vacho atencion`
    sensitive_data_auth: str | None = None  # SENSITIVE_DATA_AUTH="Who authorised|YYYY-MM-DD" (conversations)
    publish_start: str | None = None  # YYYY-MM-DD: the portal never shows data before this day
    publish_on: bool = True  # VACHO_PUBLISH: false keeps this client on this PC, off the portal (0.60.1)
    publish_days: int = 180  # VACHO_PUBLISH_DAYS: days sent by publish and the scheduled publish (max 400)
    publish_detail: str = "ad"  # VACHO_PUBLISH_DETAIL: ad | adset | campaign | none
    # Google Ads
    gads_developer_token: str | None = None
    gads_client_id: str | None = None
    gads_client_secret: str | None = None
    gads_refresh_token: str | None = None
    gads_customer_id: str | None = None
    gads_login_customer_id: str | None = None
    # CRM (Phase 2E): Respond.io contacts + Google Sheet of what each lead did (middle and final step)
    respondio_api_token: str | None = None
    respondio_api_url: str = "https://api.respond.io/v2"
    respondio_origin_fields: dict = field(default_factory=dict)
    crm_sheet_id: str | None = None
    crm_sheet_credentials_file: str | None = None
    crm_sheets: list = field(default_factory=list)  # 0.60: every sheet (CRM_SHEET_*, CRM_SHEET_2_*…) as SheetConf
    # Phase 2: writes
    enable_writes: bool = False
    meta_write_access_token: str | None = None
    gads_enable_writes: bool = False   # per client: GOOGLE_ADS_ENABLE_WRITES=true in clients/<name>.env
    gads_max_daily_writes: int = 50
    free_roam: bool = False            # per client: FREE_ROAM_ENABLED=true (EXPERIMENTAL)
    max_budget_change_pct: float = 20.0
    # 0.22: monthly Meta launch from the client's trafficker sheet (tracker)
    tracker_sheet_id: str | None = None
    tracker_tab: str = "Meta Ads"
    tracker_file: str | None = None    # 0.54: local CSV tracker when there is no Google Sheet (default trackers/<client>.csv)
    tracker_write: bool = False        # per client: TRACKER_WRITE=true lets Vacho fill its own columns
    meta_launch: bool = False          # per client: META_LAUNCH_ENABLED=true
    # 0.45: objectives lab, only on a test ad account (sandbox) marked META_LAB_ENABLED=true
    meta_lab: bool = False
    gads_lab: bool = False   # 0.51: Google Ads lab, only on a Google test account (GOOGLE_ADS_LAB_ENABLED=true)
    meta_lab_country: str = "PE"
    meta_lab_pixel_id: str | None = None
    meta_lab_whatsapp: str | None = None   # business WhatsApp number linked to the Page, digits only
    meta_lab_link: str | None = None       # a landing URL for website destinations
    meta_lab_product_set_id: str | None = None  # 0.60: a product set of the lab's catalog
    gads_lab_merchant_id: str | None = None     # 0.60: Merchant Center account linked to the Google test account
    meta_lab_app_id: str | None = None
    meta_lab_app_url: str | None = None    # store URL of that app
    meta_lab_live_cap: float | None = None  # 0.50: most the live test may spend, in the account currency
    meta_page_id: str | None = None
    meta_ig_user_id: str | None = None
    meta_launch_campaign_id: str | None = None  # where the monthly ad sets live (optional)
    meta_launch_cta: str = "WHATSAPP_MESSAGE"
    target_gender: str | None = None  # 0.56: mujeres | hombres | todos (GENERO_OBJETIVO)
    target_places: str | None = None  # 0.56: cities or regions, comma-separated (UBICACIONES_OBJETIVO)
    target_ages: str | None = None  # 0.55: the business's age range, e.g. 25-45 (EDADES_OBJETIVO)
    meta_advantage_audience: bool | None = None  # 0.54: client preference for Advantage+ audience (unset = ask)
    meta_launch_link: str | None = None  # 0.54: landing URL for ads in a website ad set made from the proposal
    meta_launch_max_ads: int = 20
    meta_launch_drive_folder: str = "Videos {Mes}"  # Drive folder with the pieces, named like the assets
    meta_launch_local_dir: str | None = None        # local folder with the pieces ({mes}, {Mes}, {AAAA}, {MM})
    changelog_path: str = "changelog/vacho_changes.csv"
    # 0.48: parte diario. Cost per result ceiling per client: "12" or "meta=2.5,google_ads=20";
    # empty = the platform's 30-day average
    parte_cpl_max: str | None = None

    SECRET_FIELDS = ("meta_access_token", "meta_app_secret", "meta_write_access_token", "gads_developer_token",
                     "gads_client_secret", "gads_refresh_token", "respondio_api_token")

    def __repr__(self) -> str:
        """Never print a credential: printing or logging settings shows only whether each one is set."""
        from dataclasses import fields
        parts = []
        for f in fields(self):
            v = getattr(self, f.name)
            if f.name in self.SECRET_FIELDS:
                v = "<set>" if v else None
            parts.append(f"{f.name}={v!r}")
        return f"Settings({', '.join(parts)})"

    __str__ = __repr__

    @classmethod
    def from_values(cls, v: dict[str, str | None], client: str = "default") -> "Settings":
        g = lambda k, d=None: v.get(k) or d  # noqa: E731
        return cls(
            client=client,
            timezone=g("VACHO_TIMEZONE", "America/Lima"),
            client_name=(g("VACHO_CLIENT_NAME") or "").strip() or None,
            # privacy fails closed: anything written there that is not a clear yes keeps the client off the portal
            publish_on=_tristate(po) is True if (po := (g("VACHO_PUBLISH") or "").strip()) else True,
            publish_start=(g("VACHO_PUBLISH_START") or "").strip() or None,
            publish_days=int(pd) if (pd := (g("VACHO_PUBLISH_DAYS") or "").strip()).isdigit() else 180,
            publish_detail=(g("VACHO_PUBLISH_DETAIL") or "ad").strip().lower() or "ad",
            meta_access_token=g("META_ACCESS_TOKEN"),
            meta_app_secret=g("META_APP_SECRET"),
            meta_ad_account_id=g("META_AD_ACCOUNT_ID"),
            meta_api_version=g("META_API_VERSION", "v24.0"),
            meta_result_actions=_csv(g("META_RESULT_ACTIONS", DEFAULT_META_RESULT_ACTIONS)),
            ga4_property_id=g("GA4_PROPERTY_ID"),
            ga4_credentials_file=g("GA4_CREDENTIALS_FILE"),
            gsc_site_url=(g("GSC_SITE_URL") or "").strip() or None,
            gsc_brand_terms=(g("GSC_MARCA") or "").strip() or None,
            ga4_key_events=_csv(g("GA4_KEY_EVENTS")),
            ga4_ads_conversion_event=g("GA4_ADS_CONVERSION_EVENT"),
            ga4_event_labels=_pairs(g("GA4_EVENT_LABELS")),
            gads_developer_token=g("GOOGLE_ADS_DEVELOPER_TOKEN"),
            gads_client_id=g("GOOGLE_ADS_CLIENT_ID"),
            gads_client_secret=g("GOOGLE_ADS_CLIENT_SECRET"),
            gads_refresh_token=g("GOOGLE_ADS_REFRESH_TOKEN"),
            gads_customer_id=g("GOOGLE_ADS_CUSTOMER_ID"),
            gads_login_customer_id=g("GOOGLE_ADS_LOGIN_CUSTOMER_ID"),
            respondio_api_token=g("RESPONDIO_API_TOKEN"),
            respondio_api_url=g("RESPONDIO_API_URL", "https://api.respond.io/v2"),
            respondio_origin_fields={k: g(f"RESPONDIO_FIELD_{k.upper()}", d)
                                     for k, d in _origin_fields().items()},
            crm_sheet_id=g("CRM_SHEET_ID"),
            crm_funnel=_csv(g("CRM_FUNNEL")),
            crm_markers=_pairs(g("CRM_MARKERS")),
            crm_stage_names=(g("CRM_STAGE_NAMES") or "").strip() or None,
            crm_booked_stages=_csv(g("CRM_BOOKED_STAGES")),
            crm_won_stages=_csv(g("CRM_WON_STAGES")),
            crm_handoff_text=g("CRM_HANDOFF_TEXT", "en breve le brindamos"),
            sensitive_data_auth=(g("SENSITIVE_DATA_AUTH") or "").strip() or None,
            crm_sheet_credentials_file=g("CRM_SHEET_CREDENTIALS_FILE"),
            crm_sheets=_crm_sheets(g),
            enable_writes=_bool(g("VACHO_ENABLE_WRITES")),
            meta_write_access_token=g("META_WRITE_ACCESS_TOKEN"),
            gads_enable_writes=_bool(g("GOOGLE_ADS_ENABLE_WRITES")),
            gads_max_daily_writes=int(g("GOOGLE_ADS_MAX_DAILY_WRITES", "50")),
            free_roam=_bool(g("FREE_ROAM_ENABLED")),
            max_budget_change_pct=float(g("VACHO_MAX_BUDGET_CHANGE_PCT", "20")),
            tracker_sheet_id=(g("TRACKER_SHEET_ID") or "").strip() or None,
            tracker_tab=(g("TRACKER_TAB") or "Meta Ads").strip(),
            tracker_file=(g("TRACKER_FILE") or "").strip() or None,
            tracker_write=_bool(g("TRACKER_WRITE")),
            meta_launch=_bool(g("META_LAUNCH_ENABLED")),
            meta_lab=_bool(g("META_LAB_ENABLED")),
            gads_lab=_bool(g("GOOGLE_ADS_LAB_ENABLED")),
            meta_lab_country=((g("META_LAB_COUNTRY") or "PE").strip().upper()[:2] or "PE"),
            meta_lab_pixel_id=(g("META_LAB_PIXEL_ID") or "").strip() or None,
            meta_lab_whatsapp=re.sub(r"\D", "", g("META_LAB_WHATSAPP") or "") or None,
            meta_lab_link=(g("META_LAB_LINK") or "").strip() or None,
            meta_lab_product_set_id=(g("META_LAB_PRODUCT_SET_ID") or "").strip() or None,
            gads_lab_merchant_id=re.sub(r"\D", "", g("GOOGLE_ADS_LAB_MERCHANT_ID") or "") or None,
            meta_lab_app_id=(g("META_LAB_APP_ID") or "").strip() or None,
            meta_lab_app_url=(g("META_LAB_APP_URL") or "").strip() or None,
            meta_lab_live_cap=_money(g("META_LAB_LIVE_CAP")),
            meta_page_id=(g("META_PAGE_ID") or "").strip() or None,
            meta_ig_user_id=(g("META_IG_USER_ID") or "").strip() or None,
            meta_launch_campaign_id=(g("META_LAUNCH_CAMPAIGN_ID") or "").strip() or None,
            meta_launch_cta=(g("META_LAUNCH_CTA") or "WHATSAPP_MESSAGE").strip().upper(),
            meta_launch_link=(g("META_LAUNCH_LINK") or "").strip() or None,
            meta_advantage_audience=_tristate(g("META_ADVANTAGE_AUDIENCE")),
            target_ages=(g("EDADES_OBJETIVO") or "").strip() or None,
            target_gender=(g("GENERO_OBJETIVO") or "").strip().lower() or None,
            target_places=(g("UBICACIONES_OBJETIVO") or "").strip() or None,
            meta_launch_max_ads=int(m) if (m := (g("META_LAUNCH_MAX_ADS") or "").strip()).isdigit() else 20,
            meta_launch_drive_folder=(g("META_LAUNCH_DRIVE_FOLDER") or "Videos {Mes}").strip(),
            meta_launch_local_dir=(g("META_LAUNCH_LOCAL_DIR") or "").strip() or None,
            changelog_path=g("VACHO_CHANGELOG_PATH", "changelog/vacho_changes.csv"),
            parte_cpl_max=(g("PARTE_CPL_MAX") or "").strip() or None,
        )

    # --- per-source validation -------------------------------------------
    def _require(self, platform: str, names: dict[str, str | None]) -> None:
        missing = [k for k, v in names.items() if not v]
        if missing:
            raise ConfigError(f"Missing {', '.join(missing)} in .env.", platform=platform,
                              hint="See .env.example and the README setup section.")

    @property
    def meta_account(self) -> str:
        acc = (self.meta_ad_account_id or "").strip()
        return acc if acc.startswith("act_") else f"act_{acc}"

    def require_meta(self) -> None:
        self._require("Meta", {"META_ACCESS_TOKEN": self.meta_access_token,
                               "META_AD_ACCOUNT_ID": self.meta_ad_account_id})

    def require_ga4(self) -> None:
        self._require("GA4", {"GA4_PROPERTY_ID": self.ga4_property_id})

    def require_gsc(self) -> None:
        self._require("Search Console", {"GSC_SITE_URL": self.gsc_site_url})

    def require_google_ads(self) -> None:
        self._require("Google Ads", {
            "GOOGLE_ADS_CLIENT_ID": self.gads_client_id,
            "GOOGLE_ADS_CLIENT_SECRET": self.gads_client_secret,
            "GOOGLE_ADS_REFRESH_TOKEN": self.gads_refresh_token,
            "GOOGLE_ADS_CUSTOMER_ID": self.gads_customer_id,
        })

    def require_sensitive_data(self, today=None) -> dict:
        """Reading conversations (personal and often sensitive data) needs a written authorisation from the client:
        SENSITIVE_DATA_AUTH="Who authorised|YYYY-MM-DD" in the client profile. Returns who and until
        when, plus the reminder every caller must show; raises if it is missing, malformed or expired."""
        from datetime import date
        hint = ("Las conversaciones son datos personales y a veces sensibles (por ejemplo, de salud). Antes de leerlas hace falta una "
                "autorización por escrito de alguien con autoridad en el negocio del cliente (dueño o gerente), "
                "con alcance y fecha de fin. Con ella firmada, agrega al perfil del cliente: "
                "SENSITIVE_DATA_AUTH=Nombre de quien autoriza|AAAA-MM-DD")
        raw = self.sensitive_data_auth or ""
        who, _, until = raw.partition("|")
        who, until = who.strip(), until.strip()
        if not raw:
            raise ConfigError("Sin autorización para leer conversaciones (falta SENSITIVE_DATA_AUTH).",
                              platform="Datos sensibles", hint=hint)
        try:
            end = date.fromisoformat(until)
        except ValueError:
            end = None
        if not who or end is None:
            raise ConfigError("SENSITIVE_DATA_AUTH mal escrito: usa Nombre|AAAA-MM-DD.",
                              platform="Datos sensibles", hint=hint)
        today = today or date.today()
        if today > end:
            raise ConfigError(f"La autorización de {who} para leer conversaciones venció el {end}.",
                              platform="Datos sensibles",
                              hint="Pide una renovación por escrito y actualiza la fecha en SENSITIVE_DATA_AUTH.")
        days = (end - today).days
        reminder = (f"⚠ DATOS SENSIBLES: lectura de conversaciones autorizada por {who} hasta el {end}. "
                    "El texto se lee en memoria y no se guarda; los reportes llevan solo agregados e IDs "
                    "de contacto, nunca nombres, teléfonos ni datos de salud. Úsalo solo para lo autorizado.")
        if days <= 14:
            reminder += f" La autorización vence en {days} días: pide la renovación."
        return {"by": who, "until": str(end), "days_left": days, "reminder": reminder}

    def require_respondio(self) -> None:
        self._require("Respond.io", {"RESPONDIO_API_TOKEN": self.respondio_api_token})

    def require_crm_sheet(self) -> None:
        self._require("Sheets", {"CRM_SHEET_ID": self.crm_sheets})

    def require_google_ads_writes(self) -> None:
        _gads_writes_check(self)

    def require_tracker(self) -> None:
        self._require("Tracker", {"TRACKER_SHEET_ID": self.tracker_sheet_id})

    def require_meta_launch(self) -> None:
        self.require_meta_writes()
        if not self.meta_launch:
            raise ConfigError(f"Meta launch is off for '{self.client}'.", platform="Meta",
                              hint=f"Add META_LAUNCH_ENABLED=true to clients/{self.client}.env.")
        self._require("Meta", {"META_PAGE_ID": self.meta_page_id})

    @property
    def is_lab(self) -> bool:
        """A lab profile (Meta or Google test account): daily sync, publish, health and parte skip it."""
        return bool(self.meta_lab or self.gads_lab)

    def require_gads_lab(self) -> None:
        if not self.enable_writes:
            raise ConfigError("Write tools are disabled.", platform="Google Ads",
                              hint="Set VACHO_ENABLE_WRITES=true in .env and restart the server.")
        if not self.gads_lab:
            raise ConfigError(f"'{self.client}' is not a Google lab client.", platform="Google Ads",
                              hint=f"The Google lab only runs on a Google Ads TEST account. Add "
                                   f"GOOGLE_ADS_LAB_ENABLED=true to clients/{self.client}.env only for that account.")
        self.require_google_ads()

    def require_meta_lab(self) -> None:
        self.require_meta_writes()
        if not self.meta_lab:
            raise ConfigError(f"'{self.client}' is not a lab client.", platform="Meta",
                              hint=f"The objectives lab only runs on a test ad account without payment method. "
                                   f"Add META_LAB_ENABLED=true to clients/{self.client}.env only for that account.")
        self._require("Meta", {"META_PAGE_ID": self.meta_page_id})

    def require_meta_writes(self) -> None:
        if not self.enable_writes:
            raise ConfigError("Write tools are disabled.", platform="Meta",
                              hint="Set VACHO_ENABLE_WRITES=true in .env and restart the server.")
        self._require("Meta", {"META_WRITE_ACCESS_TOKEN": self.meta_write_access_token,
                               "META_AD_ACCOUNT_ID": self.meta_ad_account_id})
        if self.meta_write_access_token == self.meta_access_token:
            raise ConfigError("META_WRITE_ACCESS_TOKEN must be different from META_ACCESS_TOKEN.",
                              platform="Meta",
                              hint="Use a read-only token (ads_read) for reads and a separate "
                                   "ads_management token for writes.")


def _gads_writes_check(s: "Settings") -> None:
    if not s.enable_writes:
        raise ConfigError("Write tools are disabled.", platform="Google Ads",
                          hint="Set VACHO_ENABLE_WRITES=true in .env and restart the server.")
    if not s.gads_enable_writes:
        raise ConfigError(f"Google Ads writes are off for client '{s.client}'.", platform="Google Ads",
                          hint=f"Add GOOGLE_ADS_ENABLE_WRITES=true to clients/{s.client}.env "
                               "(per client, on purpose) and restart.")
    s.require_google_ads()


class ClientConfigs:
    """Resolves `client` -> Settings. Base .env is shared; clients/<name>.env wins.

    Platform credentials are taken from files only (never os.environ), so a
    token exported in your shell can't silently apply to every client. Only
    VACHO_* globals may come from the process environment.
    """

    def __init__(self, root: str | os.PathLike | None = None):
        self.root = Path(root or os.getenv("VACHO_HOME") or Path.cwd())
        self.base = {k: v for k, v in env_values(self.root / ".env").items() if v is not None}
        for k in GLOBAL_KEYS:
            if os.getenv(k) is not None:
                self.base.setdefault(k, os.getenv(k))
        self.clients_dir = self.root / self.base.get("VACHO_CLIENTS_DIR", "clients")

    @property
    def data_dir(self) -> Path:
        """Local store (DuckDB + exports). Client data never leaves this folder."""
        return self.root / self.base.get("VACHO_DATA_DIR", "data")

    def int_setting(self, key: str, default: int) -> int:
        try:
            return max(1, int(self.base.get(key, default)))
        except (TypeError, ValueError):
            return default

    @property
    def enable_writes(self) -> bool:
        return _bool(self.base.get("VACHO_ENABLE_WRITES"))

    def list_clients(self) -> list[str]:
        if not self.clients_dir.is_dir():
            return []
        return sorted(p.stem for p in self.clients_dir.glob("*.env") if CLIENT_RE.match(p.stem))

    def resolve_name(self, client: str | None) -> str:
        client = (client or "").strip().lower() or self.base.get("VACHO_DEFAULT_CLIENT", "")
        available = self.list_clients()
        if not client:
            if len(available) == 1:
                return available[0]
            if not available:
                return "default"  # single-client mode: everything in .env
            raise ConfigError(f"Several clients configured; pass `client`. Available: {available}.")
        if not CLIENT_RE.match(client):
            raise ConfigError(f"Invalid client name '{client}' (use a-z, 0-9, _ and -).")
        if client != "default" and client not in available:
            raise ConfigError(f"Unknown client '{client}'. Available: {available or 'none'}.",
                              hint=f"Create {self.clients_dir}/{client}.env from .env.example.")
        return client

    def settings(self, client: str | None = None) -> Settings:
        name = self.resolve_name(client)
        values = {k: v for k, v in self.base.items() if k not in CLIENT_ONLY_KEYS}
        if name != "default":
            # Empty values in a client profile mean "not set here": the root .env value (e.g.
            # agency-wide Google OAuth credentials) still applies.
            values.update({k: v for k, v in env_values(self.clients_dir / f"{name}.env").items()
                           if v and k not in GLOBAL_KEYS | ROOT_ONLY_KEYS})
        return Settings.from_values(values, client=name)


def _pairs(v: str | None) -> dict[str, str]:
    """"generate_lead=Formulario,click_whatsapp=WhatsApp" -> {event: label}."""
    out = {}
    for part in (v or "").split(","):
        k, sep, label = part.partition("=")
        if sep and k.strip() and label.strip():
            out[k.strip()] = label.strip()[:40]
    return out
