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
# One login for Google Ads and GA4 (read-only). GA4 can then use this Google user instead of a
# service account, which GA4 sometimes refuses to add ("does not match any Google account").
SCOPES = [ADWORDS_SCOPE, ANALYTICS_SCOPE, SHEETS_SCOPE, DRIVE_SCOPE]


def upsert_env(path: Path, values: dict[str, str]) -> list[str]:
    """Set KEY=value in a .env file, replacing an existing (or commented) line, else appending."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.is_file() else []
    done = []
    for key, val in values.items():
        pat = re.compile(rf"^\s*#?\s*{re.escape(key)}\s*=")
        for i, line in enumerate(lines):
            if pat.match(line):
                lines[i] = f"{key}={val}"
                break
        else:
            lines.append(f"{key}={val}")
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
              flow_runner=None) -> dict:
    path = Path(oauth_file)
    if not path.is_absolute():
        path = root / path
    client_id, client_secret = read_oauth_client(path)
    if flow_runner is None:
        from google_auth_oauthlib.flow import InstalledAppFlow

        def flow_runner(p):
            flow = InstalledAppFlow.from_client_secrets_file(str(p), scopes=SCOPES)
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
            "scopes": ["Google Ads", "GA4 (read-only)", "Sheets", "Drive (read-only)"],
            "next": "Put GOOGLE_ADS_CUSTOMER_ID (and GA4_PROPERTY_ID) in each clients/<name>.env, then "
                    "`vacho sync --client <name>`. For GA4 the Google user you signed in with needs "
                    "Viewer access to the property (and to the CRM sheet); leave GA4_CREDENTIALS_FILE and "
                    "CRM_SHEET_CREDENTIALS_FILE empty."}
    shadowed = shadowing_clients(root)
    if shadowed:
        out["warning"] = (f"These client profiles have their own GOOGLE_ADS_REFRESH_TOKEN, which wins over "
                          f"the login just saved: {', '.join(shadowed)}. Empty that line there to use it.")
    return out


def shadowing_clients(root: Path) -> list[str]:
    """Client profiles whose own refresh token hides the root .env login (names only, no values)."""
    from dotenv import dotenv_values
    d = root / "clients"
    if not d.is_dir():
        return []
    return sorted(p.stem for p in d.glob("*.env")
                  if (dotenv_values(p).get("GOOGLE_ADS_REFRESH_TOKEN") or "").strip())
