from vacho.analysis import blended_summary, check_utm_consistency, is_paid, norm
from vacho.schema import PerfRow


def ads(platform, campaign, spend, results=0, currency="PEN"):
    return PerfRow(platform, campaign, "x", spend, 1000, 10, results, currency=currency,
                   result_type="r")


def ga4(campaign, source, medium, sessions, ke=0):
    return PerfRow("ga4", campaign, "x", None, None, None, ke, extra={
        "dimensions": {"sessionCampaignName": campaign, "sessionSource": source,
                       "sessionMedium": medium}, "sessions": sessions, "users": sessions})


def test_helpers():
    assert norm("Marca - Xmas 2026 ") == norm("marca_xmas_2026") == "marca_xmas_2026"
    assert is_paid("cpc") and is_paid("paid_social") and is_paid("Paid")
    assert not is_paid("organic") and not is_paid("referral") and not is_paid(None)


def test_blended_does_not_sum_results_and_uses_ga4_yardstick():
    out = blended_summary(
        {"meta": [ads("meta", "A", 300, 60)], "google_ads": [ads("google_ads", "B", 700, 20)]},
        {"tiktok": "[TikTok] not configured"},
        [ga4("A", "facebook", "paid", 100, 30), ga4("B", "google", "cpc", 200, 20),
         ga4("(organic)", "google", "organic", 500, 50)])
    t = {r["platform"]: r for r in out["table"]}
    assert t["meta"]["cost_per_result"] == 5.0 and t["google_ads"]["cost_per_result"] == 35.0
    assert t["tiktok"]["status"] == "error"
    g = t["ga4 (site-side)"]
    assert g["key_events_paid"] == 50 and g["key_events_all"] == 100
    assert g["blended_cost_per_paid_key_event"] == 20.0  # 1000 / 50
    assert out["total_paid_spend"] == 1000
    assert "results" not in out  # no cross-platform results sum


def test_blended_warns_on_mixed_currency():
    out = blended_summary({"meta": [ads("meta", "A", 1, currency="EUR")],
                           "google_ads": [ads("google_ads", "B", 1, currency="PEN")]}, {}, None)
    assert any("mixed currencies" in n for n in out["notes"])


def test_utm_statuses_sorted_by_spend():
    ads_rows = [
        ads("meta", "TiendaDemo_Navidad_WA", 500),        # ok
        ads("meta", "TiendaDemo - Navidad Leads", 900),   # format mismatch
        ads("google_ads", "Search_Brand_Lima", 300),   # probable typo
        ads("meta", "Tacna_Awareness", 1200),          # missing
        ads("meta", "Organic_Like", 50),               # non paid medium
    ]
    ga4_rows = [
        ga4("TiendaDemo_Navidad_WA", "facebook", "paid", 100),
        ga4("tiendademo_navidad_leads", "facebook", "paid", 80),
        ga4("Search_Brand_Lma", "google", "cpc", 60),
        ga4("old_campaign_2025", "ig", "paid_social", 40, 2),
        ga4("(not set)", "facebook", "paid", 30),
        ga4("Organic_Like", "l.facebook.com", "referral", 10),
        ga4("(organic)", "google", "organic", 999),
    ]
    out = check_utm_consistency(ads_rows, ga4_rows)
    by = {i.get("ads_campaign") or i["ga4_campaign"]: i["status"] for i in out["issues"]}
    assert by == {
        "TiendaDemo - Navidad Leads": "format_mismatch", "Search_Brand_Lima": "probable_typo",
        "Tacna_Awareness": "missing_in_ga4", "Organic_Like": "non_paid_medium",
        "old_campaign_2025": "orphan_in_ga4", "(not set)": "not_set_paid",
    }
    assert out["issues"][0]["ads_campaign"] == "Tacna_Awareness"  # biggest spend at risk first
    s = out["summary"]
    assert s["status_counts"]["ok"] == 1 and s["spend_without_ga4_tracking"] == 1200
    assert s["pct_spend_untracked"] == round(100 * 1200 / 2950, 1)
    assert all("explanation" in i for i in out["issues"])
