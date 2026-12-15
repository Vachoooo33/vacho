"""Vacho's Google Ads matrix: what the Google lab (vacho/gads_lab.py) saw for each campaign type × bidding
strategy on a Google Ads test account. Filled from real runs pasted in the chat (`vacho lab --matriz` on the
Google lab profile); a combo missing here is "por validar".

Each entry: status (ok | rejected | setup), code / subcode (Google's error family and value), the mode and date;
`use` points a refused combo to the form Google does take.
Runs: 2026-12-15, API v26, a test account with one test conversion action (`--preparar`): validate_only, then
mode crear gave the same 21 and Google stored each type and strategy (target CPA / ROAS inside maximize
conversions / value are stored as MAXIMIZE_CONVERSIONS / MAXIMIZE_CONVERSION_VALUE with a target).
Without any conversion action, every conversion or value strategy outside Performance Max (and Display's
maximize conversions) fails with CONVERSION_TRACKING_NOT_ENABLED: SETUP_ERRORS in gads_lab says so.
"""
UPDATED: str | None = "2026-12-15"
_AT = {"at": "2026-12-15", "mode": "validar", "api_version": "v26"}


def _ok() -> dict:
    """Validated and then created PAUSED (mode crear): Google stored the type and strategy asked for."""
    return {"status": "ok", **_AT, "mode": "crear"}


def _history() -> dict:
    return {"status": "setup", "code": "campaign_error", "subcode": "NOT_ENOUGH_CONVERSIONS", **_AT}


def _inside(use: str) -> dict:
    """The target set inside maximize conversions / value: this type only takes it as its own strategy."""
    return {"status": "rejected", "code": "context_error", "subcode": "OPERATION_NOT_PERMITTED_FOR_CONTEXT",
            "message": "The operation is not allowed for the given context.", "use": use, **_AT}


RESULTS: dict[str, dict] = {
    "search.manual_cpc": _ok(),
    "search.maximize_clicks": _ok(),
    "search.maximize_conversions": _ok(),
    "search.target_cpa": _ok(),
    "search.maximize_conversion_value": _ok(),
    "search.target_roas": _ok(),
    "search.target_impression_share": _ok(),
    "display.manual_cpc": _ok(),
    "display.manual_cpm": _ok(),
    "display.maximize_clicks": _ok(),
    "display.maximize_conversions": _ok(),
    "display.target_cpa": _inside("display.target_cpa_std"),
    "display.maximize_conversion_value": _ok(),
    "display.target_roas": _ok(),
    "display.target_cpa_std": _ok(),
    "display.target_roas_std": _history(),
    "pmax.maximize_conversions": _ok(),
    "pmax.target_cpa": _ok(),
    "pmax.maximize_conversion_value": _ok(),
    "pmax.target_roas": _ok(),
    "demand_gen.maximize_clicks": _ok(),
    "demand_gen.maximize_conversions": _ok(),
    "demand_gen.target_cpa": _inside("demand_gen.target_cpa_std"),
    "demand_gen.maximize_conversion_value": _history(),
    "demand_gen.target_roas": _inside("demand_gen.target_roas_std"),
    "demand_gen.target_cpa_std": _ok(),
    "demand_gen.target_roas_std": _history(),
}
