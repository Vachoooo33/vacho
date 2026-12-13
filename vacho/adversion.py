"""Change titles or texts of ads that already run (0.26).

Meta does not let you edit a creative. Two ways, both start with a NEW creative (same media, page,
identity, button and Advantage+ opt-outs; new texts/titles):
- version (default): a new ad "<name> v2" in the same ad set, PAUSED. The old one keeps its history
  (clean for creative fatigue); a person turns the new one on and pauses the old one.
- swap: the same ad gets the new creative. It goes back to review and can restart learning.
Dry run first, changelog, the ad must be in the client's ad account.
"""
from __future__ import annotations

import copy
import re
from typing import Any

from .errors import GuardrailError, InputError, VachoError

AD_FIELDS = ("id,name,account_id,adset_id,effective_status,creative{id,name,object_story_spec,asset_feed_spec,"
             "degrees_of_freedom_spec}")
MAX_ITEMS = 20
V_RX = re.compile(r"\s+v(\d{1,3})$", re.I)


def version_name(name: str) -> str:
    m = V_RX.search(name)
    return V_RX.sub(f" v{int(m.group(1)) + 1}", name) if m else f"{name} v2"


def _story_media(story: dict) -> dict | None:
    v = story.get("video_data") or {}
    if v.get("video_id"):
        return {"kind": "video", "video_id": v["video_id"], "thumbnail": v.get("image_url") or v.get("image_hash")}
    ld = story.get("link_data") or {}
    if ld.get("image_hash"):
        return {"kind": "image", "hash": ld["image_hash"]}
    return None


def new_creative(cr: dict, name: str, texts: list[str] | None, titles: list[str] | None) -> tuple[dict, dict]:
    """→ (creative params, before/after texts and titles)."""
    from . import launch as la
    story = copy.deepcopy(cr.get("object_story_spec") or {})
    feed = copy.deepcopy(cr.get("asset_feed_spec") or {})
    dof = cr.get("degrees_of_freedom_spec")
    if feed:
        before = {"texts": [b.get("text") for b in feed.get("bodies") or []],
                  "titles": [t.get("text") for t in feed.get("titles") or []]}
        if texts is not None:
            feed["bodies"] = [{"text": t} for t in texts]
        if titles is not None:
            if titles:
                feed["titles"] = [{"text": t} for t in titles]
            else:
                feed.pop("titles", None)
        params: dict[str, Any] = {"name": name[:400], "object_story_spec": story, "asset_feed_spec": feed}
        if dof:
            params["degrees_of_freedom_spec"] = dof
    else:
        vd, ld = story.get("video_data") or {}, story.get("link_data") or {}
        before = {"texts": [x for x in [vd.get("message") or ld.get("message")] if x],
                  "titles": [x for x in [vd.get("title") or ld.get("name")] if x]}
        media = _story_media(story)
        if not media:
            raise InputError("This ad's creative has no video or image I can reuse.", platform="Meta")
        cta = ((vd or ld).get("call_to_action") or {}).get("type") or "WHATSAPP_MESSAGE"
        params = la.build_creative(story.get("page_id"), story.get("instagram_user_id"), name,
                                   texts if texts is not None else before["texts"], media, cta,
                                   titles=titles if titles is not None else before["titles"])
        if dof:
            params["degrees_of_freedom_spec"] = dof
    after = {"texts": texts if texts is not None else before["texts"],
             "titles": titles if titles is not None else before["titles"]}
    return params, {"before": before, "after": after}


def run(reg, client: str | None, items: list[dict], mode: str = "version", execute: bool = False,
        confirm: bool = False, reason: str = "", meta=None) -> dict:
    from . import launch as la
    from .writes.changelog import Changelog
    s = reg.settings(client)
    s.require_meta_writes()
    if mode not in ("version", "swap"):
        raise InputError("mode must be 'version' (new paused ad) or 'swap' (same ad, new creative).")
    if not items or len(items) > MAX_ITEMS:
        raise InputError(f"Give 1 to {MAX_ITEMS} ads.")
    if execute and (not confirm or not (reason or "").strip()):
        raise GuardrailError("Executing needs confirm=True and a reason.", platform="Meta")
    meta = meta or la.LaunchClient(s.meta_write_access_token, s.meta_app_secret, s.meta_api_version,
                                   s.meta_account)
    acc = s.meta_account.removeprefix("act_")
    plan = []
    for it in items:
        ad_id = str(it.get("ad_id") or "")
        texts = it.get("texts")
        titles = it.get("titles")
        if not ad_id.isdigit() or (texts is None and titles is None):
            raise InputError("Each item needs ad_id and texts and/or titles.")
        for label, vals, cap in (("texto", texts, 2200), ("título", titles, la.MAX_TITLE)):
            if vals is not None and (len(vals) > la.MAX_TEXTS or any(not str(v).strip() or len(v) > cap
                                                                     for v in vals)):
                raise InputError(f"Ad {ad_id}: up to {la.MAX_TEXTS} non-empty {label}s of {cap} characters.")
        ad = meta.get(ad_id, {"fields": AD_FIELDS}) or {}
        if str(ad.get("account_id", "")) != acc:
            raise GuardrailError(f"Ad {ad_id} is not in this client's ad account.", platform="Meta")
        new_ad_name = version_name(ad.get("name", ad_id)) if mode == "version" else ad.get("name", "")
        params, diff = new_creative(ad.get("creative") or {}, new_ad_name, texts, titles)
        warn = []
        for n, t in enumerate(diff["after"]["texts"], 1):
            for rx, why in la.SENSITIVE:
                if rx.search(t):
                    warn.append(f"texto {n}: copy sensible en salud ({why})")
                    break
        if mode == "swap":
            warn.append("el anuncio vuelve a revisión y puede reiniciar el aprendizaje")
        plan.append({"ad_id": ad_id, "name": ad.get("name"), "new_ad_name": new_ad_name,
                     "adset_id": ad.get("adset_id"), "status": ad.get("effective_status"), **diff,
                     "warnings": warn, "_params": params})
    report: dict[str, Any] = {"client": s.client, "mode": mode, "run": "execute" if execute else "dry_run",
                              "items": plan, "done": 0}
    if execute:
        log = Changelog(reg.configs.root / s.changelog_path, s.timezone)
        for p in plan:
            try:
                cid = meta.create_creative(p["_params"])
                if mode == "version":
                    new_id = meta.create_ad(p["new_ad_name"], p["adset_id"], cid)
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
            except VachoError as exc:
                p["result"] = f"falló: {str(exc)[:200]}"
                log.append(client=s.client, platform="meta", reason=reason.strip(), entity_type="ad",
                           entity_id=p["ad_id"], entity_name=p["name"] or "", action=f"{mode}_ad", field="creative",
                           before="", after="", status="failed", error=str(exc)[:300])
    for p in plan:
        p.pop("_params", None)
    if mode == "version":
        report["next"] = ("Revisa las versiones nuevas (en pausa) en Ads Manager: prende la nueva y pausa la vieja "
                          "cuando estés conforme.")
    return report
