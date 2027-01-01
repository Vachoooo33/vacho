"""New month against last month: same setup? (0.61)

Reads both ad sets and their ads from Meta and lists only what differs: audience, optimisation, destination, bid,
attribution, Page, Instagram, button, WhatsApp greeting and Advantage+ enhancements. Read only.
"""
from __future__ import annotations

import json

from .errors import GuardrailError, InputError, VachoError

FIELDS = ("id,name,account_id,campaign_id,optimization_goal,billing_event,bid_strategy,bid_amount,destination_type,"
          "promoted_object,attribution_spec,targeting,daily_budget,start_time,end_time,status")
SETUP = {"campaign_id": "campaña", "optimization_goal": "optimización", "billing_event": "cobro",
         "bid_strategy": "puja", "bid_amount": "monto de puja", "destination_type": "destino",
         "promoted_object": "página o número de destino", "attribution_spec": "atribución"}
EXPECTED = ("daily_budget", "start_time", "end_time")  # these change every month: shown, not flagged
AD_FIELDS = "id,name,status,creative{title,object_story_spec,asset_feed_spec,degrees_of_freedom_spec}"


def _ads(meta, adset_id: str) -> list[dict]:
    return meta.read.get_all(f"{adset_id}/ads", {"fields": AD_FIELDS, "limit": 100})


def _ad_setup(ad: dict) -> dict:
    cr = ad.get("creative") or {}
    story = cr.get("object_story_spec") or {}
    data = story.get("video_data") or story.get("link_data") or {}
    cta = data.get("call_to_action") or {}
    feats = (cr.get("degrees_of_freedom_spec") or {}).get("creative_features_spec") or {}
    return {"página": story.get("page_id"), "Instagram": story.get("instagram_user_id"), "botón": cta.get("type"),
            "saludo de WhatsApp": "sí" if data.get("page_welcome_message") else "no",
            "mejoras prendidas": ", ".join(sorted(k for k, v in feats.items() if isinstance(v, dict)
                                                  and v.get("enroll_status") == "OPT_IN")) or "ninguna"}


def _values(ads: list[dict], key: str) -> list[str]:
    return sorted({str(_ad_setup(a)[key]) for a in ads})


def compare(meta, account: str, new_id: str, old_id: str) -> dict:
    from .copy_rules import creative_copy, title_key
    from .launch import RETIRED_TARGETING
    if str(new_id) == str(old_id):
        raise InputError("Both ids are the same ad set.", platform="Meta")
    new, old = (meta.get(str(i), {"fields": FIELDS}) or {} for i in (new_id, old_id))
    for a in (new, old):
        if str(a.get("account_id", "")) != account.removeprefix("act_"):
            raise GuardrailError("That ad set is not in this client's ad account.", platform="Meta")
    diff, same = [], []

    def put(name, before, after):
        if json.dumps(before, sort_keys=True) == json.dumps(after, sort_keys=True):
            if before not in (None, "", [], {}):
                same.append(name)
        else:
            diff.append({"what": name, "before": before, "after": after})
    for k, name in SETUP.items():
        put(name, old.get(k), new.get(k))
    to, tn = old.get("targeting") or {}, new.get("targeting") or {}
    for k in sorted((set(to) | set(tn)) - set(RETIRED_TARGETING)):
        put(f"audiencia: {k}", to.get(k), tn.get(k))
    a_new, a_old = _ads(meta, str(new_id)), _ads(meta, str(old_id))
    if a_new and a_old:
        for k in _ad_setup({}):
            put(f"anuncios: {k}", _values(a_old, k), _values(a_new, k))
    titles = [title_key(t) for a in a_new for t in creative_copy(a.get("creative") or {})[1]]
    return {"new": {"id": str(new_id), "name": new.get("name"), "ads": len(a_new),
                    "paused": sum(a.get("status") == "PAUSED" for a in a_new),
                    "repeated_titles": len(titles) - len(set(titles))},
            "old": {"id": str(old_id), "name": old.get("name"), "ads": len(a_old)},
            "different": diff, "same": same,
            "changes_every_month": {k: {"before": old.get(k), "after": new.get(k)} for k in EXPECTED},
            "in_words": "Misma configuración que el mes anterior." if not diff else
            f"{len(diff)} diferencia{'s' * (len(diff) > 1)} con el mes anterior: {', '.join(d['what'] for d in diff[:8])}."}


def tool(reg, client: str | None, month: str | None = None, new_adset_id: str | None = None,
         old_adset_id: str | None = None, line: int | None = None, meta=None) -> dict:
    from . import launch as la
    from datetime import datetime
    from zoneinfo import ZoneInfo
    s = reg.settings(client)
    s.require_meta()
    month = month or datetime.now(ZoneInfo(s.timezone)).strftime("%Y-%m")
    st = la._load_state(la.state_path(reg.configs.root, s.client, month, line))
    new_id, old_id = new_adset_id or st.get("adset"), old_adset_id or st.get("source")
    meta = meta or la.LaunchClient(s.meta_access_token, s.meta_app_secret, s.meta_api_version, s.meta_account)
    if not (new_id and old_id):
        src, cur = la._find_adsets(meta, s, month)
        new_id, old_id = new_id or (cur or {}).get("id"), old_id or (src or {}).get("id")
    if not (new_id and old_id):
        raise InputError("I could not tell which two ad sets to compare: give new_adset_id and old_adset_id.",
                         platform="Meta")
    return {"client": s.client, "month": month, **compare(meta, s.meta_account, new_id, old_id)}


def after_launch(meta, account: str, new_id: str, old_id: str | None) -> dict | None:
    """At the end of a launch; never fails it."""
    if not old_id:
        return None
    try:
        return compare(meta, account, new_id, old_id)
    except (VachoError, AttributeError, TypeError) as exc:
        return {"error": str(exc)[:200]}
