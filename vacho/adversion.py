"""Change titles or texts of ads that already run (0.26).

Meta does not let you edit a creative. Two ways, both start with a NEW creative (same media, page,
identity, button, link and WhatsApp greeting; new texts/titles; every Advantage+ enhancement off):
- version (default): a new ad "<name> v2" in the same ad set, PAUSED. The old one keeps its history
  (clean for creative fatigue); a person turns the new one on and pauses the old one.
- swap: the same ad gets the new creative. It goes back to review and can restart learning.
Dry run first, changelog, the ad must be in the client's ad account.

0.61: up to 100 ads in one go. Ads that already say that are left alone, each one is saved as soon as it is done
(launch/<client>/ediciones.json), so running the same list again only does what is missing.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from .errors import GuardrailError, InputError, RateLimitError, VachoError
from .files import read_json, write_json

AD_FIELDS = ("id,name,account_id,adset_id,effective_status,creative{id,name,object_story_spec,asset_feed_spec,"
             "degrees_of_freedom_spec}")
MAX_ITEMS = 100
BATCH = 50  # Meta reads up to 50 objects in one call
V_RX = re.compile(r"\s+v(\d{1,3})$", re.I)


def version_name(name: str) -> str:
    m = V_RX.search(name)
    return V_RX.sub(f" v{int(m.group(1)) + 1}", name) if m else f"{name} v2"


def new_creative(cr: dict, name: str, texts: list[str] | None, titles: list[str] | None) -> tuple[dict, dict]:
    """→ (creative params, before/after texts and titles). Only the words change: the rest of the ad (media, page,
    button with its link or form, WhatsApp greeting) is sent as it was."""
    from . import launch as la
    story = copy.deepcopy(cr.get("object_story_spec") or {})
    feed = copy.deepcopy(cr.get("asset_feed_spec") or {})
    params: dict[str, Any] = {"name": name[:400], "object_story_spec": story,
                              "degrees_of_freedom_spec": la.all_off(cr.get("degrees_of_freedom_spec"))}
    data = story.get("video_data") or story.get("link_data") or {}
    title_key = "title" if story.get("video_data") else "name"
    if data.get("image_hash") and data.get("image_url"):
        data.pop("image_url")  # Meta returns both and accepts only one
    def options(key: str, own: str) -> list[str]:
        return [x.get("text") for x in feed.get(key) or []] or [x for x in [data.get(own)] if x]
    before = {"texts": options("bodies", "message"), "titles": options("titles", title_key)}
    if not feed and not (data.get("video_id") or data.get("image_hash") or data.get("picture")):
        raise InputError("This ad's creative has no video or image I can reuse.", platform="Meta")
    after = {"texts": texts if texts is not None else before["texts"],
             "titles": titles if titles is not None else before["titles"]}
    if not feed and not after["texts"]:
        raise InputError("A creative needs at least one text.", platform="Meta")
    for own, new in ((("message", texts), (title_key, titles)) if data else ()):  # the first option lives in the ad too
        if new:
            data[own] = new[0]
        elif new is not None:
            data.pop(own, None)
    if feed:
        if texts is not None:
            feed["bodies"] = [{"text": t} for t in texts]
        if titles is not None:
            if titles:
                feed["titles"] = [{"text": t} for t in titles]
            else:
                feed.pop("titles", None)
        params["asset_feed_spec"] = feed
    elif len(after["texts"]) > 1 or len(after["titles"]) > 1:
        params["asset_feed_spec"] = {"bodies": [{"text": t} for t in after["texts"]],
                                     "optimization_type": "DEGREES_OF_FREEDOM",
                                     **({"titles": [{"text": t} for t in after["titles"]]} if after["titles"] else {})}
    return params, {"before": before, "after": after}


def _done_path(root: Path, client: str) -> Path:
    return Path(root) / "launch" / client / "ediciones.json"


def _key(mode: str, ad_id: str, after: dict, params: dict) -> str:
    """Same ad, same words, same piece (its preview URL does not count: Meta signs a new one every time)."""
    story, feed = params["object_story_spec"], params.get("asset_feed_spec") or {}
    data = story.get("video_data") or story.get("link_data") or {}
    piece = [data.get("video_id"), data.get("image_hash"), [v.get("video_id") for v in feed.get("videos") or []],
             [i.get("hash") for i in feed.get("images") or []]]
    return hashlib.sha256(json.dumps([mode, ad_id, after, piece], ensure_ascii=False, sort_keys=True).encode()
                          ).hexdigest()[:20]


def _deleted(meta, ids: list[str]) -> set[str]:
    """Versions made before that the user deleted since: those can be made again."""
    out: set[str] = set()
    for n in range(0, len(ids), BATCH):
        try:
            got = meta.get("", {"ids": ",".join(ids[n:n + BATCH]), "fields": "effective_status"}) or {}
        except RateLimitError:
            raise
        except VachoError:
            continue
        out |= {i for i, a in got.items() if isinstance(a, dict) and a.get("effective_status") in ("DELETED", "ARCHIVED")}
    return out


def _read_ads(meta, ids: list[str]) -> dict[str, dict]:
    """One call per 50 ads when there are many (one by one would use up the account's calls)."""
    if len(ids) <= 5:
        return {i: meta.get(i, {"fields": AD_FIELDS}) or {} for i in ids}
    out: dict[str, dict] = {}
    for n in range(0, len(ids), BATCH):
        part = ids[n:n + BATCH]
        got = meta.get("", {"ids": ",".join(part), "fields": AD_FIELDS}) or {}
        out.update({i: got.get(i) or {} for i in part})
    return out


def _landed(meta, adset_id: str, creative_id: str) -> str | None:
    """The ad that already carries this creative, when an earlier run asked for it and never heard back."""
    rows = meta.read.get_all(f"{adset_id}/ads", {"fields": "id,creative{id}", "limit": 200})
    return next((str(a["id"]) for a in rows if str((a.get("creative") or {}).get("id")) == str(creative_id)), None)


def run(reg, client: str | None, items: list[dict], mode: str = "version", execute: bool = False,
        confirm: bool = False, reason: str = "", meta=None) -> dict:
    """See _run. Executing takes the client's lock before reading what was done: two runs never make the same ad."""
    from .launch_guard import only_one
    started = time.time()
    if not execute:
        return _run(reg, client, items, mode, False, confirm, reason, meta, started)
    with only_one(reg.configs.root, reg.settings(client).client, "cambio de textos"):
        return _run(reg, client, items, mode, True, confirm, reason, meta, started)


def _run(reg, client: str | None, items: list[dict], mode: str, execute: bool, confirm: bool, reason: str, meta,
         started: float) -> dict:
    from . import copy_rules, launch as la
    from .launch_guard import LaunchStopped, stop_path
    from .writes.changelog import Changelog
    s = reg.settings(client)
    s.require_meta_writes()
    if mode not in ("version", "swap"):
        raise InputError("mode must be 'version' (new paused ad) or 'swap' (same ad, new creative).")
    if not items or len(items) > MAX_ITEMS:
        raise InputError(f"Give 1 to {MAX_ITEMS} ads.")
    if execute and (not confirm or not (reason or "").strip()):
        raise GuardrailError("Executing needs confirm=True and a reason.", platform="Meta")
    for it in items:
        ad_id, texts, titles = str(it.get("ad_id") or ""), it.get("texts"), it.get("titles")
        if not ad_id.isdigit() or (texts is None and titles is None):
            raise InputError("Each item needs ad_id and texts and/or titles.")
        for label, vals, cap in (("texto", texts, 2200), ("título", titles, la.MAX_TITLE)):
            if vals is not None and (len(vals) > la.MAX_TEXTS or any(not str(v).strip() or len(v) > cap
                                                                     for v in vals)):
                raise InputError(f"Ad {ad_id}: up to {la.MAX_TEXTS} non-empty {label}s of {cap} characters.")
    ids = [str(it["ad_id"]) for it in items]
    if len(set(ids)) != len(ids):
        raise InputError("The same ad is twice in the list.")
    if meta is None:
        meta = la.LaunchClient(s.meta_write_access_token, s.meta_app_secret, s.meta_api_version, s.meta_account,
                               stop_file=stop_path(reg.configs.root))
        meta.started = started
    acc, rules = s.meta_account.removeprefix("act_"), copy_rules.load(reg.configs.root, s.client)
    dp = _done_path(reg.configs.root, s.client)
    saved = read_json(dp, {})
    ads, plan = _read_ads(meta, ids), []
    for it in items:
        ad_id = str(it["ad_id"])
        ad = ads[ad_id]
        if str(ad.get("account_id", "")) != acc:
            raise GuardrailError(f"Ad {ad_id} is not in this client's ad account.", platform="Meta")
        new_ad_name = version_name(ad.get("name", ad_id)) if mode == "version" else ad.get("name", "")
        params, diff = new_creative(ad.get("creative") or {}, new_ad_name, it.get("texts"), it.get("titles"))
        key = _key(mode, ad_id, diff["after"], params)
        p = {"ad_id": ad_id, "name": ad.get("name"), "new_ad_name": new_ad_name, "adset_id": ad.get("adset_id"),
             "status": ad.get("effective_status"), **diff, "warnings": [], "_params": params, "_key": key}
        if diff["before"] == diff["after"]:
            p["skip"] = "ya dice eso: no lo toco"
        elif mode == "version" and (saved.get(key) or {}).get("ad_id"):
            p["skip"] = f"ya lo hice el {saved[key]['at'][:10]} (anuncio {saved[key]['ad_id']})"
        warn = p["warnings"]
        for n, t in enumerate(diff["after"]["texts"], 1):
            for rx, why in la.SENSITIVE:
                if rx.search(t):
                    warn.append(f"texto {n}: copy sensible en salud ({why})")
                    break
        if mode == "swap":
            warn.append("el anuncio vuelve a revisión y puede reiniciar el aprendizaje")
        p["blocked"] = [] if p.get("skip") else copy_rules.check_ad(rules, diff["after"]["texts"], diff["after"]["titles"])
        plan.append(p)
    clash = copy_rules.check_titles(rules, [{"row": i, "asset": p["name"], "titles": p["after"]["titles"]}
                                            for i, p in enumerate(plan)])
    for i, msgs in clash.items():
        plan[i]["blocked"] += [] if plan[i].get("skip") else msgs
    made = {saved[p["_key"]]["ad_id"]: p for p in plan if str(p.get("skip", "")).startswith("ya lo hice")}
    for i in _deleted(meta, list(made)) if made else ():
        made[i].pop("skip")
        saved.pop(made[i]["_key"])
    todo = [p for p in plan if not p.get("skip")]
    report: dict[str, Any] = {"client": s.client, "mode": mode, "run": "execute" if execute else "dry_run",
                              "items": plan, "to_do": len(todo), "already": len(plan) - len(todo), "done": 0}
    bad = [p for p in todo if p["blocked"]]
    for p in plan:
        if not p["blocked"]:
            p.pop("blocked")
    if execute and bad:
        raise GuardrailError("No cambié nada, hay textos que no cumplen las reglas del cliente: " + "; ".join(
            f"«{p['name']}» {p['blocked'][0]}" for p in bad[:5]), platform="Meta")
    if execute and todo:
        log = Changelog(reg.configs.root / s.changelog_path, s.timezone)

        def keep(p: dict, **what) -> None:
            saved[p["_key"]] = {**saved.get(p["_key"], {}), **what, "at": datetime.now().isoformat(timespec="seconds")}
            write_json(dp, saved)
        for p in todo:
            try:
                cid = (saved.get(p["_key"]) or {}).get("creative_id")
                if not cid:
                    cid = meta.create_creative(p["_params"])
                    keep(p, creative_id=cid)
                if mode == "version":
                    new_id = _landed(meta, p["adset_id"], cid) if (saved.get(p["_key"]) or {}).get("asked") else None
                    if not new_id:
                        keep(p, asked=True)
                        new_id = meta.create_ad(p["new_ad_name"], p["adset_id"], cid)
                    keep(p, ad_id=new_id)
                    p["result"] = {"new_ad_id": new_id, "status": "PAUSED"}
                    action, entity = "new_ad_version", new_id
                else:
                    meta.swap_creative(p["ad_id"], cid)
                    p["result"] = {"creative_id": cid}
                    action, entity = "swap_creative", p["ad_id"]
                report["done"] += 1
                log.append(client=s.client, platform="meta", reason=reason.strip(), entity_type="ad",
                           entity_id=entity, entity_name=p["new_ad_name"], action=action, field="creative",
                           before=(p["ad_id"] if mode == "version" else ""), after=cid, status="executed")
            except LaunchStopped as exc:
                report["stopped"] = str(exc).removeprefix("[Meta] ")
                break
            except VachoError as exc:
                p["result"] = f"falló: {str(exc)[:200]}"
                if la.DEV_MODE_RX.search(str(exc)) and p["_key"] in saved:
                    saved[p["_key"]].pop("asked", None)
                    saved[p["_key"]].pop("creative_id", None)  # made with the app in development: unusable
                    keep(p)
                log.append(client=s.client, platform="meta", reason=reason.strip(), entity_type="ad",
                           entity_id=p["ad_id"], entity_name=p["name"] or "", action=f"{mode}_ad", field="creative",
                           before="", after="", status="failed", error=str(exc)[:300])
                if isinstance(exc, RateLimitError):
                    report["stopped"] = ("Meta limitó las llamadas de la cuenta: paré. Corre la misma lista en 15–30 "
                                         "minutos y solo hago las que faltan.")
                    break
        report["pending"] = len(todo) - report["done"]
    for p in plan:
        p.pop("_params", None)
        p.pop("_key", None)
    if mode == "version":
        report["next"] = ("Revisa las versiones nuevas (en pausa) en Ads Manager: prende la nueva y pausa la vieja "
                          "cuando estés conforme.")
    return report
