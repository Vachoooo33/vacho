"""Vacho's Meta matrix (0.46): what Meta answered when the objectives lab tried each combination on Vacho's own
test ad account. It ships with every version, so the guide starts from tested answers instead of "por validar".

Only Meta-level facts live here: the combo id, Meta's answer, the date, the API version and the mode. No account,
page, campaign or ad set ids and nothing about any client. Refresh it with `vacho lab --matriz` on the lab PC:
that prints the same shape from the local lab results, ready to paste here.

A local lab run (on the user's PC) newer than an entry here wins in the guide.
"""

UPDATED = "2026-12-15"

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
    # 2026-12-14, second run: pixel, link and a personal WhatsApp number linked to the page
    "traffic.website.link_clicks": {"status": "ok"},
    "traffic.website.landing_page_views": {"status": "ok"},
    "leads.website.offsite_conversions": {"status": "ok"},
    "sales.website.offsite_conversions": {"status": "ok"},
    "traffic.whatsapp.link_clicks": {"status": "ok"},  # WhatsApp Business, 4th run
    "engagement.whatsapp.conversations": {"status": "ok"},  # WhatsApp Business, 4th run
    "leads.whatsapp.conversations": {"status": "ok"},  # WhatsApp Business, 4th run
    "sales.whatsapp.conversations": {"status": "ok"},  # WhatsApp Business, 4th run
    "sales.website.value": {"status": "setup", "code": 100, "subcode": 2446146},
    "leads.whatsapp.messaging_appointment_conversion": {
        "status": "rejected", "code": 100, "subcode": 2490408,
        "message": "El objetivo de rendimiento no está disponible con este objetivo de campaña, también con "
                   "WhatsApp Business. Usa conversaciones; Meta podría habilitarlo solo en cuentas con eventos de "
                   "mensajería configurados (sin confirmar)."},
    "sales.whatsapp.messaging_purchase_conversion": {
        "status": "rejected", "code": 100, "subcode": 2490408,
        "message": "El objetivo de rendimiento no está disponible con este objetivo de campaña, también con "
                   "WhatsApp Business. Usa conversaciones; Meta podría habilitarlo solo en cuentas con eventos de "
                   "mensajería configurados (sin confirmar)."},
    # 2026-12-15, third run: a lab Instagram account linked to the page (META_IG_USER_ID). Fourth run: a
    # WhatsApp Business number linked to the page (the WhatsApp combos above went from setup to ok)
    "traffic.instagram_profile.visit_instagram_profile": {"status": "ok", "at": "2026-12-15"},
    "engagement.instagram_direct.conversations": {"status": "ok", "at": "2026-12-15"},
    "engagement.messaging_instagram_direct_messenger_whatsapp.conversations": {"status": "ok"},
    "engagement.instagram_profile_and_facebook_page.profile_and_page_engagement": {
        "status": "setup", "code": 100, "subcode": 2016153, "at": "2026-12-15"},
}
API_VERSION = "v24.0"
FIRST_RUNS = "2026-12-14"  # entries without their own "at" were tested that day
DEFAULTS = {"at": FIRST_RUNS, "mode": "validar", "api_version": API_VERSION}


def baseline() -> dict[str, dict]:
    """The shipped answers, in the same shape as a local lab result."""
    return {cid: {**DEFAULTS, **r, "source": "vacho"} for cid, r in RESULTS.items()}
