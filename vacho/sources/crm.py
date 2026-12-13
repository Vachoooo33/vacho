"""CRM sources: Respond.io contacts and a Google Sheet of what each lead did afterwards.

Goal: join "which ad the person came from" (Respond.io custom fields filled by a workflow)
with "did they take the middle step and the final one" (the business's own sheet: booked a
visit and came, asked for a quote and bought, signed up and enrolled…), so Vacho can report the
cost per real result, not just cost per conversation. Any business: the steps are named by
CRM_STAGE_NAMES.

Decisions (privacy first: it can be personal or sensitive data, for example health):
- Names, phone numbers, emails and free-text notes are NEVER stored. The phone number is
  only used to compute `contact_key` = HMAC-SHA256(local secret, normalised digits); the
  secret lives in the data folder on this PC, so the key cannot be reversed elsewhere.
- Both sources are read-only: Respond.io `contact/list` and the Sheets API with the
  `spreadsheets.readonly` scope (the Google user of `vacho google-auth`, or a service account,
  needs Viewer access to the sheet).
- Sheet headers are matched loosely (accents, case, punctuation and line breaks ignored)
  because these sheets are edited by hand; each column can be overridden in the profile.
- The sheet is a full refresh every sync (rows get edited days later: final step yes/no).
  Respond.io is incremental on weekdays when the API lists newest first: it reads back to 30 days
  before the last good sync and upserts those contacts (new leads + recent lifecycle changes);
  on Sundays, or with no previous sync, it reads everything again.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import unicodedata
from datetime import date, datetime, timezone
from urllib.parse import parse_qs, quote, urlparse
from zoneinfo import ZoneInfo

import requests

from ..errors import APIError, AuthError, ConfigError

RESPONDIO_URL = "https://api.respond.io/v2"
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets.readonly"
SHEETS_URL = "https://sheets.googleapis.com/v4/spreadsheets"
MAX_CONTACTS = 200_000
MAX_TRIES = 6  # 429 / 5xx: wait (Retry-After or 2, 4, 8… s) and retry
PAGE = 100

DEFAULT_ORIGIN_FIELDS = {"campaign": "Campaña origen", "adset": "Conjunto origen",
                         "ad": "Anuncio origen"}
# Column → header text to look for (matched after normalising; "=" means exact). "a|b": try a
# first across the whole header row, then b… so a sheet that has the first word keeps its column.
# won = the final step the business counts (came, bought, enrolled…); booked = the middle one.
DEFAULT_SHEET_COLS = {"date": "=fecha", "phone": "numero|telefono|celular|whatsapp",
                      "booked": "programo|agendo|reservo|cotizo",
                      "won": "acudio|asistio|compro|vendio|concreto|se inscribio|matriculo",
                      "location": "sede|sucursal|tienda", "reason": "consulto|motivo|servicio|producto",
                      "origin_note": "video|anuncio", "confirm_status": "confirma",
                      "first_date": "primera revision|primera visita|primera compra",
                      "kind": "=tipo", "amount": "monto|importe|valor"}
# Profile keys from before 0.41 still work: CRM_SHEET_COL_ATTENDED, _BRANCH, _FIRST_VISIT.
OLD_SHEET_COL_KEYS = {"won": "attended", "location": "branch", "first_date": "first_visit"}
REQUIRED_SHEET_COLS = ("date", "phone")
YES = {"si", "s", "yes", "y", "x", "1", "true", "asistio", "acudio", "compro", "concreto"}
NO = {"no", "n", "0", "false"}


# ---- normalisation -------------------------------------------------------------------
def parse_amount(v) -> float | None:
    """Money as typed in a sheet: "S/ 1,250.50", "1.250,50", "350", "S/. 80" → float; empty or text → None.
    With both separators the last one is the decimal; a lone separator followed by exactly 3 digits
    is a thousands separator."""
    s = re.sub(r"[^0-9,.\-]", "", str(v or "")).strip(".,")  # "S/. 80": the dot belongs to the currency
    if not re.search(r"\d", s):
        return None
    if "," in s and "." in s:
        dec = "," if s.rfind(",") > s.rfind(".") else "."
        s = s.replace("." if dec == "," else ",", "").replace(",", ".")
    elif "," in s or "." in s:
        sep = "," if "," in s else "."
        head, _, tail = s.rpartition(sep)
        s = s.replace(sep, "") if len(tail) == 3 and s.count(sep) >= 1 and head else s.replace(sep, ".")
        if s.count(".") > 1:
            return None
    try:
        n = float(s)
    except ValueError:
        return None
    return n if 0 <= n < 1e9 else None


def norm_text(v) -> str:
    """Lowercase, no accents, punctuation → spaces, single spaces."""
    s = unicodedata.normalize("NFKD", str(v or "")).encode("ascii", "ignore").decode()
    return " ".join(re.sub(r"[^a-z0-9]+", " ", s.lower()).split())


def compact(v) -> str:
    return norm_text(v).replace(" ", "")


def norm_phone(v, default_country: str = "51") -> str | None:
    d = re.sub(r"\D", "", str(v or ""))
    if d.startswith("00"):
        d = d[2:]
    if len(d) == 9 and d.startswith("9") and default_country:  # Peruvian mobile without +51
        d = default_country + d
    return d if len(d) >= 8 else None


def contact_key(phone, secret: bytes, default_country: str = "51") -> str | None:
    d = norm_phone(phone, default_country)
    return hmac.new(secret, d.encode(), hashlib.sha256).hexdigest()[:32] if d else None


def yes_no(v) -> bool | None:
    t = norm_text(v)
    if not t:
        return None
    if t in YES or t.startswith("si "):
        return True
    if t in NO or t.startswith("no "):
        return False
    return None


_DMY = ("%d/%m/%Y", "%d/%m/%y", "%Y-%m-%d", "%d-%m-%Y", "%d.%m.%Y")
_MDY = ("%m/%d/%Y", "%m/%d/%y", "%Y-%m-%d", "%m-%d-%Y", "%m.%d.%Y")
_NUM_DATE = re.compile(r"^(\d{1,2})[/.-](\d{1,2})[/.-]\d{2,4}$")


def parse_day(v, order: str = "dmy") -> date | None:
    s = (str(v or "").strip().split() or [""])[0]
    for fmt in (_MDY if order == "mdy" else _DMY):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def date_order(cells, configured: str | None = None) -> tuple[str, str]:
    """Day/month order of a date column: 'dmy' or 'mdy', and how it was decided.

    A sheet converted from an .xlsx often keeps the US locale and writes 6/13/2026: read as
    day/month, every date with a day over 12 is lost and the rest swap month and day. A value
    with a first part over 12 proves dmy; a second part over 12 proves mdy."""
    if configured in ("dmy", "mdy"):
        return configured, "CRM_SHEET_DATE_ORDER"
    first = second = False
    for c in cells:
        m = _NUM_DATE.match((str(c or "").strip().split() or [""])[0])
        if m:
            first |= int(m.group(1)) > 12
            second |= int(m.group(2)) > 12
    if second and not first:
        return "mdy", "detected (month/day/year)"
    if first and not second:
        return "dmy", "detected (day/month/year)"
    return "dmy", "mixed: set CRM_SHEET_DATE_ORDER" if first and second else "default (day/month/year)"


# ---- Respond.io -------------------------------------------------------------------------
class RespondioSource:
    """Lists contacts (read-only). Keeps only id, created date, lifecycle and origin fields."""

    def __init__(self, token: str, base_url: str = RESPONDIO_URL, tz: str = "America/Lima",
                 session=None, timeout: int = 30, sleep=None):
        import time
        self.token, self.base = token, base_url.rstrip("/")
        self.tz = ZoneInfo(tz)
        self.http = session or requests.Session()
        self.timeout = timeout
        self.sleep = sleep or time.sleep

    def _post(self, cursor: str | None) -> dict:
        params = {"limit": PAGE, **({"cursorId": cursor} if cursor else {})}
        return self._call("POST", "/contact/list", params,
                          {"search": "", "timezone": str(self.tz), "filter": {"$and": []}})

    def _call(self, method: str, path: str, params: dict, body: dict | None = None) -> dict:
        """One read-only call with retries on 429 / 5xx / network errors."""
        for attempt in range(MAX_TRIES):
            try:
                r = self.http.request(method, f"{self.base}{path}", params=params, timeout=self.timeout,
                                      headers={"Authorization": f"Bearer {self.token}"}, json=body)
            except requests.RequestException as exc:
                if attempt + 1 < MAX_TRIES:
                    self.sleep(2 ** (attempt + 1))
                    continue
                raise APIError(f"Could not reach Respond.io: {exc}", platform="Respond.io") from exc
            if r.status_code == 429 or r.status_code >= 500:
                if attempt + 1 < MAX_TRIES:
                    wait = r.headers.get("Retry-After")
                    try:
                        wait = min(float(wait), 120.0)
                    except (TypeError, ValueError):
                        wait = 2 ** (attempt + 1)
                    self.sleep(wait)
                    continue
                raise APIError(f"Respond.io kept answering HTTP {r.status_code} (rate limit or outage).",
                               platform="Respond.io", hint="Try again in a few minutes.")
            if r.status_code in (401, 403):
                raise AuthError("Respond.io rejected the token.", platform="Respond.io",
                                hint="Create an API token in Respond.io (Workspace settings → Integrations → "
                                     "Developer API) and paste it in RESPONDIO_API_TOKEN.")
            if r.status_code >= 400:
                raise APIError(f"Respond.io returned HTTP {r.status_code}: {r.text[:200]}",
                               platform="Respond.io")
            return r.json()
        raise APIError("Respond.io: no answer.", platform="Respond.io")  # pragma: no cover

    def contacts(self, stop_before: date | None = None) -> list[dict]:
        """All contacts, or, with `stop_before`, stop early once the API is clearly listing newest
        first and a whole page was created before that day. `self.partial` says which happened.
        If the order is not newest-first, it reads everything (safe, just slower)."""
        from ..pong import progress
        out, cursor, pages, seen = [], None, 0, set()
        newest_first, last_day = True, None
        self.partial = False
        while len(out) < MAX_CONTACTS:
            data = self._post(cursor)
            items = data.get("items") or []
            out.extend(items)
            pages += 1
            if pages == 1 or pages % 10 == 0:  # stderr progress; stdout stays clean (MCP / JSON)
                progress(f"Respond.io: página {pages}, {len(out):,} contactos leídos…")
            if stop_before is not None and items:
                days = [self.created_day(c.get("created_at")) for c in items]
                for d in days:
                    if d is None or (last_day is not None and d > last_day):
                        newest_first = False
                    last_day = d if d is not None else last_day
                if pages >= 2 and newest_first and all(d is not None and d < stop_before for d in days):
                    self.partial = True
                    return out
            nxt = (data.get("pagination") or {}).get("next")
            if not nxt or not items:
                return out
            nxt_cursor = (parse_qs(urlparse(nxt).query).get("cursorId") or [None])[0]
            if not nxt_cursor or nxt_cursor in seen:  # no next page, or the API repeats one: stop
                return out
            seen.add(nxt_cursor)
            cursor = nxt_cursor
        return out

    def users(self) -> dict[int, str]:
        """Workspace users: id -> "First Last" (for the per-agent report; read-only)."""
        out, cursor = {}, None
        for _ in range(20):
            data = self._call("GET", "/space/user", {"limit": PAGE, **({"cursorId": cursor} if cursor else {})})
            for u in data.get("items") or []:
                out[int(u["id"])] = " ".join(x for x in (u.get("firstName"), u.get("lastName")) if x).strip()
            nxt = (data.get("pagination") or {}).get("next")
            cursor = (parse_qs(urlparse(nxt).query).get("cursorId") or [None])[0] if nxt else None
            if not cursor:
                break
        return out

    def messages(self, contact_id, max_pages: int = 6) -> list[dict]:
        """A contact's messages, newest first as the API gives them (read-only). The caller must not
        keep the text: only times, direction and who sent each message."""
        out, cursor = [], None
        for _ in range(max_pages):
            data = self._call("GET", f"/contact/id:{contact_id}/message/list",
                              {"limit": 50, **({"cursorId": cursor} if cursor else {})})
            out.extend(data.get("items") or [])
            nxt = (data.get("pagination") or {}).get("next")
            cursor = (parse_qs(urlparse(nxt).query).get("cursorId") or [None])[0] if nxt else None
            if not cursor:
                break
        return out

    def created_day(self, v) -> date | None:
        if v in (None, ""):
            return None
        if isinstance(v, (int, float)) or str(v).isdigit():
            ts = float(v) / (1000 if float(v) > 1e11 else 1)
            return datetime.fromtimestamp(ts, timezone.utc).astimezone(self.tz).date()
        try:
            dt = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
            return (dt.astimezone(self.tz) if dt.tzinfo else dt).date()
        except ValueError:
            return None


def respondio_row(client: str, c: dict, src: RespondioSource, fields: dict[str, str],
                  secret: bytes, synced) -> dict:
    custom = {}
    for f in c.get("custom_fields") or []:
        if isinstance(f, dict):
            custom[compact(f.get("name") or f.get("slug"))] = f.get("value")
    origin = {lvl: (str(custom.get(compact(name)) or "").strip() or None)
              for lvl, name in fields.items()}
    lc = c.get("lifecycle")
    lc = lc.get("name") if isinstance(lc, dict) else lc
    return {"client": client, "contact_id": str(c.get("id")),
            "contact_key": contact_key(c.get("phone"), secret),
            "created_date": src.created_day(c.get("created_at")), "lifecycle": lc or None,
            "campaign_name": origin.get("campaign"), "adset_name": origin.get("adset"),
            "ad_name": origin.get("ad"), "synced_at": synced}


# ---- Google Sheet -------------------------------------------------------------------------
class SheetSource:
    def __init__(self, sheet_id: str, rng: str, session):
        self.sheet_id, self.range, self.http = sheet_id, rng, session

    def values(self, rng: str | None = None) -> list[list[str]]:
        from google.auth import exceptions as gexc
        rng = rng or self.range
        try:
            r = self.http.get(f"{SHEETS_URL}/{self.sheet_id}/values/{quote(rng, safe='')}", timeout=60,
                              params={"valueRenderOption": "FORMATTED_VALUE"})
        except gexc.RefreshError as exc:
            scope = "invalid_scope" in str(exc)
            raise AuthError("Google refused the login for Sheets" + (" (missing scope)." if scope else "."),
                            platform="Sheets",
                            hint=("The Google login has no Sheets permission: run `vacho google-auth` "
                                  "again. If you just did, check that clients/<name>.env has no "
                                  "GOOGLE_ADS_REFRESH_TOKEN of its own (it wins over the root .env)."
                                  if scope else "Run `vacho google-auth` again.")) from exc
        except (requests.RequestException, gexc.TransportError) as exc:
            raise APIError(f"Could not reach Google Sheets: {exc}", platform="Sheets") from exc
        if r.status_code in (400, 404):
            raise self._diagnose(r, rng)
        if r.status_code in (401, 403):
            raise AuthError(f"Google Sheets returned HTTP {r.status_code}.", platform="Sheets",
                            hint="Share the sheet as Viewer with the Google user of `vacho google-auth` "
                                 "(or the service account, if you use one) and check CRM_SHEET_ID (the "
                                 "long id in the sheet URL). If it mentions scopes, run `vacho "
                                 "google-auth` again: logins before 0.13.2 did not include Sheets.")
        if r.status_code >= 400:
            raise APIError(f"Google Sheets returned HTTP {r.status_code}.", platform="Sheets")
        return r.json().get("values") or []

    def _diagnose(self, r, rng: str) -> Exception:
        """400/404: say whether the sheet or the tab is missing, and list the tabs (names only)."""
        said = _google_message(r)
        tab = rng.split("!", 1)[0].strip().strip("'") if "!" in rng else None
        try:
            m = self.http.get(f"{SHEETS_URL}/{self.sheet_id}", timeout=30,
                              params={"fields": "sheets.properties.title"})
        except Exception:  # noqa: BLE001 - the diagnosis must never hide the first error
            m = None
        if m is not None and m.status_code == 200:
            tabs = [s.get("properties", {}).get("title", "") for s in m.json().get("sheets", [])]
            if tab is not None and tab not in tabs:
                near = [x for x in tabs if _norm(x) == _norm(tab)]
                return ConfigError(f"The sheet exists but has no tab '{tab}'.", platform="Sheets",
                                   hint=(f"Did you mean '{near[0]}'? " if near else "") +
                                   f"Tabs: {', '.join(tabs)}. Set CRM_SHEET_RANGE=\"'<tab>'!A1:Z\" "
                                   "(with the double quotes) in clients/<name>.env.")
            return ConfigError(f"Google Sheets refused the range '{rng}' (HTTP {r.status_code}"
                               f"{': ' + said if said else ''}).", platform="Sheets",
                               hint="Check CRM_SHEET_RANGE, e.g. \"'Tab name'!A1:Z\" with the double quotes.")
        return AuthError(f"Google Sheets cannot find the sheet '{self.sheet_id}' with this login "
                         f"(HTTP {r.status_code}{': ' + said if said else ''}).", platform="Sheets",
                         hint="Check CRM_SHEET_ID (the long id between /d/ and /edit in the sheet URL; "
                              "it must be a Google Sheet, not an .xlsx in Drive) and share the sheet with "
                              "the Google user you chose in `vacho google-auth`.")


def _norm(s: str) -> str:
    """Tab names compared without case, accents or extra spaces."""
    s = unicodedata.normalize("NFKD", s or "")
    return " ".join("".join(c for c in s if not unicodedata.combining(c)).lower().split())


def _google_message(r) -> str:
    try:
        return str((r.json().get("error") or {}).get("message") or "")[:200]
    except ValueError:
        return ""


def build_sheets_session(credentials_file: str | None, s=None):
    """Credentials, in order: a service account file that exists → the Google user of
    `vacho google-auth` (spreadsheets.readonly; that user needs Viewer access to the sheet) →
    Application Default Credentials."""
    from pathlib import Path

    from google.auth.transport.requests import AuthorizedSession

    if credentials_file and Path(credentials_file).is_file():
        from google.oauth2 import service_account
        try:
            creds = service_account.Credentials.from_service_account_file(
                credentials_file, scopes=[SHEETS_SCOPE])
        except (OSError, ValueError) as exc:
            raise ConfigError(f"Cannot read the service account file: {exc}", platform="Sheets",
                              hint="Check CRM_SHEET_CREDENTIALS_FILE, or leave it empty to use your "
                                   "Google login (`vacho google-auth`).") from exc
        return AuthorizedSession(creds)
    if s is not None and s.gads_client_id and s.gads_client_secret and s.gads_refresh_token:
        from google.oauth2.credentials import Credentials
        # No scopes on refresh: Google answers invalid_scope when a refresh asks for a scope the
        # login did not grant word for word, and `vacho google-auth` (0.22+) grants `spreadsheets`,
        # not `spreadsheets.readonly`. Without scopes the token carries what was granted.
        creds = Credentials(None, refresh_token=s.gads_refresh_token, client_id=s.gads_client_id,
                            client_secret=s.gads_client_secret,
                            token_uri="https://oauth2.googleapis.com/token")
        return AuthorizedSession(creds)
    if credentials_file:
        raise ConfigError(f"CRM_SHEET_CREDENTIALS_FILE points to a file that does not exist: "
                          f"{credentials_file}", platform="Sheets",
                          hint="Leave it empty and run `vacho google-auth` to use your Google login.")
    import google.auth
    creds, _ = google.auth.default(scopes=[SHEETS_SCOPE])
    return AuthorizedSession(creds)


def _match(header: str, want: str) -> bool:
    """One alternative: "=x" exact, else contained. "a|b" is split by resolve_columns."""
    h = norm_text(header)
    if want.startswith("="):
        return h == norm_text(want[1:])
    return bool(norm_text(want)) and norm_text(want) in h


def resolve_columns(values: list[list[str]], wanted: dict[str, str]) -> tuple[int, dict[str, int]]:
    """Finds the header row (first 15 rows) and the index of each wanted column."""
    for i, row in enumerate(values[:15]):
        cols: dict[str, int] = {}
        for key, want in wanted.items():
            for alt in (want or "").split("|"):
                j = next((j for j, cell in enumerate(row)
                          if j not in cols.values() and _match(cell, alt.strip())), None)
                if j is not None:
                    cols[key] = j
                    break
        if all(k in cols for k in REQUIRED_SHEET_COLS):
            return i, cols
    raise ConfigError("Could not find the date and phone columns in the sheet.", platform="Sheets",
                      hint="Set CRM_SHEET_COL_DATE / CRM_SHEET_COL_PHONE to the header text "
                           "(prefix with = for an exact match).")


def sheet_ranges(rng: str | None) -> list[str]:
    """CRM_SHEET_RANGE may name several tabs separated by ';' (e.g. one per shift)."""
    return [x.strip() for x in (rng or "A1:Z").split(";") if x.strip()] or ["A1:Z"]


TAB_STRIDE = 1_000_000  # row_num = tab index * stride + sheet row: unique across tabs


def multi_sheet_rows(client: str, read, ranges: list[str], wanted: dict[str, str], secret: bytes,
                     synced, order: str | None = None) -> tuple[list[dict], dict]:
    """Reads each tab with its own header and date order, then drops a row already seen in an
    earlier tab (same phone and same date): one entry counted once."""
    out, seen, tabs, dup = [], set(), [], 0
    for i, rng in enumerate(ranges):
        rows, info = sheet_rows(client, read(rng), wanted, secret, synced, order)
        kept = 0
        for r in rows:
            k = (r["contact_key"], r["date"]) if r["contact_key"] else None
            if k and k in seen:
                dup += 1
                continue
            if k:
                seen.add(k)
            r["row_num"] += i * TAB_STRIDE
            out.append(r)
            kept += 1
        tabs.append({"range": rng, "rows": kept, **info})
    if len(tabs) == 1:
        return out, tabs[0]
    return out, {"range": "; ".join(ranges), "tabs": tabs, "duplicates_dropped": dup}


def sheet_rows(client: str, values: list[list[str]], wanted: dict[str, str], secret: bytes,
               synced, order: str | None = None) -> tuple[list[dict], dict]:
    head, cols = resolve_columns(values, wanted)
    body = values[head + 1:]
    order, how = date_order([r[cols["date"]] for r in body if cols["date"] < len(r)], order)
    out, skipped = [], 0
    for n, row in enumerate(body, start=head + 2):  # sheet row number (1-based)
        cell = lambda k: row[cols[k]] if k in cols and cols[k] < len(row) else ""  # noqa: E731
        day, key = parse_day(cell("date"), order), contact_key(cell("phone"), secret)
        if not day and not key:
            continue  # empty row
        if not day:
            skipped += 1
            continue
        out.append({"client": client, "row_num": n, "date": day, "contact_key": key,
                    "location": cell("location").strip() or None,
                    "reason": cell("reason").strip() or None,
                    "origin_note": cell("origin_note").strip() or None,
                    "confirm_status": cell("confirm_status").strip() or None,
                    "booked": yes_no(cell("booked")), "won": yes_no(cell("won")),
                    "first_date": parse_day(cell("first_date"), order), "synced_at": synced,
                    "kind": (norm_text(cell("kind"))[:40] or None), "amount": parse_amount(cell("amount"))})
    return out, {"header_row": head + 1, "columns_found": sorted(cols),
                 "columns_missing": sorted(set(wanted) - set(cols)), "rows_without_date": skipped,
                 "date_order": order, "date_order_from": how}
