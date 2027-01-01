"""The month's structure from the approved proposal (0.54): `/vacho:lanzar-mes` builds on Meta what the user
approved with "armar el mes" (plans/<client>.propuesta.json), instead of only copying last month's ad set.

- Compares the proposal's Meta line (objective × destination × optimization) with last month's ad set. If they
  match, nothing new is needed: lanzar-mes copies it as always.
- If they do not match (or there is no ad set to copy), it plans a NEW campaign + ad set with the approved
  combination: targeting and special ad categories copied from last month's ad set («con historial»), or the
  audience the user described in words («de cero», or a new audience on purpose: audience.py), the line's budget
  spread over the days left in the month, the same promoted object rules the lab proved (page, WhatsApp number,
  pixel event).
- Dry run: Meta checks the campaign and the ad set with execution_options=validate_only (the ad set against a
  campaign of the same objective already in the account, when there is one) and nothing is created.
- Execute (confirm + reason, META_LAUNCH_ENABLED): creates both PAUSED, reads them back and writes the ad set
  into the month's launch state, so lanzar-mes puts the ads there. Never ACTIVE, never deletes.
On a lab profile the objects carry the lab prefix and are registered for `vacho lab --archivar`.
"""
from __future__ import annotations

import re
from calendar import monthrange
from datetime import date, datetime
from zoneinfo import ZoneInfo

from .errors import APIError, GuardrailError, InputError

# Destinations lanzar-mes can build ads for today (the button and link of the creative).
AD_READY = {None: "botón por defecto del perfil", "WHATSAPP": "botón de WhatsApp", "WEBSITE": "link a la web",
            "ON_VIDEO": "botón por defecto del perfil", "ON_POST": "botón por defecto del perfil"}
SRC_FIELDS = "id,name,account_id,campaign_id,optimization_goal,destination_type,promoted_object,targeting,effective_status"
CAMPAIGN_FIELDS = "id,name,objective,special_ad_categories,special_ad_category_country,daily_budget,lifetime_budget"
READ_BACK = "name,status,effective_status,optimization_goal,destination_type,promoted_object,daily_budget"
MONTHS = ["Enero", "Febrero", "Marzo", "Abril", "Mayo", "Junio", "Julio", "Agosto", "Septiembre", "Octubre",
          "Noviembre", "Diciembre"]


def _combo(combo_id: str) -> dict:
    from .objectives import SEEDS
    c = next((c for c in SEEDS if c["id"] == combo_id), None)
    if not c:
        raise InputError(f"'{combo_id}' is not a known Meta combination.")
    return c


def meta_lines(root, client: str, month: str) -> list[dict]:
    from .month import proposal
    p = proposal(root, client, month) or {}
    return [ln for ln in p.get("lines", []) if ln.get("platform") == "meta"]


def _lab_word(reg, combo_id: str) -> dict:
    from .objectives import STATUS_WORDS, lab_results
    r = lab_results(reg.configs).get(combo_id) or {}
    out = {"status": STATUS_WORDS.get(r.get("status"), "por validar")}
    if r.get("fix"):
        out["fix"] = r["fix"]
    return out


def _days(month: str, today: date) -> tuple[date, date, int]:
    y, m = int(month[:4]), int(month[5:7])
    first, last = date(y, m, 1), date(y, m, monthrange(y, m)[1])
    if today > last:
        raise InputError(f"{month} already ended.")
    start = max(first, today)
    return start, last, (last - start).days + 1


def _iso(d: date, tz: str, end: bool) -> str:
    t = datetime.combine(d, datetime.max.time() if end else datetime.min.time()).replace(microsecond=0)
    return t.replace(tzinfo=ZoneInfo(tz)).isoformat()


def _matches(src: dict, campaign: dict, c: dict) -> bool:
    dest = src.get("destination_type")
    dest = None if dest in (None, "", "UNDEFINED") else dest
    return (campaign.get("objective") == c["objective"] and src.get("optimization_goal") == c["optimization"]
            and dest == c["destination"])


def _promoted(s, c: dict, src: dict | None, whatsapp: str | None, pixel: str | None) -> tuple[dict | None, list]:
    """→ (promoted_object, missing pieces). Same rules the lab proved."""
    missing = []
    src_po = (src or {}).get("promoted_object") or {}
    if c["objective"] == "OUTCOME_APP_PROMOTION":
        return None, ["Lanzar apps desde la propuesta todavía no: arma esa campaña en Ads Manager."]
    if "catalog" in c["needs"] or c.get("bid"):
        return None, ["Lanzar catálogo o ROAS mínimo desde la propuesta todavía no: arma esa campaña en Ads Manager."]
    if c.get("event"):
        px = pixel or src_po.get("pixel_id") or (s.meta_lab_pixel_id if s.meta_lab else None)
        if not px:
            missing.append("El píxel (dataset) del cliente: pásalo en pixel_id.")
        return {"pixel_id": px, "custom_event_type": c["event"]}, missing
    if c["optimization"] == "LANDING_PAGE_VIEWS":
        return None, missing
    po = {"page_id": s.meta_page_id}
    if "WHATSAPP" in (c["destination"] or ""):
        wa = whatsapp or src_po.get("whatsapp_phone_number") or (s.meta_lab_whatsapp if s.meta_lab else None)
        if not wa:
            missing.append("El número de WhatsApp Business vinculado a la página: pásalo en whatsapp_number.")
        po["whatsapp_phone_number"] = wa
    return po, missing


def _validator_campaign(meta, s, objective: str) -> str | None:
    """A campaign of the same objective with the budget at ad set level, to validate the ad set against."""
    try:
        rows = meta.read.get_all(f"{s.meta_account}/campaigns", {
            "fields": "id,objective,daily_budget,lifetime_budget,effective_status", "limit": 200})
    except Exception:  # noqa: BLE001 - validation is a bonus, not a requirement
        return None
    for r in rows:
        if r.get("objective") == objective and not r.get("daily_budget") and not r.get("lifetime_budget") \
                and r.get("effective_status") not in ("DELETED", "ARCHIVED"):
            return str(r["id"])
    return None


def _client(s, meta):
    if meta is not None:
        return meta
    from .lab import LabClient
    return LabClient(s.meta_write_access_token, s.meta_app_secret, s.meta_api_version, s.meta_account)


def _create_campaign(meta, params: dict, validate: bool) -> str | None:
    data = dict(params)
    if validate:
        data["execution_options"] = ["validate_only"]
    out = meta._post(f"{meta.account}/campaigns", data)
    if validate:
        return None
    cid = str(out.get("id") or "")
    if not cid.isdigit():
        raise APIError(f"Meta did not return the campaign id: {str(out)[:200]}", platform="Meta")
    return cid


def _rejection(e) -> dict:
    from .objectives import SETUP_SUBCODES
    fix = SETUP_SUBCODES.get(getattr(e, "subcode", None))
    out = {"ok": False, "code": getattr(e, "code", None), "subcode": getattr(e, "subcode", None),
           "message": getattr(e, "message", str(e))[:400]}
    if fix:
        out["fix"] = fix
    return out


def build(reg, client: str | None = None, month: str | None = None, line: int | None = None,
          execute: bool = False, confirm: bool = False, reason: str = "", meta=None,
          source_adset_id: str | None = None, campaign_name: str | None = None, adset_name: str | None = None,
          whatsapp_number: str | None = None, pixel_id: str | None = None, country: str | None = None,
          audience: dict | None = None, advantage_audience: bool | None = None,
          today: date | None = None) -> dict:
    from . import launch as la
    from .lab import Rejected, minor
    s = reg.settings(client)
    if meta is None:
        s.require_meta_writes()  # Meta's validate_only needs the ads_management token
    if execute:
        s.require_meta_launch()
        if not confirm or not (reason or "").strip():
            raise GuardrailError("Executing needs confirm=True and a reason (it goes to the changelog). Run the "
                                 "dry run first and review it.", platform="Meta")
    tz = s.timezone
    today = today or datetime.now(ZoneInfo(tz)).date()
    month = month or today.strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise InputError("month must be YYYY-MM.")
    out: dict = {"client": s.client, "month": month, "mode": "execute" if execute else "dry_run"}

    lines = meta_lines(reg.configs.root, s.client, month)
    if not lines:
        out["ask"] = ("No hay propuesta aprobada de Meta para este mes. Primero «arma el mes» "
                      "(objectives_plan_match → save_month_proposal); o sigue con lanzar-mes como siempre (copia).")
        return out
    numbered = [{"line": i, "combo": ln["combo"], "budget": ln.get("budget"), "note": ln.get("note")}
                for i, ln in enumerate(lines, 1)]
    if line is None and len(lines) > 1:
        out["lines"] = numbered
        out["ask"] = "La propuesta tiene varias líneas de Meta: ¿cuál armo ahora? (line=1, 2…). Se arma una por vez."
        return out
    line = line or 1
    if not 1 <= line <= len(lines):
        raise InputError(f"line must be between 1 and {len(lines)}.")
    pick = lines[line - 1]
    c = _combo(pick["combo"])
    out["proposal"] = {"line": line, "of": len(lines), **numbered[line - 1], "objective": c["objective"],
                       "destination": c["destination"], "optimization": c["optimization"],
                       "lab": _lab_word(reg, c["id"])}

    sp = la.state_path(reg.configs.root, s.client, month, line)
    st = la._load_state(sp)
    done = (st.get("structure") or {})
    if done.get("adset") and done.get("combo") == c["id"]:
        out["already"] = done
        out["next"] = ("La estructura de esta línea ya está creada: sigue con lanzar-mes (launch_meta_month), que "
                       "pone los anuncios en ese conjunto.")
        return out

    meta = _client(s, meta)
    # last month's ad set: the one the user named, the brief's, or the one found by name
    src = None
    if not source_adset_id:
        from .brief import load as load_brief
        source_adset_id = (load_brief(reg.configs.root, s.client, month) or {}).get("source_adset_id")
    if source_adset_id:
        la._own_adset(meta, s, source_adset_id)
        src = meta.get(str(source_adset_id), {"fields": SRC_FIELDS}) or {}
    else:
        found, _ = la._find_adsets(meta, s, month)
        if found:
            src = meta.get(found["id"], {"fields": SRC_FIELDS}) or {}
    camp = (meta.get(str(src["campaign_id"]), {"fields": CAMPAIGN_FIELDS}) or {}) if src and src.get("campaign_id") else {}
    from .audience import ADVANTAGE_RISK, _adv, advantage_warning, describe, set_advantage
    # Advantage+ audience: what the user says now, else the client's preference (META_ADVANTAGE_AUDIENCE)
    adv_pref = advantage_audience if advantage_audience is not None else s.meta_advantage_audience
    adv_clash = False
    if src:
        out["source"] = {"id": src.get("id"), "name": src.get("name"), "objective": camp.get("objective"),
                         "destination": src.get("destination_type"), "optimization": src.get("optimization_goal")}
        out["audience_found"] = describe(src.get("targeting"))
        diff = _against_saved(s, src.get("targeting") or {})
        if diff:
            out["audience_found"]["vs_saved"] = diff
        adv_clash = adv_pref is not None and _adv(src.get("targeting") or {}) is not adv_pref
        if _matches(src, camp, c) and not audience and not adv_clash:
            out["match"] = True
            out["next"] = ("El conjunto del mes pasado ya es lo que aprobaste: lanzar-mes lo copia como siempre "
                           "(launch_brief → launch_meta_month). Antes, muestra audience_found y pregunta si sigue esa "
                           "audiencia; si quiere otra (o cambiar Advantage+ audiencia), vuelve a correr con audience o "
                           "advantage_audience y armo un conjunto nuevo.")
            return out
    out["match"] = False
    out["why_new"] = ("No hay conjunto del mes pasado que copiar." if not src else
                      "Pediste otra audiencia: armo campaña y conjunto nuevos." if audience and _matches(src, camp, c) else
                      ("El conjunto del mes pasado tiene Advantage+ audiencia "
                       f"{'prendido' if _adv(src.get('targeting') or {}) else 'apagado o por defecto'} y aquí va "
                       f"{'prendido' if adv_pref else 'apagado'}: armo uno nuevo.") if adv_clash and _matches(src, camp, c) else
                      "El conjunto del mes pasado no es lo que aprobaste (objetivo, destino u optimización): "
                      "armo campaña y conjunto nuevos con la propuesta.")

    # budget: the line's amount over the days left in the month
    start, last, days = _days(month, today)
    acct = meta.get(s.meta_account, {"fields": "currency"}) or {}
    currency = (acct.get("currency") or "USD").upper()
    if pick.get("budget") is None:
        raise InputError("The proposal line has no budget: save it again with one (save_month_proposal).")
    daily = round(float(pick["budget"]) / days, 2)
    if daily <= 0:
        raise InputError("The line's budget must be more than 0.")

    po, missing = _promoted(s, c, src, whatsapp_number, pixel_id)
    # «con historial»: last month's audience, as it was. «de cero»: the audience the user described (audience.py).
    out["client_kind"] = "con historial" if src else "de cero"
    if audience:
        from .audience import build as build_audience, estimate
        aud = build_audience(meta, audience)
        targeting = aud["targeting"]
        places = ", ".join(p["name"] for p in aud["chosen"]["places"]) or ", ".join(
            targeting["geo_locations"].get("countries", []))
        targeting_from = f"la que pediste: {places}, {aud['in_words']['edades']}, {aud['in_words']['género']}" + (
            f", intereses {', '.join(i['name'] for i in aud['chosen']['interests'])}" if aud["chosen"]["interests"] else "")
        out["audience"] = {k: aud[k] for k in ("chosen", "alternatives", "not_found") if aud[k]}
        out["audience"]["size"] = estimate(meta, s.meta_account, targeting)
    elif src and src.get("targeting"):
        from .launch import clean_targeting
        targeting, gone = clean_targeting(src["targeting"])  # same audience as last month: Vacho never invents one
        if gone:
            out.setdefault("warnings", []).append("Le quité a la audiencia copiada lo que Meta ya no acepta: "
                                                  f"{', '.join(gone)}. A quién le habla no cambia.")
        targeting_from = f"copiada de «{src.get('name')}»"
    else:
        ctry = (country or (s.meta_lab_country if s.meta_lab else "") or "").strip().upper()
        if not ctry:
            sug = saved_audience(s)
            if sug:
                out["suggested_audience"] = sug
                missing.append("Es un cliente de cero: ¿uso su público guardado (suggested_audience) como audiencia? "
                               "Con su «sí», pásalo en audience (puede sumar intereses).")
            else:
                missing.append("¿A quién le hablamos? Es un cliente de cero (sin conjunto anterior): dime lugares, "
                               "edades, género e intereses (audience), o al menos el país (country). Si quiere, lo "
                               "guardo como su público (save_audience_targets).")
        targeting = {"geo_locations": {"countries": [ctry or "PE"]}, "age_min": 18}
        targeting_from = f"país {ctry or '?'}, 18+ (cliente de cero)"
    if not (audience and audience.get("advantage_audience") is not None and advantage_audience is None):
        targeting = set_advantage(targeting, adv_pref)
    out["audience_used"] = describe(targeting)
    if _adv(targeting) is None:
        out["advantage_ask"] = ("¿Advantage+ audiencia prendido o apagado? " + ADVANTAGE_RISK + " Si el cliente "
                                "siempre lo quiere igual, guárdalo en su perfil: META_ADVANTAGE_AUDIENCE=true/false.")
    elif _adv(targeting):
        out["advantage_risk"] = ADVANTAGE_RISK
    w = advantage_warning(targeting)
    if w:
        out.setdefault("warnings", []).append(w)
    from .lab import PREFIX
    label = c["optimization"].replace("_", " ").title()
    base_name = f"{MONTHS[int(month[5:]) - 1]} {month[:4]} · {c['objective'].replace('OUTCOME_', '').title()}"
    cname = (campaign_name or "").strip() or base_name
    aname = (adset_name or "").strip() or f"{base_name} · {label}"
    if s.meta_lab:
        cname = cname if cname.startswith(PREFIX) else f"{PREFIX} · {cname}"
        aname = aname if aname.startswith(PREFIX) else f"{PREFIX} · {aname}"
    special = camp.get("special_ad_categories") or []
    cparams = {"name": cname[:400], "objective": c["objective"], "status": "PAUSED", "buying_type": "AUCTION",
               "special_ad_categories": special, "is_adset_budget_sharing_enabled": "false"}
    if special and camp.get("special_ad_category_country"):
        cparams["special_ad_category_country"] = camp["special_ad_category_country"]
    aparams = {"name": aname[:400], "optimization_goal": c["optimization"], "billing_event": "IMPRESSIONS",
               "bid_strategy": "LOWEST_COST_WITHOUT_CAP", "daily_budget": minor(daily, currency),
               "targeting": targeting, "start_time": _iso(start, tz, False), "end_time": _iso(last, tz, True),
               "status": "PAUSED"}
    if c["destination"]:
        aparams["destination_type"] = c["destination"]
    if po:
        aparams["promoted_object"] = po
    out["plan"] = {
        "campaign": {"name": cparams["name"], "objective": c["objective"], "special_ad_categories": special,
                     "budget": "en el conjunto (ABO)"},
        "adset": {"name": aparams["name"], "destination": c["destination"], "optimization": c["optimization"],
                  "daily_budget": daily, "currency": currency, "days": days, "from": start.isoformat(),
                  "to": last.isoformat(), "targeting": targeting_from, "promoted_object": po},
        "ads": (f"lanzar-mes pone los anuncios del tracker aquí ({AD_READY[c['destination']]})"
                if c["destination"] in AD_READY else
                f"Vacho todavía no arma anuncios con destino {c['destination']}: créalos en Ads Manager dentro de "
                "este conjunto (o elige otra línea)."),
    }
    if c["destination"] == "WEBSITE" and not (s.meta_launch_link or (s.meta_lab and s.meta_lab_link)):
        out.setdefault("warnings", []).append("Para los anuncios a la web falta META_LAUNCH_LINK en el perfil del "
                                              "cliente (la URL de destino).")
    if c["destination"] == "ON_AD":
        from .lab import leadgen_tos
        out["lead_terms"] = leadgen_tos(meta, s.meta_page_id)
    from .month import local_plan
    plan = local_plan(reg.configs.root, s.client, month)
    if plan and (plan.get("platforms") or {}).get("meta") is not None:
        out["plan_meta"] = plan["platforms"]["meta"]
    if missing:
        out["missing"] = missing
        out["next"] = "Falta esto antes de validar con Meta: pásalo y vuelve a correr."
        return out

    if not execute:
        checks = {}
        try:
            _create_campaign(meta, cparams, validate=True)
            checks["campaign"] = {"ok": True}
        except Rejected as e:
            checks["campaign"] = _rejection(e)
        vc = _validator_campaign(meta, s, c["objective"])
        if vc:
            try:
                meta.create_adset({**aparams, "campaign_id": vc}, validate=True)
                checks["adset"] = {"ok": True}
            except Rejected as e:
                checks["adset"] = _rejection(e)
        else:
            checks["adset"] = {"ok": None, "note": "No hay en la cuenta una campaña con este objetivo para validar el "
                                                   "conjunto antes: Meta lo revisa al crearlo. El laboratorio dice: "
                                                   f"{out['proposal']['lab']['status']}."}
        out["meta_check"] = checks
        out["dry_run"] = True
        bad = [k for k, v in checks.items() if v.get("ok") is False]
        out["next"] = (f"Meta no aceptó {' y '.join(bad)}: arregla lo que dice antes de crear." if bad else
                       "Si está bien, créalo en pausa con confirm=True y un motivo; luego lanzar-mes pone los "
                       "anuncios ahí.")
        return out

    # ---- execute ------------------------------------------------------------------------------
    from .writes.changelog import Changelog
    log = Changelog(reg.configs.root / s.changelog_path, tz)
    base = dict(client=s.client, platform="meta", reason=reason.strip())
    now = datetime.now(ZoneInfo(tz)).isoformat(timespec="seconds")
    prev = st.get("structure") or {}
    if prev.get("adset"):  # the proposal changed after a structure was built: the old one stays paused
        out.setdefault("warnings", []).append(f"Ya había una estructura de {prev.get('combo')} este mes (conjunto "
                                              f"{prev['adset']}): queda en pausa; bórrala en Ads Manager si sobra.")
        st.setdefault("replaced", []).append(prev)
    keep = prev.get("campaign") if prev.get("combo") == c["id"] and not prev.get("adset") else None
    st["structure"] = {"combo": c["id"], "line": line, "destination": c["destination"], "at": now,
                       **({"campaign": keep} if keep else {})}
    try:
        cid = st["structure"].get("campaign")
        if not cid:
            cid = _create_campaign(meta, cparams, validate=False)
            st["structure"]["campaign"] = cid
            la._save_state(sp, st)
            log.append(**base, entity_type="campaign", entity_id=cid, entity_name=cparams["name"],
                       action="launch_create_campaign", field="status", before="", after="PAUSED", status="executed")
            _lab_register(reg, s, cid, "campaign", now)
        aid = meta.create_adset({**aparams, "campaign_id": cid}, validate=False)
    except Rejected as e:
        la._save_state(sp, st)
        raise GuardrailError(f"Meta no aceptó crear la estructura: {e.message}"[:400], platform="Meta") from e
    st["structure"]["adset"] = aid
    st["adset"] = aid  # lanzar-mes reuses it as this month's ad set
    la._save_state(sp, st)
    log.append(**base, entity_type="adset", entity_id=aid, entity_name=aparams["name"], action="launch_create_adset",
               field="status", before="", after="PAUSED", status="executed")
    _lab_register(reg, s, aid, "adset", now)
    stored = meta.get(aid, {"fields": READ_BACK}) or {}
    out["created"] = {"campaign": cid, "adset": aid,
                      "stored": {k: stored.get(k) for k in ("effective_status", "optimization_goal", "destination_type",
                                                            "promoted_object") if stored.get(k)}}
    if stored.get("optimization_goal") and stored["optimization_goal"] != c["optimization"]:
        out.setdefault("warnings", []).append(f"Meta guardó otra optimización: {stored['optimization_goal']}.")
    out["next"] = ("Creado en pausa. Ahora lanzar-mes (launch_meta_month" + (f" con line={line}" if len(lines) > 1 else "")
                   + ") pone los anuncios del tracker en este conjunto. Nada se activa: revísalo y préndelo en Ads "
                   "Manager.")
    return out


def _lab_register(reg, s, object_id: str, kind: str, at: str) -> None:
    """On a lab profile, list it so `vacho lab --archivar` cleans it up."""
    if not s.meta_lab:
        return
    from . import lab
    data = lab.load(reg.configs, s.client)
    data.setdefault("created", []).append({"id": object_id, "type": kind, "from": "lanzar-mes", "at": at})
    lab.save(reg.configs, s.client, data)


def ad_destination(st: dict, adset_id: str) -> tuple[bool, str | None]:
    """For lanzar-mes: (made by the proposal, destination) of the ad set the ads go to."""
    sx = st.get("structure") or {}
    if sx.get("adset") and str(sx["adset"]) == str(adset_id):
        return True, sx.get("destination")
    return False, None


def creative_button(s, destination: str | None) -> tuple[str, str | None, str | None]:
    """→ (call to action, link, problem) for ads in an ad set made from the proposal."""
    if destination == "WHATSAPP":
        return "WHATSAPP_MESSAGE", None, None
    if destination == "WEBSITE":
        link = s.meta_launch_link or (s.meta_lab_link if s.meta_lab else None)
        if not link:
            return "LEARN_MORE", None, "Falta META_LAUNCH_LINK (URL de destino) en el perfil del cliente."
        return "LEARN_MORE", link, None
    if destination in AD_READY:
        return s.meta_launch_cta, None, None
    return s.meta_launch_cta, None, (f"Vacho todavía no arma anuncios con destino {destination}: créalos en Ads "
                                     "Manager dentro del conjunto.")


def saved_audience(s) -> dict | None:
    """The business's audience saved in the client profile (0.56), as an `audience` spec for the user to confirm."""
    from .ages import target as age_target
    from .segments import places_target
    out: dict = {}
    a = age_target(s.target_ages)
    if a:
        out["age_min"], out["age_max"] = a[0], min(a[1], 65)
    if s.target_gender in ("mujeres", "hombres"):
        out["gender"] = s.target_gender
    pl = places_target(s.target_places)
    if pl:
        out["places"] = pl
    return out if out.get("places") else None


def _against_saved(s, targeting: dict) -> list[str]:
    """Where last month's audience differs from the business's saved audience (ages, gender)."""
    from .ages import target as age_target
    out = []
    a = age_target(s.target_ages)
    lo, hi = targeting.get("age_min") or 18, targeting.get("age_max") or 65
    if a and (lo != a[0] or min(hi, 65) != min(a[1], 65)):
        out.append(f"edades {lo}–{hi} y el público guardado es {a[0]}–{min(a[1], 65)}{'+' if a[1] >= 65 else ''}")
    g = {(2,): "mujeres", (1,): "hombres"}.get(tuple(targeting.get("genders") or []), "todos")
    if s.target_gender in ("mujeres", "hombres") and g != s.target_gender:
        out.append(f"género {g} y el público guardado es {s.target_gender}")
    return out

