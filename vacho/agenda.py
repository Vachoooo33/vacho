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
step would break the month's plan (or there is no way to check it), or after 3 days with the ad set off. A turn-on that
is more than 12 hours late does not run: the day may have changed, so a person decides. A pause runs however late it
is, and keeps trying until Meta takes it. The turn-on of a holiday only undoes a pause this agenda made: what was already
off stays off. When several changes are due for the same thing, only the last one counts. Nothing is deleted.

The chat, the daily task and a timer may run at once: every item is taken with a lock, read again, marked before asking
Meta and saved after, so none runs twice and a cancelled one never runs."""
from __future__ import annotations

import json
import secrets
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from .dates import ended
from .errors import APIError, GuardrailError, InputError, RateLimitError, VachoError, may_have_landed
from .files import Taken, locked, read_json, write_json

LATE_ON_HOURS = 12
OFF_DAYS = 3
MAX_FAILS = 8  # a pause has no limit
MAX_OPEN = 40
MAX_STEPS = 20
WORDS = {"pending": "pendiente", "done": "hecho", "stopped": "se detuvo", "missed": "no corrió", "cancelled": "cancelado"}


def path(root: Path, client: str) -> Path:
    return Path(root) / "agenda" / f"{client}.json"


def load(root: Path, client: str) -> list[dict]:
    return list(read_json(path(root, client), {}).get("items") or [])


def save(root: Path, client: str, items: list[dict]) -> Path:
    return write_json(path(root, client), {"items": items})


@contextmanager
def _mine(root: Path, client: str):
    """The agenda of one client, for whoever is going to change it."""
    try:
        with locked(path(root, client).with_suffix(".lock"), wait=90):
            yield
    except Taken as exc:
        raise Taken("Otro cambio programado de este cliente está corriendo ahora: intenta en un minuto.",
                    platform="Meta") from exc


def waiting(root: Path) -> list[str]:
    """Clients with something pending, lab profiles included."""
    out = []
    for p in sorted((Path(root) / "agenda").glob("*.json")):
        try:
            if _open(load(root, p.stem)):
                out.append(p.stem)
        except Exception:  # noqa: BLE001 - unreadable or taken right now: run_due says so
            out.append(p.stem)
    return out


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
            f"{'Prender' if i['status'] == 'ACTIVE' else 'Pausar'} «{i['name']}» el {i['at'][:16].replace('T', ' ')}"
            + (" (solo si Vacho lo pausó)" if i.get("after") and i["status"] == "ACTIVE" else ""))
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
        if m["projection"] is None and not dry_run:
            raise GuardrailError("The account's spend could not be read, so this cannot be checked against the month's "
                                 "plan. Try again in a few minutes.", platform="Meta")
        if m["plan"] is None:
            out.setdefault("warnings", []).append("There is no plan saved for this month: nothing will stop the increase "
                                                  "before the target. Say so to the user.")

    def room(items: list[dict]) -> None:
        if any(i["entity_id"] == str(entity_id) and i["kind"] == "ramp" for i in _open(items)):
            raise GuardrailError("There is already a stepped increase running for it: cancel that one first "
                                 "(meta_agenda).", platform="Meta")
        if len(_open(items)) >= MAX_OPEN:
            raise GuardrailError(f"There are already {MAX_OPEN} pending changes for this client.", platform="Meta")
    root = reg.configs.root
    room(load(root, s.client))
    if dry_run:
        return {**out, "message": "Dry run. Applying does the first step now and one more a day with Vacho's daily task."}
    now = now or _now(s)
    item = {"id": secrets.token_hex(3), "kind": "ramp", "entity_type": entity_type, "entity_id": str(entity_id),
            "name": first["name"], "currency": currency, "target": round(float(target), 2), "last": cur,
            "trying": nxt, "try_day": now.date().isoformat(), "reason": reason.strip(), "created": now.isoformat(timespec="seconds"),
            "state": "pending", "off_days": 0,
            "had_plan": bool(m and m["plan"] is not None)}
    with _mine(root, s.client):
        items = load(root, s.client)
        room(items)
        save(root, s.client, items + [item])  # first the note, then the change: a cut never leaves it unwritten
        try:
            done = w.set_daily_budget(entity_type, entity_id, nxt, dry_run=False, confirm=True, reason=reason)
        except Exception as exc:
            try:
                landed = abs(int(w._fetch(entity_type, entity_id).get("daily_budget") or 0) / w._account()[1] - cur) > 1e-9
            except VachoError:
                landed = may_have_landed(exc)
            if not landed:
                save(root, s.client, items)  # Meta said no: as if nothing was asked
                raise
            raise APIError(f"{exc} The increase stays saved (id {item['id']}): with the next daily run Vacho looks at the "
                           "budget and goes on from there. Do not start another one.", platform="Meta") from exc
        item.update(last=nxt, last_day=item.pop("try_day"))
        item.pop("trying")
        if nxt >= target - 1e-9:
            item.update(state="done", note=f"llegó a {currency} {nxt:.2f}")
        save(root, s.client, items + [item])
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
    root, new, warnings = reg.configs.root, [], []
    for eid in ids:
        obj = w._fetch(entity_type, eid)
        if back_at and status == "PAUSED" and obj.get("status") == status:
            warnings.append(f"«{obj.get('name')}» is already {status}: if it still is by then, the change back will not "
                            "run, because it only undoes what this agenda did. Say so to the user.")
        for n, (st, t) in enumerate(moments):
            if st == "ACTIVE" and entity_type == "adset" and ended(obj.get("end_time"), t):
                warnings.append(f"«{obj.get('name')}» will be past its end date by then ({obj.get('end_time')}): turning "
                                "it on will not make it spend. Change the date first with meta_set_schedule.")
            new.append({"id": secrets.token_hex(3), "kind": "status", "entity_type": entity_type, "entity_id": eid,
                        "name": obj.get("name") or eid, "status": st, "at": t.isoformat(timespec="seconds"),
                        "reason": (reason or "").strip(), "created": now.isoformat(timespec="seconds"), "state": "pending",
                        **({"after": new[-1]["id"]} if n else {})})

    def room(items: list[dict]) -> None:
        if len(_open(items)) + len(new) > MAX_OPEN:
            raise GuardrailError(f"At most {MAX_OPEN} pending changes per client.", platform="Meta")
    saved = load(root, s.client)
    room(saved)
    for i in _open(saved):
        if i["kind"] == "status" and i["entity_id"] in ids:
            warnings.append(f"Already saved for the same one: {view(i)['what']} (id {i['id']}). Where two pauses overlap it "
                            "stays off until the last one ends. Check with the user that both are wanted.")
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
    with _mine(root, s.client):
        items = load(root, s.client)
        room(items)
        save(root, s.client, items + new)
    return {**out, "items": [view(i) for i in new], "saved": True, **_daily_task()}


def _daily_task() -> dict:
    return {"runs_with": "Vacho's daily task (vacho schedule install). `vacho agenda` lists what is pending."}


def cancel(reg, client: str | None, item_id: str) -> dict:
    s = reg.settings(client)
    with _mine(reg.configs.root, s.client):
        items = load(reg.configs.root, s.client)
        hit = next((i for i in items if i["id"] == item_id and i["state"] == "pending"), None)
        if not hit:
            raise InputError(f"No pending change '{item_id}' for {s.client}.")
        hit.update(state="cancelled", note="lo cancelaste")
        back = [i for i in _open(items) if i.get("after") == item_id]  # the way back goes with it
        for i in back:
            i.update(state="cancelled", note="cancelaste el cambio que deshacía")
        save(reg.configs.root, s.client, items)
    return {"client": s.client, "cancelled": view(hit), **({"also_cancelled": [view(i) for i in back]} if back else {})}


def listing(reg, client: str | None, recent: int = 10) -> dict:
    s = reg.settings(client)
    items = load(reg.configs.root, s.client)
    past = [i for i in items if i["state"] != "pending"]
    return {"client": s.client, "pending": [view(i) for i in _open(items)], "past": [view(i) for i in past[-recent:]]}


def _ramp_step(w, i: dict, today: str, keep) -> None:
    """One step for the day. Updates the item; `keep` saves it before asking Meta."""
    if i.get("last_day") == today:
        return
    obj = w._fetch(i["entity_type"], i["entity_id"])
    currency, k, _ = w._account()
    cur = int(obj.get("daily_budget") or 0) / k
    if i.get("trying") is not None and abs(cur - i["trying"]) <= 0.5 / k:  # it landed, and the PC was cut before noting it
        i["last"], same_day = cur, i.get("try_day") == today
        i.pop("trying"), i.pop("try_day", None)
        if cur >= i["target"] - 1e-9:
            i.update(state="done", note=f"llegó a {currency} {cur:.2f}")
            return
        if same_day:
            i["last_day"] = today
            return
    if abs(cur - i["last"]) > 0.5 / k:
        i.update(state="stopped", note=f"alguien cambió el presupuesto a {currency} {cur:.2f}: no lo toqué más")
        return
    if obj.get("effective_status") != "ACTIVE" or ended(obj.get("end_time")):
        i.update(last_day=today, off_days=i.get("off_days", 0) + 1)
        if i["off_days"] >= OFF_DAYS:
            i.update(state="stopped", note=f"{OFF_DAYS} días apagado o vencido: paré la subida")
        return
    nxt = _next(w, i["entity_type"], i["entity_id"], i["target"])
    m = w.month(w.client, obj, nxt, currency, old_daily=cur) if w.month else None
    if m and m["over"]:
        i.update(state="stopped", note=f"el paso a {currency} {nxt:.2f} pasaba el plan del mes ({currency} {m['plan']:.2f})")
        return
    if m and m["plan"] is None and i.get("had_plan", True):
        i.update(state="stopped", note="este mes no tiene plan guardado: sin él no sigo subiendo sola")
        return
    if m and m["projection"] is None:
        raise APIError("No pude leer el gasto de la cuenta para comparar con el plan: espero al próximo intento.",
                       platform="Meta")
    i.update(off_days=0, trying=nxt, try_day=today)
    keep()
    w.set_daily_budget(i["entity_type"], i["entity_id"], nxt, dry_run=False, confirm=True, automatic=True,
                       reason=f"{i['reason']} [subida gradual {i['id']}]")
    i.update(last=nxt, last_day=today)
    i.pop("trying"), i.pop("try_day")
    if nxt >= i["target"] - 1e-9:
        i.update(state="done", note=f"llegó a {currency} {nxt:.2f}")


def _due(i: dict, now: datetime) -> bool:
    return i["kind"] == "ramp" or datetime.fromisoformat(i["at"]) <= now


def _still_off(back: dict, items: list[dict]) -> dict | None:
    """Another pause of the same entity that started during the one `back` ends, and is still in force."""
    start = next((x["at"] for x in items if x["id"] == back["after"]), back["at"])
    when = datetime.fromisoformat
    for q in items:
        if q["kind"] != "status" or q["entity_id"] != back["entity_id"] or q["status"] != "PAUSED" or \
                q["id"] == back["after"] or q["state"] not in ("pending", "done") or \
                not when(start) <= when(q["at"]) <= when(back["at"]):
            continue
        ends = [x for x in items if x.get("after") == q["id"] and x["state"] != "cancelled"]
        if all(x["state"] == "pending" and when(x["at"]) > when(back["at"]) for x in ends):
            return q
    return None


def _status_group(w, group: list[dict], items: list[dict], now: datetime, keep) -> None:
    """Every due pause/turn-on of one entity, in order. With the PC off there may be several: what they add up to is
    worked out first, and at most one change is asked of Meta. Updates the items; `keep` saves them before asking."""
    obj = w._fetch(group[0]["entity_type"], group[0]["entity_id"])
    real = obj.get("status")
    if real not in ("ACTIVE", "PAUSED"):
        for i in group:
            i.update(state="stopped", note=f"en Meta está {real}: ya no se puede prender ni pausar")
        return
    todo = []
    for i in group:
        if i.pop("trying", None) and i["status"] == real:  # asked before a cut, and it landed
            i.update(state="done", applied=True, note="hecho")
        elif i.pop("asked", None) and i["status"] == "ACTIVE" and real != "ACTIVE":
            i.update(state="missed", note="quedó a medias y ahora está pausado: préndelo tú si todavía toca")
        else:
            todo.append(i)
        i.pop("asked", None)
    state, last, moved = real, None, set()
    for n, i in enumerate(todo):
        on, late = i["status"] == "ACTIVE", now - datetime.fromisoformat(i["at"])
        undoes = i.get("after") if on else None  # a pause runs whoever turned it on; only a turn-on needs a reason
        hold = _still_off(i, items) if undoes else None
        if i["status"] == state:
            i.update(state="done", note="ya estaba así")
        elif undoes and undoes not in moved and not next((x.get("applied") for x in items if x["id"] == undoes), False):
            i.update(state="done", note="no lo prendí: el cambio que deshacía no lo hizo Vacho")
        elif hold:
            hold["applied"] = True  # its own way back, if it has one, turns it on
            i.update(state="done", note=f"no lo prendí: sigue en pie la pausa del {hold['at'][:16].replace('T', ' ')}")
        elif on and undoes not in moved and late > timedelta(hours=LATE_ON_HOURS) and \
                any(x["status"] == "PAUSED" for x in todo[n + 1:]):
            i.update(state="done", note="la PC estuvo apagada y ya tocaba pausarlo: no hizo falta")
        elif on and undoes not in moved and late > timedelta(hours=LATE_ON_HOURS):
            i.update(state="missed", note=f"tocaba el {i['at'][:16].replace('T', ' ')} y la PC no corrió a tiempo: préndelo "
                                          "tú si todavía toca")
        else:
            i.update(state="done", note="la PC estuvo apagada y ya tocaba otro cambio: no hizo falta")
            state, last = i["status"], i
            moved.add(i["id"])
    if state == real:
        return
    stamp = now.isoformat(timespec="seconds")
    last.update(state="pending", trying=stamp, asked=stamp)
    last.pop("note")
    keep()
    try:
        r = w.set_status(last["entity_type"], last["entity_id"], state, dry_run=False, confirm=True,
                         reason=f"{last['reason']} [programado {last['id']}]")
    except VachoError:
        if w._fetch(last["entity_type"], last["entity_id"]).get("status") != state:
            last.pop("trying"), last.pop("asked")  # Meta really refused it: it can be asked again
            raise
        r = {}  # the answer was lost, the change was not
    last.pop("trying"), last.pop("asked")
    soon = now - datetime.fromisoformat(last["at"]) < timedelta(minutes=30)
    last.update(state="done", applied=True, note=("hecho a su hora" if soon else "hecho, con retraso")
                + (" (ojo: su fecha de fin ya pasó, no va a gastar)" if r.get("ended") else ""))


def run_due(reg, client: str | None, now: datetime | None = None, waits: tuple = (), sleep=time.sleep) -> dict:
    """Everything due for one client, oldest first. `waits`: seconds before asking again for what Meta did not take."""
    s = reg.settings(client)
    root = reg.configs.root
    if not _open(load(root, s.client)):
        return {"client": s.client, "changed": []}
    w, changed, errors = reg.meta_writer(s), {}, {}
    for wait in (0, *waits):
        if wait:
            sleep(wait)
        errors = _pass(w, root, s.client, now or _now(s), changed)
        if not errors:
            break
    return {"client": s.client, "changed": list(changed.values()),
            **({"errors": [{"id": k, "error": v} for k, v in errors.items()]} if errors else {})}


def _units(items: list[dict], now: datetime) -> list[list[str]]:
    """What is due: the pauses and turn-ons of each entity together, oldest first; then the stepped increases."""
    due = [i for i in _open(items) if _due(i, now)]
    timed: dict[str, list[dict]] = {}
    for i in sorted((i for i in due if i["kind"] != "ramp"), key=lambda i: datetime.fromisoformat(i["at"])):
        timed.setdefault(i["entity_id"], []).append(i)
    return [[i["id"] for i in g] for g in timed.values()] + [[i["id"]] for i in due if i["kind"] == "ramp"]


def _pass(w, root: Path, client: str, now: datetime, changed: dict) -> dict[str, str]:
    errors: dict[str, str] = {}
    limited = False
    for n, ids in enumerate(_units(load(root, client), now)):
        if n:
            time.sleep(0.3)  # the lock is free for a moment: whoever waits for it gets its turn
        try:
            limited = _unit(w, root, client, now, ids, changed, errors)
        except Taken as exc:
            errors.update({iid: str(exc) for iid in ids})
        if limited:
            break  # the rest would be refused too; the next try picks them up
    return errors


def _unit(w, root: Path, client: str, now: datetime, ids: list[str], changed: dict, errors: dict) -> bool:
    """→ did Meta say "too many calls"?"""
    limited = False
    with _mine(root, client):
        items = load(root, client)
        group = sorted((i for i in _open(items) if i["id"] in ids), key=lambda i: ids.index(i["id"]))
        if not group:
            return False  # cancelled, or another run did it meanwhile
        before = {i["id"]: json.dumps(i, sort_keys=True) for i in group}

        def keep() -> None:
            save(root, client, items)
        try:
            if group[0]["kind"] == "ramp":
                _ramp_step(w, group[0], now.date().isoformat(), keep)
            else:
                _status_group(w, group, items, now, keep)
            for i in group:
                i.pop("fails", None), i.pop("error", None)
        except GuardrailError as exc:
            for i in _open(group):
                i.update(state="stopped", note=str(exc)[:200])
        except Exception as exc:  # noqa: BLE001 - one item's problem never stops the others
            limited = isinstance(exc, RateLimitError)
            for i in _open(group):
                i.update(fails=i.get("fails", 0) + 1, error=str(exc)[:160])
                errors[i["id"]] = str(exc)[:200]
                if i["fails"] >= MAX_FAILS and i.get("status") != "PAUSED":
                    i.update(state="stopped", note=f"falló {MAX_FAILS} veces: {str(exc)[:160]}")
        touched = [i for i in group if json.dumps(i, sort_keys=True) != before[i["id"]]]
        for i in touched:
            i["touched"] = now.date().isoformat()
            changed[i["id"]] = view(i)
        if touched:
            keep()
    return limited


def news(root: Path, client: str, since: str) -> list[str]:
    """For the daily note: what needs a person (stopped, missed, or a pause Meta does not take yet), touched since
    `since`."""
    try:
        items = load(root, client)
    except VachoError:
        return []
    return [f"Agenda: {view(i)['what']}. " + (f"Todavía no pude, sigo intentando: {i.get('error', '')}." if
                                               i["state"] == "pending" else
                                               f"{WORDS[i['state']].capitalize()}: {i.get('note', '')}.") for i in items
            if (i["state"] in ("stopped", "missed") or (i["state"] == "pending" and i.get("fails")))
            and i.get("touched", "") >= since]
