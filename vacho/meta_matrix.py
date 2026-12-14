"""Vacho's Meta matrix (0.46): what Meta answered when the objectives lab tried each combination on Vacho's own
test ad account. It ships with every version, so the guide starts from tested answers instead of "por validar".

Only Meta-level facts live here: the combo id, Meta's answer, the date, the API version and the mode. No account,
page, campaign or ad set ids and nothing about any client. Refresh it with `vacho lab --matriz` on the lab PC:
that prints the same shape from the local lab results, ready to paste here.

A local lab run (on the user's PC) newer than an entry here wins in the guide.
"""

UPDATED = "2026-12-14"

# combo id -> answer. status: ok (arranca), rejected (rechazado), setup (requiere configuración).
RESULTS: dict[str, dict] = {
    "awareness.none.reach": {"status": "ok"},
    "awareness.none.impressions": {"status": "ok"},
    "awareness.none.ad_recall_lift": {"status": "ok"},
    "awareness.none.thruplay": {"status": "ok"},
    "traffic.messenger.link_clicks": {"status": "ok"},
    "engagement.messenger.conversations": {"status": "ok"},
    "engagement.on_post.post_engagement": {"status": "ok"},
    "engagement.on_video.thruplay": {"status": "ok"},
    "engagement.on_page.page_likes": {"status": "ok"},
    "leads.messenger.lead_generation": {"status": "ok"},
    "leads.on_ad.lead_generation": {"status": "setup", "code": 100, "subcode": 1815089},
    "leads.on_ad.quality_lead": {"status": "setup", "code": 100, "subcode": 1815089},
}
API_VERSION = "v24.0"
DEFAULTS = {"at": UPDATED, "mode": "validar", "api_version": API_VERSION}


def baseline() -> dict[str, dict]:
    """The shipped answers, in the same shape as a local lab result."""
    return {cid: {**DEFAULTS, **r, "source": "vacho"} for cid, r in RESULTS.items()}
