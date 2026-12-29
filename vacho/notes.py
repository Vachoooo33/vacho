"""Team notes for the client portal: suggest them, save the ones the user approves.

The idea: the person should not have to write notes by hand. `suggest` finds the days where a
paid account's numbers broke (cost per result x2 or /2, daily spend x2 or /2 or stopped, a
campaign that started or stopped with a real share of the spend) and, for each one, looks for
the cause in the accounts' own change history, read-only:

- Google Ads `change_event` (budgets, bidding, campaigns created or paused, ads, assets…).
  Google keeps only the last 30 days of it. Account-level conversion actions are not in it, so
  every sync also keeps a snapshot of them and records when one stops or starts counting.
- Meta `/activities` of the ad account (budgets, optimisation, run status, new ads…).

Each suggestion carries the numbers, the changes found around that day and a draft line in the
notes file format. Nothing is published until the user approves a line and `add` saves it.
Never stored or sent: who made a change (emails, names) — the queries do not ask for it.
"""

from __future__ import annotations

import json
import math
from datetime import date, timedelta
from pathlib import Path

from .errors import InputError, VachoError

MAX_NOTES, NOTE_CHARS = 10, 600
WINDOW = 7          # days compared before and after a day
MIN_AFTER = 4       # days needed after it to call it a break
MIN_RESULTS = 10    # results on each side to compare a cost per result
RATIO = 2.0         # x2 or /2
SHARE = 0.15        # a campaign start/stop counts if it held 15% of the account's spend
MAX_SUGGESTIONS = 10
EVIDENCE_DAYS = (3, 1)   # changes from 3 days before to 1 day after the break
GADS_HISTORY = 29        # change_event only serves the last 30 days
CUR = {"PEN": "S/", "USD": "US$", "EUR": "€", "GBP": "£", "MXN": "MX$", "COP": "COL$", "CLP": "CLP$",
       "ARS": "AR$", "BRL": "R$"}
UNIT = {"messages_leads": "mensaje o formulario", "messages": "conversación", "leads": "lead", "conversions": "conversión", "purchases": "compra",
        "results": "resultado"}
LABEL = {"meta": "Meta Ads", "google_ads": "Google Ads"}
# Meta activity types worth explaining a break; the rest (reviews, billing…) rank after them.
KEY_WORDS = ("budget", "optimization", "bid", "run_status", "status", "create", "target",
             "objective", "schedule", "spend", "conversion", "creative", "delete")


# ----------------------------------------------------------------- notes file

def notes_path(root, client: str) -> Path:
    return Path(root) / "notes" / f"{client}.txt"


def parse_line(line: str) -> tuple[date | None, date | None, str]:
    """'A..B | text', 'A.. |', '..B |', 'A |' or '* |' → (from, to, text). ValueError if bad."""
    when, sep, text = line.strip().partition("|")
    when, text = when.strip(), " ".join(text.split())
    if not sep or not text:
        raise ValueError("use 'FROM..TO | text'")
    try:
        if when == "*":
            a = b = None
        elif ".." in when:
            x, y = (v.strip() for v in when.split("..", 1))
            a = date.fromisoformat(x) if x else None
            b = date.fromisoformat(y) if y else None
        else:
            a = b = date.fromisoformat(when)
    except ValueError:
        raise ValueError("dates must be YYYY-MM-DD") from None
    if a and b and a > b:
        raise ValueError("the range ends before it starts")
    return a, b, text


def read_notes(path: Path) -> tuple[list[tuple[int, date | None, date | None, str]], list[str]]:
    """Every note line of the file (comments and blank lines skipped) and the bad ones."""
    if not path.exists():
        return [], []
    out, bad = [], []
    for n, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not line.strip() or line.strip().startswith("#"):
            continue
        try:
            out.append((n, *parse_line(line)))
        except ValueError as exc:
            bad.append(f"notes line {n}: {exc}")
    return out, bad


def _line(a: date | None, b: date | None, text: str) -> str:
    when = "*" if not a and not b else a.isoformat() if a == b else \
        f"{a.isoformat() if a else ''}..{b.isoformat() if b else ''}"
    return f"{when} | {text}"


def list_notes(reg, client: str | None = None) -> dict:
    s = reg.settings(client)
    path = notes_path(reg.configs.root, s.client)
    notes, bad = read_notes(path)
    return {"client": s.client, "path": str(path), "exists": path.exists(),
            "notes": [{"line": n, "from": a and a.isoformat(), "to": b and b.isoformat(), "text": t}
                      for n, a, b, t in notes], "bad_lines": bad}


def add_notes(reg, client: str | None, lines: list[str]) -> dict:
    """Append approved lines to notes/<client>.txt. All lines are checked first: if one is bad,
    nothing is written. Lines already in the file (same days and text) are skipped."""
    s = reg.settings(client)
    if not lines:
        raise InputError("No lines to add.")
    parsed, errors = [], []
    for i, line in enumerate(lines, 1):
        try:
            a, b, text = parse_line(line)
        except ValueError as exc:
            errors.append(f"line {i}: {exc}")
            continue
        if len(text) > NOTE_CHARS:
            errors.append(f"line {i}: {len(text)} characters, max {NOTE_CHARS}")
            continue
        parsed.append((a, b, text))
    if errors:
        raise InputError("Nothing saved. " + "; ".join(errors),
                         hint="Format: 'YYYY-MM-DD..YYYY-MM-DD | text' (or 'A.. |', '..B |', 'A |', '* |').")
    path = notes_path(reg.configs.root, s.client)
    have = {(a, b, t) for _, a, b, t in read_notes(path)[0]}
    new = [p for p in parsed if p not in have]
    if new:
        path.parent.mkdir(parents=True, exist_ok=True)
        old = path.read_text(encoding="utf-8-sig") if path.exists() else ""
        sep = "" if not old or old.endswith("\n") else "\n"
        path.write_text(old + sep + "".join(_line(*p) + "\n" for p in new), encoding="utf-8")
    total = len(have) + len(new)
    out = {"client": s.client, "path": str(path), "added": [_line(*p) for p in new],
           "already_there": len(parsed) - len(new), "total_notes": total,
           "next": "Publish (publish_report / `vacho publish`) so the portal shows them."}
    if total > MAX_NOTES:
        out["warning"] = (f"The file has {total} notes; the portal gets at most {MAX_NOTES} of those "
                          "that touch the published days (the first ones in the file).")
    return out


# ----------------------------------------------------------------- breaks in the data

def _fmt_day(d: date) -> str:
    return f"{d.day}/{d.month}"


def _money(cur: str, v: float) -> str:
    sym = CUR.get(cur or "", (cur or "") + " ")
    return f"{sym}{v:,.2f}" if v < 100 else f"{sym}{v:,.0f}"


def _result_kind(platform: str, result_type: str | None) -> str:
    from .publish import _result_kind as kind
    return kind(platform, result_type)


def detect_breaks(con, client: str, start: date, last: date) -> list[dict]:
    """Days in [start, last - MIN_AFTER + 1] where a paid account's cost per result or daily
    spend moved x2 or /2 between the 7 days before and the (up to) 7 days from that day on, plus
    campaigns that started or stopped holding SHARE of the account's spend."""
    rows = con.execute(
        "SELECT platform, account_id, date, coalesce(spend, 0), coalesce(results, 0), result_type, currency "
        "FROM v_account_daily WHERE client = ? AND date BETWEEN ? AND ? AND platform != 'ga4'",
        [client, start - timedelta(days=WINDOW), last]).fetchall()
    accs: dict[tuple, dict] = {}
    for plat, acc, d, sp, res, rtype, cur in rows:
        a = accs.setdefault((plat, acc), {"days": {}, "rtype": rtype, "cur": cur})
        a["days"][d] = (float(sp), float(res))
        a["cur"] = a["cur"] or cur
    firsts = dict(((p, a), d) for p, a, d in con.execute(
        "SELECT platform, account_id, min(date) FROM v_account_daily WHERE client = ? GROUP BY ALL",
        [client]).fetchall())
    found: list[dict] = []
    for (plat, acc), a in accs.items():
        days, kind = a["days"], _result_kind(plat, a["rtype"])
        cands = []
        d = max(start, firsts.get((plat, acc), start) + timedelta(days=WINDOW))
        while d <= last - timedelta(days=MIN_AFTER - 1):
            before = [days.get(d - timedelta(days=i), (0.0, 0.0)) for i in range(1, WINDOW + 1)]
            n_after = min(WINDOW, (last - d).days + 1)
            after = [days.get(d + timedelta(days=i), (0.0, 0.0)) for i in range(n_after)]
            sb, rb = sum(x[0] for x in before), sum(x[1] for x in before)
            sa, ra = sum(x[0] for x in after), sum(x[1] for x in after)
            mb, ma = sb / WINDOW, sa / n_after
            base = {"platform": plat, "account_id": acc, "date": d, "currency": a["cur"], "unit": kind}
            if rb >= MIN_RESULTS and ra >= MIN_RESULTS and sb > 0 and sa > 0:
                cb, ca = sb / rb, sa / ra
                r = ca / cb
                if r >= RATIO or r <= 1 / RATIO:
                    cands.append({**base, "kind": "cost", "before": round(cb, 2), "after": round(ca, 2),
                                  "ratio": round(r, 2), "score": abs(math.log(r))})
            if mb > 0 and (ma == 0 or ma / mb >= RATIO or ma / mb <= 1 / RATIO) and max(mb, ma) >= 1:
                r = ma / mb
                cands.append({**base, "kind": "spend", "before": round(mb, 2), "after": round(ma, 2),
                              "ratio": round(r, 2), "score": abs(math.log(r)) if r else 5.0})
            elif mb == 0 and ma >= 1 and days.get(d, (0.0, 0.0))[0] > 0:
                cands.append({**base, "kind": "spend", "before": 0.0, "after": round(ma, 2),
                              "ratio": None, "score": 5.0})
            d += timedelta(days=1)
        # one break per kind and account in any 7 days: the sharpest split
        kept: list[dict] = []
        for c in sorted(cands, key=lambda c: -c["score"]):
            if all(k["kind"] != c["kind"] or abs((k["date"] - c["date"]).days) >= WINDOW for k in kept):
                kept.append(c)
        found += kept
    found += _campaign_breaks(con, client, start, last)
    return found


def _campaign_breaks(con, client: str, start: date, last: date) -> list[dict]:
    from .publish import campaign_types
    rows = con.execute(
        "SELECT platform, account_id, campaign_id, arg_max(campaign_name, date), date, sum(coalesce(spend, 0)) "
        "FROM fact_daily WHERE client = ? AND level = 'campaign' AND platform != 'ga4' AND date <= ? "
        "GROUP BY platform, account_id, campaign_id, date", [client, last]).fetchall()
    camp: dict[tuple, dict] = {}
    acct: dict[tuple, dict] = {}
    for plat, acc, cid, name, d, sp in rows:
        c = camp.setdefault((plat, acc, str(cid)), {"days": {}, "name": name})
        c["days"][d] = float(sp)
        acct.setdefault((plat, acc), {}).setdefault(d, 0.0)
        acct[(plat, acc)][d] += float(sp)
    types = campaign_types(con, client, start - timedelta(days=WINDOW), last)
    firsts = dict(((p, a), d) for p, a, d in con.execute(
        "SELECT platform, account_id, min(date) FROM v_account_daily WHERE client = ? GROUP BY ALL",
        [client]).fetchall())
    out = []
    for (plat, acc, cid), c in camp.items():
        spent = sorted(d for d, v in c["days"].items() if v > 0)
        if not spent:
            continue
        first, final = spent[0], spent[-1]
        base = {"platform": plat, "account_id": acc, "campaign": c["name"],
                "campaign_type": types.get((plat, acc, cid))}
        for kind, d, span in (("campaign_start", first, [first + timedelta(days=i) for i in range(WINDOW)]),
                              ("campaign_stop", final + timedelta(days=1),
                               [final - timedelta(days=i) for i in range(WINDOW)])):
            if not start <= d <= last or (kind == "campaign_stop" and d > last - timedelta(days=2)):
                continue
            if kind == "campaign_start" and d < firsts.get((plat, acc), d) + timedelta(days=WINDOW):
                continue  # it may simply have started before what is stored
            own = sum(c["days"].get(x, 0.0) for x in span)
            total = sum(acct[(plat, acc)].get(x, 0.0) for x in span)
            if total > 0 and own / total >= SHARE:
                out.append({**base, "kind": kind, "date": d, "share": round(own / total, 2),
                            "score": own / total})
    return out


# ----------------------------------------------------------------- change history

def _snapshot_file(reg, client: str) -> Path:
    return reg.configs.data_dir / "notes" / client / "conversion_actions.json"


CONV_QUERY = ("SELECT conversion_action.id, conversion_action.name, conversion_action.status, "
              "conversion_action.primary_for_goal, conversion_action.category FROM conversion_action")


def snapshot_conversions(reg, s, today: date) -> dict:
    """Keep the account's conversion actions and log when one starts or stops counting as primary,
    is enabled, removed or created. Called after each Google Ads sync (read-only, one query)."""
    src = reg.google_ads(s)
    now = {}
    for r in src.records(CONV_QUERY):
        now[str(r.get("conversion_action.id"))] = {
            "name": r.get("conversion_action.name"), "status": str(r.get("conversion_action.status")),
            "primary": bool(r.get("conversion_action.primary_for_goal")),
            "category": str(r.get("conversion_action.category"))}
    path = _snapshot_file(reg, s.client)
    old = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    changes = list((old or {}).get("changes", []))
    new_changes = []
    if old:
        prev, since = old.get("actions", {}), old.get("taken")
        for cid, a in now.items():
            b = prev.get(cid)
            what = []
            if b is None:
                what.append("created")
            else:
                if b["primary"] != a["primary"]:
                    what.append("now primary (counts as conversion)" if a["primary"]
                                else "no longer primary (stops counting as conversion)")
                if b["status"] != a["status"]:
                    what.append(f"status {b['status']} -> {a['status']}")
            if what:
                new_changes.append({"from": since, "to": today.isoformat(), "name": a["name"],
                                    "category": a["category"], "what": "; ".join(what)})
        for cid, b in prev.items():
            if cid not in now:
                new_changes.append({"from": since, "to": today.isoformat(), "name": b["name"],
                                    "category": b["category"], "what": "removed"})
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"taken": today.isoformat(), "actions": now,
                                "changes": (changes + new_changes)[-200:]},
                               ensure_ascii=False, indent=1), encoding="utf-8")
    return {"actions": len(now), "changes": len(new_changes), "first_snapshot": old is None}


def _gads_changes(reg, s, start: date, end: date, today: date, names: dict) -> tuple[list[dict], dict]:
    src = reg.google_ads(s)
    floor = today - timedelta(days=GADS_HISTORY)
    out = []
    a = max(start, floor)
    info = {"status": "ok", "from": a.isoformat()}
    if start < floor:
        info["note"] = f"Google Ads keeps change history only for 30 days: nothing before {floor}."
    if a <= end:
        q = ("SELECT change_event.change_date_time, change_event.change_resource_type, "
             "change_event.resource_change_operation, change_event.changed_fields, change_event.campaign, "
             "change_event.client_type FROM change_event "
             f"WHERE change_event.change_date_time >= '{a.isoformat()} 00:00:00' "
             f"AND change_event.change_date_time <= '{end.isoformat()} 23:59:59' "
             "ORDER BY change_event.change_date_time LIMIT 10000")
        for r in src.records(q):
            when = str(r.get("change_event.change_date_time") or "")[:10]
            try:
                d = date.fromisoformat(when)
            except ValueError:
                continue
            fields = r.get("change_event.changed_fields")
            paths = list(getattr(fields, "paths", None) or (str(fields).split(",") if fields else []))
            camp = str(r.get("change_event.campaign") or "").rsplit("/", 1)[-1]
            out.append({"platform": "google_ads", "from": d.isoformat(), "to": d.isoformat(),
                        "what": f"{r.get('change_event.resource_change_operation')} "
                                f"{r.get('change_event.change_resource_type')}".lower(),
                        "object": names.get(("google_ads", camp)) or (f"campaign {camp}" if camp else None),
                        "fields": [p.strip() for p in paths if p.strip()][:8],
                        "via": str(r.get("change_event.client_type") or "").lower() or None})
    snap = _snapshot_file(reg, s.client)
    if snap.exists():
        for c in json.loads(snap.read_text(encoding="utf-8")).get("changes", []):
            if c["to"] >= start.isoformat() and (c["from"] or c["to"]) <= end.isoformat():
                out.append({"platform": "google_ads", "from": c["from"] or c["to"], "to": c["to"],
                            "what": f"conversion action {c['what']}", "object": c["name"],
                            "fields": [], "via": "snapshot between syncs"})
    return out, info


def _meta_changes(reg, s, start: date, end: date) -> tuple[list[dict], dict]:
    src = reg.meta(s)
    client = getattr(src, "client", None)
    if client is None or not hasattr(client, "get_all"):
        return [], {"status": "skipped", "reason": "no Meta client"}
    rows = client.get_all(f"{src.account}/activities", {
        "fields": "event_type,event_time,object_name,object_type,translated_event_type,extra_data",
        "since": start.isoformat(), "until": (end + timedelta(days=1)).isoformat(), "limit": 500})
    out = []
    for r in rows:
        when = str(r.get("event_time") or "")[:10]
        try:
            d = date.fromisoformat(when)
        except ValueError:
            continue
        extra = r.get("extra_data")
        out.append({"platform": "meta", "from": d.isoformat(), "to": d.isoformat(),
                    "what": r.get("translated_event_type") or r.get("event_type"),
                    "type": r.get("event_type"), "object": r.get("object_name"),
                    "object_type": r.get("object_type"),
                    "detail": (extra if isinstance(extra, str) else json.dumps(extra, ensure_ascii=False))[:240]
                    if extra else None})
    return out, {"status": "ok", "from": start.isoformat()}


def _priority(c: dict) -> int:
    t = f"{c.get('type') or ''} {c.get('what') or ''}".lower()
    return 0 if "conversion action" in t else 1 if any(w in t for w in KEY_WORDS) else 2


# ----------------------------------------------------------------- suggestions

def _draft(b: dict) -> str:
    p, d = LABEL.get(b["platform"], b["platform"]), _fmt_day(b["date"])
    if b["kind"] == "cost":
        unit = UNIT.get(b["unit"], "resultado")
        x = b["ratio"]
        how = f"x{x:.1f}" if x >= 1 else f"{(1 - x) * 100:.0f}% menos"
        return (f"{p}: desde el {d} el costo por {unit} pasó de {_money(b['currency'], b['before'])} "
                f"a {_money(b['currency'], b['after'])} ({how}).")
    if b["kind"] == "spend":
        if not b["after"]:
            return f"{p}: desde el {d} no hay inversión."
        if not b["before"]:
            return f"{p}: desde el {d} se retoma la inversión (~{_money(b['currency'], b['after'])} al día)."
        return (f"{p}: desde el {d} la inversión diaria pasó de ~{_money(b['currency'], b['before'])} "
                f"a ~{_money(b['currency'], b['after'])}.")
    # Never the campaign's name in the draft: names often carry people's names (a doctor, a seller).
    # The name stays in "numbers" for the operator; the client reads the type.
    code = b.get("campaign_type")
    what = f"una campaña de {TYPE_ES.get(code, code.lower().replace('_', ' '))}" if code else "una campaña"
    pct = f"{b['share'] * 100:.0f}%"
    if b["kind"] == "campaign_start":
        return f"{p}: el {d} arrancó {what}, con el {pct} de la inversión de su primera semana."
    return f"{p}: el {d} se detuvo {what}, que llevaba el {pct} de la inversión."


TYPE_ES = {"CONVERSATIONS": "conversaciones (mensajes)", "REPLIES": "conversaciones (mensajes)",
           "THRUPLAY": "video (ThruPlay)", "LEAD_GENERATION": "formularios", "OUTCOME_LEADS": "clientes potenciales",
           "OUTCOME_SALES": "ventas", "OUTCOME_ENGAGEMENT": "interacción", "OUTCOME_AWARENESS": "reconocimiento",
           "OUTCOME_TRAFFIC": "tráfico", "LINK_CLICKS": "tráfico", "REACH": "alcance",
           "OFFSITE_CONVERSIONS": "conversiones en la web", "SEARCH": "búsqueda (Search)",
           "PERFORMANCE_MAX": "Performance Max", "DISPLAY": "display", "VIDEO": "video", "DEMAND_GEN": "Demand Gen"}
RANK = {"campaign_start": 0, "campaign_stop": 0, "cost": 1, "spend": 2}


def _merge(breaks: list[dict]) -> list[dict]:
    """Breaks of one account within 2 days tell one story: keep the most telling one (a campaign
    that started or stopped, then cost, then spend) and add the others to its draft."""
    out: list[dict] = []
    for b in sorted(breaks, key=lambda b: (RANK[b["kind"]], -b["score"])):
        main = next((m for m in out if m["platform"] == b["platform"]
                     and m.get("account_id") == b.get("account_id")
                     and abs((m["date"] - b["date"]).days) <= 2), None)
        if main is None:
            out.append({**b, "also": []})
        elif b["kind"] != main["kind"] or b.get("campaign") != main.get("campaign"):
            main["also"].append(b)
            main["score"] = max(main["score"], b["score"])
    return out


def _covered(d: date, notes) -> bool:
    for _, a, b, _t in notes:
        for edge in (a, b + timedelta(days=1) if b else None):
            if edge and abs((edge - d).days) <= EVIDENCE_DAYS[0]:
                return True
    return False


def suggest(reg, client: str | None = None, days: int = 60, today: date | None = None,
            changes: bool = True) -> dict:
    """Breaks in the last `days` stored days, each with the account changes found around it and
    a draft note line. Read-only: calls the platforms' change history, writes nothing."""
    from .dates import today_in
    if not 14 <= int(days) <= 400:
        raise InputError("days must be between 14 and 400.")
    s = reg.settings(client)
    store = reg.store
    if not store.exists:
        raise InputError("The local store is empty.", hint="Run `vacho sync` first.")
    today = today or today_in(s.timezone)
    with store.connect() as con:
        last = con.execute("SELECT max(date) FROM v_account_daily WHERE client = ? AND platform != 'ga4'",
                           [s.client]).fetchall()[0][0]
        if last is None:
            raise InputError(f"No stored ad data for client '{s.client}'.",
                             hint=f"Run `vacho sync --client {s.client}` first.")
        start = last - timedelta(days=int(days) - 1)
        breaks = detect_breaks(con, s.client, start, last)
        names = {(p, str(c)): n for p, c, n in con.execute(
            "SELECT platform, campaign_id, arg_max(campaign_name, date) FROM fact_daily "
            "WHERE client = ? AND level = 'campaign' GROUP BY ALL", [s.client]).fetchall()}
    notes, _ = read_notes(notes_path(reg.configs.root, s.client))
    fresh = _merge([b for b in breaks if not _covered(b["date"], notes)])
    fresh = sorted(sorted(fresh, key=lambda b: -b["score"])[:MAX_SUGGESTIONS], key=lambda b: b["date"])

    found: list[dict] = []
    sources: dict[str, dict] = {}
    if changes and fresh:
        lo = min(b["date"] for b in fresh) - timedelta(days=EVIDENCE_DAYS[0])
        hi = max(b["date"] for b in fresh) + timedelta(days=EVIDENCE_DAYS[1])
        plats = {b["platform"] for b in fresh}
        for plat, fetch in (("google_ads", lambda: _gads_changes(reg, s, lo, hi, today, names)),
                            ("meta", lambda: _meta_changes(reg, s, lo, hi))):
            if plat not in plats:
                continue
            try:
                got, info = fetch()
                found += got
                sources[plat] = {**info, "changes": len(got)}
            except VachoError as exc:
                sources[plat] = {"status": "error", "error": str(exc)}
            except Exception as exc:  # noqa: BLE001 — a history problem must not hide the breaks
                sources[plat] = {"status": "error", "error": f"{type(exc).__name__}: {exc}"[:300]}

    out = []
    for i, b in enumerate(fresh, 1):
        lo = (b["date"] - timedelta(days=EVIDENCE_DAYS[0])).isoformat()
        hi = (b["date"] + timedelta(days=EVIDENCE_DAYS[1])).isoformat()
        ev = [c for c in found if c["platform"] == b["platform"] and c["from"] <= hi and c["to"] >= lo]
        names = {x.get("campaign") for x in [b, *b["also"]] if x.get("campaign")}
        ev.sort(key=lambda c: (c.get("object") not in names, _priority(c),
                               abs((date.fromisoformat(c["to"]) - b["date"]).days)))
        draft = " ".join([_draft(b)] + [_draft(x).split(": ", 1)[1][0].upper() + _draft(x).split(": ", 1)[1][1:]
                                        for x in b["also"]])
        item = {"id": i, "date": b["date"].isoformat(), "platform": b["platform"], "kind": b["kind"],
                "numbers": {k: b[k] for k in ("before", "after", "ratio", "unit", "currency", "share",
                                              "campaign", "campaign_type") if b.get(k) is not None},
                "also": [{"kind": x["kind"], **{k: x[k] for k in ("before", "after", "ratio", "share", "campaign")
                                                if x.get(k) is not None}} for x in b["also"]],
                "evidence": ev[:6], "evidence_total": len(ev),
                "draft": draft, "line": f"{b['date'].isoformat()}.. | {draft}",
                "needs_reason": not ev}
        if not ev:
            hist = sources.get(b["platform"], {})
            item["why_no_evidence"] = (
                hist.get("note") if hist.get("note") and b["date"] < today - timedelta(days=GADS_HISTORY)
                else hist.get("error") or "No change in the account around that day: it may come from "
                                           "outside the account (offers, team, site, tracking).")
        out.append(item)
    return {"client": s.client, "range": {"start": start.isoformat(), "end": last.isoformat()},
            "suggestions": out, "history": sources, "existing_notes": len(notes),
            "how": "Show each suggestion with its evidence, write the cause in plain words for the "
                   "client (no names of people, no personal data), and save only the lines the user "
                   "approves with add_notes; then publish."}
