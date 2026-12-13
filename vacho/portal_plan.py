"""Media plan from the portal (0.21).

The portal (crowbar.pe) is the single source of the monthly media plan per platform: the admin or an
analyst edits it there, readers only see it. Vacho reads it with the same VACHO_PUBLISH_KEY it
publishes with (GET <publish url>/plan?slug=<client>, read-only, only the key owner's workspaces)
and keeps a copy in plans/<client>.portal.json so Free Roam still has the last known plan when the
portal cannot be reached.

Free Roam uses it as a ceiling: when the portal's amount for a platform is lower than the sum of
Free Roam's lines for that platform, the lines are scaled down to fit. It never raises a line
because the portal says more: Free Roam's own lines are also a ceiling, and the lower one wins.
"""
from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

import requests

from .errors import ConfigError

MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")
PLATFORM_RE = re.compile(r"^[a-z0-9_]{1,30}$")


def cache_path(root: Path, client: str) -> Path:
    return Path(root) / "plans" / f"{client}.portal.json"


def _clean(raw: dict) -> dict:
    """Keep only well-formed months and amounts: the portal validates, but this is a budget ceiling."""
    out = {}
    for month, p in (raw or {}).items():
        if not MONTH_RE.match(str(month)) or not isinstance(p, dict):
            continue
        total = p.get("total")
        total = float(total) if isinstance(total, (int, float)) and total >= 0 else None
        plats = {k: float(v) for k, v in (p.get("platforms") or {}).items()
                 if PLATFORM_RE.match(str(k)) and isinstance(v, (int, float)) and v >= 0}
        if total is not None or plats:
            out[month] = {"total": total, "platforms": plats, "at": p.get("at")}
    return out


def fetch(reg, client: str) -> dict:
    """Read the plan from the portal and refresh the local copy. Raises ConfigError on any failure."""
    from .publish import _target
    url, key = _target(reg)
    try:
        r = requests.get(url.rstrip("/") + "/plan", params={"slug": client}, timeout=20,
                         headers={"Authorization": f"Bearer {key}", "User-Agent": "vacho"})
    except requests.RequestException as exc:
        raise ConfigError(f"Could not reach the portal: {type(exc).__name__}.") from exc
    if r.status_code == 401:
        raise ConfigError("The portal rejected the publishing key (revoked or mistyped).")
    if r.status_code == 404:
        raise ConfigError(f"The portal has no workspace '{client}' for this key (publish it first).")
    if not r.ok:
        raise ConfigError(f"The portal did not return the plan ({r.status_code}).")
    try:
        body = r.json()
    except ValueError as exc:
        raise ConfigError("The portal returned an unreadable plan.") from exc
    data = {"fetched_at": datetime.now().isoformat(timespec="seconds"),
            "currency": body.get("currency"), "months": _clean(body.get("plan"))}
    p = cache_path(reg.configs.root, client)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return data


def cached(root: Path, client: str) -> dict | None:
    p = cache_path(root, client)
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        return None


def current(reg, client: str, month: str) -> tuple[dict | None, str | None]:
    """→ (month plan with source/fetched_at, note). Tries the portal, falls back to the last copy."""
    note = None
    try:
        data = fetch(reg, client)
        source = "portal"
    except ConfigError as exc:
        data = cached(reg.configs.root, client)
        source = "copia local"
        note = (f"No pude leer el plan del portal ({str(exc)[:140]}). "
                + (f"Uso la última copia ({data.get('fetched_at')})." if data else "No hay copia guardada."))
    if not data:
        return None, note
    plan = (data.get("months") or {}).get(month)
    if not plan:
        return None, note
    return {**plan, "currency": data.get("currency"), "source": source,
            "fetched_at": data.get("fetched_at")}, note


def apply_cap(lines: list[dict], portal: dict | None, platform: str) -> tuple[list[dict], str | None]:
    """Scale Free Roam lines of `platform` down so they fit the portal's amount. Never raises them."""
    mine = [ln for ln in lines if ln["platform"] == platform]
    if not portal or not mine:
        return lines, None
    cap = portal["platforms"].get(platform)
    local = round(sum(ln["budget"] for ln in mine), 2)
    if cap is None:
        if portal.get("total") is not None and not portal["platforms"]:
            return lines, (f"El plan del portal solo tiene total ({portal['total']:.2f}), sin monto por "
                           "plataforma: Free Roam sigue con sus líneas.")
        return lines, None
    if cap >= local:
        if cap > local:
            return lines, (f"El portal tiene {cap:.2f} para {platform} y las líneas de Free Roam suman "
                           f"{local:.2f}: manda la cifra más baja ({local:.2f}). Si quieres gastar más, "
                           "sube también la línea con set_media_plan.")
        return lines, None
    ratio = cap / local if local else 0
    out = [{**ln, "budget": round(ln["budget"] * ratio, 2), "budget_local": ln["budget"]}
           if ln["platform"] == platform else ln for ln in lines]
    return out, (f"El plan del portal para {platform} es {cap:.2f}, menos que las líneas de Free Roam "
                 f"({local:.2f}): las ajusto al portal.")
