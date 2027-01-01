"""Monthly Meta launch from the client's trafficker sheet (0.22).

The agency and the client already work in a shared Google Sheet ("tracker"): one row per piece
with campaign/month, asset name as it will show on the platform, Drive link, up to 5 primary
texts, end date, status and preview link. Vacho reads it and launches the month:

1. Reads the month's rows (campaign cell ends with the month name, e.g. "AON DICIEMBRE").
2. Checks each row: empty or repeated copy, missing Drive link, copy sensitive for health ads
   (asks about the person's condition), end date, and ads that already exist in Meta.
3. New ad set for the month = copy of last month's ad set (same targeting, optimisation and
   WhatsApp destination), renamed by swapping the month name, dates set to the month. It never
   invents targeting.
4. Finds each piece by name (file name = the asset name of the tracker): the local folder of the
   month first, then the month's Drive folder ("Videos Diciembre"), then the tracker's Drive link.
   Downloads it if needed, uploads it, builds the creative (page, Instagram, the texts as
   Meta "text options", WhatsApp button, Advantage+ creative enhancements opted out) and creates
   the ad. Everything is created PAUSED: Vacho never activates. A person turns it on in Ads
   Manager after reviewing the previews.
5. Writes back only to its own columns of the tracker (status, preview link, "Nombre en
   plataforma (Vacho)", "Notas Vacho"). It never edits the team's columns.

Guardrails: dry run by default (plan only, no writes anywhere); executing needs confirm + reason;
META_LAUNCH_ENABLED per client; the launch client can only POST to an allow-list of edges, with
status forced to PAUSED and no delete; source ad set must belong to the client's ad account;
max META_LAUNCH_MAX_ADS ads per run; every write goes to the changelog; a state file makes a
second run continue where the first stopped instead of creating duplicates.
"""
from __future__ import annotations

import json
import re
import time
import unicodedata
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo

import requests
from collections import Counter

from .dates import meta_time
from .errors import (APIError, ConfigError, GuardrailError, InputError, LostAnswer, RateLimitError, VachoError,
                     may_have_landed)
from .files import read_json, write_json
from .launch_guard import LaunchStopped, check_stop, only_one, stop_path

MONTHS_ES = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto",
             "septiembre", "octubre", "noviembre", "diciembre"]
SHEETS_URL = "https://sheets.googleapis.com/v4/spreadsheets"
DRIVE_URL = "https://www.googleapis.com/drive/v3/files"
TRACKER_SCOPES = ["https://www.googleapis.com/auth/spreadsheets",
                  "https://www.googleapis.com/auth/drive.readonly"]
VACHO_COLS = ("Nombre en plataforma (Vacho)", "Notas Vacho")
STATUS_DONE = "Pausado (Vacho, revisar)"
# When Meta refuses /copies because of the source's attribution window (e.g. 7-day click on an
# objective that now only allows 1-day click), the ad set is recreated with this window.
ATTRIBUTION_RX = re.compile(r"attribution|atribuci", re.I)
DOF_KEY_RX = re.compile(r"Param key '([^']+)' in degrees_of_freedom_spec")
ATTRIBUTION_FALLBACK = [{"event_type": "CLICK_THROUGH", "window_days": 1}]
# Meta refuses ads whose post was created by an app in development mode (subcode 1885183).
DEV_MODE_RX = re.compile(r"1885183|modo de desarrollo|development mode", re.I)


class DevModeError(APIError):
    """The Meta app is in development mode: no ad can be created until it is Live."""


class PageAccessError(APIError):
    """The write user cannot advertise for the Page: no ad of the month would work (0.61)."""


# 0.61: the write user (system user) has no access to the Page, often because the Page lives in another portfolio.
PAGE_ACCESS_RX = re.compile(r"1487202|acceso para crear anuncios para esta p|permission to (create|advertise)[^.]*page",
                            re.I)
# 0.61: fields Meta still returns when reading an old ad set and refuses when creating one (code 100/1870197).
RETIRED_TARGETING = ("targeting_optimization",)
RETIRED_RX = re.compile(r"1870197|targeting_optimization", re.I)


def must_recreate(exc: Exception) -> bool:
    """Meta refused /copies over a setting of the old ad set it no longer accepts: same settings, created anew."""
    return bool(ATTRIBUTION_RX.search(str(exc)) or RETIRED_RX.search(str(exc)))


def clean_targeting(targeting: dict) -> tuple[dict, list[str]]:
    """→ (targeting without the fields Meta retired, which ones were there)."""
    gone = [k for k in RETIRED_TARGETING if k in (targeting or {})]
    return {k: v for k, v in (targeting or {}).items() if k not in gone}, gone
MAX_TEXTS = 5
MAX_TITLE = 255  # Meta's limit; ~40 characters is what shows without cutting
STATUS_REVIEW = "Inactivo"
MAX_VIDEO_MB = 4000  # Meta's limit for ad videos (chunked upload)
MAX_IMAGE_MB = 30
# Advantage+ creative enhancements Meta may switch on by default. Health ads should show exactly
# what the client approved, so Vacho opts out. Meta renames these often: the list is overridable.
# "standard_enhancements" (the old bundle) is deprecated: Meta refuses any creative that carries it.
DEPRECATED_FEATURES = ("standard_enhancements", "STANDARD_ENHANCEMENTS")
OPT_OUT_FEATURES = ("image_touchups", "image_templates", "text_optimizations",
                    "video_auto_crop", "inline_comment", "enhance_cta", "music", "add_text_overlay",
                    "image_brightness_and_contrast", "video_filtering", "ig_video_native_subtitle")
DOF_RX = re.compile(r"degrees_of_freedom|creative_features|enroll_status", re.I)
# 0.61: when Meta says "too many calls" to a write, nothing was created: waiting and asking again is safe. Above
# these waits, the run stops and saves (running it again resumes).
RATE_WAITS, MAX_WAIT = (60, 120, 240), 600
SLOW_AT, SLOWER_AT = 75, 90  # % of the account's limit, from Meta's own headers


def all_off(dof: dict | None, features: tuple[str, ...] = OPT_OUT_FEATURES) -> dict:
    """0.61: degrees_of_freedom_spec with every Advantage+ enhancement off: the ones Vacho knows plus any the source
    creative had. Reusing a creative must not bring back subtitles, filters or comments nobody approved."""
    had = (dof or {}).get("creative_features_spec")
    names: dict[str, str] = {}
    for k in [*(had if isinstance(had, dict) else {}), *features]:
        if k not in DEPRECATED_FEATURES:
            names.setdefault(k.lower(), k)
    return {"creative_features_spec": {k: {"enroll_status": "OPT_OUT"} for k in names.values()}}

# Copy that implies the advertiser knows the person's health condition (Meta: personal attributes)
# or promises results. Flagged, never blocked: the team decides.
SENSITIVE = [
    (re.compile(r"¿\s*(te|le) duele", re.I), "pregunta por el dolor de la persona"),
    (re.compile(r"¿\s*(sientes|sufres|padeces|tienes)\b", re.I), "pregunta por la condición de la persona"),
    (re.compile(r"¿[^?]*\b(te|tu|tus|sientes|tienes)\b[^?]*\b(dolor|duele|molest\w*|cruj\w*|chasquid\w*|"
                r"lesi[oó]n|hormigue\w*|rigidez|inflamad\w*)", re.I), "pregunta por los síntomas de la persona"),
    (re.compile(r"¿\s*(dolor|molestias?|hormigueo|rigidez)\b", re.I), "pregunta por los síntomas de la persona"),
    (re.compile(r"¿\s*tus?\s+(hombros?|rodillas?|espalda|cadera|columna|cuello|tobillos?|mu[nñ]ecas?|pies?|"
                r"piernas?|brazos?|codos?|manos?)\b", re.I), "pregunta por el cuerpo de la persona"),
    (re.compile(r"\btu (lesi[oó]n|enfermedad|diagn[oó]stico)\b", re.I), "da por hecho una condición"),
    (re.compile(r"antes y despu[eé]s", re.I), "antes y después"),
    (re.compile(r"\b(cura|curar[aá]?|garantiza\w*|100 ?%)\b", re.I), "promete resultados"),
]

COLS = {  # canonical key → words that identify the header (accents and case ignored)
    "campaign": ("campana",), "objective": ("objetivo",), "wa_number": ("numero de conversion",),
    "added": ("fecha de anadido",), "asset_type": ("tipo de asset",), "asset": ("nombre de asset",),
    "end": ("fecha de finalizacion",), "drive": ("link drive",), "texts": ("textos principales",),
    "titles": ("titulo",), "seconds": ("segundaje",), "live": ("live date",), "status": ("status",),
    "comments": ("comentarios",), "preview": ("preview link",),
    "vacho_name": ("nombre en plataforma (vacho)",), "vacho_notes": ("notas vacho",),
    "wa_greeting": ("saludo",), "wa_prefill": ("mensaje prellenado", "mensaje pre"),  # 0.61: WhatsApp, per row
    "line": ("linea",),  # 0.54: which line of the month's proposal the row goes to (1, 2…); empty = 1
}


# ---------------------------------------------------------------- pure helpers --------------

def _plain(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", s).strip().lower()


def _col_letter(i: int) -> str:
    out = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        out = chr(65 + r) + out
    return out


def header_map(header: list[str]) -> dict[str, int]:
    found = {}
    for i, h in enumerate(header):
        p = _plain(h).rstrip(":")
        for key, words in COLS.items():
            if key not in found and any(p.startswith(w) or p == w for w in words):
                # "status" must not catch "nombre en plataforma (vacho)"-like headers
                found[key] = i
                break
    return found


def split_texts(cell: str) -> list[str]:
    """'1. A\\n\\n2. B…' → ['A', 'B']. Empty variants are dropped."""
    cell = str(cell or "").strip()
    if not cell:
        return []
    parts = re.split(r"(?:^|\n)\s*\d{1,2}\s*[.,)]\s*", "\n" + cell)
    out = [re.sub(r"\s+\n", "\n", p).strip() for p in parts]
    out = [p for p in out if p and not re.fullmatch(r"[\d\s.,)]*", p)]
    return out or ([cell] if not re.match(r"^\s*\d", cell) else [])


def _norm_text(t: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _plain(t)).strip()


def drive_id(cell: str) -> str | None:
    m = re.search(r"/d/([A-Za-z0-9_-]{20,})", str(cell or "")) or \
        re.search(r"[?&]id=([A-Za-z0-9_-]{20,})", str(cell or ""))
    return m.group(1) if m else None


VIDEO_EXT = {".mp4", ".mov", ".m4v", ".avi", ".webm", ".mkv"}
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif"}


def name_key(s: str) -> str:
    """'¿Te suena el hombro? - Dra. Ana Ruiz.mp4' and 'Te suena el hombro - Dra Ana Ruiz'
    → same key (Windows does not allow '?' in file names, so punctuation never counts)."""
    s = str(s or "")
    stem, dot, ext = s.rpartition(".")
    if dot and f".{ext.lower()}" in VIDEO_EXT | IMAGE_EXT:
        s = stem
    return re.sub(r"[^a-z0-9]+", " ", _plain(s)).strip()


def fill_month(template: str, month: str, client: str = "") -> str:
    y, m = month[:4], int(month[5:7])
    name = MONTHS_ES[m - 1]
    return (template.replace("{Mes}", name.capitalize()).replace("{MES}", name.upper())
            .replace("{mes}", name).replace("{AAAA}", y).replace("{MM}", f"{m:02d}")
            .replace("{cliente}", client))


def local_pieces(folder: Path) -> dict[str, dict]:
    out = {}
    if folder and Path(folder).is_dir():
        for f in sorted(Path(folder).iterdir()):
            ext = f.suffix.lower()
            if f.is_file() and ext in VIDEO_EXT | IMAGE_EXT:
                out.setdefault(name_key(f.name), {"from": "local", "path": str(f), "name": f.name,
                                                  "kind": "video" if ext in VIDEO_EXT else "image"})
    return out


def drive_pieces(http, folder_name: str) -> tuple[dict[str, dict], str | None]:
    """Files of the newest Drive folder with that exact name → ({key: piece}, folder id)."""
    q = (f"name = '{folder_name.replace(chr(39), chr(92) + chr(39))}' and "
         "mimeType = 'application/vnd.google-apps.folder' and trashed = false")
    r = http.get(DRIVE_URL, params={"q": q, "fields": "files(id,name,modifiedTime)", "orderBy": "modifiedTime desc",
                                    "supportsAllDrives": "true", "includeItemsFromAllDrives": "true"}, timeout=60)
    _gcheck(r, f"the Drive folder '{folder_name}'")
    folders = r.json().get("files") or []
    if not folders:
        return {}, None
    fid = folders[0]["id"]
    r = http.get(DRIVE_URL, params={"q": f"'{fid}' in parents and trashed = false", "pageSize": 200,
                                    "fields": "files(id,name,mimeType,size)", "supportsAllDrives": "true",
                                    "includeItemsFromAllDrives": "true"}, timeout=60)
    _gcheck(r, f"the files of '{folder_name}'")
    out = {}
    for f in r.json().get("files") or []:
        mime = f.get("mimeType", "")
        if mime.startswith(("video/", "image/")):
            out.setdefault(name_key(f["name"]), {"from": "drive", "id": f["id"], "name": f["name"],
                                                 "kind": "video" if mime.startswith("video/") else "image"})
    return out, fid


def parse_date(s: str) -> date | None:
    m = re.match(r"^\s*(\d{1,2})/(\d{1,2})/(\d{4})\s*$", str(s or ""))
    if not m:
        return None
    try:
        return date(int(m.group(3)), int(m.group(2)), int(m.group(1)))
    except ValueError:
        return None


def month_rows(values: list[list[str]], month: str) -> tuple[dict[str, int], list[dict]]:
    """Rows of the tracker for YYYY-MM. The header is the first row that has the asset column."""
    y, m = int(month[:4]), int(month[5:7])
    name = MONTHS_ES[m - 1]
    hdr_i = next((i for i, r in enumerate(values[:10]) if "asset" in header_map(r)), None)
    if hdr_i is None:
        raise InputError("No encontré la fila de encabezados del tracker (falta 'Nombre de Asset').",
                         platform="Tracker")
    cols = header_map(values[hdr_i])
    for k in ("campaign", "asset", "texts"):
        if k not in cols:
            raise InputError(f"Al tracker le falta la columna '{k}'.", platform="Tracker")
    rows = []
    for i, r in enumerate(values[hdr_i + 1:], start=hdr_i + 2):
        get = lambda k: (r[cols[k]] if k in cols and cols[k] < len(r) else "")  # noqa: E731
        camp = _plain(get("campaign"))
        if not camp or not camp.endswith(name):
            continue
        added = parse_date(get("added"))
        if added and added.year != y:
            continue
        rows.append({"row": i, **{k: str(get(k)).strip() for k in cols}})
    return cols, rows


def check_row(r: dict, month: str, existing: set[str], pieces: dict | None = None,
              rules: dict | None = None) -> dict:
    texts = split_texts(r.get("texts", ""))[:MAX_TEXTS + 2]
    issues = []

    def add(level, msg):
        issues.append({"level": level, "msg": msg})
    if not r.get("asset"):
        add("error", "falta el nombre del asset (columna 'Nombre de Asset')")
    if not texts:
        add("error", "copy vacío: no hay textos principales")
    if len(texts) > MAX_TEXTS:
        add("warn", f"hay {len(texts)} textos; Meta acepta {MAX_TEXTS}: uso los primeros {MAX_TEXTS}")
    seen = {}
    for n, t in enumerate(texts[:MAX_TEXTS], 1):
        k = _norm_text(t)
        if k in seen:
            add("warn", f"el texto {n} repite el {seen[k]} (solo cambian emojis o signos)")
        seen.setdefault(k, n)
        if len(t) > 2200:
            add("error", f"el texto {n} pasa los 2.200 caracteres")
        for rx, why in SENSITIVE:
            if rx.search(t):
                add("warn", f"texto {n}: copy sensible en salud ({why}); Meta puede rechazarlo")
                break
    piece = (pieces or {}).get(name_key(r.get("asset", "")))
    if not piece and drive_id(r.get("drive", "")):
        piece = {"from": "link", "id": drive_id(r.get("drive", "")), "name": r.get("drive")}
    if not piece:
        add("error", "no encontré la pieza: ni un archivo con el mismo nombre que el asset en la carpeta del "
                     "mes, ni un link de Drive en el tracker")
    end = parse_date(r.get("end", ""))
    y, m = int(month[:4]), int(month[5:7])
    if r.get("end") and not end:
        add("warn", f"no entiendo la fecha de finalización '{r['end']}' (uso fin de mes)")
    elif end and (end.year, end.month) != (y, m):
        add("warn", f"la fecha de finalización {r['end']} no es de este mes")
    if r.get("asset") and r["asset"] in existing:
        add("skip", "ya existe un anuncio con este nombre en Meta: no lo vuelvo a crear")
    uniq = []
    for t in texts[:MAX_TEXTS]:
        if _norm_text(t) not in {_norm_text(u) for u in uniq}:
            uniq.append(t)
    titles = []
    for t in split_texts(r.get("titles", "")):
        if _norm_text(t) not in {_norm_text(u) for u in titles}:
            titles.append(t)
    if len(titles) > MAX_TEXTS:
        add("warn", f"hay {len(titles)} títulos; Meta acepta {MAX_TEXTS}: uso los primeros {MAX_TEXTS}")
    for n, t in enumerate(titles[:MAX_TEXTS], 1):
        if len(t) > MAX_TITLE:
            add("error", f"el título {n} pasa los {MAX_TITLE} caracteres")
    if rules and uniq:
        from .copy_rules import check_ad
        for msg in check_ad(rules, uniq, titles[:MAX_TEXTS]):
            add("error", msg)
    greeting, prefill = str(r.get("wa_greeting") or "").strip(), str(r.get("wa_prefill") or "").strip()
    if greeting and not prefill:
        add("warn", "el saludo de WhatsApp va junto con el mensaje prellenado (columna «Mensaje prellenado»): sin él, no "
                    "lo mando")
    ok = not any(i["level"] in ("error", "skip") for i in issues)
    return {"row": r["row"], "asset": r.get("asset"), "texts": uniq, "titles": titles[:MAX_TEXTS],
            "piece": piece, **({"wa_greeting": greeting, "wa_prefill": prefill} if prefill else {}),
            "end": (end or date(y, m, monthrange(y, m)[1])).isoformat(), "issues": issues, "ready": ok}


def _swap_case(src: str, word: str) -> str:
    if src.isupper():
        return word.upper()
    if src[:1].isupper():
        return word.capitalize()
    return word


def rename_for_month(name: str, prev: str, month: str) -> str | None:
    """'AON Noviembre 2026' + 2026-12 → 'AON Diciembre 2026'. None if the old month is not in it."""
    y, m = int(month[:4]), int(month[5:7])
    py, pm = (y, m - 1) if m > 1 else (y - 1, 12)
    old = MONTHS_ES[pm - 1]
    plain = _plain(name)
    i = plain.find(old)
    if i < 0:
        return None
    # _plain keeps length for Spanish month names (no multi-char accents), so positions match.
    out = name[:i] + _swap_case(name[i:i + len(old)], MONTHS_ES[m - 1]) + name[i + len(old):]
    if py != y:
        out = out.replace(str(py), str(y))
    return out


WHATSAPP_LINK = "https://api.whatsapp.com/send"


def welcome_message(prefill: str, greeting: str | None = None) -> str:
    """0.61: what the person sees when the ad opens WhatsApp: the client's greeting and the message already typed.
    Meta takes it as JSON text inside the ad's story."""
    message: dict[str, Any] = {"autofill_message": {"content": prefill}}
    if greeting:
        message["text"] = greeting
    return json.dumps({"type": "VISUAL_EDITOR", "version": 2, "landing_screen_type": "welcome_message",
                       "media_type": "text", "text_format": {"customer_action_type": "autofill_message",
                                                             "message": message}}, ensure_ascii=False)


def build_creative(page_id: str, ig_user_id: str | None, asset: str, texts: list[str],
                   media: dict, cta: str = "WHATSAPP_MESSAGE",
                   opt_out: tuple[str, ...] = OPT_OUT_FEATURES, titles: list[str] | None = None,
                   link: str | None = None, prefill: str | None = None, greeting: str | None = None) -> dict:
    """Ad creative params. The full ad (media, first text, first title, button with its link) goes in
    object_story_spec; extra texts and titles go in asset_feed_spec as text options (Meta's "multiple text
    options"). Meta refuses a WhatsApp button without a link (code 100, subcode 2061015)."""
    if not texts:
        raise InputError("A creative needs at least one text.", platform="Meta")
    titles = [t for t in (titles or []) if t][:MAX_TEXTS]
    texts = texts[:MAX_TEXTS]
    story: dict[str, Any] = {"page_id": page_id}
    if ig_user_id:
        story["instagram_user_id"] = ig_user_id
    link = WHATSAPP_LINK if cta == "WHATSAPP_MESSAGE" or not link else link
    cta_obj: dict[str, Any] = {"type": cta, "value": {"link": link}}
    if cta == "WHATSAPP_MESSAGE":
        cta_obj["value"]["app_destination"] = "WHATSAPP"
    if media["kind"] == "video":
        story["video_data"] = {"video_id": media["video_id"], "image_url": media["thumbnail"],
                               "message": texts[0], "call_to_action": cta_obj}
        if titles:
            story["video_data"]["title"] = titles[0]
    else:
        story["link_data"] = {"image_hash": media["hash"], "message": texts[0], "link": link,
                              "call_to_action": cta_obj}
        if titles:
            story["link_data"]["name"] = titles[0]
    if prefill and cta == "WHATSAPP_MESSAGE":
        story["video_data" if media["kind"] == "video" else "link_data"]["page_welcome_message"] = \
            welcome_message(prefill, greeting)
    params: dict[str, Any] = {"name": asset[:400], "object_story_spec": story,
                              "degrees_of_freedom_spec": {"creative_features_spec": {
                                  f: {"enroll_status": "OPT_OUT"} for f in opt_out}}}
    if len(texts) > 1 or len(titles) > 1:
        feed: dict[str, Any] = {"bodies": [{"text": t} for t in texts], "optimization_type": "DEGREES_OF_FREEDOM"}
        if titles:
            feed["titles"] = [{"text": t} for t in titles]
        params["asset_feed_spec"] = feed
    return params


# ---------------------------------------------------------------- Google: tracker + Drive ---

def google_session(s):
    """The Google user of `vacho google-auth` (needs the 0.22 login: Sheets + Drive read)."""
    if not (s.gads_client_id and s.gads_client_secret and s.gads_refresh_token):
        raise ConfigError("No Google login.", platform="Tracker",
                          hint="Run `vacho google-auth` (0.22 adds Sheets edit + Drive read).")
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.credentials import Credentials
    creds = Credentials(None, refresh_token=s.gads_refresh_token, client_id=s.gads_client_id,
                        client_secret=s.gads_client_secret, token_uri="https://oauth2.googleapis.com/token")
    # No `scopes` on refresh: asking for one the login lacks makes Google answer invalid_scope for
    # everything. Without it Google returns what was granted and a missing scope shows as a clear 403.
    return AuthorizedSession(creds)


def _gcheck(r, what: str):
    if r.status_code == 403 and "insufficient" in (getattr(r, "text", "") or "").lower():
        raise ConfigError(f"Your Google login has no permission for {what}.", platform="Tracker",
                          hint="Run `vacho google-auth` and tick every box (Sheets and Drive too), then restart "
                               "the Claude Code session so Vacho reads the new login.")
    if r.status_code in (401, 403):
        raise ConfigError(f"Google refused {what} (HTTP {r.status_code}).", platform="Tracker",
                          hint="Run `vacho google-auth` again (0.22 asks for Sheets edit and Drive read) and "
                               "check the Google user has access to the sheet and the Drive files.")
    if r.status_code == 404:
        raise ConfigError(f"Google did not find {what} (404).", platform="Tracker",
                          hint="Check TRACKER_SHEET_ID / TRACKER_TAB, or that the Drive file is shared.")
    if r.status_code >= 400:
        raise APIError(f"Google returned HTTP {r.status_code} for {what}.", platform="Tracker")


class LocalTracker:
    """The tracker as a CSV file on this PC (0.54), for a client without a Google Sheet or the lab: same columns,
    Vacho fills its own ones there. Saved as UTF-8 with BOM so Excel opens it with accents."""

    def __init__(self, path: Path):
        self.path, self.tab = Path(path), Path(path).name

    def values(self) -> list[list[str]]:
        import csv
        with self.path.open(encoding="utf-8-sig", newline="") as f:
            return [list(r) for r in csv.reader(f)]

    def write(self, cells: dict[str, str]) -> None:
        import csv
        if not cells:
            return
        rows = self.values()
        for a1, v in cells.items():
            m = re.fullmatch(r"([A-Z]+)(\d+)", a1)
            col = 0
            for ch in m.group(1):
                col = col * 26 + ord(ch) - 64
            r, c = int(m.group(2)) - 1, col - 1
            while len(rows) <= r:
                rows.append([])
            rows[r] += [""] * (c + 1 - len(rows[r]))
            rows[r][c] = v
        with self.path.open("w", encoding="utf-8-sig", newline="") as f:
            csv.writer(f).writerows(rows)


def local_tracker_path(root: Path, s) -> Path:
    p = Path(s.tracker_file) if s.tracker_file else Path("trackers") / f"{s.client}.csv"
    return p if p.is_absolute() else Path(root) / p


def open_tracker(reg, s, google=None, tab: str | None = None):
    """→ (tracker, Google session or None). The Google Sheet when TRACKER_SHEET_ID is set; otherwise the
    local CSV (trackers/<client>.csv or TRACKER_FILE). Without a Google login, Drive is simply skipped."""
    if s.tracker_sheet_id:
        http = google or google_session(s)
        return Tracker(http, s.tracker_sheet_id, tab or s.tracker_tab), http
    p = local_tracker_path(reg.configs.root, s)
    if not p.is_file():
        raise ConfigError(f"No tracker for '{s.client}'.", platform="Tracker",
                          hint=f"Set TRACKER_SHEET_ID (Google Sheet) in clients/{s.client}.env, or create the local "
                               f"tracker {p} (`vacho lanzar --client {s.client} --ejemplo` makes one to fill in).")
    http = google
    if http is None:
        try:
            http = google_session(s)
        except ConfigError:
            http = None
    return LocalTracker(p), http


class Tracker:
    def __init__(self, http, sheet_id: str, tab: str):
        self.http, self.sheet_id, self.tab = http, sheet_id, tab

    def _rng(self, a1: str) -> str:
        return f"'{self.tab.replace(chr(39), chr(39) * 2)}'!{a1}"

    def values(self) -> list[list[str]]:
        r = self.http.get(f"{SHEETS_URL}/{self.sheet_id}/values/{requests.utils.quote(self._rng('A1:AZ'))}",
                          timeout=60)
        _gcheck(r, "the tracker")
        return r.json().get("values", [])

    def write(self, cells: dict[str, str]) -> None:
        """{'L71': 'text', …} → one batch update, RAW (no formulas)."""
        if not cells:
            return
        body = {"valueInputOption": "RAW",
                "data": [{"range": self._rng(a1), "values": [[v]]} for a1, v in cells.items()]}
        r = self.http.post(f"{SHEETS_URL}/{self.sheet_id}/values:batchUpdate", json=body, timeout=60)
        _gcheck(r, "writing to the tracker")


def download(http, file_id: str, folder: Path) -> dict:
    r = http.get(f"{DRIVE_URL}/{file_id}", params={"fields": "id,name,mimeType,size",
                                                   "supportsAllDrives": "true"}, timeout=60)
    _gcheck(r, f"the Drive file {file_id}")
    meta = r.json()
    mime = meta.get("mimeType", "")
    kind = "video" if mime.startswith("video/") else "image" if mime.startswith("image/") else None
    if not kind:
        raise InputError(f"'{meta.get('name')}' is {mime or 'not a file'}: I only upload videos and images.",
                         platform="Drive")
    size = int(meta.get("size") or 0)
    cap = MAX_VIDEO_MB if kind == "video" else MAX_IMAGE_MB
    if size > cap * 1024 * 1024:
        raise InputError(f"'{meta.get('name')}' weighs {size // 2**20} MB (max {cap} MB).", platform="Drive")
    safe = re.sub(r"[^\w.\-]+", "_", meta.get("name") or file_id)[:120]
    path = Path(folder) / f"{file_id}_{safe}"
    if not (path.exists() and (not size or path.stat().st_size == size)):
        path.parent.mkdir(parents=True, exist_ok=True)
        with http.get(f"{DRIVE_URL}/{file_id}", params={"alt": "media", "supportsAllDrives": "true"},
                      timeout=600, stream=True) as d:
            _gcheck(d, f"the Drive file {file_id}")
            tmp = path.with_suffix(path.suffix + ".part")
            with open(tmp, "wb") as f:
                for chunk in d.iter_content(1 << 20):
                    f.write(chunk)
            tmp.replace(path)
    return {"path": path, "kind": kind, "name": meta.get("name"), "mime": mime}


# ---------------------------------------------------------------- Meta launch client --------

class LaunchClient:
    """Meta reads + POSTs restricted to the launch edges. Ads and ad set copies are always PAUSED;
    there is no delete and no way to set ACTIVE."""

    def __init__(self, token: str, app_secret: str | None, version: str, account: str,
                 session: requests.Session | None = None, sleep: Callable[[float], None] = time.sleep,
                 stop_file: Path | None = None):
        from .sources.meta_http import MetaReadClient
        self.read = MetaReadClient(token, app_secret, version, session=session, sleep=sleep)
        self.http = self.read._session
        self.stop_file, self.started = stop_file or stop_path(), time.time()
        self.waited, self.usage_pct = 0.0, 0.0
        self._renamed: dict[str, str] = {}
        self.retired: set[str] = set()
        self.base, self.auth = self.read.base, self.read._auth
        self.account, self.sleep = account, sleep
        self._secret, self._version = app_secret, version
        self.dropped_features: set[str] = set()

    def get(self, path, params=None):
        return self.read.get(path, params)

    def page_reader(self, page_id: str):
        """Reader with the Page's own token: Meta only shows a Page's posts and its Instagram's media to
        a Page token. The token stays inside the client (never returned or logged)."""
        from .sources.meta_http import MetaReadClient
        tok = (self.get(str(page_id), {"fields": "access_token"}) or {}).get("access_token")
        if not tok:
            return None
        return MetaReadClient(tok, self._secret, self._version, session=self.http, sleep=self.sleep)

    def pause(self, seconds: float, for_limit: bool = True) -> None:
        """Waits in short stretches, so a stop order is obeyed while waiting."""
        self.waited += seconds if for_limit else 0
        while seconds > 0:
            check_stop(self.stop_file, self.started)
            self.sleep(min(seconds, 15))
            seconds -= 15

    def _post(self, path: str, data: dict | None = None, files=None, timeout=120) -> dict:
        """Every write goes through here: it obeys the stop order, slows down when the account is close to Meta's
        limit and, if Meta says "too many calls" (nothing was created), waits and asks again."""
        from .sources.meta_http import parse_meta_error, usage
        body = {k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in (data or {}).items()}
        url = path if path.startswith("https://") else f"{self.base}/{path}"
        if self.usage_pct >= SLOW_AT and self.waited < MAX_WAIT:
            self.pause(30 if self.usage_pct >= SLOWER_AT else 5)
        for wait in (*RATE_WAITS, None):
            check_stop(self.stop_file, self.started)
            try:
                resp = self.http.post(url, data={**body, **self.auth}, files=files, timeout=timeout)
            except requests.RequestException as exc:
                raise LostAnswer(f"Network error during a write (state unknown; run again, Vacho resumes): {exc}",
                                 platform="Meta") from exc
            use = usage(resp)
            self.usage_pct = use["pct"]
            if resp.status_code < 400:
                return resp.json()
            err = parse_meta_error(resp)
            wait = wait and max(wait, use["wait_min"] * 60)
            if not isinstance(err, RateLimitError) or not wait or self.waited + wait > MAX_WAIT:
                raise err
            self.pause(wait)
        raise err

    def copy_adset(self, adset_id: str, start: str, end: str) -> str:
        out = self._post(f"{adset_id}/copies", {"deep_copy": "false", "status_option": "PAUSED",
                                                 "start_time": start, "end_time": end})
        new = str(out.get("copied_adset_id") or "")
        if not new.isdigit():
            raise LostAnswer(f"Meta did not return the copied ad set: {str(out)[:200]}", platform="Meta")
        return new

    RECREATE_FIELDS = ("campaign_id,billing_event,optimization_goal,bid_strategy,bid_amount,bid_constraints,"
                       "targeting,promoted_object,destination_type,daily_budget,attribution_spec,account_id")

    def create_adset_like(self, src: dict, name: str, start: str, end: str, daily_minor: int | None,
                          attribution_spec: list, whatsapp: str | None = None, validate: bool = False) -> str:
        """New PAUSED ad set in the same campaign with the source's settings (targeting, optimization,
        destination, bid) and a given attribution. For when Meta refuses /copies over a setting it no
        longer accepts on new ad sets. validate: Meta only checks it (validate_only), nothing is created."""
        keep = ("campaign_id", "billing_event", "optimization_goal", "bid_strategy", "bid_amount",
                "bid_constraints", "targeting", "promoted_object", "destination_type", "daily_budget")
        params = {k: src[k] for k in keep if src.get(k) not in (None, "", [], {})}
        if "campaign_id" not in params or "targeting" not in params:
            raise APIError("Could not read the source ad set's campaign/targeting to recreate it.", platform="Meta")
        params["targeting"], gone = clean_targeting(params["targeting"])
        self.retired.update(gone)
        params.update({"name": name[:400], "start_time": start, "end_time": end, "status": "PAUSED",
                       "attribution_spec": attribution_spec})
        if daily_minor:
            params["daily_budget"] = int(daily_minor)
        if whatsapp:
            # the number lives in promoted_object and Meta locks it once the ad set exists: set it now
            po = dict(params.get("promoted_object") or {})
            if not po.get("page_id"):
                raise APIError("The source ad set has no promoted_object/page to attach the WhatsApp number to.",
                               platform="Meta")
            po["whatsapp_phone_number"] = re.sub(r"\D", "", whatsapp)
            params["promoted_object"] = po
        if validate:
            self._post(f"{self.account}/adsets", {**params, "execution_options": ["validate_only"]})
            return ""
        out = self._post(f"{self.account}/adsets", params)
        new = str(out.get("id") or "")
        if not new.isdigit():
            raise APIError(f"Meta did not return the new ad set: {str(out)[:200]}", platform="Meta")
        return new

    def swap_creative(self, ad_id: str, creative_id: str) -> None:
        """Give an existing ad a new creative (only the creative field; status untouched)."""
        if not str(ad_id).isdigit() or not str(creative_id).isdigit():
            raise InputError("Invalid id.", platform="Meta")
        self._post(str(ad_id), {"creative": {"creative_id": str(creative_id)}})

    def set_copy_budget(self, adset_id: str, minor: int) -> None:
        """Daily budget of the ad set this launch just copied (paused). Nothing else is writable here."""
        if not str(adset_id).isdigit() or int(minor) <= 0:
            raise InputError("Invalid ad set id or budget.", platform="Meta")
        self._post(str(adset_id), {"daily_budget": int(minor)})

    def rename(self, object_id: str, name: str) -> None:
        if not object_id.isdigit():
            raise InputError("Invalid id.", platform="Meta")
        self._post(object_id, {"name": name[:400]})

    def upload_image(self, path: Path) -> str:
        # bytes, not the open file: if Meta asks to wait, the same content is sent again
        out = self._post(f"{self.account}/adimages", files={"filename": (path.name, Path(path).read_bytes())})
        imgs = out.get("images") or {}
        h = next(iter(imgs.values()), {}).get("hash")
        if not h:
            raise APIError("Meta did not return an image hash.", platform="Meta")
        return h

    def upload_video(self, path: Path, name: str) -> str:
        """Resumable upload in chunks to graph-video (what Ads Manager does). A single POST of a large
        file to graph.facebook.com is refused with HTTP 413."""
        path = Path(path)
        size = path.stat().st_size
        url = f"{self.base.replace('://graph.facebook.com', '://graph-video.facebook.com')}/{self.account}/advideos"
        start = self._post(url, {"upload_phase": "start", "file_size": size})
        session, vid = str(start.get("upload_session_id") or ""), str(start.get("video_id") or "")
        if not session or not vid.isdigit():
            raise APIError(f"Meta did not open the video upload: {str(start)[:200]}", platform="Meta")
        lo, hi = int(start.get("start_offset", 0)), int(start.get("end_offset", 0))
        with open(path, "rb") as f:
            for _ in range(10_000):
                if lo >= hi:
                    break
                f.seek(lo)
                chunk = f.read(hi - lo)
                out = self._post(url, {"upload_phase": "transfer", "upload_session_id": session,
                                       "start_offset": lo},
                                 files={"video_file_chunk": (path.name, chunk)}, timeout=600)
                lo, hi = int(out.get("start_offset", hi)), int(out.get("end_offset", hi))
        done = self._post(url, {"upload_phase": "finish", "upload_session_id": session, "title": name[:200]})
        if done.get("success") is False:
            raise APIError(f"Meta did not finish the video upload: {str(done)[:200]}", platform="Meta")
        return vid

    def video_ready(self, video_id: str, tries: int = 40, every: float = 15) -> str | None:
        """→ thumbnail URL once Meta has processed the video, or None if still processing."""
        for _ in range(tries):
            st = self.get(video_id, {"fields": "status"}).get("status") or {}
            if st.get("video_status") == "ready":
                th = self.get(f"{video_id}/thumbnails", {}).get("data") or []
                pick = next((t for t in th if t.get("is_preferred")), th[0] if th else None)
                if pick and pick.get("uri"):
                    return pick["uri"]
            if st.get("video_status") == "error":
                raise APIError(f"Meta could not process video {video_id}.", platform="Meta")
            self.pause(every, for_limit=False)
        return None

    def _known_features(self, params: dict) -> dict:
        """A copy of the creative with only the enhancement names Meta accepted so far in this run."""
        params = json.loads(json.dumps(params))
        spec = (params.get("degrees_of_freedom_spec") or {}).get("creative_features_spec")
        if isinstance(spec, dict):
            for k in (*DEPRECATED_FEATURES, *self.dropped_features):  # also when an old creative is reused (adversion)
                spec.pop(k, None)
            for k, new in self._renamed.items():
                if k in spec:
                    spec[new] = spec.pop(k)
            if not spec:
                params.pop("degrees_of_freedom_spec", None)
        return params

    def create_creative(self, params: dict, validate: bool = False) -> str:
        """Meta renames the Advantage+ creative features it accepts: when it refuses one ("Param key 'x' in
        degrees_of_freedom_spec must be one of {...}"), use its uppercase name if Meta lists it, else drop
        it, and retry. Dropped ones are kept in self.dropped_features to tell the user, and the next creatives
        already go without them. validate: the same filters, but Meta only checks it and creates nothing."""
        params = self._known_features(params)
        extra = {"execution_options": ["validate_only"]} if validate else {}
        for _ in range(20):
            try:
                out = self._post(f"{self.account}/adcreatives", {**params, **extra})
                break
            except VachoError as exc:
                said = str(exc)
                spec = ((params.get("degrees_of_freedom_spec") or {}).get("creative_features_spec") or {})
                m = DOF_KEY_RX.search(said)
                key = m.group(1) if m else next((k for k in spec if DOF_RX.search(said) and
                                                 re.search(rf"\b{re.escape(k)}\b", said)), None)
                if key not in spec:
                    raise
                val = spec.pop(key)
                if key.upper() != key and re.search(rf"\b{re.escape(key.upper())}\b", said):
                    spec[key.upper()] = val
                    self._renamed[key] = key.upper()
                else:
                    self.dropped_features.add(key)
                if not spec:
                    params.pop("degrees_of_freedom_spec", None)
        else:
            raise APIError("Meta kept refusing the Advantage+ opt-outs.", platform="Meta")
        if validate:
            return ""
        cid = str(out.get("id") or "")
        if not cid.isdigit():
            raise APIError("Meta did not return a creative id.", platform="Meta")
        return cid

    def enhancements_on(self, creative_id: str) -> list[str]:
        """Advantage+ enhancements Meta left on in a creative Vacho made, read back from Meta."""
        dof = (self.get(str(creative_id), {"fields": "degrees_of_freedom_spec"}) or {}).get("degrees_of_freedom_spec")
        feats = (dof or {}).get("creative_features_spec") or {}
        return sorted(k for k, v in feats.items() if isinstance(v, dict) and v.get("enroll_status") == "OPT_IN")

    def validate_ad(self, adset_id: str, creative: dict) -> None:
        """Meta checks a whole ad (Page access, app Live, destination of the ad set) and creates nothing."""
        self._post(f"{self.account}/ads", {"name": "Vacho: prueba", "adset_id": str(adset_id),
                                           "creative": self._known_features(creative),
                                           "status": "PAUSED", "execution_options": ["validate_only"]})

    def create_ad(self, name: str, adset_id: str, creative_id: str) -> str:
        out = self._post(f"{self.account}/ads", {"name": name[:400], "adset_id": adset_id,
                                                 "creative": {"creative_id": creative_id},
                                                 "status": "PAUSED"})
        aid = str(out.get("id") or "")
        if not aid.isdigit():
            raise APIError("Meta did not return an ad id.", platform="Meta")
        return aid


# ---------------------------------------------------------------- orchestration -------------

def library_pieces(meta, account: str) -> dict[str, dict]:
    """Videos and images already in the ad account's media library, by name (title without extension)."""
    out: dict[str, dict] = {}
    for v in meta.read.get_all(f"{account}/advideos", {"fields": "id,title,created_time", "limit": 200}):
        t = v.get("title") or ""
        if t and str(v.get("id", "")).isdigit():
            out.setdefault(name_key(t), {"from": "library", "kind": "video", "video_id": str(v["id"]), "name": t})
    for i in meta.read.get_all(f"{account}/adimages", {"fields": "name,hash", "limit": 200}):
        t = i.get("name") or ""
        if t and i.get("hash"):
            out.setdefault(name_key(t), {"from": "library", "kind": "image", "hash": i["hash"], "name": t})
    return out


def find_pieces(reg, s, http, month: str, meta=None) -> tuple[dict, dict]:
    """Pieces of the month, by name: the ad account's media library first (nothing to upload), then the
    local folder, then the Drive folder. → (index, summary)."""
    local_dir = Path(fill_month(s.meta_launch_local_dir, month, s.client)) if s.meta_launch_local_dir else \
        Path(reg.configs.root) / "creativos" / s.client / month
    if not local_dir.is_absolute():
        local_dir = Path(reg.configs.root) / local_dir
    local = local_pieces(local_dir)
    folder = fill_month(s.meta_launch_drive_folder, month, s.client) if s.meta_launch_drive_folder else ""
    drive, fid, err = {}, None, None
    if folder and http is not None:
        try:
            drive, fid = drive_pieces(http, folder)
        except VachoError as exc:
            err = str(exc)[:200]
    lib, lib_err = {}, None
    if meta is not None:
        try:
            lib = library_pieces(meta, s.meta_account)
        except VachoError as exc:
            lib_err = str(exc)[:200]
    summary = {"local_dir": str(local_dir), "local_files": len(local), "drive_folder": folder,
               "drive_folder_found": bool(fid), "drive_files": len(drive), "library_files": len(lib)}
    if err:
        summary["drive_error"] = err
    if lib_err:
        summary["library_error"] = lib_err
    # only names that are pieces of this month matter from the library: keep the whole index, the tracker
    # rows pick what they need; library wins (already uploaded and processed)
    return {**drive, **local, **lib}, summary


def state_path(root: Path, client: str, month: str, line: int | None = None) -> Path:
    """One state per month; a second line of the month's proposal (0.54) keeps its own."""
    name = month if not line or line == 1 else f"{month}-linea{line}"
    return Path(root) / "launch" / client / f"{name}.json"


def _load_state(p: Path) -> dict:
    return read_json(p, {"adset": None, "rows": {}})


def asked_copy(source: str, name: str) -> dict:
    """Noted before asking Meta for an ad set: if its answer is lost, lost_copy finds it instead of making another."""
    return {"source": str(source), "name": name, "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}


def lost_copy(meta, account: str, mark: dict | None, known=()) -> str | None:
    """The ad set an earlier run asked for and never heard back about, or None. If Meta does not answer, it raises:
    copying again without looking could leave two."""
    if not mark:
        return None
    since = meta_time(mark["at"]) - timedelta(minutes=5)  # the two clocks may not agree
    for a in meta.read.get_all(f"{account}/adsets", {
            "fields": "id,name,status,source_adset_id,created_time", "limit": 500}):
        born = meta_time(a.get("created_time"))
        # Vacho makes them paused: one that is on was made by someone else
        if born and born >= since and str(a["id"]) not in known and a.get("status", "PAUSED") == "PAUSED" and \
                (str(a.get("source_adset_id") or "") == mark["source"] or a.get("name") == mark["name"]):
            return str(a["id"])
    return None


def _save_state(p: Path, st: dict) -> None:
    write_json(p, st, indent=2)


def _finish_setup(meta, st: dict, sp: Path, brief: dict | None, report: dict, log, base: dict) -> None:
    """Name and budget of the ad set this month's launch made. Whatever is missing stays noted in the state (`setup`),
    and the next run does it: a copy must never stay with last month's budget without anyone knowing."""
    from . import brief as brief_mod
    if not st.get("setup"):
        return
    name = report["adset"]["new_name"] = st["setup"]["name"]
    try:
        if not st["setup"].get("named"):
            meta.rename(st["adset"], name)
            st["setup"]["named"] = True
            _save_state(sp, st)
        if brief and brief.get("daily_budget") and brief.get("mode") == "copy" and not st.get("budget_set"):
            meta.set_copy_budget(st["adset"], brief_mod.to_minor(brief["daily_budget"], brief.get("currency", "USD")))
            st["budget_set"] = True
            log.append(**base, entity_type="adset", entity_id=st["adset"], entity_name=name, action="launch_set_budget",
                       field="daily_budget", before="copy", after=str(brief["daily_budget"]), status="executed")
    except LaunchStopped:
        raise
    except VachoError as exc:
        report["questions"].append(
            f"No pude terminar de armar el conjunto «{name}» ({str(exc)[:160]}): está en pausa, pero puede tener el nombre o "
            "el presupuesto del mes pasado. Vuelve a correr el lanzamiento para terminarlo, o revísalo en Ads Manager "
            "antes de prender.")
        return
    st.pop("setup")
    _save_state(sp, st)


def _existing_ads(meta, account: str) -> set[str]:
    rows = meta.read.get_all(f"{account}/ads", {"fields": "name", "limit": 500,
                                                "effective_status": json.dumps(
                                                    ["ACTIVE", "PAUSED", "PENDING_REVIEW", "DISAPPROVED",
                                                     "PREAPPROVED", "PENDING_BILLING_INFO", "CAMPAIGN_PAUSED",
                                                     "ADSET_PAUSED", "IN_PROCESS", "WITH_ISSUES"])})
    return {r.get("name", "") for r in rows}


def _account_adsets(meta, s) -> list[dict]:
    """The account's ad sets, read once per run (Meta counts every call toward the account's limit)."""
    path = f"{s.meta_launch_campaign_id}/adsets" if s.meta_launch_campaign_id else f"{s.meta_account}/adsets"
    cache = getattr(meta, "_adsets_cache", None)
    if cache is not None and path in cache:
        return [dict(a) for a in cache[path]]
    sets = meta.read.get_all(path, {"fields": "id,name,account_id,campaign_id,created_time,effective_status",
                                    "limit": 200})
    try:
        if cache is None:
            meta._adsets_cache = cache = {}
        cache[path] = [dict(a) for a in sets]
    except AttributeError:
        pass
    acc = s.meta_account.removeprefix("act_")
    sets = [a for a in sets if str(a.get("account_id", acc)) == acc]
    sets.sort(key=lambda a: a.get("created_time", ""), reverse=True)
    return sets


def _own_adset(meta, s, adset_id: str) -> dict:
    """The ad set, only if it belongs to the client's ad account."""
    a = meta.get(str(adset_id), {"fields": "id,name,account_id,campaign_id,effective_status"}) or {}
    if str(a.get("account_id", "")) != s.meta_account.removeprefix("act_"):
        raise GuardrailError(f"The ad set {adset_id} is not in this client's ad account.", platform="Meta")
    return {"id": str(a.get("id") or adset_id), "name": a.get("name", ""), "campaign_id": a.get("campaign_id"),
            "effective_status": a.get("effective_status")}


def _find_adsets(meta, s, month: str) -> tuple[dict | None, dict | None]:
    """→ (last month's ad set to copy, this month's ad set if it already exists)."""
    m = int(month[5:7])
    prev = MONTHS_ES[(m - 2) % 12]
    sets = _account_adsets(meta, s)
    src = next((a for a in sets if prev in _plain(a.get("name"))), None)
    target_name = rename_for_month(src["name"], prev, month) if src else None
    cur = next((a for a in sets if target_name and a.get("name") == target_name), None) or \
        next((a for a in sets if MONTHS_ES[m - 1] in _plain(a.get("name"))), None)
    return src, cur


def _wa(x) -> str:
    return re.sub(r"\D", "", str(x or ""))[-9:]


def _adset_wa(meta, adset_id: str) -> str | None:
    """The WhatsApp number an ad set sends to (promoted_object), or None if the API does not show one."""
    try:
        po = (meta.get(adset_id, {"fields": "promoted_object"}) or {}).get("promoted_object") or {}
    except VachoError:
        return None
    return str(po["whatsapp_phone_number"]) if po.get("whatsapp_phone_number") else None


def _new_attribution(spec) -> list:
    """Attribution for an ad set Vacho creates: the source's, unless it has a click window over 1 day
    (Meta no longer accepts those on new ad sets)."""
    spec = [x for x in (spec or []) if isinstance(x, dict)]
    if not spec or any(x.get("event_type") == "CLICK_THROUGH" and int(x.get("window_days") or 0) > 1
                       for x in spec):
        return ATTRIBUTION_FALLBACK
    return spec


def preflight(reg, s, meta, report: dict, brief: dict | None) -> list[dict]:
    """Everything that made a real run fail before, checked in the dry run: piece size and format, the
    source ad set's attribution, identity, WhatsApp number, brief vs plan, naming, repeated ad names."""
    out: list[dict] = []

    def add(check, status, msg):
        out.append({"check": check, "status": status, "msg": msg})
    ready = [c for c in report.get("rows", []) if c.get("ready")]
    for c in ready:
        pc = c.get("piece") or {}
        if pc.get("from") == "local" and pc.get("path"):
            p = Path(pc["path"])
            try:
                mb = p.stat().st_size / 2**20
            except OSError:
                add("pieza", "error", f"«{c['asset']}»: no encuentro el archivo {p.name}")
                continue
            if p.suffix.lower() not in VIDEO_EXT | IMAGE_EXT:
                add("pieza", "error", f"«{c['asset']}»: formato {p.suffix} no se sube")
            elif mb > MAX_VIDEO_MB:
                add("pieza", "error", f"«{c['asset']}»: {mb:.0f} MB pasa el tope de {MAX_VIDEO_MB} MB")
            elif mb > 500:
                add("pieza", "warn", f"«{c['asset']}»: {mb:.0f} MB, la subida tarda varios minutos")
    names = Counter(c["asset"] for c in ready)
    for n, k in names.items():
        if k > 1:
            add("nombres", "error", f"«{n}» está {k} veces en el mes: Meta tendría anuncios con el mismo nombre")
    a = report.get("adset") or {}
    if a.get("copy_from"):
        try:
            cfg = meta.get(a["copy_from"]["id"], {"fields": "attribution_spec,optimization_goal,promoted_object"}) or {}
            long = [x for x in cfg.get("attribution_spec") or [] if x.get("event_type") == "CLICK_THROUGH"
                    and int(x.get("window_days") or 0) > 1]
            wa = (cfg.get("promoted_object") or {}).get("whatsapp_phone_number")
            want = (brief or {}).get("whatsapp_number")
            if long:
                add("atribución", "warn", f"el conjunto origen usa {long[0]['window_days']} días después del clic: " +
                    ("como Vacho crea el conjunto (no lo copia), va con 1 día después del clic"
                     if want and _wa(wa) != _wa(want) else "si Meta rechaza la copia, Vacho lo recrea con 1 día"))
            if want and _wa(wa) != _wa(want):
                add("whatsapp", "warn", f"el conjunto origen manda al {wa or 'número de la página'}; el brief "
                                        f"pide {want}: como Meta no deja cambiar el número después, Vacho crea "
                                        "el conjunto nuevo (no lo copia) con el número del brief")
        except VachoError as exc:
            add("conjunto", "warn", f"no pude leer el conjunto origen ({str(exc)[:120]})")
    want = (brief or {}).get("whatsapp_number")
    if a.get("existing") and want:
        wa = _adset_wa(meta, a["existing"]["id"])
        if not wa:
            add("whatsapp", "warn", f"no veo en la API a qué número manda «{a['existing']['name']}»: revísalo en "
                                    f"Ads Manager (debe ser {want})")
        elif _wa(wa) != _wa(want):
            add("whatsapp", "error", f"«{a['existing']['name']}» manda al {wa} y Meta no deja cambiar el número "
                                     f"una vez creado el conjunto. Lanza con new_adset=True (crea uno nuevo con "
                                     f"{want}; el viejo queda pausado para que lo borres) o quita el número del brief")
    if (brief or {}).get("whatsapp_number") and report.get("wa_numbers") and not any(
            re.sub(r"\D", "", n)[-9:] == re.sub(r"\D", "", brief["whatsapp_number"])[-9:]
            for n in report["wa_numbers"]):
        add("whatsapp", "warn", f"el tracker dice {', '.join(report['wa_numbers'])}; el brief pide "
                                f"{brief['whatsapp_number']}")
    if not brief:
        add("brief", "warn", "sin brief del mes: no se contrastó el presupuesto con el plan (launch_brief)")
    elif (brief.get("contrast") or {}).get("pct") and brief["contrast"]["pct"] > 105:
        add("plan", "warn", f"el brief cierra el mes en {brief['contrast']['pct']}% del plan "
                            f"({brief.get('over_plan_reason') or 'sin razón'})")
    try:
        from .brief import _identities
        ids = {i["id"] for i in _identities(meta, s)}
        want = {str((brief or {}).get("ig_user_id") or s.meta_ig_user_id or "")} | \
            set(((brief or {}).get("row_identity") or {}).values())
        bad = sorted(i for i in want if i and ids and i not in ids)
        if bad:
            add("identidad", "error", f"Instagram {', '.join(bad)} no está conectado a la cuenta publicitaria")
    except Exception:  # noqa: BLE001
        pass
    if hasattr(meta, "validate_ad"):  # 0.61: permissions first, before a single upload
        from .launch_access import check as access
        try:
            report["access"] = access(reg, s.client, meta)
            for r in report["access"]["checks"]:
                if r["status"] != "ok":
                    add(r["check"], r["status"], r["msg"] + (f" → {r['link']}" if r.get("link") else ""))
        except RateLimitError as exc:
            add("permisos", "error" if report.get("mode") == "execute" else "warn",
                f"Meta limitó las llamadas y no pude revisar los permisos ({str(exc)[:120]}): reintenta en 15–30 minutos")
    conv = None
    try:
        from .naming import load as nload, template_regex
        conv = nload(reg.configs.root, s.client).get("adset", {}).get("template")
        if conv and a.get("new_name") and not template_regex(conv).fullmatch(a["new_name"]):
            add("nombres", "warn", f"«{a['new_name']}» no sigue la convención aprobada ({conv})")
    except Exception:  # noqa: BLE001
        pass
    if not out:
        add("todo", "ok", "sin problemas conocidos")
    return out


def _last_month_style(meta, s, report: dict, brief: dict | None, rows: list[dict], cta: str) -> None:
    """0.61: warns when a new text lacks what last month's texts had almost always. Never blocks."""
    from .copy_rules import missing_parts, read_style
    src = ((report.get("adset") or {}).get("copy_from") or {}).get("id") or (brief or {}).get("source_adset_id")
    if not src:
        return
    try:
        st = read_style(meta, src)
    except VachoError:
        return
    if not st["texts"]:
        return
    report["last_month_style"] = st
    for c in rows:
        for msg in missing_parts(st, c["texts"]) if c.get("texts") else []:
            c["issues"].append({"level": "warn", "msg": msg})
    if st.get("whatsapp") and cta == "WHATSAPP_MESSAGE" and rows and not any(c.get("wa_prefill") for c in rows):
        report["questions"].append("El mes pasado los anuncios abrían WhatsApp con un mensaje ya escrito (está en "
                                   "last_month_style.whatsapp) y este mes no: ¿lo ponemos? Va en las columnas «Mensaje "
                                   "prellenado» y «Saludo» del tracker.")


def _next_adset_name(meta, s, name: str, month: str) -> str | None:
    """Name of the month's copy: month words, quarter and next free Wave (naming.next_name)."""
    from .naming import month_words, next_name
    try:
        existing = [a.get("name", "") for a in _account_adsets(meta, s)]
    except VachoError:
        existing = []
    out = next_name(name, month, existing)
    return out if out != name or month_words(name) else None


def _tz_iso(d: date, tz: str, end: bool) -> str:
    t = datetime(d.year, d.month, d.day, 23, 59, 0) if end else datetime.now(ZoneInfo(tz)).replace(tzinfo=None)
    return t.replace(tzinfo=ZoneInfo(tz)).isoformat(timespec="seconds")


def run(reg, client: str | None = None, month: str | None = None, execute: bool = False,
        confirm: bool = False, reason: str = "", google=None, meta=None, tab: str | None = None,
        source_adset_id: str | None = None, adset_name: str | None = None,
        target_adset_id: str | None = None, new_adset: bool = False, line: int | None = None,
        rehearse: bool = False) -> dict:
    """See _run. Executing runs one at a time per client, and can be stopped (launch_guard, 0.61)."""
    how = dict(started=time.time(), google=google, meta=meta, tab=tab, source_adset_id=source_adset_id, adset_name=adset_name,
               target_adset_id=target_adset_id, new_adset=new_adset, line=line, rehearse=rehearse)
    if not execute:
        return _run(reg, client, month, False, confirm, reason, **how)
    with only_one(reg.configs.root, reg.settings(client).client, "lanzamiento del mes"):
        return _run(reg, client, month, True, confirm, reason, **how)


def _run(reg, client: str | None, month: str | None, execute: bool, confirm: bool, reason: str, google=None,
         meta=None, tab: str | None = None, source_adset_id: str | None = None, adset_name: str | None = None,
         target_adset_id: str | None = None, new_adset: bool = False, line: int | None = None,
         rehearse: bool = False, started: float | None = None) -> dict:
    """source_adset_id: copy this ad set instead of guessing last month's by name. adset_name: name for
    the copy. target_adset_id: put the ads in this existing ad set (no copy). Both must be in the
    client's ad account. new_adset: do not reuse this month's ad set when it sends to another WhatsApp
    number than the brief's (Meta locks the number): create a new one, the old one stays paused.
    line: the line of the month's proposal (0.54) when it has more than one for Meta; rows go by the tracker's
    «Línea» column (empty = line 1).
    rehearse: on a dry run, Meta also checks the ad set and every creative (validate_only), creating nothing."""
    s = reg.settings(client)
    tz = s.timezone
    month = month or datetime.now(ZoneInfo(tz)).strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise InputError("month must be YYYY-MM.")
    if execute:
        s.require_meta_launch()
        if not confirm or not (reason or "").strip():
            raise GuardrailError("Executing needs confirm=True and a reason (it goes to the changelog). "
                                 "Run the dry run first and review it.", platform="Meta")
    tracker, http = open_tracker(reg, s, google, tab)
    local = isinstance(tracker, LocalTracker)
    values = tracker.values()
    cols, rows = month_rows(values, month)
    whole_month = rows
    if line is not None and line < 1:
        raise InputError("line must be 1 or more.")
    line_q = None
    if line and line > 1 and "line" not in cols:
        line_q = (f"Para la línea {line} el tracker necesita una columna «Línea» con el número de línea en cada "
                  "fila: sin ella no sé qué piezas van a este conjunto.")
        rows = []
    elif "line" in cols:
        want = str(line or 1)
        rows = [r for r in rows if (str(r.get("line") or "").strip() or "1") == want]
    cta, cta_link = s.meta_launch_cta, None
    report: dict[str, Any] = {"client": s.client, "month": month, "tab": tracker.tab,
                              "mode": "execute" if execute else "dry_run",
                              "tracker_rows": len(rows), "rows": [], "adset": None, "created": [],
                              "questions": [], "tracker_written": False}
    if line:
        report["line"] = line
    if line_q:
        report["questions"].append(line_q)
        return _save_report(reg, s, report)
    if not rows:
        report["questions"].append(f"El tracker no tiene filas de {MONTHS_ES[int(month[5:]) - 1]} "
                                   f"(la columna Campaña debe terminar en el mes, p. ej. 'AON "
                                   f"{MONTHS_ES[int(month[5:]) - 1].upper()}').")
        return _save_report(reg, s, report)

    existing: set[str] = set()
    if meta is None and s.meta_write_access_token and s.meta_ad_account_id:
        meta = LaunchClient(s.meta_write_access_token, s.meta_app_secret, s.meta_api_version, s.meta_account,
                            stop_file=stop_path(reg.configs.root))
        meta.started = started or meta.started  # a stop given while the tracker was being read counts too
    if meta is not None:
        try:
            existing = _existing_ads(meta, s.meta_account)
        except VachoError as exc:
            report["questions"].append(f"No pude leer los anuncios de Meta ({str(exc)[:160]}).")
            if execute:
                # without this read Vacho cannot check for duplicates: never create blind
                limited = "(#17)" in str(exc) or "code 17" in str(exc).lower() or "rate" in str(exc).lower()
                raise GuardrailError("No pude leer los anuncios que ya hay en Meta, así que no puedo comprobar "
                                     "duplicados: no creo nada." + (" Meta limitó las llamadas de la cuenta; "
                                     "reintenta en 15–30 minutos." if limited else ""), platform="Meta") from exc
    pieces, report["pieces"] = find_pieces(reg, s, http, month, meta)
    from . import copy_rules
    rules = copy_rules.load(reg.configs.root, s.client)
    checked = [check_row(r, month, existing, pieces, rules) for r in rows]
    if rules["one_title"]:
        recent = None
        if meta is not None:
            try:
                recent = copy_rules.recent_titles(meta, s.meta_account)
            except VachoError as exc:
                report["questions"].append("No pude leer los títulos de los anuncios recientes "
                                           f"({str(exc)[:120]}): solo comparé los del mes entre sí.")
        clash = copy_rules.check_titles(rules, [{"row": r["row"], "asset": r.get("asset"),
                                                 "titles": split_texts(r.get("titles", ""))} for r in whole_month], recent)
        for c in checked:
            for msg in clash.get(c["row"], []):
                c["issues"].append({"level": "error", "msg": msg})
                c["ready"] = False
    report["rows"] = checked
    report["wa_numbers"] = sorted({r.get("wa_number", "").strip() for r in rows if r.get("wa_number", "").strip()})
    from . import brief as brief_mod
    brief = brief_mod.load(reg.configs.root, s.client, month)
    from_brief = bool(brief and not (source_adset_id or target_adset_id))
    if from_brief:
        source_adset_id, target_adset_id = brief.get("source_adset_id"), brief.get("target_adset_id")
        adset_name = adset_name or brief.get("adset_name")
    want_wa = (brief or {}).get("whatsapp_number")
    if new_adset and (target_adset_id or not want_wa):
        raise InputError("new_adset rehace el conjunto del mes con el WhatsApp del brief: necesita un brief con "
                         "whatsapp_number y en modo copia (no target_adset_id).")
    report["brief"] = brief and {k: brief.get(k) for k in ("mode", "source_name", "adset_name", "daily_budget",
                                                            "currency", "previous", "end", "contrast")}
    if brief and "running_daily" not in (brief.get("contrast") or {}):
        report["questions"].append("El brief se guardó con una versión que no contaba lo que la cuenta ya gasta "
                                   "por día: rehazlo (launch_brief → launch_brief_save) antes de ejecutar.")
        if execute:
            raise GuardrailError("Brief guardado con la proyección vieja (0.24.0): rehazlo antes de ejecutar.",
                                 platform="Meta")
    if brief and brief.get("previous") == "pause":
        report["questions"].append(f"Brief: al prender el mes nuevo, pausa «{brief.get('source_name')}» en Ads "
                                   "Manager (Vacho no activa ni pausa conjuntos).")
    used = {name_key(c["asset"] or "") for c in checked}
    extra = sorted(p["name"] for k, p in pieces.items() if k not in used)
    if extra:
        report["questions"].append("Archivos en la carpeta del mes sin fila en el tracker (¿el nombre no coincide "
                                   f"con 'Nombre de Asset'?): {', '.join(extra[:10])}.")
    ready = [c for c in checked if c["ready"]]
    if len(ready) > s.meta_launch_max_ads:
        report["questions"].append(f"Hay {len(ready)} piezas listas y el tope por corrida es "
                                   f"{s.meta_launch_max_ads}: subo las primeras.")
        ready = ready[:s.meta_launch_max_ads]

    # An ad set this launch already created (state file) or one with the planned name wins over copying:
    # the dry run must show the same thing the execution will do.
    made = _load_state(state_path(reg.configs.root, s.client, month, line)).get("adset") if meta is not None else None
    if meta is not None and not target_adset_id and (made or adset_name):
        hit = None
        if made:
            try:
                hit = _own_adset(meta, s, made)
            except VachoError:
                hit = None
        if not hit and adset_name:
            hit = next((a for a in _account_adsets(meta, s) if a.get("name") == adset_name.strip()), None)
        if hit and new_adset:
            wa = _adset_wa(meta, hit["id"])
            if _wa(wa) != _wa(want_wa):
                report["adset_replaced"] = {"id": hit["id"], "name": hit.get("name"), "whatsapp": wa,
                                            "why": f"manda al {wa or '¿?'} y el brief pide {want_wa}; el número "
                                                   "no se cambia: creo uno nuevo y este queda pausado"}
                hit = None
        if hit:
            source_adset_id, target_adset_id = None, hit["id"]
            report["adset_reused"] = {"id": hit["id"], "name": hit.get("name"),
                                      "why": "ya lo creó un lanzamiento anterior" if made else "ya existe con ese nombre"}

    if meta is not None and (source_adset_id or target_adset_id):
        if source_adset_id and target_adset_id:
            raise InputError("Give source_adset_id (copy it) or target_adset_id (use it), not both.")
        if target_adset_id:
            cur = _own_adset(meta, s, target_adset_id)
            report["adset"] = {"copy_from": None, "existing": {"id": cur["id"], "name": cur["name"]},
                               "new_name": None, "chosen_by": "brief" if from_brief else "user"}
        else:
            src = _own_adset(meta, s, source_adset_id)
            name = (adset_name or "").strip() or \
                _next_adset_name(meta, s, src["name"], month)
            if report.get("adset_replaced") and name and \
                    name in {a.get("name") for a in _account_adsets(meta, s)}:
                name = _next_adset_name(meta, s, src["name"], month) or f"{name} v2"
            report["adset"] = {"copy_from": {"id": src["id"], "name": src["name"]}, "existing": None,
                               "new_name": name, "chosen_by": "brief" if from_brief else "user"}
            if not name:
                report["questions"].append(f"¿Con qué nombre creo la copia de «{src['name']}»? Pásalo en "
                                           "adset_name (el nombre no trae el mes pasado para cambiarlo solo).")
    elif meta is not None:
        src, cur = _find_adsets(meta, s, month)
        new_name = _next_adset_name(meta, s, src["name"], month) if src else None
        if src and adset_name and not cur:
            new_name = adset_name.strip()
        report["adset"] = {"copy_from": src and {"id": src["id"], "name": src["name"]},
                           "existing": cur and {"id": cur["id"], "name": cur["name"]},
                           "new_name": None if cur else new_name, "chosen_by": "name"}
        if not src and not cur:
            report["adset_candidates"] = [
                {k: a.get(k) for k in ("id", "name", "campaign_id", "created_time", "effective_status")}
                for a in _account_adsets(meta, s)[:5]]
            report["questions"].append("No encontré el conjunto del mes pasado por su nombre. Elige uno de "
                                       "adset_candidates: source_adset_id para copiarlo (con adset_name para "
                                       "el nombre nuevo) o target_adset_id para poner los anuncios en uno que "
                                       "ya existe.")
    else:
        report["questions"].append("Sin token de escritura de Meta: solo revisé el tracker.")

    if meta is not None:
        report["preflight"] = preflight(reg, s, meta, report, brief)
        # 0.54: an ad set built from the month's proposal sets the ads' button by its destination
        from .launch_structure import ad_destination, creative_button
        tid = ((report.get("adset") or {}).get("existing") or {}).get("id")
        by_prop, dest = ad_destination(_load_state(state_path(reg.configs.root, s.client, month, line)), tid) \
            if tid else (False, None)
        if by_prop:
            cta, cta_link, problem = creative_button(s, dest)
            report["adset"]["from_proposal"] = {"destination": dest, "button": cta, "link": cta_link}
            if problem:
                report["preflight"].append({"check": "destino", "status": "error", "msg": problem})
        blocking = [p["msg"] for p in report["preflight"] if p["status"] == "error" and p["check"] != "pieza"]
        if execute and blocking:
            raise GuardrailError("La revisión previa encontró errores: " + "; ".join(blocking)[:400], platform="Meta")
    a = report["adset"]

    def creative_of(c: dict, media: dict) -> dict:
        """The creative of one row: the same for the rehearsal and for the real thing."""
        ig = ((brief or {}).get("row_identity") or {}).get(str(c["row"])) or (brief or {}).get("ig_user_id") or \
            s.meta_ig_user_id
        return build_creative(s.meta_page_id, ig, c["asset"], c["texts"], media, cta, titles=c.get("titles"),
                              link=cta_link, prefill=c.get("wa_prefill"), greeting=c.get("wa_greeting"))
    if not execute and meta is not None:
        _last_month_style(meta, s, report, brief, checked, cta)
        if rehearse and ready and s.meta_page_id:
            from .launch_rehearsal import rehearse as rehearsal
            report["rehearsal"] = rehearsal(s, meta, report, ready, brief, creative_of)
    if execute and meta is not None and not ready:  # nothing to create, but the ad set may be half set up
        sp = state_path(reg.configs.root, s.client, month, line)
        st = _load_state(sp)
        if st.get("setup"):
            from .writes.changelog import Changelog
            report["adset"] = {**(a or {}), "id": st["adset"]}
            _finish_setup(meta, st, sp, brief, report, Changelog(reg.configs.root / s.changelog_path, tz),
                          dict(client=s.client, platform="meta", reason=reason.strip()))
    if not execute or not ready or not a or not (a["existing"] or (a["copy_from"] and a["new_name"])):
        return _save_report(reg, s, report)

    # ---- execute -------------------------------------------------------------------------
    from .writes.changelog import Changelog
    log = Changelog(reg.configs.root / s.changelog_path, tz)
    sp = state_path(reg.configs.root, s.client, month, line)
    st = _load_state(sp)
    base = dict(client=s.client, platform="meta", reason=reason.strip())
    old = report.get("adset_replaced")
    if old and st.get("adset") == old["id"]:
        st.setdefault("replaced", []).append(old["id"])
        for k in ("adset", "budget_set", "whatsapp_set", "setup"):
            st.pop(k, None)
        _save_state(sp, st)
    adset_id = st.get("adset") or (report["adset"]["existing"] or {}).get("id")
    if not adset_id and st.get("asked"):
        adset_id = lost_copy(meta, s.meta_account, st["asked"])
        if adset_id:
            st.update(adset=adset_id, setup={"name": st["asked"]["name"]})
        st.pop("asked")
        _save_state(sp, st)
    if not adset_id:
        src = report["adset"]["copy_from"]
        st["source"] = src["id"]  # so the new month can be compared with the one it came from
        acc_ok = str(meta.get(src["id"], {"fields": "account_id"}).get("account_id")) == \
            s.meta_account.removeprefix("act_")
        if not acc_ok:
            raise GuardrailError("The source ad set is not in this client's ad account.", platform="Meta")
        start = _tz_iso(date.today(), tz, end=False)
        last = date.fromisoformat(brief["end"]) if brief and brief.get("end") else \
            max(date.fromisoformat(c["end"]) for c in ready)
        end = _tz_iso(last, tz, end=True)
        def recreate(why: str, question: str) -> str:
            """Same settings as the source, created (not copied) in its campaign, paused."""
            cfg = meta.get(src["id"], {"fields": LaunchClient.RECREATE_FIELDS}) or {}
            if str(cfg.get("account_id", "")) != s.meta_account.removeprefix("act_"):
                raise GuardrailError("The source ad set is not in this client's ad account.", platform="Meta")
            minor = None
            if brief and brief.get("daily_budget") and brief.get("mode") == "copy":
                minor = brief_mod.to_minor(brief["daily_budget"], brief.get("currency", "USD"))
            attr = _new_attribution(cfg.get("attribution_spec"))
            new = meta.create_adset_like(cfg, report["adset"]["new_name"], start, end, minor, attr,
                                         whatsapp=want_wa or None)
            st["adset"], st["budget_set"], st["whatsapp_set"] = new, bool(minor), bool(want_wa)
            _save_state(sp, st)
            gone = sorted(getattr(meta, "retired", set()) or [])
            if gone:
                report["questions"].append("Le quité a la audiencia copiada lo que Meta ya no acepta: "
                                           f"{', '.join(gone)}. A quién le habla no cambia.")
            report["adset"]["recreated"] = {
                "why": why[:300], "whatsapp": want_wa or None, "old_attribution": cfg.get("attribution_spec"),
                "attribution": "1 día después del clic" if attr == ATTRIBUTION_FALLBACK else "la del origen"}
            report["questions"].append(question)
            log.append(**base, entity_type="adset", entity_id=new, entity_name=report["adset"]["new_name"],
                       action="launch_recreate_adset", field="attribution_spec,promoted_object",
                       before=json.dumps(cfg.get("attribution_spec"))[:200],
                       after=json.dumps({"attribution": attr, "whatsapp": want_wa or None})[:200], status="executed")
            return new

        try:
            st["asked"] = asked_copy(src["id"], report["adset"]["new_name"])
            _save_state(sp, st)
            src_wa = _adset_wa(meta, src["id"]) if want_wa else None
            if want_wa and _wa(src_wa) != _wa(want_wa):
                adset_id = recreate(f"WhatsApp: el origen manda al {src_wa or 'número de la página'}, el brief "
                                    f"pide {want_wa}",
                                    f"Creé el conjunto nuevo (no copia) con el WhatsApp {want_wa}: Meta no deja "
                                    "cambiar el número después. Misma segmentación, optimización, destino y puja "
                                    "que el origen; revísalo en Ads Manager antes de prender.")
            else:
                try:
                    adset_id = meta.copy_adset(src["id"], start, end)
                except VachoError as exc:
                    if not must_recreate(exc):
                        raise
                    adset_id = recreate(str(exc),
                                        "Meta no aceptó copiar el conjunto por su ventana de atribución: lo "
                                        "recreé igual (segmentación, optimización, destino, puja) con 1 día "
                                        "después del clic. Revísalo en Ads Manager antes de prender."
                                        if ATTRIBUTION_RX.search(str(exc)) else
                                        "Meta no aceptó copiar el conjunto por un ajuste viejo de su audiencia: lo recreé "
                                        "igual, sin ese ajuste. Revísalo en Ads Manager antes de prender.")
            # saved before the rename: a re-run never copies twice, and finishes what was left (name and budget)
            st.update(adset=adset_id, setup={"name": report["adset"]["new_name"],
                                             "named": bool(report["adset"].get("recreated"))})
            st.pop("asked", None)
            _save_state(sp, st)
        except LaunchStopped:
            st.pop("asked", None)  # the order is obeyed before asking Meta for anything
            _save_state(sp, st)
            raise
        except Exception as exc:
            if not may_have_landed(exc):
                st.pop("asked", None)
                _save_state(sp, st)
            log.append(**base, entity_type="adset", entity_id=src["id"], entity_name=src["name"],
                       action="launch_copy_adset", field="copy", before="", after="", status="failed",
                       error=str(exc)[:300])
            if isinstance(exc, VachoError) and not st.get("adset"):
                raise type(exc)(str(exc), hint=(
                    "Meta no aceptó copiar este conjunto tal cual. Duplícalo en Ads Manager con el nombre, "
                    "presupuesto y fechas del brief, y guarda el brief con mode='target' y su id: Vacho sube "
                    "los anuncios ahí.")) from exc
            raise
        if not report["adset"].get("recreated"):
            log.append(**base, entity_type="adset", entity_id=adset_id, entity_name=report["adset"]["new_name"],
                       action="launch_copy_adset", field="copy", before=src["id"], after="PAUSED",
                       status="executed")
    st["adset"] = adset_id
    _save_state(sp, st)
    report["adset"]["id"] = adset_id
    _finish_setup(meta, st, sp, brief, report, log, base)

    files = reg.configs.root / "launch" / s.client / month / "files"
    cells: dict[str, str] = {}
    name_col, notes_col = _vacho_columns(cols, values, tracker, s.tracker_write or local)
    same_error, looked, left_on = ["", 0], set(), set()

    def stop_here(c: dict, why: str) -> None:
        for x in ready:
            if x is not c and not x.get("result"):
                x["result"] = f"pendiente: {why}"
    for c in ready:
        key = str(c["row"])
        rs = st["rows"].setdefault(key, {})
        try:
            if not rs.get("media"):
                pc = c["piece"]
                if pc["from"] == "library":
                    f = {"kind": pc["kind"], "path": None}
                    if pc["kind"] == "image":
                        rs["media"] = {"kind": "image", "hash": pc["hash"]}
                    else:
                        rs["video_id"] = rs.get("video_id") or pc["video_id"]
                elif pc["from"] == "local":
                    f = {"path": Path(pc["path"]), "kind": pc["kind"]}
                else:
                    if http is None:
                        raise ConfigError("The piece is a Drive link and there is no Google login.", platform="Tracker",
                                          hint="Put the file in the month's local folder with the asset's name, or "
                                               "run `vacho google-auth`.")
                    f = download(http, pc["id"], files)
                if rs.get("media"):
                    pass
                elif f["kind"] == "image":
                    rs["media"] = {"kind": "image", "hash": meta.upload_image(f["path"])}
                else:
                    rs["video_id"] = rs.get("video_id") or meta.upload_video(f["path"], c["asset"])
                    _save_state(sp, st)
                    thumb = meta.video_ready(rs["video_id"])
                    if not thumb:
                        c["result"] = "video subido; Meta aún lo procesa: vuelve a correr en unos minutos"
                        continue
                    rs["media"] = {"kind": "video", "video_id": rs["video_id"], "thumbnail": thumb}
                _save_state(sp, st)
            if not rs.get("creative_id"):
                rs["creative_id"] = meta.create_creative(creative_of(c, rs["media"]))
                _save_state(sp, st)
                kind = rs["media"]["kind"]
                if kind not in looked and hasattr(meta, "enhancements_on"):  # one look per kind of piece is enough
                    looked.add(kind)
                    try:
                        left_on.update(meta.enhancements_on(rs["creative_id"]))
                    except VachoError:
                        pass
            if not rs.get("ad_id"):
                try:
                    rs["ad_id"] = meta.create_ad(c["asset"], adset_id, rs["creative_id"])
                except VachoError as exc:
                    if not DEV_MODE_RX.search(str(exc)):
                        raise
                    # the creative's post was made while the Meta app was in development mode and stays
                    # unusable: forget it and make a new one (works once the app is Live)
                    rs.pop("creative_id", None)
                    _save_state(sp, st)
                    rs["creative_id"] = meta.create_creative(creative_of(c, rs["media"]))
                    _save_state(sp, st)
                    try:
                        rs["ad_id"] = meta.create_ad(c["asset"], adset_id, rs["creative_id"])
                    except VachoError as exc2:
                        if DEV_MODE_RX.search(str(exc2)):
                            rs.pop("creative_id", None)
                            _save_state(sp, st)
                            raise DevModeError(str(exc2), platform="Meta") from exc2
                        raise
                _save_state(sp, st)
                log.append(**base, entity_type="ad", entity_id=rs["ad_id"], entity_name=c["asset"],
                           action="launch_create_ad", field="status", before="", after="PAUSED",
                           status="executed")
                if s.meta_lab:  # so `vacho lab --archivar` cleans the lab's test ads too
                    from .launch_structure import _lab_register
                    _lab_register(reg, s, rs["ad_id"], "ad", datetime.now(ZoneInfo(tz)).isoformat(timespec="seconds"))
            try:
                rs["preview"] = meta.get(rs["ad_id"], {"fields": "preview_shareable_link"}).get(
                    "preview_shareable_link")
            except VachoError:
                rs["preview"] = None
            _save_state(sp, st)
            c["result"] = "creado en pausa"
            report["created"].append({"row": c["row"], "asset": c["asset"], "ad_id": rs["ad_id"],
                                      "preview": rs.get("preview")})
            if "status" in cols:
                cells[f"{_col_letter(cols['status'])}{c['row']}"] = STATUS_DONE
            if "preview" in cols and rs.get("preview"):
                cells[f"{_col_letter(cols['preview'])}{c['row']}"] = rs["preview"]
            if name_col is not None:
                cells[f"{_col_letter(name_col)}{c['row']}"] = c["asset"]
            same_error = ["", 0]
        except LaunchStopped as exc:
            c["result"] = "pendiente: lo paraste"
            stop_here(c, "lo paraste")
            report["questions"].append(str(exc).removeprefix("[Meta] "))
            report["stopped"] = True
            break
        except VachoError as exc:
            c["result"] = f"falló: {str(exc)[:200]}"
            log.append(**base, entity_type="ad", entity_id=rs.get("ad_id") or "", entity_name=c["asset"],
                       action="launch_create_ad", field="status", before="", after="", status="failed",
                       error=str(exc)[:300])
            if PAGE_ACCESS_RX.search(str(exc)):
                from .launch_access import USERS, page_steps
                stop_here(c, "falta el permiso de la página")
                report["questions"].append(f"El usuario de cambios no puede anunciar con la página {s.meta_page_id}: "
                                           f"ninguna otra pieza pasaría. {USERS} → "
                                           + " ".join(page_steps(s.meta_page_id or "", False)))
                break
            said = re.sub(r"fbtrace_id \S+", "", str(exc))
            same_error = [said, same_error[1] + 1 if same_error[0] == said else 1]
            if isinstance(exc, DevModeError):
                stop_here(c, "la app de Meta está en modo desarrollo")
                report["questions"].append(
                    "Meta no deja crear anuncios con una app en modo desarrollo (subcode 1885183). En "
                    "developers.facebook.com → la app de Vacho: carga la política de privacidad "
                    "(https://crowbar.pe/privacidad) y una categoría, y pasa el interruptor a Live. Luego reintenta: "
                    "Vacho rehace los creativos y usa el mismo conjunto, sin duplicar.")
                break
            if isinstance(exc, RateLimitError):
                # every further call would also be refused and lengthen the wait: stop here, resume later
                stop_here(c, "Meta limitó las llamadas")
                report["questions"].append("Meta limitó las llamadas de la cuenta a mitad del lanzamiento: paré "
                                           "para no alargar la espera. Lo hecho quedó guardado; reintenta en "
                                           "15–30 minutos y Vacho sigue donde quedó, sin duplicar.")
                break
            if same_error[1] >= 3:
                stop_here(c, "paré: las últimas 3 fallaron por lo mismo")
                report["questions"].append(f"Las últimas 3 piezas fallaron por lo mismo ({str(exc)[:200]}): paré para no "
                                           "repetir el error en las demás. Al corregirlo, vuelve a correr y sigo ahí.")
                break
    if left_on:
        report["questions"].append(f"Meta dejó prendidas estas mejoras automáticas aunque Vacho las apaga: "
                                   f"{', '.join(sorted(left_on))}. Apágalas en Ads Manager antes de prender.")
    if getattr(meta, "waited", 0) >= 60:
        report["waited_min"] = round(meta.waited / 60, 1)
        report["questions"].append(f"La cuenta estuvo cerca de su límite de llamadas: esperé {report['waited_min']} min en "
                                   "total para no cortar el lanzamiento.")
    if report["created"] and st.get("source"):
        from .launch_compare import after_launch
        report["comparison"] = after_launch(meta, s.meta_account, adset_id, st["source"])
    dropped = sorted(getattr(meta, "dropped_features", set()) or [])
    if dropped:
        report["questions"].append("Meta ya no acepta apagar por API estas mejoras de Advantage+ creative: "
                                   f"{', '.join(dropped)}. Revisa en Ads Manager que estén apagadas antes de prender.")
    if notes_col is not None:
        for c in checked:
            note = "; ".join(i["msg"] for i in c["issues"])
            if c.get("result"):
                note = (c["result"] + (". " + note if note else ""))
            if note:
                cells[f"{_col_letter(notes_col)}{c['row']}"] = note[:500]
    if (s.tracker_write or local) and cells:
        tracker.write(cells)
        report["tracker_written"] = True
    elif cells and not s.tracker_write:
        report["questions"].append("No escribí en el tracker (TRACKER_WRITE no está activo).")
    return _save_report(reg, s, report)


def _vacho_columns(cols: dict, values: list[list[str]], tracker: Tracker, write: bool):
    """Indexes of Vacho's own columns; creates their headers at the first free columns when allowed."""
    hdr_i = next(i for i, r in enumerate(values[:10]) if "asset" in header_map(r))
    header = values[hdr_i]
    have = {"vacho_name": cols.get("vacho_name"), "vacho_notes": cols.get("vacho_notes")}
    if all(v is not None for v in have.values()) or not write:
        return have["vacho_name"], have["vacho_notes"]
    width = max(len(r) for r in values[:hdr_i + 1] + values[hdr_i + 1:hdr_i + 200] if r) if values else 0
    nxt, cells = max(width, len(header)), {}
    for key, title in zip(("vacho_name", "vacho_notes"), VACHO_COLS):
        if have[key] is None:
            have[key] = nxt
            cells[f"{_col_letter(nxt)}{hdr_i + 1}"] = title
            nxt += 1
    tracker.write(cells)
    return have["vacho_name"], have["vacho_notes"]


def _save_report(reg, s, report: dict) -> dict:
    d = Path(reg.configs.root) / "reports" / "launch" / s.client
    d.mkdir(parents=True, exist_ok=True)
    p = d / f"{report['month']}_{report['mode']}.json"
    p.write_text(json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    report["saved_to"] = str(p)
    return report


def read_tracker(reg, client: str | None = None, month: str | None = None, google=None,
                 tab: str | None = None) -> dict:
    """The month's rows as the team wrote them, with Vacho's checks (no Meta call)."""
    s = reg.settings(client)
    month = month or datetime.now(ZoneInfo(s.timezone)).strftime("%Y-%m")
    tracker, http = open_tracker(reg, s, google, tab)
    cols, rows = month_rows(tracker.values(), month)
    pieces, summary = find_pieces(reg, s, http, month)
    out = []
    for r in rows:
        c = check_row(r, month, set(), pieces)
        out.append({"row": r["row"], "asset": r.get("asset"), "status": r.get("status"),
                    "live": r.get("live"), "texts": split_texts(r.get("texts", "")),
                    "titles": split_texts(r.get("titles", "")), "issues": c["issues"],
                    "piece": c["piece"] and {k: c["piece"][k] for k in ("from", "name")},
                    "vacho_notes": r.get("vacho_notes", "")})
    return {"client": s.client, "month": month, "tab": tracker.tab,
            "has_titles_column": "titles" in cols, "pieces": summary, "rows": out}


def write_note(reg, client: str | None, month: str, row: int, note: str, google=None,
               tab: str | None = None) -> dict:
    """Write a proposal in the tracker's 'Notas Vacho' column for one row of the month."""
    s = reg.settings(client)
    if s.tracker_sheet_id and not s.tracker_write:
        raise ConfigError("Writing to the tracker is off.", platform="Tracker",
                          hint=f"Add TRACKER_WRITE=true to clients/{s.client}.env.")
    note = (note or "").strip()
    if not note or len(note) > 500:
        raise InputError("The note must have 1 to 500 characters.", platform="Tracker")
    tracker, _ = open_tracker(reg, s, google, tab)
    values = tracker.values()
    cols, rows = month_rows(values, month)
    if not any(r["row"] == row for r in rows):
        raise InputError(f"Row {row} is not a row of {month} in the tracker.", platform="Tracker")
    _, notes_col = _vacho_columns(cols, values, tracker, True)
    tracker.write({f"{_col_letter(notes_col)}{row}": note})
    return {"ok": True, "row": row, "cell": f"{_col_letter(notes_col)}{row}", "note": note}


# ---------------------------------------------------------------- review tab -----------------

REVIEW_EXTRA = ("Textos del equipo (original)", "Cambios Vacho", "Fila original")


def review_tab_name(month: str) -> str:
    return f"{MONTHS_ES[int(month[5:7]) - 1].capitalize()} {month[:4]} · Vacho"


def join_texts(texts: list[str]) -> str:
    """['A', 'B'] → '1. A\\n\\n2. B' (the format split_texts reads back)."""
    return "\n\n".join(f"{n}. {t.strip()}" for n, t in enumerate(texts, 1))


def _clean_edit(e: dict, month_row_ids: set[int]) -> dict:
    row = int(e.get("row") or 0)
    if row not in month_row_ids:
        raise InputError(f"La fila {row} no es una fila del mes en el tracker.", platform="Tracker")
    out: dict[str, Any] = {"row": row}
    for key, cap, label in (("texts", 2200, "texto"), ("titles", MAX_TITLE, "título")):
        if e.get(key) is None:
            continue
        items = [str(t).strip() for t in e[key] if str(t or "").strip()]
        if len(items) > MAX_TEXTS:
            raise InputError(f"Fila {row}: máximo {MAX_TEXTS} {label}s.", platform="Tracker")
        for t in items:
            if len(t) > cap:
                raise InputError(f"Fila {row}: un {label} pasa los {cap} caracteres.", platform="Tracker")
        out[key] = items
    out["why"] = str(e.get("why") or "").strip()[:500]
    return out


def _sheet_titles(http, sheet_id: str) -> dict[str, int]:
    r = http.get(f"{SHEETS_URL}/{sheet_id}", params={"fields": "sheets.properties(title,sheetId)"}, timeout=60)
    _gcheck(r, "the tracker")
    return {p["properties"]["title"]: p["properties"].get("sheetId")
            for p in r.json().get("sheets", [])}


def review_tab(reg, client: str | None, month: str, edits: list[dict], tab_name: str | None = None,
               replace: bool = False, google=None) -> dict:
    """Copy the month's rows to a new tab with Vacho's corrected texts and titles, every status set to
    'Inactivo'. The team's tab is only read, never changed. The new tab can then be launched with
    launch_meta_month(tab=…)."""
    s = reg.settings(client)
    s.require_tracker()
    if not s.tracker_write:
        raise ConfigError("Writing to the tracker is off.", platform="Tracker",
                          hint=f"Add TRACKER_WRITE=true to clients/{s.client}.env.")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month or ""):
        raise InputError("month must be YYYY-MM.")
    name = (tab_name or review_tab_name(month)).strip()[:90]
    if _plain(name) == _plain(s.tracker_tab):
        raise GuardrailError("The review goes to a new tab, never over the team's tab.", platform="Tracker")
    http = google or google_session(s)
    src = Tracker(http, s.tracker_sheet_id, s.tracker_tab)
    values = src.values()
    cols, rows = month_rows(values, month)
    if not rows:
        raise InputError(f"El tracker no tiene filas de {MONTHS_ES[int(month[5:]) - 1]}.", platform="Tracker")
    by_row = {}
    for e in edits or []:
        ce = _clean_edit(e, {r["row"] for r in rows})
        by_row[ce["row"]] = ce
    hdr_i = next(i for i, r in enumerate(values[:10]) if "asset" in header_map(r))
    header = list(values[hdr_i])
    while header and not str(header[-1]).strip():
        header.pop()
    need = {}
    if "titles" not in cols:
        need["titles"] = "Títulos"
    for key, title in zip(("vacho_name", "vacho_notes"), VACHO_COLS):
        if key not in cols:
            need[key] = title
    for k, title in need.items():
        cols = {**cols, k: len(header)}
        header.append(title)
    orig_i, why_i, src_i = (len(header) + n for n in range(3))
    header += list(REVIEW_EXTRA)
    header[orig_i + 2] = f"Fila en '{s.tracker_tab}'"
    out_rows, summary = [header], []
    for r in rows:
        line = list(values[r["row"] - 1]) if r["row"] - 1 < len(values) else []
        line = [str(v) for v in line[:len(header)]] + [""] * max(0, len(header) - len(line))
        e = by_row.get(r["row"], {})
        texts = e.get("texts") if e.get("texts") is not None else split_texts(r.get("texts", ""))
        titles = e.get("titles") if e.get("titles") is not None else split_texts(r.get("titles", ""))
        line[cols["texts"]] = join_texts(texts)
        line[cols["titles"]] = join_texts(titles)
        if "status" in cols:
            line[cols["status"]] = STATUS_REVIEW
        line[orig_i] = r.get("texts", "")
        line[why_i] = e.get("why") or ("sin cambios" if not e else "")
        line[src_i] = str(r["row"])
        out_rows.append(line)
        chk = check_row({**r, "texts": line[cols["texts"]], "titles": line[cols["titles"]]}, month, set(), None)
        left = [i["msg"] for i in chk["issues"] if not i["msg"].startswith("no encontré la pieza")]
        summary.append({"row": len(out_rows), "source_row": r["row"], "asset": r.get("asset"),
                        "texts": len(texts), "titles": len(titles), "edited": bool(e), "warnings": left})
    sheets = _sheet_titles(http, s.tracker_sheet_id)
    dst = Tracker(http, s.tracker_sheet_id, name)
    if name in sheets:
        if not replace:
            raise InputError(f"Ya existe la pestaña '{name}'.", platform="Tracker",
                             hint="Pasa replace=true para reescribirla (solo esa pestaña) o usa otro nombre.")
        r = http.post(f"{SHEETS_URL}/{s.tracker_sheet_id}/values/"
                      f"{requests.utils.quote(dst._rng('A1:AZ2000'))}:clear", json={}, timeout=60)
        _gcheck(r, "clearing the review tab")
    else:
        r = http.post(f"{SHEETS_URL}/{s.tracker_sheet_id}:batchUpdate",
                      json={"requests": [{"addSheet": {"properties": {"title": name}}}]}, timeout=60)
        _gcheck(r, "creating the review tab")
    r = http.post(f"{SHEETS_URL}/{s.tracker_sheet_id}/values:batchUpdate",
                  json={"valueInputOption": "RAW",
                        "data": [{"range": dst._rng("A1"), "values": out_rows}]}, timeout=60)
    _gcheck(r, "writing the review tab")
    return {"ok": True, "tab": name, "rows": summary, "status_set": STATUS_REVIEW,
            "source_tab": s.tracker_tab, "replaced": name in sheets,
            "next": f"Revisa la pestaña y lanza con launch_meta_month(month='{month}', tab='{name}')."}


# ---------------------------------------------------------------- local tracker sample (0.54) --

SAMPLE_HEADER = ["Campaña", "Objetivo", "Número de conversión", "Fecha de añadido", "Tipo de Asset", "Nombre de Asset",
                 "Fecha de finalización", "Link drive", "Textos principales", "Títulos", "Línea", "Status",
                 "Preview Link"]


def _png(path: Path, size: int = 1080, rgb: tuple[int, int, int] = (0x4D, 0x60, 0x40)) -> None:
    """A plain square PNG (brand green), enough for Meta to accept an image ad in the lab."""
    import struct
    import zlib

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    row = b"\x00" + bytes(rgb) * size
    raw = zlib.compress(row * size, 9)
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", raw) + chunk(b"IEND", b""))


def sample_tracker(reg, client: str | None = None, month: str | None = None) -> dict:
    """Create the local tracker (trackers/<client>.csv) to fill in. On a lab profile it comes with two test rows
    and their images in the month's local folder, so the whole launch can be tried end to end."""
    s = reg.settings(client)
    month = month or datetime.now(ZoneInfo(s.timezone)).strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise InputError("month must be YYYY-MM.")
    if s.tracker_sheet_id:
        raise InputError(f"'{s.client}' already uses a Google Sheet tracker (TRACKER_SHEET_ID).")
    p = local_tracker_path(reg.configs.root, s)
    if p.exists():
        raise InputError(f"{p} already exists: open it and add the month's rows (nothing was overwritten).")
    p.parent.mkdir(parents=True, exist_ok=True)
    rows = [SAMPLE_HEADER]
    out = {"client": s.client, "month": month, "tracker": str(p)}
    if s.meta_lab:
        y, m = int(month[:4]), int(month[5:7])
        mes = MONTHS_ES[m - 1].capitalize()
        end = f"{monthrange(y, m)[1]:02d}/{m:02d}/{y}"
        folder = Path(reg.configs.root) / "creativos" / s.client / month
        folder.mkdir(parents=True, exist_ok=True)
        for i in (1, 2):
            name = f"Vacho Lab {i}"
            _png(folder / f"{name}.png")
            rows.append([f"Prueba {mes}", "", "", f"01/{m:02d}/{y}", "Imagen", name, end, "",
                         f"1. Prueba {i} del laboratorio de Vacho: no se publica.\n\n2. Texto alternativo {i} de prueba.",
                         f"1. Prueba {i} de Vacho", "1", "", ""])
        out["pieces"] = str(folder)
        out["next"] = (f"Listo para probar: `vacho lanzar --client {s.client}` (ensayo) y, con tu «sí», --execute. Todo "
                       "en pausa; `vacho lab --archivar` lo limpia.")
    else:
        out["next"] = ("Llena una fila por pieza: Campaña termina en el mes (p. ej. «Siempre activo Diciembre»), Nombre "
                       "de Asset = nombre del archivo en creativos/<cliente>/<AAAA-MM>/, textos «1. … 2. …». Ábrelo con "
                       "Excel y guárdalo como CSV.")
    import csv
    with p.open("w", encoding="utf-8-sig", newline="") as f:
        csv.writer(f).writerows(rows)
    return out
