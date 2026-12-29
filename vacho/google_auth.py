"""`vacho google-auth`: authorise Google Ads (and GA4, read-only) once; save credentials in the root .env.

Decisions:
- Runs the OAuth "installed app" flow on this PC (a browser tab opens, you sign in with the
  Google user that can see the ad accounts, ideally through your MCC).
- The refresh token and client secret are written straight into the root .env and never
  printed, so they do not end up in a terminal log or a chat with Claude.
- Root .env, not a client profile: one agency login (MCC) serves every client; each client
  profile only needs GOOGLE_ADS_CUSTOMER_ID.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

from .errors import ConfigError

ADWORDS_SCOPE = "https://www.googleapis.com/auth/adwords"
ANALYTICS_SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
SHEETS_SCOPE = "https://www.googleapis.com/auth/spreadsheets"  # 0.22: Vacho fills its own tracker columns
DRIVE_SCOPE = "https://www.googleapis.com/auth/drive.readonly"  # 0.22: download the pieces linked in the tracker
GSC_SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"  # 0.59: Search Console, read-only
# One login for Google Ads and GA4 (read-only). GA4 can then use this Google user instead of a
# service account, which GA4 sometimes refuses to add ("does not match any Google account").
SCOPES = [ADWORDS_SCOPE, ANALYTICS_SCOPE, SHEETS_SCOPE, DRIVE_SCOPE, GSC_SCOPE]
# 0.36.1: `--only ga4` (or ga4,ads,…) asks Google for just what the user needs, so a first-time user
# who only connects GA4 is not asked to let Vacho edit all their Sheets.
SCOPE_NAMES = {"ads": (ADWORDS_SCOPE, "Google Ads"), "ga4": (ANALYTICS_SCOPE, "GA4 (read-only)"),
               "sheets": (SHEETS_SCOPE, "Sheets"), "drive": (DRIVE_SCOPE, "Drive (read-only)"),
               "gsc": (GSC_SCOPE, "Search Console (read-only)")}


def scopes_for(only: str | None) -> tuple[list[str], list[str]]:
    """Google scopes and their names for `--only` (comma list of ads, ga4, sheets, drive, gsc; empty = all)."""
    keys = [k.strip().lower() for k in (only or "").split(",") if k.strip()] or list(SCOPE_NAMES)
    bad = [k for k in keys if k not in SCOPE_NAMES]
    if bad:
        raise ConfigError(f"Unknown --only value(s): {', '.join(bad)}. Use: {', '.join(SCOPE_NAMES)}.",
                          platform="Google")
    keys = [k for k in SCOPE_NAMES if k in keys]
    return [SCOPE_NAMES[k][0] for k in keys], [SCOPE_NAMES[k][1] for k in keys]


def upsert_env(path: Path, values: dict[str, str]) -> list[str]:
    """Set KEY=value in a .env file: replaces the line that sets it, else the first commented one, else appends."""
    from .config import read_env_text
    lines = read_env_text(path).splitlines() if path.is_file() else []
    done = []
    for key, val in values.items():
        live, note = (re.compile(rf"^\s*{c}{re.escape(key)}\s*=") for c in ("", r"#\s*"))
        at = [i for i, line in enumerate(lines) if live.match(line)]  # the last one is the one that counts
        i = at[-1] if at else next((i for i, line in enumerate(lines) if note.match(line)), None)
        if i is None:
            lines.append(f"{key}={val}")
        else:
            lines[i] = f"{key}={val}"
        done.append(key)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return done


def read_oauth_client(path: Path) -> tuple[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConfigError(f"Cannot read the OAuth client file {path}: {exc}", platform="Google Ads",
                          hint="Download the JSON of a Desktop OAuth client from Google Cloud "
                               "(Google Auth Platform → Clients) into secrets/.") from exc
    block = data.get("installed") or data.get("web") or {}
    if not block.get("client_id") or not block.get("client_secret"):
        raise ConfigError("The OAuth client file has no client_id/client_secret.",
                          platform="Google Ads", hint="Use a client of type 'Desktop app'.")
    if "installed" not in data:
        raise ConfigError("The OAuth client must be of type 'Desktop app'.", platform="Google Ads")
    return block["client_id"], block["client_secret"]


def authorize(root: Path, oauth_file: str, login_customer_id: str | None = None,
              flow_runner=None, only: str | None = None) -> dict:
    scopes, names = scopes_for(only)
    path = Path(oauth_file)
    if not path.is_absolute():
        path = root / path
    client_id, client_secret = read_oauth_client(path)
    if flow_runner is None:
        from google_auth_oauthlib.flow import InstalledAppFlow

        def flow_runner(p):
            flow = InstalledAppFlow.from_client_secrets_file(str(p), scopes=scopes)
            return flow.run_local_server(port=0, prompt="consent", access_type="offline",
                                         open_browser=True).refresh_token
    token = flow_runner(path)
    if not token:
        raise ConfigError("Google returned no refresh token.", platform="Google Ads",
                          hint="Remove Vacho from myaccount.google.com → Security → Third-party "
                               "access and run `vacho google-auth` again.")
    values = {"GOOGLE_ADS_CLIENT_ID": client_id, "GOOGLE_ADS_CLIENT_SECRET": client_secret,
              "GOOGLE_ADS_REFRESH_TOKEN": token}
    if login_customer_id:
        values["GOOGLE_ADS_LOGIN_CUSTOMER_ID"] = re.sub(r"\D", "", login_customer_id)
    written = upsert_env(root / ".env", values)
    out = {"ok": True, "env_file": str(root / ".env"), "written": written,
            "scopes": names,
            "next": "Put GOOGLE_ADS_CUSTOMER_ID (and GA4_PROPERTY_ID) in each clients/<name>.env, then "
                    "`vacho sync --client <name>`. For GA4 the Google user you signed in with needs "
                    "Viewer access to the property (and to the CRM sheet); leave GA4_CREDENTIALS_FILE and "
                    "CRM_SHEET_CREDENTIALS_FILE empty."}
    if len(names) < len(SCOPE_NAMES):
        out["note"] = ("This login only covers " + ", ".join(names) + ". To add more later, run "
                       "`vacho google-auth --only …` again with everything you need: it replaces this login.")
    shadowed = shadowing_clients(root)
    if shadowed:
        out["warning"] = (f"These client profiles have their own GOOGLE_ADS_REFRESH_TOKEN, which wins over "
                          f"the login just saved: {', '.join(shadowed)}. Empty that line there to use it.")
    return out


def shadowing_clients(root: Path) -> list[str]:
    """Client profiles whose own refresh token hides the root .env login (names only, no values)."""
    from .config import env_values
    d = root / "clients"
    if not d.is_dir():
        return []
    return sorted(p.stem for p in d.glob("*.env")
                  if (env_values(p).get("GOOGLE_ADS_REFRESH_TOKEN") or "").strip())
