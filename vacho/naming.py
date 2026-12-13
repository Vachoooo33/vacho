"""Naming conventions, name audit and bulk rename (0.26).

Convention (per client, approved by the user, stored in <home>/naming/<client>.json):
  Vacho infers it from the account's recent names, e.g.
  'Social OCTUBRE AON | Wave15 | HM-Broad Lima Metropolitana | Q42026 NOV'
    → 'Social {MES} AON | Wave{n} | {texto} | Q{T}{AAAA} {MES3}'
  Placeholders: {MES} {Mes} {mes} (month), {MES3} (3-4 letter month), {n} (wave/number),
  {T} (quarter), {AAAA} (year), {texto} (free text). Literal parts must match exactly.

`next_name` makes the name of a copy for another month: every month word (full or short) becomes the
new month in the same case, the quarter/year are recomputed and Wave{n} becomes the next free number.

Audit: duplicated names, months that disagree inside one name, '- Copia' / 'Copy' leftovers,
double spaces, names that do not follow the convention, with a proposed fix for each.

Bulk rename: only the name changes (no learning reset in Meta). Dry run first, changelog, ids checked
against the client's ad account.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

from .errors import GuardrailError, InputError

MONTHS = ["enero", "febrero", "marzo", "abril", "mayo", "junio", "julio", "agosto", "septiembre", "octubre",
          "noviembre", "diciembre"]
SHORT = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sept", "oct", "nov", "dic"]
SHORT_ALT = {"sep": 8, "set": 8, "jun": 5, "jul": 6}
COPY_RX = re.compile(r"\s*[-–]?\s*(copia|copy)(\s*\d+)?\s*$", re.I)
FULL_RX = re.compile(r"\b(" + "|".join(MONTHS) + r")\b", re.I)
SHORT_RX = re.compile(r"\b(" + "|".join(sorted(set(SHORT) | set(SHORT_ALT), key=len, reverse=True)) + r")\b",
                      re.I)
Q_RX = re.compile(r"\bQ([1-4])(\d{4})\b")
WAVE_RX = re.compile(r"\b(Wave|Ola|W)(\d{1,3})\b", re.I)
MAX_RENAME = 200


def _case(src: str, word: str) -> str:
    if src.isupper():
        return word.upper()
    if src[:1].isupper():
        return word.capitalize()
    return word


def _short_idx(tok: str) -> int | None:
    t = tok.lower()
    if t in SHORT:
        return SHORT.index(t)
    return SHORT_ALT.get(t)


# ---------------------------------------------------------------- convention -----------------

def generalize(token: str) -> str:
    t = token.strip()
    t = Q_RX.sub("Q{T}{AAAA}", t)
    t = WAVE_RX.sub(lambda m: m.group(1) + "{n}", t)
    t = FULL_RX.sub(lambda m: "{MES}" if m.group(1).isupper() else "{Mes}" if m.group(1)[0].isupper()
                    else "{mes}", t)
    t = SHORT_RX.sub(lambda m: "{MES3}" if m.group(1).isupper() and len(m.group(1)) >= 3 else m.group(1), t)
    return t


def infer(names: list[str], sep: str = "|") -> dict:
    """Most common shape of the names → template + how many names follow it."""
    clean = [COPY_RX.sub("", n).strip() for n in names if n and n.strip()]
    if not clean:
        raise InputError("No names to learn from.", platform="Meta")
    shapes = Counter(len(n.split(sep)) for n in clean)
    parts_n = shapes.most_common(1)[0][0]
    cols = list(zip(*[[p.strip() for p in n.split(sep)] for n in clean if len(n.split(sep)) == parts_n]))
    out = []
    for col in cols:
        gens = Counter(generalize(t) for t in col)
        g, c = gens.most_common(1)[0]
        out.append(g if c / len(col) >= 0.6 else "{texto}")
    template = f" {sep} ".join(out)
    rx = template_regex(template)
    ok = [n for n in clean if rx.fullmatch(n)]
    return {"template": template, "sample": len(clean), "matching": len(ok),
            "coverage": round(len(ok) / len(clean) * 100), "examples": ok[:3],
            "not_matching": [n for n in clean if not rx.fullmatch(n)][:10]}


def template_regex(template: str) -> re.Pattern:
    tokens = {"{MES}": "(?:" + "|".join(m.upper() for m in MONTHS) + ")",
              "{Mes}": "(?:" + "|".join(m.capitalize() for m in MONTHS) + ")",
              "{mes}": "(?:" + "|".join(MONTHS) + ")",
              "{MES3}": "(?:" + "|".join(sorted({s.upper() for s in SHORT} | {s.upper() for s in SHORT_ALT}, key=len,
                                                reverse=True)) + "|" + "|".join(m.upper() for m in MONTHS) + ")",
              "{n}": r"\d{1,3}", "{T}": "[1-4]", "{AAAA}": r"\d{4}", "{texto}": ".+?"}
    def lit(t: str) -> str:
        return r"\s+".join(re.escape(p) for p in re.split(r"\s+", t)) if t.strip() else (r"\s*" if t else "")
    out, i = "", 0
    for m in re.finditer(r"\{(MES|Mes|mes|MES3|n|T|AAAA|texto)\}", template):
        out += lit(template[i:m.start()]) + tokens[m.group(0)]
        i = m.end()
    out += lit(template[i:])
    return re.compile(out)


def conv_path(root: Path, client: str) -> Path:
    return Path(root) / "naming" / f"{client}.json"


def load(root: Path, client: str) -> dict:
    p = conv_path(root, client)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}


def save(root: Path, client: str, level: str, template: str) -> dict:
    if level not in ("campaign", "adset", "ad"):
        raise InputError("level must be campaign, adset or ad.")
    template = (template or "").strip()
    if not template or len(template) > 300:
        raise InputError("The template must have 1 to 300 characters.")
    template_regex(template)  # validates
    data = load(root, client)
    data[level] = {"template": template, "approved_at": datetime.now().isoformat(timespec="seconds")}
    p = conv_path(root, client)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"ok": True, "level": level, "template": template, "saved_to": str(p)}


# ---------------------------------------------------------------- names for a month ----------

def month_words(name: str) -> set[int]:
    found = {MONTHS.index(m.group(1).lower()) for m in FULL_RX.finditer(name)}
    for m in SHORT_RX.finditer(name):
        if m.group(1).isupper():
            i = _short_idx(m.group(1))
            if i is not None:
                found.add(i)
    return found


def next_name(name: str, month: str, existing: list[str] | None = None) -> str:
    """Name for the same thing in YYYY-MM: month words, quarter/year swapped, next free Wave number."""
    y, m = int(month[:4]), int(month[5:7])
    out = COPY_RX.sub("", name).strip()
    out = FULL_RX.sub(lambda x: _case(x.group(1), MONTHS[m - 1]), out)
    out = SHORT_RX.sub(lambda x: _case(x.group(1), SHORT[m - 1]) if x.group(1).isupper() else x.group(1), out)
    out = Q_RX.sub(f"Q{(m - 1) // 3 + 1}{y}", out)
    waves = [int(w.group(2)) for n in (existing or []) + [name] for w in WAVE_RX.finditer(n)]
    if waves and WAVE_RX.search(out):
        nxt = max(waves) + 1
        out = WAVE_RX.sub(lambda w: f"{w.group(1)}{nxt}", out, count=1)
    return re.sub(r"\s{2,}", " ", out)


# ---------------------------------------------------------------- audit ----------------------

def check(name: str, template: str | None = None) -> list[str]:
    issues = []
    if COPY_RX.search(name):
        issues.append("tiene '- Copia' / 'Copy' de un duplicado")
    if len(month_words(name)) > 1:
        issues.append("dice dos meses distintos")
    if re.search(r"\s{2,}", name) or name != name.strip():
        issues.append("espacios dobles o al borde")
    if template and not template_regex(template).fullmatch(COPY_RX.sub("", name).strip()):
        issues.append("no sigue la convención")
    return issues


def propose_fix(name: str, created_month: str | None) -> str:
    fixed = re.sub(r"\s{2,}", " ", COPY_RX.sub("", name).strip())
    if created_month and len(month_words(fixed)) > 1:
        y, m = created_month[:4], int(created_month[5:7])
        fixed = FULL_RX.sub(lambda x: _case(x.group(1), MONTHS[m - 1]), fixed)
        fixed = SHORT_RX.sub(lambda x: _case(x.group(1), SHORT[m - 1]) if x.group(1).isupper() else x.group(1),
                             fixed)
    return fixed


def audit(reg, client: str | None, level: str = "adset", only_active: bool = True, client_obj=None) -> dict:
    """Name problems in the account, with a proposed fix for each (feed the fixes to rename)."""
    s = reg.settings(client)
    if level not in ("campaign", "adset", "ad"):
        raise InputError("level must be campaign, adset or ad.")
    read = client_obj or reg.meta(s).client
    rows = read.get_all(f"{s.meta_account}/{level}s", {"fields": "id,name,effective_status,created_time",
                                                        "limit": 500})
    if only_active:
        rows = [r for r in rows if r.get("effective_status") in ("ACTIVE", "PAUSED", "ADSET_PAUSED",
                                                                 "CAMPAIGN_PAUSED", "IN_PROCESS", "WITH_ISSUES")
                and r.get("effective_status") != "ARCHIVED"]
    conv = load(reg.configs.root, s.client).get(level, {}).get("template")
    counts = Counter(r.get("name", "") for r in rows)
    out = []
    for r in rows:
        n = r.get("name", "")
        iss = check(n, conv)
        if counts[n] > 1:
            iss.append(f"nombre repetido ({counts[n]} veces)")
        if iss:
            fix = propose_fix(n, (r.get("created_time") or "")[:7] or None)
            out.append({"id": r["id"], "name": n, "status": r.get("effective_status"), "issues": iss,
                        "proposed": fix if fix != n else None})
    return {"client": s.client, "level": level, "checked": len(rows), "convention": conv,
            "problems": out, "next": "Revisa las propuestas; con tu sí, rename_meta_objects con dry_run."}


# ---------------------------------------------------------------- bulk rename ----------------

def rename(reg, client: str | None, level: str, items: list[dict], execute: bool = False, confirm: bool = False,
           reason: str = "", meta=None) -> dict:
    """[{id, new_name}] → dry run (before/after) or rename. Only the name changes."""
    from . import launch as la
    from .writes.changelog import Changelog
    s = reg.settings(client)
    s.require_meta_writes()
    if level not in ("campaign", "adset", "ad"):
        raise InputError("level must be campaign, adset or ad.")
    if not items or len(items) > MAX_RENAME:
        raise InputError(f"Give 1 to {MAX_RENAME} items.")
    if execute and (not confirm or not (reason or "").strip()):
        raise GuardrailError("Executing needs confirm=True and a reason.", platform="Meta")
    meta = meta or la.LaunchClient(s.meta_write_access_token, s.meta_app_secret, s.meta_api_version,
                                   s.meta_account)
    acc = s.meta_account.removeprefix("act_")
    conv = load(reg.configs.root, s.client).get(level, {}).get("template")
    plan, seen = [], set()
    for it in items:
        oid, new = str(it.get("id") or ""), re.sub(r"\s{2,}", " ", str(it.get("new_name") or "")).strip()
        if not oid.isdigit() or not new or len(new) > 400:
            raise InputError(f"Bad item: {it}.")
        if oid in seen:
            raise InputError(f"Id {oid} appears twice.")
        seen.add(oid)
        cur = meta.get(oid, {"fields": "id,name,account_id"}) or {}
        if str(cur.get("account_id", "")) != acc:
            raise GuardrailError(f"{oid} is not in this client's ad account.", platform="Meta")
        plan.append({"id": oid, "before": cur.get("name"), "after": new, "same": cur.get("name") == new,
                     "follows_convention": None if not conv else bool(template_regex(conv).fullmatch(new))})
    afters = Counter(p["after"] for p in plan)
    warnings = [f"«{n}» quedaría repetido {c} veces" for n, c in afters.items() if c > 1]
    report: dict[str, Any] = {"client": s.client, "level": level, "mode": "execute" if execute else "dry_run",
                              "items": plan, "warnings": warnings, "renamed": 0}
    if not execute:
        return report
    log = Changelog(reg.configs.root / s.changelog_path, s.timezone)
    for p in plan:
        if p["same"]:
            continue
        try:
            meta.rename(p["id"], p["after"])
            p["result"] = "ok"
            report["renamed"] += 1
            log.append(client=s.client, platform="meta", reason=reason.strip(), entity_type=level,
                       entity_id=p["id"], entity_name=p["after"], action="rename", field="name",
                       before=p["before"] or "", after=p["after"], status="executed")
        except Exception as exc:  # noqa: BLE001 — one failure must not stop the rest
            p["result"] = f"falló: {str(exc)[:160]}"
            log.append(client=s.client, platform="meta", reason=reason.strip(), entity_type=level,
                       entity_id=p["id"], entity_name=p["before"] or "", action="rename", field="name",
                       before=p["before"] or "", after=p["after"], status="failed", error=str(exc)[:300])
    return report


def suggest(reg, client: str | None, level: str = "adset", client_obj=None) -> dict:
    s = reg.settings(client)
    read = client_obj or reg.meta(s).client
    rows = read.get_all(f"{s.meta_account}/{level}s", {"fields": "name,created_time", "limit": 200})
    rows.sort(key=lambda r: r.get("created_time", ""), reverse=True)
    out = infer([r.get("name", "") for r in rows[:60]])
    out["saved"] = load(reg.configs.root, s.client).get(level)
    out["level"] = level
    return out
