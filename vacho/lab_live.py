"""Live test of the objectives lab (0.50): a few real ads on the lab account, one day, to confirm what `validar`
cannot: that Meta approves the ad, that it delivers, that results are counted and that Vacho reads them back.

Guardrails, on top of the lab's (META_LAB_ENABLED in the client profile, writes on, write token, dry run first,
confirm + reason, changelog):
- META_LAB_LIVE_CAP in clients/<lab>.env (the most this test may spend, in the account currency), and the ad
  account's own Meta spending limit set so that it leaves at most that much to spend. Meta enforces that limit:
  even a bug here cannot spend past it;
- only the combos in LIVE_COMBOS, each with a lifetime budget and an end time 24 h later, so Meta stops them on
  its own; the sum of the budgets must fit in what the spending limit leaves;
- one live test at a time; everything is built PAUSED first, and only complete combos (campaign, ad set, ad)
  are switched on, all ids created by this run;
- `vacho lab --archivar` archives everything the lab created, ads included (allowed even when the limit is used up).
"""
from __future__ import annotations

import struct
import zlib
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests

from . import lab
from .errors import APIError, ConfigError, GuardrailError, InputError
from .objectives import NEEDS, SEEDS

LIVE_PREFIX = "VACHO LAB EN VIVO"
LIVE_HOURS = 24
# One representative combo per family, the ones the matrix already says "arranca" with what a lab page has.
LIVE_COMBOS = ("awareness.none.reach", "traffic.website.link_clicks", "engagement.messenger.conversations",
               "leads.website.offsite_conversions")
CTA = {"awareness.none.reach": "LEARN_MORE", "traffic.website.link_clicks": "LEARN_MORE",
       "leads.website.offsite_conversions": "SIGN_UP", "engagement.messenger.conversations": "MESSAGE_PAGE"}
MESSENGER_LINK = "https://fb.com/messenger_doc/"
AD_FIELDS = "effective_status,ad_review_feedback"
INSIGHT_FIELDS = "spend,impressions,reach,clicks,actions"


class LiveLabClient(lab.LabClient):
    """The lab client plus what one live ad needs: an image, a creative, a PAUSED ad, and switching on ids that
    this run created. Still no delete and no budget or targeting edits."""

    def upload_image(self, png: bytes, name: str) -> str:
        try:
            resp = self.http.post(f"{self.base}/{self.account}/adimages", data=self.auth,
                                  files={"filename": (name, png, "image/png")}, timeout=120)
        except requests.RequestException as exc:
            raise APIError(f"Network error uploading the lab image (run again): {exc}", platform="Meta") from exc
        if resp.status_code >= 400:
            from .sources.meta_http import parse_meta_error
            raise parse_meta_error(resp)
        h = next(iter((resp.json().get("images") or {}).values()), {}).get("hash")
        if not h:
            raise APIError("Meta did not return an image hash.", platform="Meta")
        return h

    def library_image(self) -> str | None:
        try:
            rows = (self.get(f"{self.account}/adimages", {"fields": "hash", "limit": 1}) or {}).get("data") or []
        except Exception:  # noqa: BLE001 - no library image is fine: Vacho makes one
            return None
        return (rows[0] if rows else {}).get("hash")

    def create_creative(self, params: dict) -> str:
        cid = str(self._post(f"{self.account}/adcreatives", params).get("id") or "")
        if not cid.isdigit():
            raise APIError("Meta did not return a creative id.", platform="Meta")
        return cid

    def create_ad(self, name: str, adset_id: str, creative_id: str) -> str:
        out = self._post(f"{self.account}/ads", {"name": name[:400], "adset_id": adset_id,
                                                 "creative": {"creative_id": creative_id}, "status": "PAUSED"})
        aid = str(out.get("id") or "")
        if not aid.isdigit():
            raise APIError("Meta did not return an ad id.", platform="Meta")
        return aid

    def switch_on(self, object_id: str) -> None:
        if not str(object_id).isdigit():
            raise InputError(f"Bad id: {object_id}")
        self._post(str(object_id), {"status": "ACTIVE"})


def png(w: int = 1080, h: int = 1080) -> bytes:
    """A plain square in the brand colours (no text: nothing to translate or to get wrong in review)."""
    light, dark, green = b"\xf2\xef\xe8", b"\x0f\x0f\x0f", b"\x4d\x60\x40"
    band = h * 3 // 4
    row_light = b"\x00" + light * (w // 6) + green * (w - 2 * (w // 6)) + light * (w // 6)
    raw = b"".join(row_light if y < band else b"\x00" + dark * w for y in range(h))

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b""))


def creative_params(s, combo: dict, image_hash: str) -> dict:
    cid = combo["id"]
    domain = (s.meta_lab_link or "").split("//")[-1].split("/")[0]
    if cid == "engagement.messenger.conversations":
        link_data = {"image_hash": image_hash, "link": MESSENGER_LINK, "message": "Escríbenos por Messenger.",
                     "call_to_action": {"type": "MESSAGE_PAGE", "value": {"app_destination": "MESSENGER"}}}
    else:
        link_data = {"image_hash": image_hash, "link": s.meta_lab_link,
                     "message": f"Más información en {domain}." if domain else "Más información.",
                     "call_to_action": {"type": CTA[cid], "value": {"link": s.meta_lab_link}}}
    return {"name": f"{LIVE_PREFIX} · {cid}", "object_story_spec": {"page_id": s.meta_page_id, "link_data": link_data}}


def _client(s, meta):
    return meta or LiveLabClient(s.meta_write_access_token, s.meta_app_secret, s.meta_api_version, s.meta_account)


def _settings(reg, client):
    s = reg.settings(client)
    s.require_meta_lab()
    if not s.meta_lab_live_cap:
        raise ConfigError("The live test needs a spending cap in the lab profile.", platform="Meta",
                          hint=f"Add META_LAB_LIVE_CAP=50 (the most it may spend, in the account currency) to "
                               f"clients/{s.client}.env, and set the same spending limit on the ad account in Meta.")
    return s


def _running(data: dict, now: datetime) -> dict | None:
    live = data.get("live") or {}
    if not live.get("ends"):
        return None
    created = {x["id"]: x for x in data.get("created", [])}
    on = [c for c in (live.get("combos") or {}).values() if c.get("ad") and c.get("status") == "activo"
          and not (created.get(c["ad"]) or {}).get("archived")]
    return live if on and datetime.fromisoformat(live["ends"]) > now else None


def run(reg, client: str | None = None, combos: list[str] | None = None, execute: bool = False,
        confirm: bool = False, reason: str = "", meta: LiveLabClient | None = None,
        now: datetime | None = None) -> dict:
    s = _settings(reg, client)
    want = [c.strip() for c in (combos or LIVE_COMBOS) if c and c.strip()]
    bad = [c for c in want if c not in LIVE_COMBOS]
    if bad:
        raise InputError(f"Not in the live test: {', '.join(bad)}. Use some of: {', '.join(LIVE_COMBOS)}.")
    picked = [c for c in SEEDS if c["id"] in want]
    cli = _client(s, meta)
    acct = lab.check_account(cli, s.meta_lab_live_cap)
    limit = acct.get("spend_limit")
    cur = acct.get("currency")
    now = now or datetime.now(ZoneInfo(s.timezone))
    start = now + timedelta(minutes=10)
    ends = start + timedelta(hours=LIVE_HOURS)
    budget = lab._budget(acct)
    plan, todo = [], []
    for c in picked:
        missing = [NEEDS[n] for n in c["needs"] if not lab._have(s, n)]
        plan.append({"id": c["id"], "action": "omitir" if missing else "en vivo", **({"missing": missing} if missing else {}),
                     **({} if missing else {"budget": lab.major(budget, cur)})})
        if not missing:
            todo.append(c)
    total = budget * len(todo)
    report = {"client": s.client, "currency": cur, "plan": plan,
              "account": {k: acct[k] for k in ("name", "currency", "amount_spent", "has_payment", "spend_limit",
                                               "problems", "meta_errors") if k in acct},
              "window": {"start": start.isoformat(timespec="minutes"), "ends": ends.isoformat(timespec="minutes")},
              "max_total": lab.major(total, cur), "cap_in_profile": s.meta_lab_live_cap,
              "what_happens": (f"Una campaña, un conjunto y un anuncio por combinación, armados en PAUSA; luego se "
                               f"encienden juntos. Cada conjunto tiene presupuesto total y se apaga solo a las "
                               f"{LIVE_HOURS} h. Meta corta todo al llegar al límite de gasto de la cuenta.")}
    blocked = None
    if not limit:
        blocked = (f"La cuenta necesita un límite de gasto de Meta que deje como máximo {s.meta_lab_live_cap:g} "
                   f"{cur or ''} por gastar (META_LAB_LIVE_CAP). Ponlo en Facturación → Límite de gasto de la cuenta: "
                   f"https://business.facebook.com/billing_hub/accounts/details/?asset_id={s.meta_account.removeprefix('act_')}")
    elif not acct.get("has_payment"):
        blocked = "La cuenta no tiene medio de pago: Meta no entregaría los anuncios."
    elif not todo:
        blocked = "Ninguna combinación tiene lo que necesita (página, link o pixel)."
    elif total > limit["left_minor"]:
        blocked = (f"Los presupuestos suman {lab.major(total, cur):g} y el límite deja {limit['left']:g}: "
                   "prueba menos combinaciones o sube el límite.")
    data = lab.load(reg.configs, s.client)
    running = _running(data, now)
    if running and not blocked:
        blocked = f"Ya hay una prueba en vivo corriendo hasta {running['ends'][:16]}. Mira `--estado` o archívala."
    if blocked:
        report["blocked"] = blocked
    if not execute:
        report["dry_run"] = True
        report["next"] = ("Si el plan está bien, ejecuta con confirm=True y un motivo "
                          "(CLI: --en-vivo --execute --reason \"…\").")
        return report
    if blocked:
        raise GuardrailError("Live test refused: " + blocked)
    if not confirm or not (reason or "").strip():
        raise GuardrailError("Executing needs confirm=True and a reason (it goes to the changelog).")
    data.setdefault("created", [])
    log = lab._changelog(reg, s)
    at = now.isoformat(timespec="seconds")

    def created(oid, kind, name, **extra):
        data["created"].append({"id": oid, "type": kind, "at": at, "live": True, **extra})
        log.append(client=s.client, platform="Meta", entity_type=kind, entity_id=oid, entity_name=name,
                   action="lab_live_create", field="status", before="", after="PAUSED", reason=reason, status="ok")
        lab.save(reg.configs, s.client, data)

    image = cli.library_image() or cli.upload_image(png(), "vacho-lab.png")
    live = {"at": at, "start": start.isoformat(), "ends": ends.isoformat(), "currency": cur, "combos": {}}
    data["live"] = live
    for c in todo:
        row = live["combos"].setdefault(c["id"], {"budget": lab.major(budget, cur)})
        step = "campaign"
        try:
            name = f"{LIVE_PREFIX} · {c['id']} · {now.date().isoformat()}"
            row["campaign"] = cli.create_campaign(name, c["objective"])
            created(row["campaign"], "campaign", name, objective=c["objective"])
            step = "adset"
            params = lab.adset_params(s, c, row["campaign"], budget, start.isoformat())
            params.pop("daily_budget", None)
            params.update({"name": name, "lifetime_budget": int(budget), "end_time": ends.isoformat()})
            row["adset"] = cli.create_adset(params, validate=False)
            created(row["adset"], "adset", name, combo=c["id"])
            step = "creative"
            creative = cli.create_creative(creative_params(s, c, image))
            step = "ad"
            row["ad"] = cli.create_ad(name, row["adset"], creative)
            created(row["ad"], "ad", name, combo=c["id"])
            row["status"] = "armado"
        except lab.Rejected as e:
            row.update({"status": "rechazado", "step": step, "code": e.code, "subcode": e.subcode, "message": e.message})
            data.setdefault("live_results", {})[c["id"]] = {"verdict": "rechazado al armar", "step": step,
                                                            "code": e.code, "subcode": e.subcode, "at": at[:10]}
        lab.save(reg.configs, s.client, data)
    for cid, row in live["combos"].items():
        if row.get("status") != "armado":
            continue
        try:
            for kind in ("campaign", "adset", "ad"):
                cli.switch_on(row[kind])
                log.append(client=s.client, platform="Meta", entity_type=kind, entity_id=row[kind], entity_name=cid,
                           action="lab_live_on", field="status", before="PAUSED", after="ACTIVE", reason=reason,
                           status="ok")
                next(x for x in data["created"] if x["id"] == row[kind])["status"] = "ACTIVE"
            row["status"] = "activo"
        except lab.Rejected as e:
            row.update({"status": "no encendió", "code": e.code, "subcode": e.subcode, "message": e.message})
        lab.save(reg.configs, s.client, data)
    report.pop("dry_run", None)
    report.update({"executed": True, "combos": live["combos"],
                   "next": f"Mañana, o cuando quieras: `vacho lab --client {s.client} --en-vivo --estado` "
                           f"(revisión, entrega y resultados). Se apaga solo a las {LIVE_HOURS} h."})
    return report


def _results(actions) -> dict:
    keep = ("lead", "offsite_conversion.fb_pixel_lead", "onsite_conversion.messaging_conversation_started_7d",
            "link_click", "landing_page_view")
    return {a["action_type"]: a.get("value") for a in (actions or []) if a.get("action_type") in keep}


def status(reg, client: str | None = None, meta: LiveLabClient | None = None) -> dict:
    """Read-only: review, delivery and results of the last live test; saves the verdict per combo."""
    s = reg.settings(client)
    s.require_meta_lab()
    data = lab.load(reg.configs, s.client)
    live = data.get("live")
    if not live:
        return {"client": s.client, "note": "Todavía no hubo prueba en vivo."}
    cli = _client(s, meta)
    out = {}
    for cid, row in (live.get("combos") or {}).items():
        if not row.get("ad"):
            out[cid] = {k: row.get(k) for k in ("status", "step", "code", "message")}
            continue
        ad = cli.get(row["ad"], {"fields": AD_FIELDS}) or {}
        ins = ((cli.get(f"{row['adset']}/insights", {"fields": INSIGHT_FIELDS, "date_preset": "maximum"}) or {})
               .get("data") or [{}])[0]
        st = ad.get("effective_status")
        imp = int(ins.get("impressions") or 0)
        verdict = ("rechazado en revisión" if st == "DISAPPROVED" else "entregó" if imp else
                   "en revisión" if st in ("PENDING_REVIEW", "IN_PROCESS") else "sin entrega")
        res = _results(ins.get("actions"))
        out[cid] = {"verdict": verdict, "effective_status": st, "spend": ins.get("spend"), "impressions": imp,
                    "reach": ins.get("reach"), "clicks": ins.get("clicks"), "results": res,
                    **({"review": ad["ad_review_feedback"]} if ad.get("ad_review_feedback") else {})}
        data.setdefault("live_results", {})[cid] = {"verdict": verdict, "at": str(live["at"])[:10]}
    lab.save(reg.configs, s.client, data)
    return {"client": s.client, "started": live["at"], "ends": live["ends"], "combos": out,
            "next": "Para apagar y limpiar: `vacho lab --archivar` (primero muestra la lista)."}
