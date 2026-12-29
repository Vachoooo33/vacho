"""Which Google Sheet is the client's results sheet (0.60): paste its link, Vacho finds the tabs and columns.

The results sheet is where a business writes down what each lead did afterwards: bookings and visits, quotes and
sales, sign-ups and enrolments… It is optional, and each client points at its own. Decisions:
- It looks before it saves: which tabs it would count, which header it takes for each thing, how many rows and
  until which day. It never returns a cell: only tab names, headers and counts.
- A tab with a visit date, a "booked?" column or a "came / bought?" column is clearly a list of entries. A tab
  that only has a date and a phone may be anything (quotes, a summary): it is named, not counted, until the user says.
- The final step may live in a tab of its own ("Asistencias", "Ventas"): its rows close the entries.
- A new sheet does not erase the one before: that one stays for its history unless the user asks to replace it.
"""
from __future__ import annotations

import re

from .errors import ConfigError, InputError
from .sources.crm import (DEFAULT_SHEET_COLS, OLD_SHEET_COL_KEYS, SheetConf, _norm, norm_phone, norm_text, parse_day,
                          read_sheets, resolve_columns, sheet_id_from, sheet_rows)

MAX_TABS = 20
COLUMNS = "A1:AZ"
RESULT_TAB = re.compile(r"\b(asistenci|asistio|venta|compra|pago|cobro|cierre|matricula|inscrit|entrega|"
                        r"attendance|sale|purchase|payment|enrol)")
STRONG = {"event_date", "booked", "won"}


def tab_range(tab: str) -> str:
    return "'" + tab.replace("'", "''") + f"'!{COLUMNS}"


def look(source, wanted: dict[str, str], entries_tabs=None, results_tabs=None) -> tuple[list[dict], dict]:
    """Each visible tab with what Vacho recognises in it and how it would use it, and the values read by range."""
    names = source.tabs()[:MAX_TABS]
    out, read = [], {}
    for name in names:
        rng = tab_range(name)
        read[rng] = values = source.values(rng)
        tab = {"tab": name, "use": None}
        try:
            head, cols = resolve_columns(values, wanted)
        except ConfigError:
            tab["why"] = "no tiene una columna de fecha y una de teléfono o id del contacto"
            if headers := _headers(values):
                tab["headers"] = headers
            out.append(tab)
            continue
        rows, info = sheet_rows("", values, wanted, b"look", None)
        tab["columns"] = {k: " ".join(str(values[head][j]).split()) for k, j in cols.items()}
        tab["rows"] = len(rows)
        if rows:
            tab["last_entry"] = max(r["date"] for r in rows).isoformat()
        for k in ("rows_without_contact", "rows_without_date"):
            if info.get(k):
                tab[k] = info[k]
        out.append(tab)
    _roles(out, _named(names, entries_tabs), _named(names, results_tabs))
    return out, read


def _named(names: list[str], wanted) -> list[str] | None:
    if not wanted:
        return None
    by = {_norm(n): n for n in names}
    missing = [w for w in wanted if _norm(w) not in by]
    if missing:
        raise InputError(f"No existe la pestaña {', '.join(missing)}.", hint=f"Pestañas: {', '.join(names)}.")
    return [by[_norm(w)] for w in wanted]


def _headers(values: list[list[str]]) -> list[str] | None:
    """The first row that looks like headers, to ask the user which is which. A row with a date, a phone or an
    amount is data (someone's), so it is not shown."""
    for row in values[:15]:
        cells = [" ".join(str(c).split()) for c in row if str(c).strip()]
        if len(cells) >= 2:
            data = any(parse_day(c) or norm_phone(c) or re.fullmatch(r"[\W\d]*\d[\W\d]*", c) for c in cells)
            return None if data else [c[:60] for c in cells[:20]]
    return None


def _roles(tabs: list[dict], entries: list[str] | None, results: list[str] | None) -> None:
    """Fills `use`: entries, results or None, with the reason when a tab is left out."""
    ok = [t for t in tabs if "columns" in t]
    named = set(entries or []) | set(results or [])
    unreadable = [t["tab"] for t in tabs if t["tab"] in named and t not in ok]
    if unreadable:
        raise InputError(f"En {', '.join(unreadable)} no encuentro la fecha y el teléfono (o id del contacto).",
                         hint="Dime qué encabezado es cada uno con columns={'date': '…', 'phone': '…'}.")
    has = {t["tab"]: set(t["columns"]) for t in ok}
    for t in ok:
        if t["tab"] in (results or []):
            t["use"] = "results"
        elif t["tab"] in (entries or []):
            t["use"] = "entries"
    if entries is None:
        free = [t for t in ok if not t["use"]]
        strong = [t for t in free if has[t["tab"]] & {"event_date", "booked"}] or \
                 [t for t in free if "won" in has[t["tab"]]] or [t for t in free if not _by_name(t)] or free
        first = next((t for t in strong if t["rows"]), strong[0] if strong else None)
        for t in strong:  # one tab per shift or per month: same columns, all count
            if t is first or has[t["tab"]] & STRONG == has[first["tab"]] & STRONG != set():
                t["use"] = "entries"
    if results is None and not any("won" in has[t["tab"]] for t in ok if t["use"] == "entries"):
        for t in ok:
            if not t["use"] and ("won" in has[t["tab"]] or _by_name(t)):
                t["use"] = "results"
    for t in ok:
        if not t["use"]:
            t["why"] = "tiene fecha y contacto, pero no está claro si cuenta: dime si es de citas, ventas u otra cosa"


def _by_name(t: dict) -> bool:
    return bool(RESULT_TAB.search(norm_text(t["tab"])))


def _env(v: str) -> str:
    return '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"' if re.search(r"[\s#'\"\\]", v) else v


def setup(reg, client: str | None, link: str, entries_tabs=None, results_tabs=None, columns: dict | None = None,
          replace: bool = False, confirm: bool = False) -> dict:
    """Looks at the sheet and, with confirm, saves it in clients/<client>.env."""
    from .config import MAX_SHEETS, env_values
    from .google_auth import upsert_env
    s = reg.settings(client)
    sid = sheet_id_from(link)
    if not sid or len(sid) < 20:
        raise InputError("Eso no es el link de una Google Sheet.",
                         hint="Abre la hoja y copia la dirección completa: https://docs.google.com/spreadsheets/d/…")
    bad = sorted(set(columns or {}) - set(DEFAULT_SHEET_COLS))
    if bad:
        raise InputError(f"No conozco {', '.join(bad)}.", hint=f"columns admite: {', '.join(DEFAULT_SHEET_COLS)}.")
    same = next((c for c in s.crm_sheets if c.sheet_id == sid), None)
    custom = {k: v if "|" in v or v.startswith("=") else f"={v}|{DEFAULT_SHEET_COLS[k]}"
              for k, v in (columns or {}).items() if v and v.strip()}
    conf = SheetConf(sid, cols={**(same.cols if same else DEFAULT_SHEET_COLS), **custom},
                     date_order=same.date_order if same else None)
    tabs, read = look(reg.crm_sheet(s, conf), conf.cols, entries_tabs, results_tabs)
    conf.ranges = [tab_range(t["tab"]) for t in tabs if t["use"] == "entries"]
    conf.result_ranges = [tab_range(t["tab"]) for t in tabs if t["use"] == "results"]
    out = {"client": s.client, "tabs": tabs}
    if not conf.ranges:
        return {**out, "ok": False, "problem": "Ninguna pestaña tiene una columna de fecha y una de teléfono (o id "
                "del contacto).", "note": "Pregunta al usuario qué encabezado es cada uno y vuelve a llamar con columns."}
    rows, info = read_sheets(s.client, [(read.get, conf)], b"look", None)
    out["counts"] = {"entries": len(rows), "with_final_step": sum(1 for r in rows if r["won"]),
                     "last_entry": max((r["date"] for r in rows), default=None) and
                     max(r["date"] for r in rows).isoformat(), **({"results": info["results"]} if "results" in info else {})}
    out["warnings"] = _warnings(tabs, conf, rows)

    others = [c for c in s.crm_sheets if c.sheet_id != sid]
    if same:
        slot = same.slot
    elif replace or not others:
        slot = 1
    else:
        slot = next((n for n in range(2, MAX_SHEETS + 1) if n not in {c.slot for c in others}), None)
        if not slot:
            raise InputError(f"Ya hay {MAX_SHEETS} hojas guardadas.", hint="Usa replace=true para dejar solo esta.")
    pre = prefix(slot)
    path = reg.configs.clients_dir / f"{s.client}.env"
    saved = env_values(path)
    values = {f"{pre}ID": sid, f"{pre}RANGE": _env("; ".join(conf.ranges))}
    if conf.result_ranges or saved.get(f"{pre}RESULT_RANGE"):
        values[f"{pre}RESULT_RANGE"] = _env("; ".join(conf.result_ranges))
    if not same:  # headers written for the sheet that was here do not apply to this one
        keys = [f"{pre}DATE_ORDER"] + [f"{pre}COL_{k.upper()}" for k in (*DEFAULT_SHEET_COLS, *OLD_SHEET_COL_KEYS.values())]
        values.update({k: "" for k in keys if saved.get(k)})
    values.update({f"{pre}COL_{k.upper()}": _env(v) for k, v in custom.items()})
    if replace:
        values.update({f"{prefix(c.slot)}ID": "" for c in others if c.slot != slot})
    kept = [] if replace else others
    out["previous_sheets"] = ("Se queda la hoja anterior para la historia y esta se suma." if len(kept) == 1 else
                              f"Se quedan las {len(kept)} hojas anteriores y esta se suma." if kept else
                              "Esta reemplaza a la anterior." if others else None)
    if not confirm:
        return {**out, "dry_run": True, "file": str(path), "would_set": values,
                "note": "Cuéntale al usuario, en sus palabras, qué pestañas cuentan y qué toma de cada una, y vuelve a "
                        "llamar con confirm=true tras su «sí»."}
    upsert_env(path, values)
    return {**out, "ok": True, "file": str(path), "set": values,
            "next": "Sincroniza con platforms=['crm'] y mira get_crm_funnel."}


def prefix(slot: int) -> str:
    return "CRM_SHEET_" if slot == 1 else f"CRM_SHEET_{slot}_"


def _warnings(tabs: list[dict], conf: SheetConf, rows: list[dict]) -> list[str]:
    out = []
    lost = sum(1 for r in rows if not r["contact_key"])
    if lost:
        out.append(f"{lost} de {len(rows)} filas no tienen teléfono ni id del contacto: cuentan, pero sin saber de qué "
                   "anuncio vienen.")
    used = [t for t in tabs if t["use"]]
    if not conf.result_ranges and not any("won" in t["columns"] for t in used):
        out.append("No veo dónde se anota el resultado final (asistió, compró, se matriculó…): el costo por resultado "
                   "final saldrá vacío hasta que haya una columna o una pestaña con eso.")
    elif rows and not any(r["won"] is not None for r in rows):
        out.append("Nadie ha llenado todavía el resultado final (asistió, compró, se matriculó…).")
    undated = sum(t.get("rows_without_date", 0) for t in used)
    if undated:
        out.append(f"{undated} filas no tienen una fecha que se entienda y no cuentan.")
    return out
