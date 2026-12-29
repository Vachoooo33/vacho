"""Objectives lab (0.45): tries each objective × destination × optimization combo of the guide on a TEST ad
account and records what Meta answers, so the guide (vacho/objectives.py) can say "arranca" or "rechazado
(code …)" instead of guessing.

Guardrails, on top of the usual write ones (VACHO_ENABLE_WRITES, separate write token, dry run first,
confirm + reason, changelog):
- only a client marked META_LAB_ENABLED=true in its own clients/<name>.env (never the root .env);
- the ad account must have spent nothing ever and have no payment method; otherwise nothing runs;
- campaigns and ad sets are created PAUSED; there is no way to activate or delete anything;
- by default ad sets are only validated (execution_options=validate_only: Meta checks them and creates
  nothing); mode "crear" creates them PAUSED and reads back what Meta stored;
- archiving touches only objects this lab created (listed in data/lab/<client>.json).
"""
from __future__ import annotations

import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

import requests

from .errors import APIError, GuardrailError, InputError
from .objectives import NEEDS, OBJECTIVES, SEEDS, SETUP_SUBCODES, lab_dir, lab_results

PREFIX = "VACHO LAB"
OFFSET_1 = {"CLP", "COP", "CRC", "HUF", "ISK", "IDR", "JPY", "KRW", "PYG", "TWD", "VND"}
MODES = ("validar", "crear")
READ_BACK = "name,status,effective_status,optimization_goal,billing_event,destination_type,promoted_object"


class Rejected(Exception):
    """Meta refused this call (bad parameter, combo not allowed...). The lab records it and moves on."""

    def __init__(self, code, subcode, message):
        super().__init__(message)
        self.code, self.subcode, self.message = code, subcode, message


class LabClient:
    """Reads, plus exactly three writes: create a PAUSED campaign, create (or validate) a PAUSED ad set,
    and set ARCHIVED on an id. No ads, no creatives, no ACTIVE, no delete."""

    def __init__(self, token: str, app_secret: str | None, version: str, account: str,
                 session: requests.Session | None = None, sleep: Callable[[float], None] = time.sleep):
        from .sources.meta_http import MetaReadClient
        self.read = MetaReadClient(token, app_secret, version, session=session, sleep=sleep)
        self.http, self.base, self.auth = self.read._session, self.read.base, self.read._auth
        self.account, self.version = account, version

    def get(self, path, params=None):
        return self.read.get(path, params)

    def _post(self, path: str, data: dict) -> dict:
        from .sources.meta_http import AUTH_CODES, THROTTLE_CODES, parse_meta_error
        body = {k: (json.dumps(v) if isinstance(v, (dict, list)) else v) for k, v in data.items()}
        try:
            resp = self.http.post(f"{self.base}/{path}", data={**body, **self.auth}, timeout=60)
        except requests.RequestException as exc:
            raise APIError(f"Network error during a lab write (run again): {exc}", platform="Meta") from exc
        if resp.status_code < 400:
            return resp.json()
        try:
            err = resp.json().get("error", {}) or {}
        except ValueError:
            err = {}
        code = err.get("code")
        if resp.status_code in (401, 429) or code in THROTTLE_CODES or code in AUTH_CODES:
            raise parse_meta_error(resp)  # stop the run: token, permission or rate limit
        title, msg = err.get("error_user_title"), err.get("error_user_msg") or err.get("message") or resp.text[:300]
        raise Rejected(code, err.get("error_subcode"), (f"{title}: {msg}" if title else str(msg))[:400])

    def create_campaign(self, name: str, objective: str) -> str:
        out = self._post(f"{self.account}/campaigns", {
            "name": name, "objective": objective, "status": "PAUSED", "buying_type": "AUCTION",
            "special_ad_categories": [], "is_adset_budget_sharing_enabled": "false"})
        cid = str(out.get("id") or "")
        if not cid.isdigit():
            raise APIError(f"Meta did not return the campaign id: {str(out)[:200]}", platform="Meta")
        return cid

    def create_adset(self, params: dict, validate: bool) -> str | None:
        data = {**params, "status": "PAUSED"}
        if validate:
            data["execution_options"] = ["validate_only"]
        out = self._post(f"{self.account}/adsets", data)
        if validate:
            return None
        aid = str(out.get("id") or "")
        if not aid.isdigit():
            raise APIError(f"Meta did not return the ad set id: {str(out)[:200]}", platform="Meta")
        return aid

    def archive(self, object_id: str) -> None:
        if not str(object_id).isdigit():
            raise InputError(f"Bad id: {object_id}")
        self._post(str(object_id), {"status": "ARCHIVED"})


# --- account guard ------------------------------------------------------------------------------------------
def _note(errors: list | None, exc: Exception) -> None:
    if errors is not None:
        from .errlog import clean
        msg = clean(str(exc))[:240]
        if msg not in errors:
            errors.append(msg)


def _field(lab: LabClient, fields: str, errors: list | None = None) -> dict | None:
    """One read; None if Meta refuses it. Meta answers some ad account fields with a bare code 2 ("unexpected
    error") on personal accounts, so each fact is read on its own and an unreadable one counts as unknown.
    Meta's message (tokens masked) goes to `errors` so the user sees why."""
    from .errors import VachoError
    try:
        return lab.get(lab.account, {"fields": fields}) or {}
    except VachoError as exc:
        _note(errors, exc)
        return None


def _lifetime_spend(lab: LabClient, errors: list | None = None) -> str | None:
    from .errors import VachoError
    try:
        rows = (lab.get(f"{lab.account}/insights", {"date_preset": "maximum", "fields": "spend"}) or {}).get("data")
    except VachoError as exc:
        _note(errors, exc)
        return None
    if rows is None:
        return None
    return str(sum(float(r.get("spend") or 0) for r in rows))


def minor(amount: float, currency: str | None) -> int:
    """Account currency → Meta's minor units (cents, or the unit itself for JPY, CLP...)."""
    return int(round(amount * (1 if currency in OFFSET_1 else 100)))


def major(value, currency: str | None) -> float:
    return float(value or 0) / (1 if currency in OFFSET_1 else 100)


def spend_limit(lab: LabClient, acc: dict, cap: float | None, errors: list | None = None,
                stopping: bool = False) -> dict | None:
    """0.50, live test: the account's own Meta spending limit (spend_cap, minor units) must be set and leave at
    most `cap` (META_LAB_LIVE_CAP, account currency) to spend. → {cap, spent, left} in the account currency when
    that holds, None otherwise (or when there is no cap in the profile). `stopping` (archiving) also accepts a
    limit already used up: stopping is always allowed."""
    if not cap:
        return None
    got = _field(lab, "spend_cap,amount_spent", errors) or {}
    try:
        sc, sp = int(str(got.get("spend_cap") or "0")), int(str(got.get("amount_spent") or "0"))
    except ValueError:
        return None
    left = sc - sp
    if sc <= 0 or left > minor(cap, acc.get("currency")) or (left <= 0 and not stopping):
        return None
    cur = acc.get("currency")
    return {"cap": major(sc, cur), "spent": major(sp, cur), "left": major(left, cur), "left_minor": left}


def check_account(lab: LabClient, cap: float | None = None, stopping: bool = False) -> dict:
    """A lab account either never spent and has no payment method, or (0.50, for the live test) has a Meta
    spending limit that leaves at most META_LAB_LIVE_CAP to spend."""
    errors: list[str] = []
    acc = _field(lab, "name,currency,account_status", errors) or _field(lab, "name", errors) or {}
    for f in ("currency", "account_status", "min_daily_budget"):
        if f not in acc:
            acc.update(_field(lab, f) or {})
    limit = spend_limit(lab, acc, cap, errors, stopping)
    spent = _field(lab, "amount_spent")
    spent = (str(spent["amount_spent"]).strip() if spent and "amount_spent" in spent
             else _lifetime_spend(lab, errors))
    funding = _field(lab, "funding_source", errors)
    if limit:
        return {"name": acc.get("name"), "currency": acc.get("currency"), "amount_spent": spent,
                "account_status": acc.get("account_status"), "min_daily_budget": acc.get("min_daily_budget"),
                "has_payment": bool(funding and (funding.get("funding_source") or funding.get("funding_source_details"))),
                "spend_limit": limit, "ok": True, "problems": [], **({"meta_errors": errors[:4]} if errors else {})}
    problems = []
    if spent is None:
        problems.append("No se pudo leer cuánto gastó la cuenta: el laboratorio no corre a ciegas.")
    elif float(spent or 0) != 0:
        problems.append(f"La cuenta registra gasto ({spent}): el laboratorio solo corre en una cuenta de prueba "
                        "que nunca gastó.")
    if funding is None:
        problems.append("No se pudo leer si la cuenta tiene medio de pago: el laboratorio no corre a ciegas.")
    elif funding.get("funding_source") or funding.get("funding_source_details"):
        problems.append("La cuenta tiene un medio de pago: el laboratorio solo corre en una cuenta sin medio de pago "
                        "o, para la prueba en vivo, con un límite de gasto de Meta que deje como máximo "
                        "META_LAB_LIVE_CAP por gastar.")
    return {"name": acc.get("name"), "currency": acc.get("currency"), "amount_spent": spent,
            "account_status": acc.get("account_status"), "min_daily_budget": acc.get("min_daily_budget"),
            "ok": not problems, "problems": problems, **({"meta_errors": errors[:4]} if errors else {})}


def _guard(acct: dict) -> None:
    if not acct["ok"]:
        raise GuardrailError("Objectives lab refused: " + " ".join(acct["problems"]),
                             hint="Use a Meta test (sandbox) ad account without payment method and mark only "
                                  "that client with META_LAB_ENABLED=true.")


# --- plan ---------------------------------------------------------------------------------------------------
def _have(s, need: str) -> bool:
    return bool({"page": s.meta_page_id, "ig": s.meta_ig_user_id, "whatsapp": s.meta_lab_whatsapp,
                 "pixel": s.meta_lab_pixel_id, "link": s.meta_lab_link,
                 "app": s.meta_lab_app_id and s.meta_lab_app_url, "catalog": s.meta_lab_product_set_id}[need])


def promoted_object(s, combo: dict) -> dict | None:
    opt, dest = combo["optimization"], combo["destination"] or ""
    if "app" in combo["needs"]:
        return {"application_id": s.meta_lab_app_id, "object_store_url": s.meta_lab_app_url}
    if combo.get("event"):
        return {"pixel_id": s.meta_lab_pixel_id, "custom_event_type": combo["event"],
                **({"product_set_id": s.meta_lab_product_set_id} if "catalog" in combo["needs"] else {})}
    if opt == "LANDING_PAGE_VIEWS":
        return None
    po = {"page_id": s.meta_page_id}
    if "WHATSAPP" in dest:
        po["whatsapp_phone_number"] = s.meta_lab_whatsapp
    return po


def adset_params(s, combo: dict, campaign_id: str, budget_minor: int, start: str) -> dict:
    p = {"name": f"{PREFIX} · {combo['id']}", "campaign_id": campaign_id,
         "optimization_goal": combo["optimization"], "billing_event": "IMPRESSIONS",
         "bid_strategy": "LOWEST_COST_WITHOUT_CAP", "daily_budget": int(budget_minor),
         "targeting": {"geo_locations": {"countries": [s.meta_lab_country]}, "age_min": 18},
         "start_time": start, "status": "PAUSED", **(combo.get("bid") or {})}
    if combo["destination"]:
        p["destination_type"] = combo["destination"]
    po = promoted_object(s, combo)
    if po:
        p["promoted_object"] = po
    return p


def _budget(acct: dict) -> int:
    m = str(acct.get("min_daily_budget") or "").strip()
    if m.isdigit() and int(m) > 0:
        return int(m) * 2
    return 10000 if acct.get("currency") in OFFSET_1 else 1000  # 10.00 in a 2-decimal currency


def _pick(objectives) -> list[dict]:
    if not objectives:
        return list(SEEDS)
    want = set()
    for o in objectives:
        o = str(o).strip().upper()
        o = o if o.startswith("OUTCOME_") else f"OUTCOME_{o}"
        if o not in OBJECTIVES:
            raise InputError(f"Unknown objective '{o}'. Use one of: {', '.join(OBJECTIVES)}.")
        want.add(o)
    return [c for c in SEEDS if c["objective"] in want]


# --- results file -------------------------------------------------------------------------------------------
def results_path(configs, client: str) -> Path:
    return lab_dir(configs) / f"{client}.json"


def load(configs, client: str) -> dict:
    p = results_path(configs, client)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (OSError, ValueError):
        return {}


def save(configs, client: str, data: dict) -> None:
    p = results_path(configs, client)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _changelog(reg, s):
    from .writes.changelog import Changelog
    return Changelog(reg.configs.root / s.changelog_path, s.timezone)


def _client(s, meta):
    return meta or LabClient(s.meta_write_access_token, s.meta_app_secret, s.meta_api_version, s.meta_account)


def leadgen_tos(lab: LabClient, page_id: str) -> dict:
    """Read-only: whether Meta says the page accepted the lead ads terms (field leadgen_tos_accepted), first with
    the lab token, then with the page's own token if the lab token cannot read it. Error 1815089 can come back
    while Ads Manager shows the terms accepted: this shows what the API itself sees."""
    from .errors import VachoError
    out: dict = {"page_id": page_id}
    try:
        got = lab.get(str(page_id), {"fields": "leadgen_tos_accepted"}) or {}
        if "leadgen_tos_accepted" in got:
            return {**out, "leadgen_tos_accepted": bool(got["leadgen_tos_accepted"]), "read_with": "token del laboratorio"}
    except VachoError as exc:
        out["error"] = str(exc)[:200]
    try:
        pages = (lab.get("me/accounts", {"fields": "id,access_token", "limit": 100}) or {}).get("data") or []
        tok = next((x.get("access_token") for x in pages if str(x.get("id")) == str(page_id)), None)
        if not tok:
            return {**out, "leadgen_tos_accepted": None,
                    "note": "Meta no deja leer la página con el token del laboratorio: le faltan permisos de página "
                            "(pages_show_list, pages_read_engagement, pages_manage_ads, leads_retrieval) o su usuario "
                            "no administra la página. Para formularios instantáneos por API, genera el token con esos "
                            "permisos además de ads_management y ads_read, eligiendo la página al autorizar."}
        resp = lab.http.get(f"{lab.base}/{page_id}", params={"fields": "leadgen_tos_accepted", "access_token": tok},
                            timeout=60)
        data = resp.json() if resp.status_code < 400 else {}
        if "leadgen_tos_accepted" in data:
            return {**out, "leadgen_tos_accepted": bool(data["leadgen_tos_accepted"]), "read_with": "token de la página"}
    except (VachoError, requests.RequestException, ValueError) as exc:
        out["error"] = str(exc)[:200]
    return {**out, "leadgen_tos_accepted": None}


# --- run ----------------------------------------------------------------------------------------------------
def run(reg, client: str | None = None, objectives: list[str] | None = None, mode: str = "validar",
        execute: bool = False, confirm: bool = False, reason: str = "", meta: LabClient | None = None,
        today: date | None = None) -> dict:
    s = reg.settings(client)
    s.require_meta_lab()
    if mode not in MODES:
        raise InputError(f"mode must be one of {', '.join(MODES)}.")
    combos = _pick(objectives)
    lab = _client(s, meta)
    acct = check_account(lab, s.meta_lab_live_cap)
    now = datetime.now(ZoneInfo(s.timezone))
    start = (datetime.combine((today or now.date()) + timedelta(days=1), datetime.min.time())
             .replace(tzinfo=ZoneInfo(s.timezone)).isoformat())
    budget = _budget(acct)
    plan = []
    for c in combos:
        missing = [NEEDS[n] for n in c["needs"] if not _have(s, n)]
        plan.append({"id": c["id"], "objective": c["objective"], "destination": c["destination"],
                     "optimization": c["optimization"], "action": "omitir" if missing else mode,
                     **({"missing": missing} if missing else {})})
    testable = [c for c, p in zip(combos, plan) if p["action"] != "omitir"]
    objs = sorted({c["objective"] for c in testable})
    report = {"client": s.client, "account": {k: acct[k] for k in ("name", "currency", "amount_spent", "ok",
                                                                   "problems", "meta_errors") if k in acct},
              "mode": mode, "plan": plan,
              "summary": {"to_test": len(testable), "skipped": len(plan) - len(testable),
                          "campaigns_needed": len(objs)},
              "what_happens": ("validar: Meta revisa cada conjunto y no crea ninguno (execution_options=validate_only); "
                               "sí deja una campaña PAUSADA y vacía por objetivo, que se reutiliza en la próxima corrida."
                               if mode == "validar" else
                               "crear: una campaña PAUSADA por objetivo y un conjunto PAUSADO por combinación, sin "
                               "anuncios. Vacho lee lo que Meta guardó. Nada se activa; `vacho lab --archivar` los archiva."),
              }
    if any(c["destination"] == "ON_AD" for c in testable):
        report["lead_terms"] = leadgen_tos(lab, s.meta_page_id)
    if testable:
        report["sample_params"] = adset_params(s, testable[0], "<campaign_id>", budget, start)
    if not execute:
        report["dry_run"] = True
        if not acct["ok"]:
            report["blocked"] = "La cuenta no pasa la guarda: no se puede ejecutar."
        report["next"] = "Si el plan está bien, ejecuta con confirm=True y un motivo (CLI: --execute --reason \"…\")."
        return report
    _guard(acct)
    if not confirm or not (reason or "").strip():
        raise GuardrailError("Executing needs confirm=True and a reason (it goes to the changelog).")
    data = load(reg.configs, s.client)
    data.setdefault("results", {})
    data.setdefault("created", [])
    data.setdefault("campaigns", {})
    data.update({"client": s.client, "account": s.meta_account, "api_version": s.meta_api_version})
    log = _changelog(reg, s)
    at = now.isoformat(timespec="seconds")
    base = {"at": at, "mode": mode, "api_version": s.meta_api_version}

    def record(cid, **r):
        data["results"][cid] = {**base, **r}

    for c, p in zip(combos, plan):
        if p["action"] == "omitir":
            record(c["id"], status="skipped", missing=p["missing"])
    campaign_err: dict[str, Rejected] = {}
    for obj in objs:
        cid = _usable_campaign(lab, data["campaigns"].get(obj))
        if not cid:
            name = f"{PREFIX} · {obj} · {now.date().isoformat()}"
            try:
                cid = lab.create_campaign(name, obj)
            except Rejected as e:
                campaign_err[obj] = e
                continue
            data["campaigns"][obj] = cid
            data["created"].append({"id": cid, "type": "campaign", "objective": obj, "at": at})
            log.append(client=s.client, platform="Meta", entity_type="campaign", entity_id=cid, entity_name=name,
                       action="lab_create", field="status", before="", after="PAUSED", reason=reason, status="ok")
        save(reg.configs, s.client, data)
    for c in testable:
        obj = c["objective"]
        if obj in campaign_err:
            e = campaign_err[obj]
            record(c["id"], status="rejected", step="campaign", code=e.code, subcode=e.subcode, message=e.message)
            continue
        params = adset_params(s, c, data["campaigns"][obj], budget, start)
        try:
            aid = lab.create_adset(params, validate=(mode == "validar"))
        except Rejected as e:
            fix = SETUP_SUBCODES.get(e.subcode)
            record(c["id"], status="setup" if fix else "rejected", step="adset", code=e.code, subcode=e.subcode,
                   message=e.message, **({"fix": fix} if fix else {}))
            save(reg.configs, s.client, data)
            continue
        r = {"status": "ok"}
        if aid:
            data["created"].append({"id": aid, "type": "adset", "combo": c["id"], "at": at})
            log.append(client=s.client, platform="Meta", entity_type="adset", entity_id=aid,
                       entity_name=params["name"], action="lab_create", field="status", before="", after="PAUSED",
                       reason=reason, status="ok")
            stored = lab.get(aid, {"fields": READ_BACK}) or {}
            r["adset_id"] = aid
            r["stored"] = {k: stored.get(k) for k in ("optimization_goal", "billing_event", "destination_type",
                                                      "promoted_object", "effective_status") if stored.get(k)}
            if stored.get("optimization_goal") and stored["optimization_goal"] != c["optimization"]:
                r["note"] = f"Meta guardó otra optimización: {stored['optimization_goal']}"
        record(c["id"], **r)
        save(reg.configs, s.client, data)
    runs = data.setdefault("runs", [])
    tally = {k: sum(1 for c in combos if data["results"].get(c["id"], {}).get("at") == at
                    and data["results"][c["id"]]["status"] == k) for k in ("ok", "rejected", "setup", "skipped")}
    runs.append({"at": at, "mode": mode, "objectives": objs or sorted({c["objective"] for c in combos}), **tally})
    data["runs"] = runs[-20:]
    data["updated"] = at
    save(reg.configs, s.client, data)
    report.pop("dry_run", None)
    report["executed"] = True
    report["result"] = tally
    report["results"] = [{"id": c["id"], **{k: v for k, v in data["results"][c["id"]].items()
                                            if k in ("status", "code", "subcode", "message", "missing", "note", "fix",
                                                     "stored", "step")}} for c in combos]
    report["file"] = str(results_path(reg.configs, s.client))
    report["next"] = "La guía (`vacho objetivos`, /vacho:objetivos) ya muestra estas respuestas."
    return report


def _usable_campaign(lab: LabClient, cid: str | None) -> str | None:
    if not cid:
        return None
    try:
        c = lab.get(cid, {"fields": "effective_status,objective"}) or {}
    except Exception:  # noqa: BLE001 - gone or unreadable: create a new one
        return None
    return cid if c.get("effective_status") not in (None, "ARCHIVED", "DELETED") else None


def archive(reg, client: str | None = None, execute: bool = False, confirm: bool = False, reason: str = "",
            meta: LabClient | None = None) -> dict:
    """Archive what this lab created (ad sets first, then campaigns). Only ids listed in the lab file."""
    s = reg.settings(client)
    s.require_meta_lab()
    data = load(reg.configs, s.client)
    todo = [x for x in data.get("created", []) if not x.get("archived")]
    todo.sort(key=lambda x: {"ad": 0, "adset": 1}.get(x["type"], 2))
    out = {"client": s.client, "to_archive": [{"id": x["id"], "type": x["type"]} for x in todo]}
    if not todo:
        out["note"] = "Nada que archivar: el laboratorio no tiene objetos activos creados por él."
        return out
    if not execute:
        out["dry_run"] = True
        out["next"] = "Para archivarlos: confirm=True y un motivo (CLI: --archivar --execute --reason \"…\")."
        return out
    if not confirm or not (reason or "").strip():
        raise GuardrailError("Executing needs confirm=True and a reason (it goes to the changelog).")
    lab = _client(s, meta)
    _guard(check_account(lab, s.meta_lab_live_cap, stopping=True))
    log = _changelog(reg, s)
    done, failed = [], []
    for x in todo:
        try:
            lab.archive(x["id"])
        except Rejected as e:
            failed.append({"id": x["id"], "code": e.code, "message": e.message})
            continue
        x["archived"] = datetime.now(ZoneInfo(s.timezone)).isoformat(timespec="seconds")
        done.append(x["id"])
        log.append(client=s.client, platform="Meta", entity_type=x["type"], entity_id=x["id"], entity_name="",
                   action="lab_archive", field="status", before=x.get("status", "PAUSED"), after="ARCHIVED", reason=reason, status="ok")
        if x["type"] == "campaign":
            data["campaigns"] = {k: v for k, v in data.get("campaigns", {}).items() if v != x["id"]}
    save(reg.configs, s.client, data)
    out.update({"archived": done, "failed": failed})
    return out


# --- Vacho's matrix ---------------------------------------------------------------------------------------------
def _scrub(text: str | None) -> str | None:
    """Meta's messages can carry ids (page, account, ad set): keep the words, drop long numbers."""
    import re
    return re.sub(r"\d{5,}", "#", text)[:300] if text else text


def matrix_export(reg) -> dict:
    """This PC's lab answers in the shape of vacho/meta_matrix.py (no ids, nothing about any client), plus what
    changed against the matrix that ships with this version. Read-only: nothing goes to Meta."""
    from .meta_matrix import RESULTS, UPDATED
    local = lab_results(reg.configs, with_baseline=False)
    keep = ("status", "code", "subcode", "api_version", "mode")
    rows = {}
    for cid in [c["id"] for c in SEEDS]:
        r = local.get(cid)
        if not r or r.get("status") not in ("ok", "rejected", "setup"):
            continue
        row = {k: r[k] for k in keep if r.get(k) not in (None, "")}
        row["at"] = str(r.get("at") or "")[:10]
        if r.get("status") == "rejected" and r.get("message"):
            row["message"] = _scrub(r["message"])
        rows[cid] = row
    live = {}
    d = lab_dir(reg.configs)
    for p in sorted(d.glob("*.json")) if d.exists() else []:
        try:
            got = json.loads(p.read_text(encoding="utf-8")).get("live_results") or {}
        except (OSError, ValueError, AttributeError):
            continue
        for cid, r in got.items():
            if isinstance(r, dict) and r.get("verdict") and str(r.get("at", "")) >= str(live.get(cid, {}).get("at", "")):
                live[cid] = {k: r[k] for k in ("verdict", "at", "code", "subcode") if r.get(k) not in (None, "")}
    changed = [{"id": cid, "before": (RESULTS.get(cid) or {}).get("status", "por validar"), "now": row["status"]}
               for cid, row in rows.items() if (RESULTS.get(cid) or {}).get("status") != row["status"]]
    return {"shipped_matrix": UPDATED, "results": rows, "changed": changed, **({"live": live} if live else {}),
            "next": ("Nada cambió respecto a la matriz de esta versión." if not changed else
                     "Estas respuestas difieren de la matriz de Vacho: pégalas en el chat para actualizar "
                     "vacho/meta_matrix.py.")}
