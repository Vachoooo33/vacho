"""Local error log (0.25): every tool failure goes to <home>/logs/errors.jsonl so Vacho can be improved
from real runs, not from screenshots. Never stores tokens, emails, phone numbers or tool argument
values (only safe ones: client, month, ids, modes). `vacho_errors` / `/vacho:errores` summarise it in a
block that can be pasted into a chat or a GitHub issue.
"""
from __future__ import annotations

import json
import re
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

MAX_BYTES = 2 * 1024 * 1024
SAFE_ARGS = {"client", "month", "platform", "level", "date_range", "dry_run", "confirm", "mode", "tab",
             "entity_type", "status", "replace", "source_adset_id", "target_adset_id", "entity_id", "row", "new_adset"}
REDACT = [
    (re.compile(r"EAA[A-Za-z0-9]{10,}"), "[token]"),
    (re.compile(r"ya29\.[\w\-.]+"), "[token]"),
    (re.compile(r"1//[\w\-]{10,}"), "[token]"),
    (re.compile(r"vch_[A-Za-z0-9_\-]+"), "[key]"),
    (re.compile(r"(?i)((?:access_)?token|secret|password|api[_-]?key|authorization)([\"'=: ]+)[^\s\"'&,]+"),
     r"\1\2[redacted]"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "[email]"),
    (re.compile(r"\+\d{1,3}[\s\d]{8,14}\d"), "[phone]"),
    (re.compile(r"(?<!\d)9\d{2}[\s-]?\d{3}[\s-]?\d{3}(?!\d)"), "[phone]"),
]


# Errors already fixed in a later version: (pattern on the message, fixed in, what to tell the user)
KNOWN = [
    (re.compile(r"invalid_scope", re.I), "0.22.2", "el login de Google ya no pide scopes al renovar"),
    (re.compile(r"\b413\b|too large|request entity", re.I), "0.25.1", "los videos se suben por partes"),
    (re.compile(r"attribution|atribuci", re.I), "0.25.0", "si Meta rechaza la copia, el conjunto se recrea con "
                                                          "1 día después del clic"),
    (re.compile(r"2061015|link.{0,20}(obligatorio|required)", re.I), "0.26.2", "el botón de WhatsApp lleva su link"),
    (re.compile(r"Param key '\w+' in degrees_of_freedom_spec", re.I), "0.26.1", "Vacho reintenta sin la mejora "
                                                                                 "que Meta rechaza"),
    (re.compile(r"proyecci[oó]n vieja|0\.24\.0", re.I), "0.24.1", "el brief cuenta el gasto diario actual"),
    (re.compile(r"1885183|modo de desarrollo|development mode", re.I), "0.27.1",
     "no es del código: pasa la app de Meta a Live (privacidad: crowbar.pe/privacidad); al reintentar Vacho "
     "rehace los creativos"),
    (re.compile(r"mejoras est[aá]ndar|standard.?enhancements", re.I), "0.27.2",
     "el creativo ya no manda el paquete de mejoras estándar, solo cada mejora por separado"),
    (re.compile(r"no pude leer los anuncios", re.I), "0.26.3", "sin poder comprobar duplicados no se crea nada"),
    (re.compile(r"whatsapp_phone_number|promoted_object", re.I), "0.27.0",
     "el WhatsApp del brief se pone al crear el conjunto (Meta lo bloquea después)"),
]


def _vkey(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in str(v or "0").split("."))


def known_fix(message: str, versions: list[str]) -> dict | None:
    """The fix for this error if it shipped after every version that logged it."""
    for rx, fixed, what in KNOWN:
        if rx.search(message or "") and versions and all(_vkey(v) < _vkey(fixed) for v in versions):
            return {"fixed_in": fixed, "what": what}
    return None


def path(root: Path) -> Path:
    return Path(root) / "logs" / "errors.jsonl"


def clean(text: str) -> str:
    t = str(text or "")
    for rx, rep in REDACT:
        t = rx.sub(rep, t)
    return t[:1200]


def _safe_args(kwargs: dict) -> dict:
    out = {}
    for k, v in (kwargs or {}).items():
        if k in SAFE_ARGS and (v is None or isinstance(v, (bool, int, float)) or
                               (isinstance(v, str) and len(v) <= 80)):
            out[k] = clean(v) if isinstance(v, str) else v
    return out


def record(root: Path | None, tool: str, exc: BaseException, kwargs: dict | None = None,
           version: str = "") -> None:
    """Best effort: logging must never break the tool's own error."""
    if root is None:
        return
    try:
        p = path(root)
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists() and p.stat().st_size > MAX_BYTES:
            lines = p.read_text(encoding="utf-8").splitlines()
            p.write_text("\n".join(lines[len(lines) // 2:]) + "\n", encoding="utf-8")
        row = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "version": version,
               "tool": tool, "type": type(exc).__name__, "platform": getattr(exc, "platform", None),
               "message": clean(str(exc)), "args": _safe_args(kwargs or {})}
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:  # noqa: BLE001
        pass


def summary(root: Path, days: int = 14, limit: int = 30) -> dict:
    p = path(root)
    if not p.exists():
        return {"days": days, "total": 0, "groups": [], "markdown": "Sin errores registrados."}
    since = datetime.now(timezone.utc) - timedelta(days=days)
    groups: "OrderedDict[tuple, dict[str, Any]]" = OrderedDict()
    total = 0
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            r = json.loads(line)
            at = datetime.fromisoformat(r["at"])
        except (ValueError, KeyError):
            continue
        if at < since:
            continue
        total += 1
        first = re.sub(r"\d{6,}", "#", (r.get("message") or "").split(" Hint:")[0])[:160]
        key = (r.get("tool"), r.get("type"), first)
        g = groups.setdefault(key, {"tool": r.get("tool"), "type": r.get("type"), "platform": r.get("platform"),
                                    "message": r.get("message"), "count": 0, "first": r["at"],
                                    "versions": [], "args": r.get("args")})
        g["count"] += 1
        g["last"], g["message"], g["args"] = r["at"], r.get("message"), r.get("args")
        if r.get("version") and r["version"] not in g["versions"]:
            g["versions"].append(r["version"])
    rows = sorted(groups.values(), key=lambda g: g.get("last", ""), reverse=True)[:limit]
    for g in rows:
        g["known_fix"] = known_fix(g["message"], g["versions"])
    md = [f"### Errores de Vacho (últimos {days} días): {total}", ""]
    for g in rows:
        md.append(f"- **{g['tool']}** ×{g['count']} · {g['type']} · versión {', '.join(g['versions']) or '?'} · "
                  f"última {g.get('last', '')[:16]}")
        md.append(f"  - {g['message']}")
        if g.get("args"):
            md.append(f"  - args: `{json.dumps(g['args'], ensure_ascii=False)}`")
        if g.get("known_fix"):
            md.append(f"  - ya arreglado en {g['known_fix']['fixed_in']}: {g['known_fix']['what']}. Actualiza el "
                      "plugin y reintenta.")
    return {"days": days, "total": total, "groups": rows, "file": str(p),
            "markdown": "\n".join(md) if rows else "Sin errores en ese periodo."}
