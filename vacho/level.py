"""How much Vacho explains (0.57): principiante, intermedio or avanzado (VACHO_NIVEL in the folder's .env).

The level changes only how Vacho talks: how much it explains, in what order and with what words. It never changes
what Vacho can do or how safe it is: the dry run, the user's yes and the risk warnings stay at every level (shorter
when advanced). It is asked once in the first steps, can change anytime («háblame más corto», «explícame más»), and
Vacho suggests moving up once the user has done enough with it.
"""
from __future__ import annotations

import csv
from pathlib import Path

from .errors import InputError

LEVELS = ("principiante", "intermedio", "avanzado")
ALIASES = {"beginner": "principiante", "basico": "principiante", "básico": "principiante", "nuevo": "principiante",
           "intermediate": "intermedio", "medio": "intermedio", "advanced": "avanzado", "experto": "avanzado",
           "pro": "avanzado"}
STYLE = {
    "principiante": (
        "Level principiante: before each step say in one line what it is for (the goal), then the recommendation and "
        "why, in plain words. Explain each metric the first time it appears (CPM = costo por mil impresiones, CTR = % "
        "que hace clic, costo por resultado…). One thing at a time; end with the single next step."),
    "intermedio": (
        "Level intermedio: the recommendation with one line of why. Metrics without definitions. Short lists; explain "
        "only what is new or risky."),
    "avanzado": (
        "Level avanzado: only the recommendation and the number, in bullets, no preamble and no definitions; jargon is "
        "fine (ABO/CBO, tCPA, Advantage+, CPM). Explain only if asked. Keep every confirmation and risk warning, in "
        "one line."),
}
ALWAYS = ("At every level: dry run first, the user's yes before any change, and risk warnings (shorter when "
          "advanced). The level changes how much you explain, never what is safe.")
QUESTION = ("¿Cuánta experiencia tienes con Meta y Google Ads? Principiante (te explico el porqué de cada paso), "
            "intermedio (recomendación con una línea de porqué) o avanzado (solo recomendaciones concisas).")
LEVEL_UP = 15  # executed changes in the changelog before suggesting the next level


def normalize(raw: str | None) -> str | None:
    v = (raw or "").strip().lower()
    v = ALIASES.get(v, v)
    return v if v in LEVELS else None


def current(configs) -> str | None:
    return normalize(configs.base.get("VACHO_NIVEL"))


def style(level: str | None) -> str:
    return (STYLE.get(level or "intermedio") or STYLE["intermedio"]) + " " + ALWAYS


def instructions(level: str | None) -> str:
    """The paragraph that goes into the MCP server instructions at start."""
    if not level:
        return ("Level (0.57): not chosen yet. Talk as intermedio, and in the first steps ask once: " + QUESTION
                + " Save it with vacho_level.")
    return f"Level (0.57): the user chose «{level}». " + style(level) + (
        " The user can change it anytime («háblame más corto», «explícame más»): call vacho_level.")


def _done(configs) -> int:
    """Executed changes in the changelog (launches, renames, edits…): a rough measure of experience."""
    p = Path(configs.root) / (configs.base.get("VACHO_CHANGELOG_PATH") or "changelog/vacho_changes.csv")
    if not p.is_file():
        return 0
    try:
        with p.open(encoding="utf-8-sig", newline="") as f:
            return sum(1 for r in csv.DictReader(f) if (r.get("status") or "").lower() in ("executed", "ok"))
    except (OSError, csv.Error):
        return 0


def info(configs) -> dict:
    lv = current(configs)
    out = {"level": lv, "style": style(lv), "levels": list(LEVELS)}
    if not lv:
        out["ask"] = QUESTION
    else:
        nxt = {"principiante": "intermedio", "intermedio": "avanzado"}.get(lv)
        n = _done(configs)
        if nxt and n >= LEVEL_UP:
            out["suggest"] = (f"Ya hiciste {n} cambios con Vacho: ¿pasamos a {nxt}? (menos explicación, "
                              "recomendaciones más directas)")
    return out


def save(reg, level: str, confirm: bool = False) -> dict:
    from .google_auth import upsert_env
    lv = normalize(level)
    if not lv:
        raise InputError(f"level must be one of {', '.join(LEVELS)}.")
    before = current(reg.configs)
    out = {"from": before, "to": lv, "file": ".env", "style": style(lv), "dry_run": not confirm}
    if confirm:
        upsert_env(Path(reg.configs.root) / ".env", {"VACHO_NIVEL": lv})
        reg.configs.base["VACHO_NIVEL"] = lv  # this session talks the new way right away
        out["saved"] = True
        out["next"] = "Desde ahora habla así en esta conversación; el parte por correo también se adapta."
    return out
