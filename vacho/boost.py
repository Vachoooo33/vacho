"""Boost of organic posts from the tracker's "Boost orgánico" tab: ads that use posts already published
on the Page or on Instagram (no upload, no new copy), in the month's video-views ad set, always PAUSED.

Same rules as the monthly launch: dry run first, execute with confirm + reason, ad set copied from last
month's (or one the user names), everything paused, changelog, resumable state, no tracker writes (the
tab is the team's)."""
from __future__ import annotations

import json
import re
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests

from .errors import APIError, GuardrailError, InputError, RateLimitError, VachoError, may_have_landed
from . import launch as la
from .launch_guard import LaunchStopped, only_one, stop_path

TAB = "Boost orgánico"
BOOST_GOALS = {"THRUPLAY", "VIDEO_VIEWS", "TWO_SECOND_CONTINUOUS_VIDEO_VIEWS", "POST_ENGAGEMENT",
               "REACH", "IMPRESSIONS", "AD_RECALL_LIFT"}
VIEW_GOALS = {"THRUPLAY", "VIDEO_VIEWS", "TWO_SECOND_CONTINUOUS_VIDEO_VIEWS"}
COLS = {"mes": ("mes",), "objetivo": ("objetivo",), "asset": ("nombre de asset",),
        "added": ("fecha de anadido",), "end": ("fecha de finalizacion",), "red": ("red social",),
        "link": ("link post", "link")}
FB_ID_RX = [re.compile(r"facebook\.com/(?:reel|watch/?\?v=|[^/]+/videos)/?(\d{6,})"),
            re.compile(r"facebook\.com/watch/?\?v=(\d{6,})"),
            re.compile(r"[?&](?:story_fbid|fbid|v)=(\d{6,})"),
            re.compile(r"facebook\.com/[^/]+/posts/(\d{6,})")]
FB_SHARE_RX = re.compile(r"facebook\.com/share/|fb\.watch/")
IG_RX = re.compile(r"instagram\.com/(?:[^/]+/)?(?:reel|reels|p|tv)/([A-Za-z0-9_-]+)")


def _cols(header: list[str]) -> dict[str, int]:
    out = {}
    for i, h in enumerate(header):
        p = la._plain(h).rstrip(":").strip()
        for k, words in COLS.items():
            if k not in out and any(p.startswith(w) for w in words):
                out[k] = i
                break
    return out


def month_rows(values: list[list[str]], month: str) -> list[dict]:
    """Rows whose 'Mes' is the month (and whose added date, if any, is in its year)."""
    y, m = int(month[:4]), int(month[5:7])
    hi = next((i for i, r in enumerate(values[:10]) if "link" in " ".join(la._plain(c) for c in r)
               and any(la._plain(c) == "mes" for c in r)), None)
    if hi is None:
        raise InputError(f"No encuentro la cabecera (Mes … Link post) en la pestaña '{TAB}'.")
    cols = _cols(values[hi])
    if "asset" not in cols or "link" not in cols:
        raise InputError("La pestaña de boost necesita las columnas 'Nombre de Asset' y 'Link post'.")
    out = []
    for i, r in enumerate(values[hi + 1:], start=hi + 2):
        cell = lambda k: (r[cols[k]] if k in cols and cols[k] < len(r) else "").strip()  # noqa: E731
        if la._plain(cell("mes")) != la.MONTHS_ES[m - 1]:
            continue
        added = la.parse_date(cell("added"))
        if added and added.year != y:
            continue
        out.append({"row": i, "asset": re.sub(r"\s+", " ", cell("asset")), "link": cell("link"),
                    "red": la._plain(cell("red")), "objetivo": cell("objetivo"), "end": cell("end")})
    return out


def parse_link(link: str) -> dict:
    """→ {'net': 'fb'|'ig', 'id'|'code': …} or {'net': 'fb', 'share': url} or {}."""
    link = (link or "").strip()
    m = IG_RX.search(link)
    if m:
        return {"net": "ig", "code": m.group(1)}
    for rx in FB_ID_RX:
        m = rx.search(link)
        if m:
            return {"net": "fb", "id": m.group(1)}
    if FB_SHARE_RX.search(link):
        return {"net": "fb", "share": link}
    return {}


def _follow_share(url: str, session=None) -> str | None:
    """facebook.com/share/... links only say where they go after a redirect."""
    try:
        r = (session or requests).get(url, allow_redirects=True, timeout=15,
                                      headers={"User-Agent": "Mozilla/5.0"})
        final = str(getattr(r, "url", "") or "")
    except Exception:  # noqa: BLE001
        return None
    p = parse_link(final)
    return p.get("id") if p.get("net") == "fb" else None


def _err(diag: list, what: str, exc: Exception) -> None:
    msg = f"{what}: {str(exc)[:220]}"
    if msg not in diag:
        diag.append(msg)


def _fb_story(reader, page_id: str, obj_id: str, diag: list) -> str | None:
    """'<page>_<post>' of a Page post or reel, checked against the API."""
    cands = []
    try:
        got = reader.get(obj_id, {"fields": "post_id,permalink_url"}) or {}
        if got.get("post_id"):
            cands.append(str(got["post_id"]))
    except VachoError as exc:
        _err(diag, "leer el video o reel", exc)
    cands.append(obj_id)
    for c in cands:
        sid = c if "_" in c else f"{page_id}_{c}"
        if not sid.startswith(f"{page_id}_"):
            continue
        try:
            got = reader.get(sid, {"fields": "id"}) or {}
        except VachoError as exc:
            _err(diag, "leer el post de la página", exc)
            continue
        if got.get("id"):
            return str(got["id"])
    return None


def _scan_page(reader, page_id: str, ids: set[str], diag: list, pages: int = 5) -> dict[str, str]:
    """video/reel id → '<page>_<post>' by reading the Page's newest posts and reels."""
    found: dict[str, str] = {}
    edges = (("video_reels", "id,post_id,permalink_url"),
             ("published_posts", "id,permalink_url,attachments{target{id},url}"))
    for edge, fields in edges:
        if ids <= set(found):
            break
        try:
            page = reader.get(f"{page_id}/{edge}", {"fields": fields, "limit": 100}) or {}
        except VachoError as exc:
            _err(diag, f"leer {edge} de la página", exc)
            continue
        for _ in range(pages):
            for x in page.get("data") or []:
                blob = json.dumps(x)
                for vid in ids - set(found):
                    if x.get("id") == vid and x.get("post_id"):
                        pid = str(x["post_id"])
                        found[vid] = pid if "_" in pid else f"{page_id}_{pid}"
                    elif edge == "published_posts" and vid in blob:
                        found[vid] = str(x["id"])
            nxt = (page.get("paging") or {}).get("next")
            if not nxt or ids <= set(found):
                break
            try:
                page = reader.get(nxt) or {}
            except VachoError:
                break
    return found


def _ig_media(reader, ig_ids: list[str], codes: set[str], diag: list, pages: int = 6) -> dict[str, dict]:
    """shortcode → {'id', 'ig'} over the connected Instagram accounts (newest 600 posts each)."""
    found: dict[str, dict] = {}
    for ig in ig_ids:
        if codes <= set(found):
            break
        try:
            page = reader.get(f"{ig}/media", {"fields": "id,shortcode,permalink", "limit": 100}) or {}
        except VachoError as exc:
            _err(diag, f"leer los posts de Instagram {ig}", exc)
            continue
        for _ in range(pages):
            for md in page.get("data") or []:
                code = md.get("shortcode") or (IG_RX.search(md.get("permalink") or "") or [None, None])[1]
                if code in codes and code not in found:
                    found[code] = {"id": str(md["id"]), "ig": str(ig)}
            nxt = (page.get("paging") or {}).get("next")
            if not nxt or codes <= set(found):
                break
            try:
                page = reader.get(nxt) or {}
            except VachoError:
                break
    return found


def _boost_adsets(meta, s) -> list[dict]:
    sets = meta.read.get_all(f"{s.meta_account}/adsets",
                             {"fields": "id,name,account_id,campaign_id,created_time,effective_status,"
                                        "optimization_goal", "limit": 200})
    acc = s.meta_account.removeprefix("act_")
    sets = [a for a in sets if str(a.get("account_id", acc)) == acc and a.get("optimization_goal") in BOOST_GOALS]
    sets.sort(key=lambda a: a.get("created_time", ""), reverse=True)
    return sets


def build_creative(asset: str, post: dict, page_id: str, ig_default: str | None) -> dict:
    """Creative that uses the published post as is (Meta shows its likes and comments)."""
    if post["net"] == "ig":
        return {"name": asset[:400], "object_id": str(page_id), "instagram_user_id": post["ig"],
                "source_instagram_media_id": post["media_id"]}
    out = {"name": asset[:400], "object_story_id": post["story_id"]}
    if ig_default:
        out["instagram_user_id"] = str(ig_default)
    return out


def state_path(root, client: str, month: str):
    return Path(root) / "launch" / client / f"{month}.boost.state.json"


def run(reg, client: str | None = None, month: str | None = None, execute: bool = False,
        confirm: bool = False, reason: str = "", google=None, meta=None, tab: str = TAB,
        source_adset_id: str | None = None, target_adset_id: str | None = None,
        adset_name: str | None = None, daily_budget: float | None = None, share_session=None,
        per_post: bool = False, adset_template: str | None = None) -> dict:
    """See _run. Executing runs one at a time per client, and can be stopped (launch_guard, 0.61)."""
    how = dict(google=google, meta=meta, tab=tab, source_adset_id=source_adset_id, target_adset_id=target_adset_id,
               adset_name=adset_name, daily_budget=daily_budget, share_session=share_session, per_post=per_post,
               adset_template=adset_template, started=time.time())
    if not execute:
        return _run(reg, client, month, False, confirm, reason, **how)
    with only_one(reg.configs.root, reg.settings(client).client, "boost de publicaciones"):
        return _run(reg, client, month, True, confirm, reason, **how)


def _run(reg, client: str | None, month: str | None, execute: bool, confirm: bool, reason: str, google=None, meta=None,
         tab: str = TAB, source_adset_id: str | None = None, target_adset_id: str | None = None,
         adset_name: str | None = None, daily_budget: float | None = None, share_session=None, per_post: bool = False,
         adset_template: str | None = None, started: float | None = None) -> dict:
    """per_post: one ad set per row (copies of source_adset_id, named with adset_template, the daily budget
    split evenly), like a campaign with one ThruPlay ad set per post. Without it, all ads in one ad set."""
    s = reg.settings(client)
    s.require_tracker()
    tz = s.timezone
    month = month or datetime.now(ZoneInfo(tz)).strftime("%Y-%m")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        raise InputError("month must be YYYY-MM.")
    if source_adset_id and target_adset_id:
        raise InputError("Give source_adset_id (copy it) or target_adset_id (use it), not both.")
    if execute:
        s.require_meta_launch()
        if not confirm or not (reason or "").strip():
            raise GuardrailError("Executing needs confirm=True and a reason (it goes to the changelog). "
                                 "Run the dry run first and review it.", platform="Meta")
    http = google or la.google_session(s)
    rows = month_rows(la.Tracker(http, s.tracker_sheet_id, tab).values(), month)
    report: dict[str, Any] = {"client": s.client, "month": month, "tab": tab, "kind": "boost",
                              "mode": "boost_execute" if execute else "boost_dry_run", "rows": [],
                              "adset": None, "created": [], "questions": []}
    if not rows:
        report["questions"].append(f"La pestaña '{tab}' no tiene filas de {la.MONTHS_ES[int(month[5:]) - 1]}.")
        return la._save_report(reg, s, report)
    if meta is None and s.meta_write_access_token and s.meta_ad_account_id:
        meta = la.LaunchClient(s.meta_write_access_token, s.meta_app_secret, s.meta_api_version, s.meta_account,
                               stop_file=stop_path(reg.configs.root))
        meta.started = started or meta.started
    if meta is None:
        report["questions"].append("Sin token de escritura de Meta: solo leí la pestaña.")
        report["rows"] = rows
        return la._save_report(reg, s, report)

    # ---- posts --------------------------------------------------------------------------------
    from .brief import _identities
    ig_ids = [str(s.meta_ig_user_id)] if s.meta_ig_user_id else []
    ig_ids += [i["id"] for i in _identities(meta, s) if i["id"] not in ig_ids]
    diag: list[str] = []
    report["diagnostics"] = diag
    reader = meta
    if hasattr(meta, "page_reader"):
        try:
            reader = meta.page_reader(s.meta_page_id) or meta
            if reader is meta:
                diag.append("Meta no dio el token de la página: el usuario de Vacho necesita la página asignada "
                            "en Business Manager (con permiso de contenido)")
        except VachoError as exc:
            _err(diag, "pedir el token de la página", exc)
    parsed = [(r, parse_link(r["link"])) for r in rows]
    media = _ig_media(reader, ig_ids, {p["code"] for _, p in parsed if p.get("net") == "ig"}, diag)
    fb_ids = {}
    for r, p in parsed:
        if p.get("net") == "fb":
            oid = p.get("id") or _follow_share(p["share"], share_session)
            if oid:
                fb_ids[r["row"]] = oid
    stories = {oid: _fb_story(reader, s.meta_page_id, oid, diag) for oid in set(fb_ids.values())}
    missing = {o for o, sid in stories.items() if not sid}
    if missing:
        stories.update(_scan_page(reader, s.meta_page_id, missing, diag))
    names = {}
    for r, _ in parsed:
        names[la._plain(r["asset"])] = names.get(la._plain(r["asset"]), 0) + 1
    for r, p in parsed:
        c = {**r, "post": None, "issues": []}
        net = p.get("net")
        if r["red"] and net and not r["red"].startswith({"fb": "face", "ig": "insta"}[net]):
            c["issues"].append(f"la red dice {r['red']} y el link es de {'Facebook' if net == 'fb' else 'Instagram'}")
        if not r["asset"]:
            c["issues"].append("sin nombre de asset")
        if net == "ig":
            hit = media.get(p["code"])
            if hit:
                c["post"] = {"net": "ig", "media_id": hit["id"], "ig": hit["ig"]}
            else:
                c["issues"].append("no encuentro ese post en las cuentas de Instagram conectadas (¿es de otra "
                                   "cuenta o tiene más de 600 posts encima?)")
        elif net == "fb":
            oid = fb_ids.get(r["row"])
            sid = stories.get(oid) if oid else None
            if sid:
                c["post"] = {"net": "fb", "story_id": sid}
            else:
                c["issues"].append("no pude abrir ese link: pega el link completo del post o reel "
                                   "(facebook.com/reel/<número>)" if not oid else
                                   "ese post no es de la página del cliente o no lo encuentro")
        else:
            c["issues"].append("el link no es de un post de Facebook ni de Instagram")
        c["name"] = r["asset"] + ((" - FB" if net == "fb" else " - IG") if names[la._plain(r["asset"])] > 1 else "")
        c["ready"] = bool(c["post"]) and not c["issues"]
        report["rows"].append(c)
    goals = {la._plain(r["objetivo"]) for r in rows if r["objetivo"]}

    if per_post:
        return _per_post(reg, s, meta, report, month, execute, reason, source_adset_id, daily_budget,
                         adset_template or DEFAULT_TEMPLATE)

    # ---- ad set -------------------------------------------------------------------------------
    sp = state_path(reg.configs.root, s.client, month)
    st = la._load_state(sp)
    st.setdefault("rows", {})
    y, m = int(month[:4]), int(month[5:7])
    sets = _boost_adsets(meta, s)
    if st.get("adset") and not target_adset_id:
        target_adset_id = st["adset"]
    if target_adset_id:
        cur = la._own_adset(meta, s, target_adset_id)
        report["adset"] = {"existing": cur, "copy_from": None, "new_name": None}
    else:
        src = la._own_adset(meta, s, source_adset_id) if source_adset_id else \
            next((a for a in sets if la.MONTHS_ES[(m - 2) % 12] in la._plain(a.get("name"))), None)
        cur = None if source_adset_id else \
            next((a for a in sets if la.MONTHS_ES[m - 1] in la._plain(a.get("name"))), None)
        if cur:
            report["adset"] = {"existing": {"id": cur["id"], "name": cur["name"]}, "copy_from": None,
                               "new_name": None}
        elif src:
            from .naming import next_name
            name = (adset_name or "").strip() or next_name(src["name"], month, [a.get("name", "") for a in sets])
            if name == src["name"]:
                name = None
            report["adset"] = {"existing": None, "copy_from": {"id": src["id"], "name": src["name"]},
                               "new_name": name}
            if not name:
                report["questions"].append(f"¿Con qué nombre creo la copia de «{src['name']}»? Pásalo en adset_name.")
        else:
            report["adset_candidates"] = [{k: a.get(k) for k in ("id", "name", "optimization_goal",
                                                                 "effective_status")} for a in sets[:5]]
            report["questions"].append("No encontré el conjunto de boost del mes pasado por su nombre. Elige uno "
                                       "de adset_candidates: source_adset_id para copiarlo (con adset_name) o "
                                       "target_adset_id para usar uno que ya existe.")
    a = report["adset"] or {}
    ref = a.get("existing") or a.get("copy_from")
    if ref:
        try:
            info = meta.get(ref["id"], {"fields": "optimization_goal,daily_budget,lifetime_budget"}) or {}
        except VachoError:
            info = {}
        report["adset"]["optimization_goal"] = info.get("optimization_goal")
        report["adset"]["daily_budget_minor"] = info.get("daily_budget")
        if goals and any("view" in g or "vista" in g for g in goals) and \
                info.get("optimization_goal") not in VIEW_GOALS | {None}:
            report["questions"].append(f"La pestaña pide Video Views y el conjunto optimiza "
                                       f"{info.get('optimization_goal')}: revisa que sea el conjunto correcto.")
    existing_names = set()
    if a.get("existing"):
        try:
            existing_names = {x.get("name", "") for x in meta.read.get_all(f"{a['existing']['id']}/ads",
                                                                          {"fields": "name", "limit": 200})}
        except VachoError as exc:
            if execute:
                raise GuardrailError("No pude leer los anuncios del conjunto para no duplicar: no creo nada.",
                                     platform="Meta") from exc
    for c in report["rows"]:
        if c["ready"] and (c["name"] in existing_names or st["rows"].get(str(c["row"]), {}).get("ad_id")):
            c["ready"], c["result"] = False, "ya existe"
    ready = [c for c in report["rows"] if c["ready"]]
    report["summary"] = {"rows": len(rows), "ready": len(ready),
                         "with_issues": sum(1 for c in report["rows"] if c["issues"])}
    if not execute or not ready or not report["adset"] or \
            not (a.get("existing") or (a.get("copy_from") and a.get("new_name"))):
        return la._save_report(reg, s, report)

    # ---- execute ------------------------------------------------------------------------------
    from .writes.changelog import Changelog
    from . import brief as brief_mod
    log = Changelog(reg.configs.root / s.changelog_path, tz)
    base = dict(client=s.client, platform="meta", reason=reason.strip())
    adset_id = (a.get("existing") or {}).get("id")
    if not adset_id and st.get("asked"):
        adset_id = la.lost_copy(meta, s.meta_account, st["asked"])
        if adset_id:
            st.update(adset=adset_id, half={"name": st["asked"]["name"], "budget": st["asked"]["budget"]})
        st.pop("asked")
        la._save_state(sp, st)
    if not adset_id:
        src = a["copy_from"]
        start = la._tz_iso(date.today(), tz, end=False)
        last = max((la.parse_date(c["end"]) for c in ready if la.parse_date(c["end"])), default=None) or \
            date(y, m, 28)
        end = la._tz_iso(last, tz, end=True)
        try:
            sb = meta.get(src["id"], {"fields": "daily_budget,lifetime_budget"}) or {}
        except VachoError:
            sb = {}
        lifetime = int(float(sb.get("lifetime_budget") or 0)) > 0
        if lifetime and not daily_budget:
            raise GuardrailError("El conjunto de base usa presupuesto total: pasa daily_budget (Vacho lo crea con "
                                 "presupuesto diario en vez de arrastrar el total).", platform="Meta")
        st["asked"] = {**la.asked_copy(src["id"], a["new_name"]), "budget": daily_budget}
        la._save_state(sp, st)
        try:
            if lifetime:
                raise _Create()
            adset_id = meta.copy_adset(src["id"], start, end)
            st.update(adset=adset_id, half={"name": a["new_name"], "budget": daily_budget})
            st.pop("asked")
            la._save_state(sp, st)
            action = "boost_copy_adset"
        except (VachoError, _Create) as exc:
            if not isinstance(exc, _Create) and not la.must_recreate(exc):
                if not may_have_landed(exc):
                    st.pop("asked", None)
                    la._save_state(sp, st)
                raise
            cfg = meta.get(src["id"], {"fields": la.LaunchClient.RECREATE_FIELDS}) or {}
            if str(cfg.get("account_id", "")) != s.meta_account.removeprefix("act_"):
                raise GuardrailError("The source ad set is not in this client's ad account.", platform="Meta")
            minor = None
            if lifetime:
                cur_ = _currency(meta, s)
                minor = brief_mod.to_minor(daily_budget, cur_)
            adset_id = meta.create_adset_like(cfg, a["new_name"], start, end, minor,
                                              la._new_attribution(cfg.get("attribution_spec")))
            st["adset"] = adset_id
            st.pop("asked", None)
            la._save_state(sp, st)
            action = "boost_recreate_adset"
            report["questions"].append("Meta no aceptó copiar el conjunto por su atribución: lo recreé igual con "
                                       "1 día después del clic.")
        log.append(**base, entity_type="adset", entity_id=adset_id, entity_name=a["new_name"], action=action,
                   field="copy", before=src["id"], after="PAUSED", status="executed")
    if st.get("half") and st.get("adset") == adset_id:  # a fresh copy, or one left half done by a stop: name and budget
        half = st["half"]
        meta.rename(adset_id, half["name"])
        if half["budget"]:
            cur_ = _currency(meta, s)
            meta.set_copy_budget(adset_id, brief_mod.to_minor(half["budget"], cur_))
            log.append(**base, entity_type="adset", entity_id=adset_id, entity_name=half["name"],
                       action="boost_set_budget", field="daily_budget", before="copy", after=str(half["budget"]),
                       status="executed")
        st.pop("half")
        la._save_state(sp, st)
    report["adset"]["id"] = adset_id
    for c in ready:
        rs = st["rows"].setdefault(str(c["row"]), {})
        try:
            if not rs.get("creative_id"):
                rs["creative_id"] = meta.create_creative(build_creative(c["name"], c["post"], s.meta_page_id,
                                                                        s.meta_ig_user_id))
                la._save_state(sp, st)
            rs["ad_id"] = meta.create_ad(c["name"], adset_id, rs["creative_id"])
            la._save_state(sp, st)
            log.append(**base, entity_type="ad", entity_id=rs["ad_id"], entity_name=c["name"],
                       action="boost_create_ad", field="status", before="", after="PAUSED", status="executed")
            try:
                rs["preview"] = meta.get(rs["ad_id"], {"fields": "preview_shareable_link"}).get(
                    "preview_shareable_link")
            except VachoError:
                rs["preview"] = None
            la._save_state(sp, st)
            c["result"] = "creado en pausa"
            report["created"].append({"row": c["row"], "name": c["name"], "ad_id": rs["ad_id"],
                                      "preview": rs.get("preview")})
        except VachoError as exc:
            c["result"] = f"falló: {str(exc)[:200]}"
            log.append(**base, entity_type="ad", entity_id="", entity_name=c["name"], action="boost_create_ad",
                       field="status", before="", after="", status="failed", error=str(exc)[:300])
            if isinstance(exc, LaunchStopped):
                report["questions"].append(str(exc).removeprefix("[Meta] "))
                break
            if isinstance(exc, RateLimitError) or la.DEV_MODE_RX.search(str(exc)):
                report["questions"].append("Meta frenó la corrida (límite de llamadas o app en desarrollo): paré. "
                                           "Lo hecho quedó guardado; reintenta y Vacho sigue donde quedó.")
                break
    report["questions"].append("Revisa los previews y prende el conjunto y los anuncios en Ads Manager (Vacho no "
                               "activa nada).")
    return la._save_report(reg, s, report)


def _currency(meta, s) -> str:
    """Never guessed: a wrong one puts budgets 100 times too high in currencies without cents."""
    code = (meta.get(s.meta_account, {"fields": "currency"}) or {}).get("currency")
    if not code:
        raise APIError("No pude leer la moneda de la cuenta: no pongo presupuestos a ciegas.", platform="Meta")
    return str(code)


class _Create(Exception):
    """Create the ad set from the source's settings instead of copying it."""


DEFAULT_TEMPLATE = "Boost {MES} | ThruPlay | {asset} | Q{T}{AAAA} {MES3}"


def adset_name_for(template: str, month: str, asset: str) -> str:
    m = int(month[5:7])
    t = la.fill_month(template, month).replace("{MES3}", la.MONTHS_ES[m - 1][:3].upper()) \
        .replace("{T}", str((m - 1) // 3 + 1)).replace("{asset}", asset)
    return re.sub(r"\s+", " ", t).strip()[:400]


def _per_post(reg, s, meta, report: dict, month: str, execute: bool, reason: str,
              source_adset_id: str | None, daily_budget: float | None, template: str) -> dict:
    from .writes.changelog import Changelog
    from . import brief as brief_mod
    tz = s.timezone
    sp = state_path(reg.configs.root, s.client, month)
    st = la._load_state(sp)
    st.setdefault("rows", {})
    sets = _boost_adsets(meta, s)
    src = la._own_adset(meta, s, source_adset_id) if source_adset_id else \
        next((a for a in sets if a.get("optimization_goal") in VIEW_GOALS), None)
    if not src:
        report["adset_candidates"] = [{k: a.get(k) for k in ("id", "name", "optimization_goal", "effective_status")}
                                      for a in sets[:8]]
        report["questions"].append("¿Qué conjunto ThruPlay copio para cada post? Pásalo en source_adset_id.")
        return la._save_report(reg, s, report)
    by_name = {a.get("name"): a for a in sets}
    ready = [c for c in report["rows"] if c["ready"]]
    for c in ready:
        rs = st["rows"].get(str(c["row"]), {})
        c["adset_name"] = adset_name_for(template, month, c["name"])
        hit = rs.get("adset") or (by_name.get(c["adset_name"]) or {}).get("id")
        c["adset_existing"] = hit
        if rs.get("ad_id"):
            c["ready"], c["result"] = False, "ya existe"
        elif hit:
            try:
                names = {x.get("name") for x in meta.read.get_all(f"{hit}/ads", {"fields": "name", "limit": 50})}
            except VachoError as exc:
                if execute:
                    raise GuardrailError("No pude leer los anuncios de un conjunto para no duplicar: no creo nada.",
                                         platform="Meta") from exc
                names = set()
            if c["name"] in names:
                c["ready"], c["result"] = False, "ya existe"
    ready = [c for c in ready if c["ready"]]
    new_sets = [c for c in ready if not c["adset_existing"]]
    per = round(daily_budget / len(new_sets), 2) if daily_budget and new_sets else None
    cut, still = st.get("split") or {}, {c["row"] for c in new_sets}
    resumed = bool(per and cut.get("total") == daily_budget and still <= set(cut["rows"]))
    if resumed:
        per = cut["each"]  # the rest of a run that was cut: the same share, or the total would grow
    report["adset"] = {"mode": "per_post", "copy_from": {"id": src["id"], "name": src["name"]},
                       "template": template, "new_adsets": len(new_sets), "daily_budget_each": per,
                       "daily_budget_total": daily_budget}
    report["summary"] = {"rows": len(report["rows"]), "ready": len(ready),
                         "with_issues": sum(1 for c in report["rows"] if c["issues"])}
    if per is not None and per < 4:
        report["questions"].append(f"{per}/día por conjunto es muy poco para ThruPlay: Meta puede no entregar.")
    try:
        sb = meta.get(src["id"], {"fields": "daily_budget,lifetime_budget"}) or {}
    except VachoError:
        sb = {}
    lifetime = int(float(sb.get("lifetime_budget") or 0)) > 0
    report["adset"]["source_budget"] = "total (lifetime)" if lifetime else "diario"
    if lifetime:
        # a copy would carry last month's lifetime budget into the new dates: create the ad sets instead,
        # with the same settings and a daily budget
        report["questions"].append("El conjunto de base usa presupuesto total: Vacho no lo copia (arrastraría ese "
                                   "total a las fechas nuevas) sino que crea cada conjunto igual, con presupuesto "
                                   "diario." + ("" if per else " Falta daily_budget."))
        if execute and not per:
            raise GuardrailError("El conjunto de base usa presupuesto total: pasa daily_budget (total por día, se "
                                 "reparte entre los conjuntos).", platform="Meta")
    if not execute or not ready:
        return la._save_report(reg, s, report)
    if per and not resumed:
        st["split"] = {"total": daily_budget, "each": per, "rows": sorted(still)}
        la._save_state(sp, st)

    log = Changelog(reg.configs.root / s.changelog_path, tz)
    base = dict(client=s.client, platform="meta", reason=reason.strip())
    owed = any((st["rows"].get(str(c["row"])) or {}).get(k) for c in ready for k in ("half", "asked"))
    currency = None
    if per or owed:
        currency = _currency(meta, s)
    y, m = int(month[:4]), int(month[5:7])
    for c in ready:
        rs = st["rows"].setdefault(str(c["row"]), {})
        try:
            adset_id = rs.get("adset") or c["adset_existing"]
            if not adset_id and rs.get("asked"):
                adset_id = la.lost_copy(meta, s.meta_account, rs["asked"],
                                        {str(x.get("adset")) for x in st["rows"].values()})
                if adset_id:
                    rs.update(adset=adset_id, half={"name": rs["asked"]["name"], "budget": rs["asked"]["budget"]})
                rs.pop("asked")
                la._save_state(sp, st)
            if not adset_id:
                start = la._tz_iso(date.today(), tz, end=False)
                end = la._tz_iso(la.parse_date(c["end"]) or date(y, m, 28), tz, end=True)
                rs["asked"] = {**la.asked_copy(src["id"], c["adset_name"]), "budget": per}
                la._save_state(sp, st)
                try:
                    if lifetime:
                        raise _Create()
                    adset_id = meta.copy_adset(src["id"], start, end)
                    rs.update(adset=adset_id, half={"name": c["adset_name"], "budget": per})
                    rs.pop("asked")
                    la._save_state(sp, st)
                except (VachoError, _Create) as exc:
                    if not isinstance(exc, _Create) and not la.must_recreate(exc):
                        if not may_have_landed(exc):
                            rs.pop("asked", None)
                            la._save_state(sp, st)
                        raise
                    cfg = meta.get(src["id"], {"fields": la.LaunchClient.RECREATE_FIELDS}) or {}
                    if str(cfg.get("account_id", "")) != s.meta_account.removeprefix("act_"):
                        raise GuardrailError("The source ad set is not in this client's ad account.",
                                             platform="Meta")
                    adset_id = meta.create_adset_like(cfg, c["adset_name"], start, end,
                                                      brief_mod.to_minor(per, currency) if per else None,
                                                      la._new_attribution(cfg.get("attribution_spec")))
                    rs["adset"], rs["budget_set"] = adset_id, bool(per)
                    rs.pop("asked", None)
                    la._save_state(sp, st)
                log.append(**base, entity_type="adset", entity_id=adset_id, entity_name=c["adset_name"],
                           action="boost_copy_adset", field="copy", before=src["id"], after="PAUSED",
                           status="executed")
            if rs.get("half"):  # a fresh copy, or one left half done by a stop: name and budget
                meta.rename(adset_id, rs["half"]["name"])
                if rs["half"]["budget"]:
                    meta.set_copy_budget(adset_id, brief_mod.to_minor(rs["half"]["budget"], currency))
                    rs["budget_set"] = True
                rs.pop("half")
                la._save_state(sp, st)
            c["adset_id"] = adset_id
            if not rs.get("creative_id"):
                rs["creative_id"] = meta.create_creative(build_creative(c["name"], c["post"], s.meta_page_id,
                                                                        s.meta_ig_user_id))
                la._save_state(sp, st)
            rs["ad_id"] = meta.create_ad(c["name"], adset_id, rs["creative_id"])
            la._save_state(sp, st)
            log.append(**base, entity_type="ad", entity_id=rs["ad_id"], entity_name=c["name"],
                       action="boost_create_ad", field="status", before="", after="PAUSED", status="executed")
            try:
                rs["preview"] = meta.get(rs["ad_id"], {"fields": "preview_shareable_link"}).get(
                    "preview_shareable_link")
            except VachoError:
                rs["preview"] = None
            la._save_state(sp, st)
            c["result"] = "creado en pausa"
            report["created"].append({"row": c["row"], "name": c["name"], "adset": c["adset_name"],
                                      "adset_id": adset_id, "ad_id": rs["ad_id"], "preview": rs.get("preview")})
        except VachoError as exc:
            c["result"] = f"falló: {str(exc)[:200]}"
            log.append(**base, entity_type="ad", entity_id="", entity_name=c["name"], action="boost_create_ad",
                       field="status", before="", after="", status="failed", error=str(exc)[:300])
            if isinstance(exc, LaunchStopped):
                report["questions"].append(str(exc).removeprefix("[Meta] "))
                break
            if isinstance(exc, RateLimitError) or la.DEV_MODE_RX.search(str(exc)):
                report["questions"].append("Meta frenó la corrida: paré. Lo hecho quedó guardado; reintenta y Vacho "
                                           "sigue donde quedó.")
                break
    report["questions"].append("Revisa los previews y prende la campaña, los conjuntos y los anuncios en Ads "
                               "Manager (Vacho no activa nada).")
    return la._save_report(reg, s, report)
