"""Team analysis for the slides of the CROWBAR portal's monthly presentation (0.36).

The portal builds the presentation in the browser and writes one automatic sentence per slide.
This module sends the team's own reading for a month: 1-2 plain sentences per slide. When the
client opens the presentation for that full calendar month, the portal shows the team's text
("Análisis del equipo") instead of the automatic one, and `next` adds "Próximos pasos".

Decisions:
- Dry run by default. Sending needs dry_run=False and confirm=True, after the user saw the text.
- Only the slide keys the portal knows, up to 320 characters each. Empty notes delete the month.
- Privacy guard: refused if any text looks like a phone number or an email address. Aggregates only.
- Same key and URL as `vacho publish`. The client's space must already be published.
"""
from __future__ import annotations

import json
from pathlib import Path

import requests

from .errors import ConfigError, InputError
from .report_doc import EMAIL_RE, MONTH_RE, PHONE_RE, _mask, last_month

KEYS = ("numbers", "daily", "platforms", "plan", "crm", "real", "attention", "top", "ads", "next")
MAX_CHARS = 320
SLIDES = {
    "numbers": "El periodo en 3 números", "daily": "Resultados por día", "platforms": "Plataformas",
    "plan": "Plan del mes", "crm": "Embudo del CRM", "real": "Costo real por conjunto (leads del mes)",
    "attention": "Atención",
    "top": "Campañas con más inversión", "ads": "Qué funcionó y qué revisar (anuncios)",
    "next": "Próximos pasos (diapositiva de cierre)",
}


def _load(reg, notes, path):
    if notes is None and path:
        p = Path(path).expanduser()
        if not p.is_absolute():
            p = Path(reg.configs.root) / p
        if p.suffix.lower() != ".json" or not p.is_file():
            raise InputError(f"No JSON file at {p}.", hint='Save the notes as {"numbers": "…", "crm": "…"}.')
        try:
            notes = json.loads(p.read_text(encoding="utf-8"))
        except ValueError as exc:
            raise InputError(f"{p.name} is not valid JSON.") from exc
    if not isinstance(notes, dict):
        raise InputError("Notes must be an object: slide key -> text.", hint="Keys: " + ", ".join(KEYS))
    return notes


def check(notes: dict) -> dict:
    """Clean the texts and list what blocks sending. Shows no full phone or email."""
    errors, clean = [], {}
    unknown = [k for k in notes if k not in KEYS]
    if unknown:
        errors.append(f"Unknown slide key(s): {', '.join(map(str, unknown))}. Use: {', '.join(KEYS)}.")
    for k in KEYS:
        v = notes.get(k)
        if v is None:
            continue
        if not isinstance(v, str):
            errors.append(f"'{k}' must be text.")
            continue
        v = " ".join(v.split())
        if not v:
            continue
        if len(v) > MAX_CHARS:
            errors.append(f"'{k}' has {len(v)} characters; the portal takes up to {MAX_CHARS}.")
        phones, emails = PHONE_RE.findall(v), EMAIL_RE.findall(v)
        if phones:
            errors.append(f"'{k}' has a phone-like number (e.g. {_mask(phones[0])}): aggregates only.")
        if emails:
            errors.append(f"'{k}' has an email address (e.g. {_mask(emails[0])}): remove it.")
        clean[k] = v
    return {"notes": clean, "errors": errors}


def publish_deck_notes(reg, client: str | None, month: str | None = None, notes: dict | None = None,
                       path: str | None = None, dry_run: bool = True, confirm: bool = False) -> dict:
    s = reg.settings(client)
    month = (month or last_month()).strip()
    if not MONTH_RE.match(month):
        raise InputError(f"Invalid month '{month}'. Use YYYY-MM, e.g. 2026-11.")
    found = check(_load(reg, notes, path))
    clean = found["notes"]
    summary = {"client": s.client, "month": month, "deletes_month": not clean,
               "slides": [{"key": k, "slide": SLIDES[k], "chars": len(v), "text": v} for k, v in clean.items()]}
    if found["errors"]:
        return {"sent": False, "ok": False, **summary, "errors": found["errors"],
                "next": "Fix the errors and run it again. Nothing was sent."}
    if dry_run or not confirm:
        return {"dry_run": True, "ok": True, **summary,
                "next": ("Show the texts to the user. Send only after their OK: dry_run=False and confirm=True "
                         "(CLI: --yes).") + (" With no text, sending deletes this month's analysis." if not clean else "")}
    from .publish import _target, require_portal
    require_portal(s)
    url, key = _target(reg)
    body = {"slug": s.client, "month": month, "notes": clean}
    try:
        r = requests.post(url.rstrip("/") + "/deck", data=json.dumps(body).encode("utf-8"), timeout=30,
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
                          "presentation notes yet.", hint=f"Run `vacho publish --client {s.client}` first.")
    if not r.ok:
        raise InputError(f"The portal refused the notes ({r.status_code}): {res.get('error') or 'unknown error'}.")
    return {"sent": True, "ok": True, "replaced": bool(res.get("replaced")), "portal_id": res.get("id"),
            **summary}
