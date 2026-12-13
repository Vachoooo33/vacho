"""Cross-platform analysis: blended summary and UTM consistency.

Pure functions over PerfRow lists → trivially testable, no API calls here.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

from .schema import PerfRow, money, safe_div

PAID_MEDIUM = re.compile(r"^(cpc|ppc|cpm|cpv|cpa|paid.*|.*[-_ ]paid|paidsocial|paid[-_ ]?social|"
                         r"social[-_ ]?(paid|ads)|display|ads?)$", re.I)
META_SOURCES = re.compile(r"(facebook|^fb$|instagram|^ig$|^meta$|messenger|whatsapp|an$)", re.I)
GOOGLE_SOURCES = re.compile(r"^(google|youtube|youtube\.com|gmail|dv360)$", re.I)
NOT_SET = {"(not set)", "(direct)", "(organic)", "(referral)", "(none)", ""}
FUZZY_THRESHOLD = 0.85


def is_paid(medium: str | None) -> bool:
    return bool(medium and PAID_MEDIUM.match(medium.strip()))


def norm(name: str | None) -> str:
    """'Marca - Xmas 2026 ' and 'marca_xmas_2026' both → 'marca_xmas_2026'."""
    return re.sub(r"[^a-z0-9]+", "_", (name or "").strip().lower()).strip("_")


# --------------------------------------------------------------------------- blended
def blended_summary(platform_rows: dict[str, list[PerfRow]], errors: dict[str, str],
                    ga4_rows: list[PerfRow] | None) -> dict:
    """One row per platform: spend, results, cost per result.

    Decisions:
    - A platform failing doesn't fail the whole summary: it appears with
      status=error and the message (partial data beats no data).
    - We do NOT add Meta results + Google conversions into one "total results".
      They are different events (a WhatsApp chat vs a primary Google conversion)
      with overlapping users; summing them double counts. Instead we use GA4
      key events from paid traffic as the common, deduplicated yardstick:
      blended cost per paid key event = total paid spend / GA4 paid key events.
    """
    table, currencies = [], set()
    for platform, rows in platform_rows.items():
        spend = sum(r.spend or 0 for r in rows)
        results = sum(r.results for r in rows)
        currencies |= {r.currency for r in rows if r.currency}
        table.append({
            "platform": platform, "status": "ok", "spend": money(spend),
            "impressions": sum(r.impressions or 0 for r in rows),
            "clicks": sum(r.clicks or 0 for r in rows), "results": round(results, 2),
            "result_definition": rows[0].result_type if rows else None,
            "cost_per_result": money(safe_div(spend, results)), "campaigns": len(rows),
        })
    for platform, msg in errors.items():
        table.append({"platform": platform, "status": "error", "error": msg})

    paid_spend = sum(t.get("spend") or 0 for t in table if t["status"] == "ok")
    ga4 = None
    if ga4_rows is not None:
        paid = [r for r in ga4_rows if is_paid(r.extra["dimensions"].get("sessionMedium"))]
        paid_ke = sum(r.results for r in paid)
        ga4 = {
            "platform": "ga4 (site-side)", "status": "ok", "spend": None,
            "sessions_all": sum(r.extra["sessions"] for r in ga4_rows),
            "sessions_paid": sum(r.extra["sessions"] for r in paid),
            "key_events_all": round(sum(r.results for r in ga4_rows), 2),
            "key_events_paid": round(paid_ke, 2),
            "result_definition": "GA4 keyEvents from paid mediums",
            "blended_cost_per_paid_key_event": money(safe_div(paid_spend, paid_ke)),
        }
        table.append(ga4)

    notes = ["Results are platform-reported and use different definitions; don't sum them "
             "across platforms. Use GA4 paid key events as the deduplicated yardstick."]
    if len(currencies) > 1:
        notes.append(f"WARNING: mixed currencies {sorted(currencies)}; spend totals are not "
                     "comparable until converted.")
    return {"table": table, "total_paid_spend": money(paid_spend),
            "currencies": sorted(currencies), "notes": notes}


# --------------------------------------------------------------------------- UTMs
STATUS_HELP = {
    "ok": "Exact match between ad platform campaign name and GA4 utm_campaign.",
    "format_mismatch": "Same name but different case/separators. GA4 is case-sensitive and will "
                       "split this campaign into several rows. Standardise the naming.",
    "probable_typo": "Very similar but not equal. Likely a typo in the URL parameters.",
    "missing_in_ga4": "Spend in the ad platform but no GA4 sessions with this utm_campaign. "
                      "Check URL parameters (Meta: utm_campaign={{campaign.name}}), Google Ads "
                      "auto-tagging/GA4 link, redirects stripping params, or consent banners.",
    "orphan_in_ga4": "Paid-medium sessions in GA4 whose utm_campaign matches no active campaign. "
                     "Old links, manual UTMs or naming drift.",
    "not_set_paid": "Paid-medium sessions with campaign '(not set)': UTMs missing utm_campaign.",
    "non_paid_medium": "Matched campaign, but GA4 sees it under a non-paid medium, so it will be "
                       "reported as organic/referral.",
}


def check_utm_consistency(ads_rows: list[PerfRow], ga4_rows: list[PerfRow]) -> dict:
    """Cross ad-platform campaign names with GA4 sessionCampaignName.

    Decision: issues are sorted by spend at risk, so the first thing you see is
    the biggest budget you currently can't measure on-site.
    """
    ga4_by_name: dict[str, dict] = {}
    for r in ga4_rows:
        d = r.extra["dimensions"]
        name = d.get("sessionCampaignName") or ""
        g = ga4_by_name.setdefault(name, {"sessions": 0, "key_events": 0.0, "media": set(),
                                          "sources": set()})
        g["sessions"] += r.extra["sessions"]
        g["key_events"] += r.results
        g["media"].add(d.get("sessionMedium") or "")
        g["sources"].add(d.get("sessionSource") or "")
    by_norm: dict[str, list[str]] = {}
    for name in ga4_by_name:
        by_norm.setdefault(norm(name), []).append(name)

    # aggregate ads rows by (platform, campaign)
    ads: dict[tuple[str, str], float] = {}
    for r in ads_rows:
        ads[(r.platform, r.campaign)] = ads.get((r.platform, r.campaign), 0) + (r.spend or 0)

    issues, matched_ga4, ok = [], set(), 0
    for (platform, campaign), spend in ads.items():
        item = {"platform": platform, "ads_campaign": campaign, "spend": money(spend)}
        if campaign in ga4_by_name:
            matched_ga4.add(campaign)
            g = ga4_by_name[campaign]
            if not any(is_paid(m) for m in g["media"]):
                issues.append({**item, "status": "non_paid_medium", "ga4_campaign": campaign,
                               "ga4_media": sorted(g["media"])})
            else:
                ok += 1
            continue
        same = by_norm.get(norm(campaign))
        if same:
            matched_ga4.update(same)
            issues.append({**item, "status": "format_mismatch", "ga4_campaign": same,
                           "ga4_sessions": sum(ga4_by_name[n]["sessions"] for n in same)})
            continue
        best, score = None, 0.0
        for name in ga4_by_name:
            if name.lower() in NOT_SET:
                continue
            s = SequenceMatcher(None, norm(campaign), norm(name)).ratio()
            if s > score:
                best, score = name, s
        if best and score >= FUZZY_THRESHOLD:
            matched_ga4.add(best)
            issues.append({**item, "status": "probable_typo", "ga4_campaign": best,
                           "similarity": round(score, 2),
                           "ga4_sessions": ga4_by_name[best]["sessions"]})
        elif spend > 0:
            issues.append({**item, "status": "missing_in_ga4"})

    for name, g in ga4_by_name.items():
        if name in matched_ga4 or not any(is_paid(m) for m in g["media"]):
            continue
        status = "not_set_paid" if name.lower() in NOT_SET else "orphan_in_ga4"
        issues.append({"platform": "ga4", "ga4_campaign": name, "status": status,
                       "ga4_sessions": g["sessions"], "ga4_key_events": round(g["key_events"], 2),
                       "ga4_sources": sorted(g["sources"]), "ga4_media": sorted(g["media"]),
                       "spend": None})

    issues.sort(key=lambda i: (i.get("spend") or 0, i.get("ga4_sessions") or 0), reverse=True)
    for i in issues:
        i["explanation"] = STATUS_HELP[i["status"]]
    total_spend = sum(ads.values())
    unmatched_spend = sum(i["spend"] or 0 for i in issues if i["status"] == "missing_in_ga4")
    counts: dict[str, int] = {"ok": ok}
    for i in issues:
        counts[i["status"]] = counts.get(i["status"], 0) + 1
    return {
        "summary": {
            "ads_campaigns_checked": len(ads), "status_counts": counts,
            "spend_checked": money(total_spend),
            "spend_without_ga4_tracking": money(unmatched_spend),
            "pct_spend_untracked": round(100 * unmatched_spend / total_spend, 1) if total_spend else 0,
        },
        "issues": issues,
    }
