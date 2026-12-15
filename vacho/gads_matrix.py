"""Vacho's Google Ads matrix: what the Google lab (vacho/gads_lab.py) saw for each campaign type × bidding
strategy on a Google Ads test account. Filled from real runs pasted in the chat (`vacho lab --matriz` on the
Google lab profile); a combo missing here is "por validar".

Each entry: status (ok | rejected | setup), code / subcode (Google's error family and value), the mode and date.
First run: 2026-12-15, API v26, validate_only, a test account with no conversion action yet.
"""
UPDATED: str | None = "2026-12-15"
_AT = {"at": "2026-12-15", "mode": "validar", "api_version": "v26"}


def _ok() -> dict:
    return {"status": "ok", **_AT}


def _no_tracking() -> dict:
    return {"status": "setup", "code": "campaign_error", "subcode": "CONVERSION_TRACKING_NOT_ENABLED", **_AT}


def _context() -> dict:
    return {"status": "rejected", "code": "context_error", "subcode": "OPERATION_NOT_PERMITTED_FOR_CONTEXT",
            "message": "The operation is not allowed for the given context.", **_AT}


RESULTS: dict[str, dict] = {
    "search.manual_cpc": _ok(),
    "search.maximize_clicks": _ok(),
    "search.maximize_conversions": _no_tracking(),
    "search.target_cpa": _no_tracking(),
    "search.maximize_conversion_value": _no_tracking(),
    "search.target_roas": _no_tracking(),
    "search.target_impression_share": _ok(),
    "display.manual_cpc": _ok(),
    "display.manual_cpm": _ok(),
    "display.maximize_clicks": _ok(),
    "display.maximize_conversions": _ok(),
    "display.target_cpa": _context(),          # target CPA inside maximize_conversions: not for Display
    "display.maximize_conversion_value": _no_tracking(),
    "display.target_roas": _no_tracking(),
    "pmax.maximize_conversions": _ok(),
    "pmax.target_cpa": _ok(),
    "pmax.maximize_conversion_value": _ok(),
    "pmax.target_roas": _ok(),
    "demand_gen.maximize_clicks": _ok(),
    "demand_gen.maximize_conversions": _no_tracking(),
    "demand_gen.target_cpa": _context(),       # same: try target_cpa_std
    "demand_gen.maximize_conversion_value": {"status": "setup", "code": "campaign_error",
                                             "subcode": "NOT_ENOUGH_CONVERSIONS", **_AT},
    "demand_gen.target_roas": _context(),
}
