"""Response times per agent in Respond.io (read-only): `vacho atencion`.

Question it answers: after the AI hands a patient to a person, and later each time the patient
writes, how long until a person answers, and who answered? Per agent, per shift and per weekday,
for the contacts created in a date range.

Privacy (health data): message text is read in memory only to spot the AI's hand-off phrase and is
never stored or printed. The report has contact ids (so the clinic can open them in Respond.io),
times, and agent names from Respond.io; no patient names, phones or message text.

Definitions
- Hand-off wait: from the AI message that hands over (`CRM_HANDOFF_TEXT`, default "en breve le
  brindamos") to the first message sent by a person. Counted for the person who answered.
- Reply wait: once a person has answered, each time the patient writes again (the first message of
  a run), until the next message from a person. If the AI or a workflow answers first, that wait
  is not counted (the patient was attended).
- Unanswered: a wait with no answer from a person, older than 24 h when the report runs. Counted
  for the agent the contact is assigned to now.
- Messages sent from the WhatsApp app or Messenger itself (source "echo") count as a person
  ("Fuera de Respond.io"), since someone answered.
- Shifts (local time): madrugada 00–07, mañana 07–13, tarde 13–19, noche 19–24.
"""

from __future__ import annotations

import statistics
import unicodedata
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

DEFAULT_HANDOFF = "en breve le brindamos"
SHIFTS = (("madrugada", 0, 7), ("mañana", 7, 13), ("tarde", 13, 19), ("noche", 19, 24))
DAYS = ("lun", "mar", "mié", "jue", "vie", "sáb", "dom")
OUTSIDE = "Fuera de Respond.io"
UNASSIGNED = "Sin asignar"
STALE_H = 24
TOP = 15


def _plain(s: str) -> str:
    s = unicodedata.normalize("NFKD", str(s or "").lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def msg_time(m: dict) -> float | None:
    """Seconds since epoch. Outgoing messages carry status timestamps (ms); every message id is a
    microsecond timestamp in Respond.io, which is the fallback (and the only clock for incoming)."""
    st = [s.get("timestamp") for s in (m.get("status") or []) if s.get("value") == "pending" and s.get("timestamp")]
    if st:
        return float(st[0]) / 1000
    mid = m.get("messageId")
    try:
        mid = float(mid)
    except (TypeError, ValueError):
        return None
    if mid > 1e15:
        return mid / 1e6
    if mid > 1e11:
        return mid / 1e3
    return None


def kind(m: dict) -> str:
    """contact | human | ai | bot (workflow, broadcast, anything automatic)."""
    snd = m.get("sender") or {}
    src = snd.get("source")
    if m.get("traffic") == "incoming" or src == "contact":
        return "contact"
    if src in ("user", "echo"):
        return "human"
    if src == "ai_agent":
        return "ai"
    return "bot"


def waits(messages: list[dict], handoff: str = DEFAULT_HANDOFF) -> list[dict]:
    """Waits in one conversation: [{type, start, end|None, user|None}]. Text is only matched, not kept."""
    key = _plain(handoff)
    msgs = sorted(((msg_time(m), m) for m in messages), key=lambda x: x[0] or 0)
    out, open_w, human_seen = [], None, False
    for t, m in msgs:
        if t is None:
            continue
        k = kind(m)
        if k == "human":
            if open_w:
                snd = m.get("sender") or {}
                open_w.update(end=t, user=snd.get("userId") if snd.get("source") == "user" else OUTSIDE)
                out.append(open_w)
                open_w = None
            human_seen = True
        elif k == "ai":
            text = _plain(((m.get("message") or {}).get("text")) or "")
            if not human_seen and key and key in text:
                if open_w is None or open_w["type"] != "handoff":
                    open_w = {"type": "handoff", "start": t, "end": None, "user": None}
            elif open_w and open_w["type"] == "reply":
                open_w = None  # the AI answered the patient: not a person's wait
        elif k == "contact":
            if human_seen and open_w is None:
                open_w = {"type": "reply", "start": t, "end": None, "user": None}
        elif open_w and open_w["type"] == "reply":  # a workflow answered
            open_w = None
    if open_w:
        out.append(open_w)
    return out


def shift_of(dt: datetime) -> str:
    return next(n for n, a, b in SHIFTS if a <= dt.hour < b)


def _stats(mins: list[float]) -> dict:
    if not mins:
        return {"n": 0}
    m = sorted(mins)
    q = lambda p: m[min(len(m) - 1, int(round(p * (len(m) - 1))))]
    return {"n": len(m), "mediana_min": round(statistics.median(m), 1), "p75_min": round(q(0.75), 1),
            "p90_min": round(q(0.9), 1), "hasta_15min_pct": round(100 * sum(x <= 15 for x in m) / len(m)),
            "mas_1h_pct": round(100 * sum(x > 60 for x in m) / len(m)),
            "mas_3h_pct": round(100 * sum(x > 180 for x in m) / len(m))}


def analyze(contacts: list[dict], fetch, users: dict, tz: str = "America/Lima", start: date | None = None,
            end: date | None = None, handoff: str = DEFAULT_HANDOFF, now: float | None = None,
            progress=None) -> dict:
    """`fetch(contact_id)` returns the contact's messages. Only contacts created in [start, end]."""
    z = ZoneInfo(tz)
    now = now if now is not None else datetime.now(timezone.utc).timestamp()
    name = lambda u: u if isinstance(u, str) else users.get(int(u), f"Usuario {u}") if u is not None else UNASSIGNED
    rows, unanswered, scanned = [], [], 0
    for c in contacts:
        cd = c.get("created_at")
        if cd is None:
            continue
        cday = datetime.fromtimestamp(float(cd) / (1000 if float(cd) > 1e11 else 1), timezone.utc).astimezone(z).date()
        if (start and cday < start) or (end and cday > end):
            continue
        scanned += 1
        if progress and scanned % 50 == 0:
            progress(f"Respond.io: {scanned:,} conversaciones leídas…")
        assignee = ((c.get("assignee") or {}).get("id"))
        for w in waits(fetch(c["id"]), handoff):
            st = datetime.fromtimestamp(w["start"], timezone.utc).astimezone(z)
            base = {"contact": c["id"], "type": w["type"], "start": st, "shift": shift_of(st), "weekday": DAYS[st.weekday()]}
            if w["end"] is None:
                if now - w["start"] > STALE_H * 3600:
                    unanswered.append({**base, "agent": name(assignee)})
                continue
            rows.append({**base, "agent": name(w["user"]), "min": (w["end"] - w["start"]) / 60})

    def group(keyf, data):
        g = {}
        for r in data:
            g.setdefault(keyf(r), []).append(r["min"])
        return {k: _stats(v) for k, v in sorted(g.items())}

    agents = sorted({r["agent"] for r in rows} | {u["agent"] for u in unanswered})
    per_agent = {}
    for a in agents:
        mine = [r for r in rows if r["agent"] == a]
        per_agent[a] = {
            "derivacion": _stats([r["min"] for r in mine if r["type"] == "handoff"]),
            "respuesta": _stats([r["min"] for r in mine if r["type"] == "reply"]),
            "por_turno": group(lambda r: r["shift"], mine),
            "sin_respuesta": sum(u["agent"] == a for u in unanswered),
        }
    top = sorted(rows, key=lambda r: -r["min"])[:TOP]
    return {
        "range": {"from": str(start) if start else None, "to": str(end) if end else None},
        "contacts": scanned,
        "waits": len(rows),
        "todos": {"derivacion": _stats([r["min"] for r in rows if r["type"] == "handoff"]),
                  "respuesta": _stats([r["min"] for r in rows if r["type"] == "reply"])},
        "por_turno": group(lambda r: r["shift"], rows),
        "por_dia": {d: v for d in DAYS if (v := group(lambda r: r["weekday"], rows).get(d))},
        "por_agente": per_agent,
        "turno_por_agente": {s: {a: sum(r["shift"] == s and r["agent"] == a for r in rows) for a in agents}
                             for s, _, _ in SHIFTS},
        "sin_respuesta": len(unanswered),
        "mas_largas": [{"contacto": r["contact"], "tipo": r["type"], "inicio": r["start"].strftime("%a %d/%m %H:%M"),
                        "horas": round(r["min"] / 60, 1), "respondio": r["agent"]} for r in top],
    }


def _fmt(st: dict) -> list[str]:
    if not st.get("n"):
        return ["0", "—", "—", "—", "—"]
    return [str(st["n"]), f'{st["mediana_min"]:g} min', f'{st["hasta_15min_pct"]}%', f'{st["mas_1h_pct"]}%',
            f'{st["mas_3h_pct"]}%']


def markdown(rep: dict, client: str) -> str:
    h = "| {} | N | Mediana | ≤ 15 min | > 1 h | > 3 h |\n|---|---|---|---|---|---|"
    L = [f"# Tiempos de respuesta por agente · {client}",
         f"Contactos creados del {rep['range']['from']} al {rep['range']['to']} · {rep['contacts']:,} conversaciones · "
         f"{rep['waits']:,} esperas medidas · {rep['sin_respuesta']} sin respuesta de una persona (más de 24 h).",
         "", "Solo tiempos e IDs de contacto: sin nombres, teléfonos ni texto de mensajes.", "",
         "## Por agente: derivación (la IA pasa el caso → primer mensaje de una persona)", h.format("Agente")]
    for a, v in rep["por_agente"].items():
        L.append("| " + " | ".join([a] + _fmt(v["derivacion"])) + " |")
    L += ["", "## Por agente: respuesta (el paciente vuelve a escribir → una persona responde)", h.format("Agente")]
    for a, v in rep["por_agente"].items():
        L.append("| " + " | ".join([a] + _fmt(v["respuesta"])) + " |")
    L += ["", "## Por turno (derivación + respuesta)", h.format("Turno")]
    for s, v in rep["por_turno"].items():
        L.append("| " + " | ".join([s] + _fmt(v)) + " |")
    agents = list(rep["por_agente"])
    L += ["", "## Quién responde en cada turno (esperas atendidas)",
          "| Turno | " + " | ".join(agents) + " |", "|---|" + "---|" * len(agents)]
    for s, v in rep["turno_por_agente"].items():
        L.append(f"| {s} | " + " | ".join(str(v[a]) for a in agents) + " |")
    L += ["", "## Por agente y turno: mediana (N)", "| Agente | " + " | ".join(n for n, _, _ in SHIFTS) + " |",
          "|---|" + "---|" * len(SHIFTS)]
    for a, v in rep["por_agente"].items():
        cells = [(f'{t["mediana_min"]:g} min ({t["n"]})' if (t := v["por_turno"].get(n)) else "—") for n, _, _ in SHIFTS]
        L.append(f"| {a} | " + " | ".join(cells) + " |")
    L += ["", "## Por día de la semana", h.format("Día")]
    for d, v in rep["por_dia"].items():
        L.append("| " + " | ".join([d] + _fmt(v)) + " |")
    L += ["", "## Sin respuesta de una persona (más de 24 h), por agente asignado hoy",
          "| Agente | Esperas |", "|---|---|"]
    for a, v in rep["por_agente"].items():
        if v["sin_respuesta"]:
            L.append(f"| {a} | {v['sin_respuesta']} |")
    L += ["", f"## Las {len(rep['mas_largas'])} esperas más largas (para revisar en Respond.io por ID de contacto)",
          "| Contacto | Tipo | Inicio | Horas | Respondió |", "|---|---|---|---|---|"]
    for r in rep["mas_largas"]:
        L.append(f"| {r['contacto']} | {r['tipo']} | {r['inicio']} | {r['horas']} | {r['respondio']} |")
    L += ["", "## Cómo se mide",
          "- **Derivación:** desde el mensaje de la IA que pasa el caso (frase de `CRM_HANDOFF_TEXT`) hasta el primer mensaje de una persona.",
          "- **Respuesta:** cuando el paciente vuelve a escribir después de que una persona ya respondió, hasta la siguiente respuesta de una persona. Si antes contesta la IA o un flujo, esa espera no se cuenta.",
          "- Tiempo de reloj, sin descontar horas fuera de turno. Turnos: madrugada 00–07, mañana 07–13, tarde 13–19, noche 19–24.",
          "- Se cuenta para quien respondió. Las esperas sin respuesta van al agente asignado hoy.",
          "- Solo contactos creados en el rango. No incluye llamadas.", ""]
    return "\n".join(L)


def run(reg, client: str | None, start: date, end: date, out_dir: Path | None = None) -> dict:
    from .pong import progress
    s = reg.settings(client)
    auth = s.require_sensitive_data()  # before any conversation is read
    progress(auth["reminder"])
    src = reg.respondio(s)
    users = src.users()
    progress("Respond.io: leyendo contactos…")
    contacts = src.contacts(stop_before=start - timedelta(days=1))
    rep = analyze(contacts, src.messages, users, s.timezone, start, end, s.crm_handoff_text or DEFAULT_HANDOFF,
                  progress=progress)
    folder = (out_dir or reg.configs.root / "reports" / "atencion")
    folder.mkdir(parents=True, exist_ok=True)
    name = s.client or "cliente"
    path = folder / f"atencion_{name}_{start}_{end}.md"
    path.write_text(f"> {auth['reminder']}\n\n" + markdown(rep, name), encoding="utf-8")
    return {**rep, "report": str(path), "autorizacion": auth}


# ---- weekly dashboard (portal) ---------------------------------------------------------------
# Team-level only, per week (Monday to Sunday) of contact creation. Nothing per agent or per
# contact is stored or published: only counts, a median and percentages.
WEEKLY_BACKFILL = 4      # weeks computed the first time
WEEKLY_MAX = 8           # weeks the portal shows
SILENCE_H = 24           # the patient did not answer an outgoing message for this long
FOLLOW_H = 12            # an outgoing message this long after the silence started is a follow-up
RECONTACT_H = 2          # we wrote again this long after our last message, with no reply between
FINAL_DAYS = 8           # a week is final this many days after its Sunday (silences had time)
REFRESH_DAYS = 3         # a provisional week is recomputed at most this often
METRICS_FROM = date(2026, 12, 13)  # 0.33.1 changed silences: weeks computed before are recomputed once
WORKERS = 4              # conversations fetched at once (the client retries on 429)


def _week_start(d: date) -> date:
    return d - timedelta(days=d.weekday())


def week_metrics(convs: list[list[dict]], handoff: str = DEFAULT_HANDOFF, now: float | None = None,
                 booked: list[bool] | None = None) -> dict:
    """Aggregates for one week's conversations. Text is only matched for the hand-off phrase.
    Silences count contacts, not pauses: a contact that went SILENCE_H hours without answering us
    and never booked (`booked[i]`, from the appointments sheet). Followed = we wrote again FOLLOW_H
    hours or more after one of its silences started.
    Re-contacted = we wrote again RECONTACT_H hours or more after our last message, with no patient
    message between (a "¿sigues ahí?", by a person or the bot); reactivated = the patient wrote back
    after one of those. Both count contacts once, booked or not."""
    now = now if now is not None else datetime.now(timezone.utc).timestamp()
    greeted = replied = silences = followed = unanswered = recontacted = reactivated = 0
    handoffs = []
    for ci, messages in enumerate(convs):
        msgs = sorted(((t, kind(m)) for m in messages if (t := msg_time(m)) is not None), key=lambda x: x[0])
        first_out = next((t for t, k in msgs if k in ("ai", "bot")), None)
        if first_out is not None:
            greeted += 1
            replied += any(k == "contact" and t > first_out for t, k in msgs)
        for w in waits(messages, handoff):
            if w["end"] is None:
                unanswered += now - w["start"] > STALE_H * 3600
            elif w["type"] == "handoff":
                handoffs.append((w["end"] - w["start"]) / 60)
        # re-contact: an outgoing message RECONTACT_H+ hours after the previous one, nothing from the patient between
        rc = [i for i in range(1, len(msgs)) if msgs[i][1] != "contact" and msgs[i - 1][1] != "contact"
              and msgs[i][0] - msgs[i - 1][0] >= RECONTACT_H * 3600]
        if rc:
            recontacted += 1
            reactivated += any(k == "contact" for _, k in msgs[rc[0] + 1:])
        # silence: after an outgoing message, no patient message for SILENCE_H hours (once per contact)
        if booked is not None and ci < len(booked) and booked[ci]:
            continue
        went_silent = was_followed = False
        i = 0
        while i < len(msgs):
            t, k = msgs[i]
            if k == "contact":
                i += 1
                continue
            nxt = next((j for j in range(i + 1, len(msgs)) if msgs[j][1] == "contact"), None)
            until = msgs[nxt][0] if nxt is not None else now
            if until - t >= SILENCE_H * 3600:
                went_silent = True
                was_followed = was_followed or any(
                    t + FOLLOW_H * 3600 <= tt < until and kk != "contact" for tt, kk in msgs[i + 1:])
            i = nxt if nxt is not None else len(msgs)
        silences += went_silent
        followed += was_followed
    st = _stats(handoffs)
    pct = lambda a, b: round(100 * a / b) if b else None
    return {"contacts": len(convs), "first_reply_pct": pct(replied, greeted), "handoffs": st["n"],
            "handoff_median": st.get("mediana_min"), "handoff_over1h_pct": st.get("mas_1h_pct"),
            "silences": silences, "followed_pct": pct(followed, silences), "unanswered": unanswered,
            "recontacted": recontacted, "reactivated_pct": pct(reactivated, recontacted)}


def weeks_due(stored: dict, today: date, backfill: int = WEEKLY_BACKFILL,
              metrics_from: date = METRICS_FROM) -> list[date]:
    """Week ends (Sundays) to compute: the last `backfill` complete weeks that are missing, still
    provisional and not refreshed in REFRESH_DAYS, or provisional but now old enough to be final.
    `stored` maps week end -> {"final": bool, "computed": date}."""
    last = today - timedelta(days=today.weekday() + 1)  # last Sunday before today
    out = []
    for i in range(backfill):
        end = last - timedelta(days=7 * i)
        row = stored.get(end)
        final_now = today >= end + timedelta(days=FINAL_DAYS)
        if row is not None and row["computed"] < metrics_from:
            row = None
        if row is None or (not row["final"] and (final_now or (today - row["computed"]).days >= REFRESH_DAYS)):
            out.append(end)
    return sorted(out)


def weekly(contacts: list[dict], fetch, ends: list[date], tz: str = "America/Lima",
           handoff: str = DEFAULT_HANDOFF, now: float | None = None, progress=None,
           booked_ids: set | None = None, workers: int = WORKERS) -> dict:
    """{week_end: metrics} for the contacts created in each of those weeks.
    `booked_ids`: contact ids that booked (their silences don't count). Conversations are fetched
    `workers` at a time; the order of the results does not matter for the aggregates."""
    from concurrent.futures import ThreadPoolExecutor
    z = ZoneInfo(tz)
    by_week = {e: [] for e in ends}
    for c in contacts:
        cd = c.get("created_at")
        if cd is None:
            continue
        day = datetime.fromtimestamp(float(cd) / (1000 if float(cd) > 1e11 else 1), timezone.utc).astimezone(z).date()
        end = _week_start(day) + timedelta(days=6)
        if end in by_week:
            by_week[end].append(c["id"])
    total = sum(len(v) for v in by_week.values())
    done = [0]

    def get(cid):
        r = fetch(cid)
        done[0] += 1
        if progress and done[0] % 50 == 0:
            progress(f"Respond.io: {done[0]:,} de {total:,} conversaciones leídas…")
        return r
    out = {}
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        for end, ids in by_week.items():
            convs = list(pool.map(get, ids))
            flags = [str(cid) in booked_ids for cid in ids] if booked_ids is not None else None
            out[end] = week_metrics(convs, handoff, now, booked=flags)
    return out


def run_weekly(reg, client: str | None, today: date | None = None, backfill: int = WEEKLY_BACKFILL) -> dict:
    """Compute the weeks due and keep them in the local store (aggregates only)."""
    from .pong import progress
    s = reg.settings(client)
    auth = s.require_sensitive_data()
    s.require_respondio()
    today = today or datetime.now(ZoneInfo(s.timezone)).date()
    store = reg.store
    with store.connect() as con:
        stored = store.attention_stored(con, s.client)
    due = weeks_due(stored, today, backfill)
    if not due:
        return {"client": s.client, "computed": [], "autorizacion": auth}
    progress(auth["reminder"])
    src = reg.respondio(s)
    first = due[0] - timedelta(days=6)
    contacts = src.contacts(stop_before=first - timedelta(days=1))
    with store.connect() as con:
        booked_ids = store.booked_contact_ids(con, s.client)
    res = weekly(contacts, src.messages, due, s.timezone, s.crm_handoff_text or DEFAULT_HANDOFF,
                 progress=progress, booked_ids=booked_ids)
    rows = [{"week_end": e, "final": today >= e + timedelta(days=FINAL_DAYS), **m} for e, m in res.items()]
    with store.connect() as con:
        store.save_attention(con, s.client, rows)
    return {"client": s.client, "computed": [str(e) for e in due], "autorizacion": auth}
