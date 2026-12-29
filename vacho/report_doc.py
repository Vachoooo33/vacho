"""Monthly business report ("Informe comercial") for the CROWBAR client portal (0.31).

The month's full analysis is an HTML page (usually written by Claude from the local store). This
module sends it to the portal, where it shows up in the client's space as a dropdown for that
month: everyone the space is shared with can open it. One report per month: publishing the same
month again replaces it.

Decisions:
- Dry run by default. Sending needs dry_run=False and confirm=True, after the user saw the summary.
- Privacy guard: the file is refused if it holds anything that looks like a phone number or an
  email address. Reports carry aggregates only, never anyone's personal data.
- Only complete documents (<!DOCTYPE html>) up to 3 MB. The portal serves them sandboxed: scripts
  run but cannot reach the session, the API or the network; only Google Fonts load. External
  images or scripts would be blocked, so they are flagged as warnings.
- Same key and URL as `vacho publish` (VACHO_PUBLISH_KEY in the root .env). The client's space
  must already be published, because the report attaches to it.
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path

import requests

from .errors import ConfigError, InputError

MAX_BYTES = 3 * 1024 * 1024
MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
DOCTYPE_RE = re.compile(r"^\s*<!doctype html", re.I)
# Peruvian mobiles (9 digits starting with 9, optional +51) and international numbers written with +.
PHONE_RE = re.compile(r"(?<![\d.,])(?:\+?51[\s-]?)?9\d{2}[\s-]?\d{3}[\s-]?\d{3}(?![\d.,])"
                      r"|\+\d{1,3}[\s-]?\d{2,4}[\s-]?\d{3}[\s-]?\d{3,4}(?!\d)")
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z0-9.-]{2,}")
EXTERNAL_RE = re.compile(r"""(?:src|href)\s*=\s*["']?(https?://[^"'\s>]+)""", re.I)
ALLOWED_HOSTS = ("fonts.googleapis.com", "fonts.gstatic.com")
DEFAULT_TITLE = "Informe comercial"


def last_month(today: date | None = None) -> str:
    d = today or date.today()
    y, m = (d.year, d.month - 1) if d.month > 1 else (d.year - 1, 12)
    return f"{y}-{m:02d}"


def _mask(s: str) -> str:
    keep = re.sub(r"\D", "", s)[-3:] if "@" not in s else s.split("@")[-1]
    return ("…" + keep) if "@" not in s else ("…@" + keep)


def check(html: str) -> dict:
    """Problems that block sending (errors) and things worth knowing (warnings). Shows no full match."""
    errors, warnings = [], []
    size = len(html.encode("utf-8"))
    if size > MAX_BYTES:
        errors.append(f"The file is {size / 1048576:.1f} MB; the portal takes up to 3 MB.")
    if not DOCTYPE_RE.match(html.lstrip("﻿")):
        errors.append("Not a complete HTML document: it must start with <!DOCTYPE html>.")
    phones = PHONE_RE.findall(html)
    emails = EMAIL_RE.findall(html)
    if phones:
        errors.append(f"{len(phones)} phone-like number(s) found (e.g. {_mask(phones[0])}). "
                      "Reports carry aggregates only: remove them.")
    if emails:
        errors.append(f"{len(emails)} email address(es) found (e.g. {_mask(emails[0])}). Remove them.")
    ext = sorted({u.split("/")[2] for u in EXTERNAL_RE.findall(html)} - set(ALLOWED_HOSTS))
    if ext:
        warnings.append("These hosts will be blocked in the portal (only Google Fonts load): " + ", ".join(ext[:5]))
    return {"size_kb": round(size / 1024, 1), "errors": errors, "warnings": warnings}


def publish_doc(reg, client: str | None, path: str, month: str | None = None, title: str | None = None,
                dry_run: bool = True, confirm: bool = False) -> dict:
    s = reg.settings(client)
    month = (month or last_month()).strip()
    if not MONTH_RE.match(month):
        raise InputError(f"Invalid month '{month}'. Use YYYY-MM, e.g. 2026-11.")
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = Path(reg.configs.root) / p
    if p.suffix.lower() not in (".html", ".htm") or not p.is_file():
        raise InputError(f"No HTML file at {p}.", hint="Save the report as a .html file first.")
    html = p.read_text(encoding="utf-8")
    title = (title or DEFAULT_TITLE).strip()[:120] or DEFAULT_TITLE
    found = check(html)
    summary = {"client": s.client, "month": month, "title": title, "file": str(p), **found}
    if found["errors"]:
        return {"sent": False, "ok": False, **summary,
                "next": "Fix the errors and run it again. Nothing was sent."}
    if dry_run or not confirm:
        return {"dry_run": True, "ok": True, **summary,
                "next": "Show this to the user. Send only after their OK: dry_run=False and confirm=True "
                        "(CLI: --yes)."}
    from .publish import _target, require_portal
    require_portal(s)
    url, key = _target(reg)
    body = {"slug": s.client, "month": month, "title": title, "html": html}
    try:
        r = requests.post(url.rstrip("/") + "/report", data=json.dumps(body).encode("utf-8"), timeout=60,
                          headers={"Authorization": f"Bearer {key}", "User-Agent": "vacho",
                                   "Content-Type": "application/json"})
    except requests.RequestException as exc:
        raise ConfigError(f"Could not reach the portal: {type(exc).__name__}.") from exc
    try:
        res = r.json()
    except ValueError:
        res = {}
    if r.status_code == 401:
        raise ConfigError("The portal rejected the publishing key (revoked or mistyped).")
    if r.status_code == 404:
        raise ConfigError(f"The portal has no space '{s.client}' for this key, or it does not take "
                          "reports yet.", hint=f"Run `vacho publish --client {s.client}` first.")
    if not r.ok:
        raise InputError(f"The portal refused the report ({r.status_code}): {res.get('error') or 'unknown error'}.")
    rep = res.get("report") or {}
    return {"sent": True, "ok": True, "replaced": bool(res.get("replaced")), "portal_id": res.get("id"),
            "published_at": rep.get("at"), **summary}
