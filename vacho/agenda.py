"""Changes that happen later, without a chat open (0.61).

Two kinds of item, both approved by the user when they are saved (confirm + reason):
- ramp: take a daily budget to a target in daily steps of the client's limit (+20%): 55 → 66 → 79.20 → 95.04 → 100.
  The first step is applied when it is saved; the daily task does one more each day.
- status: turn on or pause something at a date and time (a holiday: a pause and the matching turn-on).

They live in <home>/agenda/<client>.json. Who runs them: the daily task (`vacho sync --freeroam`, 07:00 and after
logging on) catches up with whatever is due, and a timed item also gets its own one-time task on this PC, so it runs
at its hour. To STOP an ad set on a date, meta_set_schedule is safer: Meta applies it even with the PC off.

Brakes: every change goes through the Meta writer (this client's account only, changelog, read back) as an automatic
change, which can never pass the daily limit. A ramp stops by itself when someone else touched that budget, when the
step would break the month's plan, or after 3 days with the ad set off. A turn-on that is more than 12 hours late
does not run: the day may have changed, so a person decides. A pause runs however late it is. Nothing is deleted."""
from __future__ import annotations

import json
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .dates import ended
from .errors import GuardrailError, InputError, RateLimitError, VachoError

LATE_ON_HOURS = 12
OFF_DAYS = 3
MAX_OPEN = 40
MAX_STEPS = 20
WORDS = {"pending": "pendiente", "done": "hecho", "stopped": "se detuvo", "missed": "no corrió", "cancelled": "cancelado"}


def path(root: Path, client: str) -> Path:
    return Path(root) / "agenda" / f"{client}.json"


def load(root: Path, client: str) -> list[dict]:
    p = path(root, client)
    if not p.exists():
        return []
    try:
        return list(json.loads(p.read_text(encoding="utf-8")).get("items") or [])
    except (ValueError, AttributeError) as exc:
        raise InputError(f"{p} is not readable: {exc}") from exc


def save(root: Path, client: str, items: list[dict]) -> Path:
    """Written whole and swapped in: a cut never leaves half a file."""
    p = path(root, client)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps({"items": items}, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)
    return p


def steps(now: float, target: float, pct: float, unit: float = 0.01) -> list[float]:
    """Daily budgets from the next step to the target: 55 → 100 at 20% = [66, 79.2, 95.04, 100]."""
    out, cur = [], now
    while cur < target - 1e-9:
        nxt = int(cur * (1 + pct / 100) / unit + 1e-6) * unit  # rounded down: never over the limit
        if nxt <= cur:
            raise InputError("The budget is too small to grow in steps of this limit.", platform="Meta")
        cur = round(min(nxt, target), 2)
        out.append(cur)
        if len(out) > MAX_STEPS:
            raise InputError(f"That is more than {MAX_STEPS} daily steps: set a closer target.", platform="Meta")
    return out


def _now(s) -> datetime:
    return datetime.now(ZoneInfo(s.timezone))


def _open(items: list[dict]) -> list[dict]:
    return [i for i in items if i["state"] == "pending"]


def view(i: dict) -> dict:
    """One item in plain words, for the chat, the terminal and the daily note."""
    what = (f"Subir «{i['name']}» hasta {i['currency']} {i['target']:.2f} al día (va en {i['last']:.2f})"
            if i["kind"] == "ramp" else
            f"{'Prender' if i['status'] == 'ACTIVE' else 'Pausar'} «{i['name']}» el {i['at'][:16].replace('T', ' ')}")
    return {"id": i["id"], "what": what, "state": WORDS[i["state"]], "entity_id": i["entity_id"],
            **({"why": i["note"]} if i.get("note") else {}), **({"timer": i["timer"]} if i.get("timer") else {})}


def ramp(reg, client: str | None, entity_type: str, entity_id: str, target: float, *, dry_run: bool = True,
         confirm: bool = False, reason: str = "", now: datetime | None = None) -> dict:
    """Take a daily budget to `target` in daily steps."""
    from .month_guard import words
    from .writes.meta_write import OFFSET_1
    s = reg.settings(client)
    w = reg.meta_writer(s)
    w._gate(dry_run, confirm, reason)
    if not target or target <= 0:
        raise InputError("target must be more than 0.", platform="Meta")
    first = w.set_daily_budget(entity_type, entity_id, _next(w, entity_type, entity_id, target), dry_run=True)
    cur, currency = first["before"], first["currency"]
    unit = 1.0 if currency.upper() in OFFSET_1 else 0.01
    top = first["max_today_without_override"]
    nxt = min(first["after"], target)
    plan = [nxt] + steps(nxt, target, w.max_pct, unit)
    obj = w._fetch(entity_type, entity_id)
    m = w.month(w.client, obj, nxt, currency, old_daily=cur, steps=plan) if w.month else None
    out = {"client": s.client, "entity_type": entity_type, "entity_id": str(entity_id), "name": first["name"],
           "currency": currency, "before": cur, "target": round(float(target), 2), "limit_today": top, "dry_run": dry_run,
           "steps": [{"day": n, "daily_budget": b} for n, b in enumerate(plan, 1)]}
    if first.get("warnings"):
        out["warnings"] = first["warnings"]
    if m:
        out["month"], out["month_in_words"] = m, words(m, currency)
        if m["over"]:
            raise GuardrailError(f"That target goes over the month's plan. {words(m, currency)} Lower the target or "
                                 "change the plan first if the client approved more.", platform="Meta")
    items = load(reg.configs.root, s.client)
    if any(i["entity_id"] == str(entity_id) and i["kind"] == "ramp" for i in _open(items)):
        raise GuardrailError("There is already a stepped increase running for it: cancel that one first "
                             "(meta_agenda).", platform="Meta")
    if len(_open(items)) >= MAX_OPEN:
        raise GuardrailError(f"There are already {MAX_OPEN} pending changes for this client.", platform="Meta")
    if dry_run:
        return {**out, "message": "Dry run. Applying does the first step now and one more a day with Vacho's daily task."}
    done = w.set_daily_budget(entity_type, entity_id, nxt, dry_run=False, confirm=True, reason=reason)
    now = now or _now(s)
    item = {"id": secrets.token_hex(3), "kind": "ramp", "entity_type": entity_type, "entity_id": str(entity_id),
            "name": first["name"], "currency": currency, "target": round(float(target), 2), "last": nxt,
            "last_day": now.date().isoformat(), "reason": reason.strip(), "created": now.isoformat(timespec="seconds"),
            "state": "done" if nxt >= target - 1e-9 else "pending", "off_days": 0}
    save(reg.configs.root, s.client, items + [item])
    return {**out, "first_step": {k: done.get(k) for k in ("executed", "verified_after")}, "item": view(item),
            **_daily_task()}


def _next(w, entity_type: str, entity_id: str, target: float) -> float:
    """Today's step: what the limit allows now, never over the target."""
    obj = w._fetch(entity_type, entity_id)
    if not obj.get("daily_budget"):
        return target  # set_daily_budget explains where the budget lives
    currency, k, _ = w._account()
    cur = int(obj["daily_budget"]) / k
    if target <= cur + 1e-9:
        raise InputError(f"It already has {currency} {cur:.2f} a day. To lower it, change the budget directly: cuts "
                         "apply at once.", platform="Meta")
    sod = w.log.start_of_day_value(w.client_name, obj["id"], "daily_budget")
    base = float(sod) if sod else cur
    top = int(base * (1 + w.max_pct / 100) * k + 1e-6) / k
    if top <= cur + 1e-9:
        raise GuardrailError(f"Today's limit is already used ({currency} {top:.2f}): start the stepped increase "
                             "tomorrow.", platform="Meta")
    return min(top, target)


def at_time(reg, client: str | None, entity_type: str, entity_ids: list[str], status: str, at: str, *,
            back_at: str | None = None, dry_run: bool = True, confirm: bool = False, reason: str = "",
            now: datetime | None = None, timers: bool = True) -> dict:
    """Turn on or pause at a date and time of the ad account. back_at: the opposite change later (a holiday)."""
    from .writes.meta_write import ALLOWED_STATUS, when
    s = reg.settings(client)
    w = reg.meta_writer(s)
    w._gate(dry_run, confirm, reason)
    status = (status or "").strip().upper()
    if status not in ALLOWED_STATUS:
        raise GuardrailError("status must be ACTIVE or PAUSED.", platform="Meta")
    ids = list(dict.fromkeys(str(i) for i in entity_ids or []))
    if not ids or len(ids) > 20:
        raise InputError("Give 1 to 20 ids.", platform="Meta")
    tz = w._account()[2] or ZoneInfo(s.timezone)
    now = (now or datetime.now(tz)).astimezone(tz)
    moments = [(status, when(at, tz, False))]
    if back_at:
        moments.append(("ACTIVE" if status == "PAUSED" else "PAUSED", when(back_at, tz, False)))
    for i, (_, t) in enumerate(moments):
        if t <= now or (i and t <= moments[0][1]):
            raise InputError("Dates must be in the future, and back_at after at.", platform="Meta")
    items, new, warnings = load(reg.configs.root, s.client), [], []
    for eid in ids:
        obj = w._fetch(entity_type, eid)
        for st, t in moments:
            if st == "ACTIVE" and entity_type == "adset" and ended(obj.get("end_time"), t):
                warnings.append(f"«{obj.get('name')}» will be past its end date by then ({obj.get('end_time')}): turning "
                                "it on will not make it spend. Change the date first with meta_set_schedule.")
            new.append({"id": secrets.token_hex(3), "kind": "status", "entity_type": entity_type, "entity_id": eid,
                        "name": obj.get("name") or eid, "status": st, "at": t.isoformat(timespec="seconds"),
                        "reason": (reason or "").strip(), "created": now.isoformat(timespec="seconds"), "state": "pending"})
    if len(_open(items)) + len(new) > MAX_OPEN:
        raise GuardrailError(f"At most {MAX_OPEN} pending changes per client.", platform="Meta")
    out = {"client": s.client, "timezone": str(tz), "items": [view(i) for i in new], "dry_run": dry_run,
           "note": "It runs from this PC: it has to be on around that time (a pause catches up later; a turn-on more "
                   f"than {LATE_ON_HOURS} h late waits for a person). For a plain stop date, meta_set_schedule is safer: "
                   "Meta applies it by itself."}
    if warnings:
        out["warnings"] = warnings
    if dry_run:
        return {**out, "message": "Dry run. To save it: dry_run=False, confirm=True, reason=..."}
    if timers:
        from . import schedule
        made = {}
        for i in new:
            if i["at"] not in made:  # one timer per moment, whatever the number of ad sets
                made[i["at"]] = schedule.install_once(Path(reg.configs.root).resolve(), datetime.fromisoformat(i["at"]),
                                                      i["id"])
            i["timer"] = "a su hora" if made[i["at"]].get("ok") else "con la tarea diaria (no pude poner el reloj)"
    save(reg.configs.root, s.client, items + new)
    return {**out, "items": [view(i) for i in new], "saved": True, **_daily_task()}


def _daily_task() -> dict:
    return {"runs_with": "Vacho's daily task (vacho schedule install). `vacho agenda` lists what is pending."}


def cancel(reg, client: str | None, item_id: str) -> dict:
    s = reg.settings(client)
    items = load(reg.configs.root, s.client)
    hit = next((i for i in items if i["id"] == item_id and i["state"] == "pending"), None)
    if not hit:
        raise InputError(f"No pending change '{item_id}' for {s.client}.")
    hit.update(state="cancelled", note="lo cancelaste")
    save(reg.configs.root, s.client, items)
    return {"client": s.client, "cancelled": view(hit)}


def listing(reg, client: str | None, recent: int = 10) -> dict:
    s = reg.settings(client)
    items = load(reg.configs.root, s.client)
    past = [i for i in items if i["state"] != "pending"]
    return {"client": s.client, "pending": [view(i) for i in _open(items)], "past": [view(i) for i in past[-recent:]]}


def _ramp_step(w, i: dict, today: str) -> None:
    """One step for the day. Updates the item."""
    if i.get("last_day") == today:
        return
    obj = w._fetch(i["entity_type"], i["entity_id"])
    currency, k, _ = w._account()
    cur = int(obj.get("daily_budget") or 0) / k
    if abs(cur - i["last"]) > 0.5 / k:
        i.update(state="stopped", note=f"alguien cambió el presupuesto a {currency} {cur:.2f}: no lo toqué más")
        return
    i["last_day"] = today
    if obj.get("effective_status") != "ACTIVE" or ended(obj.get("end_time")):
        i["off_days"] = i.get("off_days", 0) + 1
        if i["off_days"] >= OFF_DAYS:
            i.update(state="stopped", note=f"{OFF_DAYS} días apagado o vencido: paré la subida")
        return
    i["off_days"] = 0
    nxt = _next(w, i["entity_type"], i["entity_id"], i["target"])
    m = w.month(w.client, obj, nxt, currency, old_daily=cur) if w.month else None
    if m and m["over"]:
        i.update(state="stopped", note=f"el paso a {currency} {nxt:.2f} pasaba el plan del mes ({currency} {m['plan']:.2f})")
        return
    w.set_daily_budget(i["entity_type"], i["entity_id"], nxt, dry_run=False, confirm=True, automatic=True,
                       reason=f"{i['reason']} [subida gradual {i['id']}]")
    i["last"] = nxt
    if nxt >= i["target"] - 1e-9:
        i.update(state="done", note=f"llegó a {currency} {nxt:.2f}")


def _status_step(w, i: dict, now: datetime) -> None:
    at = datetime.fromisoformat(i["at"])
    if now < at:
        return
    late = now - at
    if i["status"] == "ACTIVE" and late > timedelta(hours=LATE_ON_HOURS):
        i.update(state="missed", note=f"tocaba el {i['at'][:16].replace('T', ' ')} y la PC no corrió a tiempo: préndelo tú "
                                      "si todavía toca")
        return
    r = w.set_status(i["entity_type"], i["entity_id"], i["status"], dry_run=False, confirm=True,
                     reason=f"{i['reason']} [programado {i['id']}]")
    note = "ya estaba así" if r.get("no_op") else "hecho a su hora" if late < timedelta(minutes=30) else \
        "hecho, con retraso"
    i.update(state="done", note=note + (" (ojo: su fecha de fin ya pasó, no va a gastar)" if r.get("ended") else ""))


def run_due(reg, client: str | None, now: datetime | None = None) -> dict:
    """Everything due for one client. Each item is saved as soon as it is done, so a cut never repeats it."""
    s = reg.settings(client)
    items = load(reg.configs.root, s.client)
    todo = _open(items)
    if not todo:
        return {"client": s.client, "changed": []}
    now = now or _now(s)
    w, changed, errors = reg.meta_writer(s), [], []
    for i in todo:
        before = json.dumps(i, sort_keys=True)
        try:
            _ramp_step(w, i, now.date().isoformat()) if i["kind"] == "ramp" else _status_step(w, i, now)
        except RateLimitError as exc:
            errors.append({"id": i["id"], "error": str(exc)[:200]})
            break  # the rest would be refused too; the next run picks them up
        except GuardrailError as exc:
            i.update(state="stopped", note=str(exc)[:200])
        except VachoError as exc:
            i["fails"] = i.get("fails", 0) + 1
            errors.append({"id": i["id"], "error": str(exc)[:200]})
            if i["fails"] >= 3:
                i.update(state="stopped", note=f"falló 3 veces: {str(exc)[:160]}")
            elif i["kind"] == "ramp":
                i["last_day"] = None  # the same day's next run may try again
        if json.dumps(i, sort_keys=True) != before:
            i["touched"] = now.date().isoformat()
            save(reg.configs.root, s.client, items)
            changed.append(view(i))
    return {"client": s.client, "changed": changed, **({"errors": errors} if errors else {})}


def news(root: Path, client: str, since: str) -> list[str]:
    """For the daily note: what needs a person (stopped, missed) among the items touched since `since`."""
    try:
        items = load(root, client)
    except VachoError:
        return []
    return [f"Agenda: {view(i)['what']}. {WORDS[i['state']].capitalize()}: {i.get('note', '')}." for i in items
            if i["state"] in ("stopped", "missed") and i.get("touched", "") >= since]
