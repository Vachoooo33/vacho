from datetime import date

import pytest

from vacho import gads_audit as g
from vacho.dates import DateRange
from vacho.errors import InputError

DR = DateRange(date(2026, 11, 1), date(2026, 11, 30), "2026-11-01..2026-11-30")


def m(cost, imp, clk, conv, **kw):
    return {"metrics.cost_micros": int(cost * 1_000_000), "metrics.impressions": imp,
            "metrics.clicks": clk, "metrics.conversions": conv, **kw}


def fake_data():
    search = {"campaign.id": "1", "campaign.name": "CD | Search | Lima", "campaign.status": "ENABLED",
              "campaign.advertising_channel_type": "SEARCH", "customer.currency_code": "PEN",
              "campaign.bidding_strategy_type": "MAXIMIZE_CONVERSIONS",
              "campaign_budget.amount_micros": 20_000_000, "metrics.search_impression_share": 0.35,
              "metrics.search_budget_lost_impression_share": 0.5,
              "metrics.search_rank_lost_impression_share": 0.15}
    pmax = {"campaign.id": "2", "campaign.name": "CD | PMax | WhatsApp", "campaign.status": "PAUSED",
            "campaign.advertising_channel_type": "PERFORMANCE_MAX", "customer.currency_code": "PEN"}
    return {
        "campaigns": [m(600, 8000, 800, 40, **search), m(400, 30000, 2000, 700, **pmax)],
        "conversions": [
            {"conversion_action.name": "Clic en WhatsApp", "conversion_action.category": "CONTACT",
             "conversion_action.primary_for_goal": True},
            {"conversion_action.name": "Formulario", "conversion_action.category": "SUBMIT_LEAD_FORM",
             "conversion_action.primary_for_goal": True},
            {"conversion_action.name": "Vista de página", "conversion_action.category": "PAGE_VIEW",
             "conversion_action.primary_for_goal": False},
        ],
        "search_terms": [
            m(30, 300, 30, 0, **{"campaign.id": "1", "search_term_view.search_term": "traumatologo trabajo lima",
                                 "search_term_view.status": "NONE"}),
            m(5, 50, 5, 0, **{"campaign.id": "1", "search_term_view.search_term": "rodilla",
                              "search_term_view.status": "NONE"}),
            m(40, 200, 40, 6, **{"campaign.id": "1", "search_term_view.search_term": "traumatologo san isidro",
                                 "search_term_view.status": "NONE"}),
            m(40, 200, 40, 6, **{"campaign.id": "1", "search_term_view.search_term": "traumatologo lima",
                                 "search_term_view.status": "ADDED"}),
        ],
        "keywords": [m(80, 900, 50, 0, **{"campaign.id": "1", "ad_group_criterion.keyword.text": "dolor",
                                          "ad_group_criterion.keyword.match_type": "BROAD",
                                          "ad_group_criterion.quality_info.quality_score": 3})],
        "ads": [m(100, 1000, 100, 5, **{"campaign.id": "1", "ad_group_ad.ad.id": "9",
                                        "ad_group_ad.ad_strength": "POOR",
                                        "ad_group_ad.policy_summary.approval_status": "APPROVED_LIMITED"})],
        "asset_groups": [m(400, 30000, 2000, 700, **{"campaign.id": "2", "asset_group.name": "Pmax Clics",
                                                     "asset_group.ad_strength": "AVERAGE"})],
        "device": [m(700, 1, 1, 735, **{"campaign.id": "1", "segments.device": "MOBILE"}),
                   m(300, 1, 1, 5, **{"campaign.id": "1", "segments.device": "DESKTOP"})],
        "conversions_by_action": [
            {"campaign.id": "1", "segments.conversion_action_name": "generate_lead",
             "segments.conversion_action_category": "SUBMIT_LEAD_FORM", "metrics.conversions": 20,
             "metrics.all_conversions": 22},
            {"campaign.id": "1", "segments.conversion_action_name": "tmwhatsapp_click",
             "segments.conversion_action_category": "CONTACT", "metrics.conversions": 15,
             "metrics.all_conversions": 15},
            {"campaign.id": "1", "segments.conversion_action_name": "Local actions - Directions",
             "segments.conversion_action_category": "GET_DIRECTIONS", "metrics.conversions": 5,
             "metrics.all_conversions": 5},
            {"campaign.id": "2", "segments.conversion_action_name": "tmwhatsapp_click",
             "segments.conversion_action_category": "CONTACT", "metrics.conversions": 700,
             "metrics.all_conversions": 700},
        ],
        "hour": {"error": "field not available"},
        "weekday": [],
    }


class FakeSrc:
    def __init__(self, data):
        self.data = data
        self.queries = []

    def records(self, q):
        self.queries.append(q)
        if "FROM ad_group_criterion" in q:
            return self.data.get("keyword_texts", [])
        name = next(k for k, frag in (("conversions_by_action", "segments.conversion_action_name"),
                                       ("asset_groups", "FROM asset_group "), ("search_terms", "search_term_view"),
                                       ("keywords", "keyword_view"), ("ads", "FROM ad_group_ad"),
                                       ("conversions", "FROM conversion_action"), ("device", "segments.device"),
                                       ("hour", "segments.hour"), ("weekday", "segments.day_of_week"),
                                       ("campaigns", "FROM campaign")) if frag in q)
        v = self.data[name]
        if isinstance(v, dict):
            raise RuntimeError(v["error"])
        return v


def test_queries_follow_scope():
    q = g.queries(DR, ["SEARCH"], "123", only_enabled=True)
    assert set(q) == {"campaigns", "device", "hour", "weekday", "conversions", "conversions_by_action",
                      "keywords", "keyword_texts", "search_terms", "ads"}
    assert "campaign.id = 123" in q["campaigns"] and "campaign.status = 'ENABLED'" in q["keywords"]
    assert "IN ('SEARCH')" in q["campaigns"]
    pmax = g.queries(DR, ["PERFORMANCE_MAX"])
    assert "asset_groups" in pmax and "keywords" not in pmax and "search_terms" not in pmax
    assert all(x.startswith("SELECT ") for x in pmax.values())  # GAQL is read-only by design
    with pytest.raises(InputError):
        g.queries(DR, ["SEARCH"], "1; DROP")
    with pytest.raises(InputError):
        g.queries(DR, ["TV"])


def test_account_audit_finds_what_matters():
    out = g.audit(FakeSrc(fake_data()), DR)
    a = out["account"]
    titles = [f["title"] for f in a["findings"]]
    assert a["findings"][0]["area"] == "medicion"  # measurement first
    assert a["findings"][0]["evidence"]["actions"] == [{"name": "Clic en WhatsApp", "category": "CONTACT"}]
    assert "El presupuesto corta las impresiones" in titles
    waste = next(f for f in a["findings"] if f["title"].startswith("Términos con gasto"))
    assert [t["term"] for t in waste["evidence"]["terms"]] == ["traumatologo trabajo lima"]  # "rodilla" below floor
    info = next(f for f in a["findings"] if "informativas" in f["title"])
    assert info["evidence"]["terms"][0]["term"] == "traumatologo trabajo lima"
    win = next(f for f in a["findings"] if "aún no son keyword" in f["title"])
    assert [t["term"] for t in win["evidence"]["terms"]] == ["traumatologo san isidro"]  # ADDED one excluded
    assert any("Quality Score" in t for t in titles) and any("políticas" in t for t in titles)
    assert any(f["area"] == "pmax" for f in a["findings"])
    assert any(f["title"].startswith("device = DESKTOP") for f in a["findings"])
    assert out["account"]["errors"] == {"hour": "field not available"}
    assert a["campaigns"][0]["campaign"] == "CD | Search | Lima"  # sorted by spend
    assert a["totals"]["cost"] == 1000 and a["currency"] == "PEN"
    sev = [f["severity"] for f in a["findings"]]
    assert sev == sorted(sev, key=["alta", "media", "baja"].index)


def test_campaign_by_campaign_splits_and_keeps_measurement_on_top():
    out = g.audit(FakeSrc(fake_data()), DR, by_campaign=True)
    assert [f["area"] for f in out["account"]["findings"]] == ["medicion"]
    names = [c["campaign"] for c in out["by_campaign"]]
    assert names == ["CD | Search | Lima", "CD | PMax | WhatsApp"]
    search, pmax = out["by_campaign"]
    assert any("presupuesto" in f["title"] for f in search["findings"])
    assert not any(f["area"] == "terminos" for f in pmax["findings"])
    assert any(f["area"] == "pmax" for f in pmax["findings"])
    assert all(f["area"] != "medicion" for c in out["by_campaign"] for f in c["findings"])


def test_small_samples_are_flagged_as_hypotheses():
    d = fake_data()
    d["campaigns"] = [m(100, 1000, 100, 5, **{"campaign.id": "1", "campaign.name": "x",
                                              "customer.currency_code": "PEN"})]
    notes = g.analyze(d)["notes"]
    assert any("hipótesis" in n for n in notes)


def test_conversion_mix_shows_real_leads_per_campaign():
    out = g.audit(FakeSrc(fake_data()), DR, by_campaign=True)
    search, pmax = out["by_campaign"]
    assert search["conversion_mix"] == {"counted": 40.0, "lead_like": 20.0, "lead_share": 0.5,
                                        "cpa_counted": 15.0, "cpa_lead_like": 30.0}
    assert [a["action"] for a in search["conversions_by_action"]] == [
        "generate_lead", "tmwhatsapp_click", "Local actions - Directions"]
    assert pmax["conversion_mix"]["lead_like"] == 0 and pmax["conversion_mix"]["cpa_lead_like"] is None
    acc = g.audit(FakeSrc(fake_data()), DR)["account"]
    med = acc["findings"][0]
    assert med["area"] == "medicion" and med["evidence"]["mix"]["lead_like"] == 20.0
    assert g.queries(DR, ["SEARCH"])["conversions_by_action"].find("cost_micros") == -1
