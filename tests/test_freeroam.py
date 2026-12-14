from datetime import date

import pytest

from vacho.config import ClientConfigs
from vacho.errors import ConfigError, InputError
from vacho import freeroam as fr
from vacho.registry import Registry
from vacho.writes.changelog import Changelog
from vacho.writes.gads_write import FreeRoamWriter

from .test_gads_write import FakeGC

DEC9 = date(2026, 12, 9)  # 23 days left including today


def C(**kw):
    return {"id": "7", "name": "Search Lima", "budget": 20.0, "spend14": 280.0, "conv14": 20.0,
            "lost_budget": 0.5, **kw}


def test_pacing_cap_never_passes_the_plan():
    assert fr.pacing_cap(1500, 600, DEC9) == pytest.approx(900 / 23)
    assert fr.pacing_cap(1500, 1600, DEC9) == 0
    assert fr.pacing_cap(1500, 1400, date(2026, 12, 31)) == pytest.approx(50)  # last day: half


def test_raises_toward_plan_pace_max_20pct_a_day():
    new, why = fr.budget_decision(C(), 15.0, cap=57.88, start_of_day=None, tracking_ok=True)
    assert new == 24.0 and "ritmo del plan" in why


def test_raise_stops_at_plan_pace():
    assert fr.budget_decision(C(), 15.0, cap=22.5, start_of_day=None, tracking_ok=True)[0] == 22.5


def test_cut_to_plan_is_immediate():
    assert fr.budget_decision(C(), 15.0, cap=5, start_of_day=None, tracking_ok=True)[0] == 5


def test_expensive_cpl_does_not_cut_spend():
    # CPL 25 vs target 15 (1.7x): spending the approved plan wins, still raises
    assert fr.budget_decision(C(spend14=500), 15.0, 57.88, None, True)[0] == 24.0


def test_brakes_only_when_something_looks_broken():
    new, why = fr.budget_decision(C(spend14=700), 15.0, 57.88, None, True)  # CPL 35 > 2x
    assert new == 20.0 and "revisar" in why
    assert fr.budget_decision(C(), 15.0, 57.88, None, tracking_ok=False)[0] == 20.0


def test_one_raise_per_day_vs_start_of_day():
    assert fr.budget_decision(C(budget=24.0), 15.0, 57.88, start_of_day=20.0, tracking_ok=True)[0] == 24.0


def test_projection_and_explore():
    assert fr.projection(168.86, 140.0, DEC9) == round(168.86 + 20 * 22, 2)
    tips = fr.explore([{"name": "S", "lost_rank": 0.4, "impression_share": 0.8}])
    assert len(tips) == 2 and "ranking" in tips[0]
    assert "auditoría" in fr.explore([{"name": "S"}])[0]


def test_plan_validation(tmp_path):
    with pytest.raises(InputError):
        fr.save_plan(tmp_path, "x", "2026-13", [{"platform": "google_ads", "channel": "SEARCH", "budget": 1}], "PEN")
    with pytest.raises(InputError):
        fr.save_plan(tmp_path, "x", "2026-12", [{"platform": "google_ads", "channel": "SEARCH"}], "PEN")
    out = fr.save_plan(tmp_path, "x", "2026-12", [{"platform": "google_ads", "channel": "search",
                                                    "budget": 1500}], "pen")
    assert out["lines"][0]["target_cpl"] == "since_launch" and out["currency"] == "PEN"
    assert fr.load_plan(tmp_path, "x", "2026-12")["lines"][0]["budget"] == 1500


def test_keyword_decisions():
    terms = [
        {"campaign.id": 7, "ad_group.id": 5, "search_term_view.search_term": "trabajo electricista",
         "search_term_view.status": "NONE", "metrics.cost_micros": 40_000_000, "metrics.conversions": 0},
        {"campaign.id": 7, "ad_group.id": 5, "search_term_view.search_term": "electricista surco",
         "search_term_view.status": "NONE", "metrics.cost_micros": 30_000_000, "metrics.conversions": 3},
        {"campaign.id": 7, "ad_group.id": 5, "search_term_view.search_term": "ya negada",
         "search_term_view.status": "EXCLUDED", "metrics.cost_micros": 90_000_000, "metrics.conversions": 0},
    ]
    kws = [{"ad_group.id": 5, "ad_group_criterion.criterion_id": i, "ad_group_criterion.keyword.text": f"k{i}",
            "ad_group_criterion.keyword.match_type": "BROAD", "ad_group_criterion.status": "ENABLED",
            "metrics.cost_micros": c, "metrics.conversions": 0} for i, c in ((1, 50_000_000), (2, 40_000_000))]
    existing = [{"ad_group.id": 5, "ad_group_criterion.criterion_id": i, "ad_group_criterion.keyword.text": f"k{i}",
                 "ad_group_criterion.status": "ENABLED", "ad_group_criterion.negative": False} for i in (1, 2, 3)]
    out = fr.keyword_decisions({"terms": terms, "keywords": kws, "existing": existing}, target=15.0)
    kinds = [(o["type"], o["text"]) for o in out]
    assert ("negative", "trabajo electricista") in kinds and ("add", "electricista surco") in kinds
    assert not any(t == "ya negada" for _, t in kinds)
    assert [o["text"] for o in out if o["type"] == "pause"] == ["k1 [BROAD]"]  # keeps ≥ 2 enabled


# ---- end to end with a fake Google Ads -------------------------------------------------

class FakeSrc:
    def __init__(self, mtd=600.0, budget=20.0):
        self.mtd, self.budget = mtd, budget

    def records(self, q):
        if "FROM customer" in q:
            return [{"customer.currency_code": "PEN"}]
        if "campaign_budget.amount_micros" in q:
            return [{"campaign.id": 7, "campaign.name": "Search Lima", "campaign.status": "ENABLED",
                     "campaign.advertising_channel_type": "SEARCH",
                     "campaign.campaign_budget": "customers/1/campaignBudgets/9",
                     "campaign_budget.amount_micros": int(self.budget * 1e6),
                     "campaign_budget.explicitly_shared": False},
                    {"campaign.id": 8, "campaign.name": "PMax", "campaign.status": "ENABLED",
                     "campaign.advertising_channel_type": "PERFORMANCE_MAX",
                     "campaign.campaign_budget": "customers/1/campaignBudgets/10",
                     "campaign_budget.amount_micros": 50_000_000, "campaign_budget.explicitly_shared": False}]
        if "LAST_14_DAYS" in q:
            return [{"campaign.id": 7, "metrics.cost_micros": 280_000_000, "metrics.conversions": 20,
                     "metrics.search_budget_lost_impression_share": 0.5}]
        if "LAST_7_DAYS" in q:
            return [{"campaign.id": 7, "metrics.cost_micros": 140_000_000, "metrics.conversions": 10}]
        if "THIS_MONTH" in q:
            return [{"campaign.id": 7, "metrics.cost_micros": int(self.mtd * 1e6)}]
        return []


class Reg(Registry):
    def __init__(self, home, src, gc):
        super().__init__(ClientConfigs(home))
        self.src, self.gc = src, gc

    def google_ads(self, s):
        return self.src

    def free_roam_writer(self, s):
        s.require_google_ads_writes()
        return FreeRoamWriter(self.gc, "1234567890", Changelog(self.configs.root / s.changelog_path, s.timezone),
                              s.client, 50)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("VACHO_ENABLE_WRITES", raising=False)
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("VACHO_ENABLE_WRITES=true\nFREE_ROAM_ENABLED=true\n")
    (tmp_path / "clients/cd.env").write_text("GOOGLE_ADS_CUSTOMER_ID=1234567890\nGOOGLE_ADS_ENABLE_WRITES=true\n"
                                            "GOOGLE_ADS_CLIENT_ID=a\nGOOGLE_ADS_CLIENT_SECRET=b\n"
                                            "GOOGLE_ADS_REFRESH_TOKEN=c\nFREE_ROAM_ENABLED=true\n")
    return tmp_path


def test_flag_is_client_only(home):
    (home / "clients/other.env").write_text("GOOGLE_ADS_CUSTOMER_ID=1\n")
    assert ClientConfigs(home).settings("other").free_roam is False
    with pytest.raises(ConfigError):
        fr.run(Reg(home, FakeSrc(), FakeGC()), "other")


def test_no_plan_asks_and_changes_nothing(home):
    gc = FakeGC()
    r = fr.run(Reg(home, FakeSrc(), gc), "cd", execute=True, today=DEC9)
    assert r["questions"] and not r["actions"] and not gc.sent
    assert (home / "reports/freeroam/cd/2026-12-09_execute.md").exists()


def test_run_raises_search_budget_within_plan_and_leaves_pmax(home):
    fr.save_plan(home, "cd", "2026-12", [{"name": "Search", "platform": "google_ads", "channel": "SEARCH",
                                          "budget": 1500, "target_cpl": 15},
                                         {"name": "Meta", "platform": "meta", "budget": 800}], "PEN")
    gc = FakeGC()
    r = fr.run(Reg(home, FakeSrc(), gc), "cd", execute=False, today=DEC9)
    budget = [a for a in r["actions"] if a["type"] == "budget"]
    assert budget and budget[0]["after"] == 24.0 and budget[0]["ok"]
    assert gc.sent and all(req.validate_only for req in gc.sent)  # preview = Google validate_only
    assert r["lines"][0]["daily_cap_today"] == round(900 / 23, 2)
    assert any("Meta" in x for x in r["skipped"])
    assert "EXPERIMENTAL" in (home / "reports/freeroam/cd/2026-12-09_dry_run.md").read_text(encoding="utf-8")


class SlowSrc(FakeSrc):
    """Not budget-limited and spending well under its budget."""
    def records(self, q):
        if "LAST_14_DAYS" in q:
            return [{"campaign.id": 7, "metrics.cost_micros": 140_000_000, "metrics.conversions": 10,
                     "metrics.search_budget_lost_impression_share": 0.02,
                     "metrics.search_rank_lost_impression_share": 0.15, "metrics.search_impression_share": 0.82}]
        if "LAST_7_DAYS" in q:
            return [{"campaign.id": 7, "metrics.cost_micros": 70_000_000, "metrics.conversions": 5}]
        return super().records(q)


def test_underspend_without_budget_limit_explains_what_to_explore(home):
    fr.save_plan(home, "cd", "2026-12", [{"name": "Search", "platform": "google_ads", "channel": "SEARCH",
                                          "budget": 1500, "target_cpl": 15}], "PEN")
    r = fr.run(Reg(home, SlowSrc(mtd=100), FakeGC()), "cd", today=DEC9)
    ln = r["lines"][0]
    assert ln["pacing"] == "bajo el plan" and ln["projected_month"] == 320.0
    assert any("82%" in x for x in ln["explore"]) and any("no es el límite" in q for q in r["questions"])
    assert "Proyección del mes" in (home / "reports/freeroam/cd/2026-12-09_dry_run.md").read_text(encoding="utf-8")


def test_plan_used_up_pauses_and_logs(home):
    fr.save_plan(home, "cd", "2026-12", [{"platform": "google_ads", "channel": "SEARCH", "budget": 1500,
                                          "target_cpl": 15}], "PEN")
    gc = FakeGC()
    r = fr.run(Reg(home, FakeSrc(mtd=1499.5), gc), "cd", execute=True, today=DEC9)
    assert [a["type"] for a in r["actions"]] == ["pause_campaign"] and r["actions"][0]["ok"]
    assert gc.sent[-1].validate_only is False
    rows = Changelog(home / "changelog/vacho_changes.csv").rows()
    assert rows[-1]["action"] == "freeroam_campaign_paused"


def test_existing_keywords_and_context_are_respected():
    terms = [
        {"campaign.id": 7, "ad_group.id": 5, "search_term_view.search_term": "electricista comas",
         "search_term_view.status": "NONE", "metrics.cost_micros": 30_000_000, "metrics.conversions": 3},
        {"campaign.id": 7, "ad_group.id": 5, "search_term_view.search_term": "cirugia estetica lima",
         "search_term_view.status": "NONE", "metrics.cost_micros": 30_000_000, "metrics.conversions": 3},
        {"campaign.id": 7, "ad_group.id": 5, "search_term_view.search_term": "instalacion tablero",
         "search_term_view.status": "NONE", "metrics.cost_micros": 90_000_000, "metrics.conversions": 0},
    ]
    existing = [{"ad_group.id": 9, "ad_group_criterion.criterion_id": 1,
                 "ad_group_criterion.keyword.text": "electricista comas", "ad_group_criterion.status": "ENABLED",
                 "ad_group_criterion.negative": False}]
    ctx = fr.clean_context({"protect": "Instalación, mantenimiento", "block": ["cirugía estética"]})
    assert ctx["protect"] == ["instalacion", "mantenimiento"]
    out = fr.keyword_decisions({"terms": terms, "keywords": [], "existing": existing}, 15.0, ctx)
    assert out == []  # exists in another group (accents ignored), blocked, protected


def test_plan_saves_context(tmp_path):
    out = fr.save_plan(tmp_path, "x", "2026-12", [{"platform": "google_ads", "channel": "SEARCH", "budget": 1}],
                       "PEN", context={"about": "Servicio de electricidad", "protect": ["mantenimiento"]})
    assert out["context"] == {"about": "Servicio de electricidad", "protect": ["mantenimiento"], "block": [],
                              "negative_words": [], "contact_events": {}}


def test_since_launch_reads_the_local_store(home):
    """Real DuckDB store: CPL from the first day with spend, excluding today."""
    reg = Reg(home, FakeSrc(), FakeGC())
    with reg.store.connect() as con:
        rows = [("2026-10-08", 0, 0), ("2026-10-09", 100, 5), ("2026-12-08", 50, 5), ("2026-12-09", 999, 0)]
        for d, spend, res in rows:
            con.execute("INSERT INTO fact_daily (client, platform, account_id, level, entity_kind, date, entity_id, "
                        "campaign_id, spend, results, synced_at) VALUES ('cd', 'google_ads', '1', 'campaign', "
                        "'campaign', ?, '7', '7', ?, ?, now())", [d, spend, res])
    assert fr._since_launch_cpl(reg, "cd", ["7"], DEC9) == 15.0
    assert fr._since_launch_cpl(reg, "cd", ["99"], DEC9) is None


def test_run_with_since_launch_target(home):
    reg = Reg(home, FakeSrc(), FakeGC())
    with reg.store.connect() as con:
        con.execute("INSERT INTO fact_daily (client, platform, account_id, level, entity_kind, date, entity_id, "
                    "campaign_id, spend, results, synced_at) VALUES ('cd', 'google_ads', '1', 'campaign', "
                    "'campaign', '2026-10-09', '7', '7', 1413, 100, now())")
    fr.save_plan(home, "cd", "2026-12", [{"platform": "google_ads", "channel": "SEARCH", "budget": 1500}], "PEN")
    r = fr.run(reg, "cd", today=DEC9)
    assert r["lines"][0]["target_cpl"] == 14.13 and r["actions"]


def test_efficiency_mode_keeps_cpl_rules():
    assert fr.budget_decision(C(), 15.0, 57.88, None, True, "efficiency")[0] == 24.0       # cheap + limited
    assert fr.budget_decision(C(lost_budget=0.05), 15.0, 57.88, None, True, "efficiency")[0] == 20.0
    assert fr.budget_decision(C(spend14=500), 15.0, 57.88, None, True, "efficiency")[0] == 16.0  # cut
    assert fr.budget_decision(C(spend14=500), 15.0, 57.88, None, True, "deliver")[0] == 24.0


def test_mode_is_validated_and_efficiency_underspend_points_to_audit(home):
    with pytest.raises(InputError):
        fr.save_plan(home, "cd", "2026-12", [{"platform": "google_ads", "channel": "SEARCH", "budget": 1,
                                              "mode": "yolo"}], "PEN")
    fr.save_plan(home, "cd", "2026-12", [{"name": "Search", "platform": "google_ads", "channel": "SEARCH",
                                          "budget": 1500, "target_cpl": 15, "mode": "efficiency"}], "PEN")
    r = fr.run(Reg(home, SlowSrc(mtd=100), FakeGC()), "cd", today=DEC9)
    assert r["lines"][0]["mode"] == "efficiency" and r["lines"][0]["explore"]
    assert any("auditoría" in q for q in r["questions"])
    assert "Modo eficiencia" in (home / "reports/freeroam/cd/2026-12-09_dry_run.md").read_text(encoding="utf-8")


# ---- 0.13: GA4 contacts protect keywords ------------------------------------------------

def test_contact_events_validation():
    assert fr.clean_contact_events({"whatsapp_click": "0.3"}) == {"whatsapp_click": 0.3}
    for bad in ({"x": 0}, {"x": 1.5}, {"bad name": 0.3}, ["whatsapp_click"]):
        with pytest.raises(InputError):
            fr.clean_contact_events(bad)


GA4_ROWS = [
    {"sessionGoogleAdsCampaignId": "7", "sessionGoogleAdsKeyword": "k1", "sessionGoogleAdsQuery": "Trabajo Electricista",
     "keyEvents:whatsapp_click": 4.0},
    {"sessionGoogleAdsCampaignId": "7", "sessionGoogleAdsKeyword": "k2", "sessionGoogleAdsQuery": "otra cosa",
     "keyEvents:whatsapp_click": 0.0},
    {"sessionGoogleAdsCampaignId": "(not set)", "sessionGoogleAdsKeyword": "(not set)",
     "sessionGoogleAdsQuery": "(not set)", "keyEvents:whatsapp_click": 50.0},  # organic: ignored
]


def test_aggregate_contacts_weights_and_keys():
    c = fr.aggregate_contacts(GA4_ROWS, {"whatsapp_click": 0.3})
    assert c["linked_rows"] == 2 and c["by_campaign"]["7"]["weighted"] == pytest.approx(1.2)
    assert ("7", "k1") in c["by_keyword"] and "trabajo electricista" in c["by_term"]


def test_ga4_contacts_keep_terms_and_keywords_from_negatives_and_pauses():
    terms = [{"campaign.id": 7, "ad_group.id": 5, "search_term_view.search_term": "trabajo electricista",
              "search_term_view.status": "NONE", "metrics.cost_micros": 40_000_000, "metrics.conversions": 0}]
    kws = [{"campaign.id": 7, "ad_group.id": 5, "ad_group_criterion.criterion_id": i,
            "ad_group_criterion.keyword.text": f"k{i}", "ad_group_criterion.keyword.match_type": "BROAD",
            "ad_group_criterion.status": "ENABLED", "metrics.cost_micros": c, "metrics.conversions": 0}
           for i, c in ((1, 50_000_000), (2, 40_000_000))]
    existing = [{"ad_group.id": 5, "ad_group_criterion.criterion_id": i, "ad_group_criterion.keyword.text": f"k{i}",
                 "ad_group_criterion.status": "ENABLED", "ad_group_criterion.negative": False} for i in (1, 2, 3, 4)]
    data = {"terms": terms, "keywords": kws, "existing": existing}
    contacts = fr.aggregate_contacts(GA4_ROWS, {"whatsapp_click": 0.3})
    out = fr.keyword_decisions(data, 15.0, None, contacts)
    kinds = [(o["type"], o["text"]) for o in out]
    assert ("keep", "trabajo electricista") in kinds and ("keep", "k1 [BROAD]") in kinds
    assert ("pause", "k2 [BROAD]") in kinds  # no contacts → still paused
    assert not any(t == "negative" for t, _ in kinds)
    assert "4 whatsapp_click" in next(o["why"] for o in out if o["text"] == "k1 [BROAD]")


class Src30(FakeSrc):
    def records(self, q):
        if "FROM campaign WHERE segments.date DURING LAST_30_DAYS" in q:
            return [{"campaign.id": 7, "metrics.cost_micros": 600_000_000, "metrics.conversions": 50}]
        if "search_term_view" in q:
            return [{"campaign.id": 7, "ad_group.id": 5, "search_term_view.search_term": "trabajo electricista",
                     "search_term_view.status": "NONE", "metrics.cost_micros": 40_000_000, "metrics.conversions": 0}]
        return super().records(q)


def test_run_reports_cost_per_contact_and_kept_terms(home, monkeypatch):
    monkeypatch.setattr(fr, "_ga4_contacts", lambda reg, s, w, today: fr.aggregate_contacts(GA4_ROWS, w))
    fr.save_plan(home, "cd", "2026-12", [{"name": "Search", "platform": "google_ads", "channel": "SEARCH",
                                          "budget": 1500, "target_cpl": 15}], "PEN",
                 context={"contact_events": {"whatsapp_click": 0.3}})
    gc = FakeGC()
    r = fr.run(Reg(home, Src30(), gc), "cd", today=DEC9)
    cc = r["lines"][0]["contacts_30d"]
    assert cc["ads_conversions"] == 50 and cc["ga4_events"] == {"whatsapp_click": 4.0}
    assert cc["cost_per_conversion"] == 12.0 and cc["cost_per_weighted_contact"] == round(600 / 51.2, 2)
    assert any(a["type"] == "kept_by_ga4" for a in r["actions"])
    assert not any(a["type"] == "negative" for a in r["actions"])
    md = (home / "reports/freeroam/cd/2026-12-09_dry_run.md").read_text(encoding="utf-8")
    assert "Contactos 30 días" in md and "por contacto ponderado" in md


def test_ga4_failure_never_stops_budgets(home, monkeypatch):
    def boom(*a):
        raise RuntimeError("GA4 down")
    monkeypatch.setattr(fr, "_ga4_contacts", boom)
    fr.save_plan(home, "cd", "2026-12", [{"name": "Search", "platform": "google_ads", "channel": "SEARCH",
                                          "budget": 1500, "target_cpl": 15}], "PEN",
                 context={"contact_events": {"whatsapp_click": 0.3}})
    r = fr.run(Reg(home, FakeSrc(), FakeGC()), "cd", today=DEC9)
    assert any("GA4" in x for x in r["skipped"]) and any(a["type"] == "budget" for a in r["actions"])


def test_high_health_alert_stops_raises(home, monkeypatch):
    import vacho.health as health
    monkeypatch.setattr(health, "check", lambda reg, c, today=None, save=True: {"alerts": [
        {"severity": "alta", "check": "evento_caido", "platform": "ga4", "message": "GA4: generate_lead cayó",
         "evidence": {}}]})
    fr.save_plan(home, "cd", "2026-12", [{"name": "Search", "platform": "google_ads", "channel": "SEARCH",
                                          "budget": 1500, "target_cpl": 15}], "PEN")
    r = fr.run(Reg(home, FakeSrc(), FakeGC()), "cd", today=DEC9)
    b = next(a for a in r["actions"] if a["type"] == "budget")
    assert b["after"] == b["before"] and "tracking" in b["why"]
    assert "Alertas de salud" in (home / "reports/freeroam/cd/2026-12-09_dry_run.md").read_text(encoding="utf-8")


def test_recent_budget_change_defers_the_not_the_limit_verdict(home):
    fr.save_plan(home, "cd", "2026-12", [{"name": "Search", "platform": "google_ads", "channel": "SEARCH",
                                          "budget": 1500, "target_cpl": 15}], "PEN")
    reg = Reg(home, SlowSrc(mtd=100), FakeGC())
    Changelog(home / "changelog/vacho_changes.csv").append(
        timestamp="2026-12-08T07:00:00", client="cd", platform="google_ads", entity_type="campaign_budget",
        entity_id="7", field="campaign_budget", before="20", after="24", status="executed")
    r = fr.run(reg, "cd", today=DEC9)
    ln = r["lines"][0]
    assert "2026-12-08" in ln["projection_note"] and not any("no es el límite" in q for q in r["questions"])



def _term(t, cost, conv=0, camp=1):
    return {"campaign.id": camp, "ad_group.id": 10, "search_term_view.search_term": t,
            "search_term_view.status": "NONE", "metrics.cost_micros": int(cost * 1e6), "metrics.conversions": conv}


def test_negative_words_by_intent_with_guards():
    terms = [_term("trabajo de tecnico electrico", 1.2), _term("trabajo empresa lima", 0.8, camp=2),
             _term("electricista gratis", 0.5), _term("electricista gratis cerca", 0, conv=1),  # converted
             _term("senati electricista", 0.9), _term("instalacion pdf", 4.0), _term("pdf tablero", 4.0),
             _term("electricista lima", 30, conv=3), _term("mantenimiento preventivo empleo", 2.0)]
    ctx = fr.clean_context({"negative_words": ["Trabajo", "gratis", "senati", "empleo", "curso", "mantenimiento preventivo"],
                            "protect": ["mantenimiento"]})
    contacts = {"by_term": {"senati electricista": {"weighted": 0.3}}}
    out = fr.word_decisions({"terms": terms}, 15.0, ctx, contacts)
    neg = [(o["text"], o["campaign_id"]) for o in out if o["type"] == "negative_word"]
    assert neg == [("trabajo", "1"), ("trabajo", "2")]  # one PHRASE negative per campaign where it showed up
    keep = {o["text"] for o in out if o["type"] == "keep_word"}
    assert keep == {"gratis", "senati", "mantenimiento preventivo"}  # converted · GA4 contacts · clashes with protect
    assert "empleo" not in [t for t, _ in neg]  # its only term has a protected word: not evidence
    sug = [o["text"] for o in out if o["type"] == "suggest_word"]
    assert sug == ["pdf"]  # 2 terms, 8.00 ≥ 0.5 × target; never "lima" (stopword) or words in converting terms
    assert "curso" not in keep and "curso" not in [t for t, _ in neg]  # no evidence in 30 days: nothing


def test_negative_words_are_capped_and_markdown_lists_suggestions():
    terms = [_term(f"w{i} x", 1) for i in range(8)]
    ctx = fr.clean_context({"negative_words": [f"w{i}" for i in range(8)]})
    out = fr.word_decisions({"terms": terms}, 15.0, ctx)
    assert sum(o["type"] == "negative_word" for o in out) == fr.MAX_KW_OPS["negative_word"]
    md = fr.to_markdown({"banner": "b", "client": "c", "date": "d", "mode": "m", "context": ctx, "lines": [],
                         "actions": [], "questions": [], "skipped": [],
                         "suggested_negatives": [{"word": "pdf", "why": "porque"}]})
    assert "Palabras negativas sugeridas" in md and "**pdf**" in md and "w0" in md


# ---- media plan from the portal (0.21) --------------------------------------------------

def _portal(monkeypatch, months, status=200):
    from vacho import portal_plan

    class R:
        status_code = status
        ok = status == 200

        def json(self):
            return {"ok": True, "currency": "PEN", "plan": months}
    calls = []

    def get(url, params=None, timeout=None, headers=None):
        calls.append((url, params, headers))
        if status == 0:
            raise portal_plan.requests.ConnectionError()
        return R()
    monkeypatch.setattr(portal_plan.requests, "get", get)
    return calls


def _keyed(home):
    with open(home / ".env", "a") as f:
        f.write("VACHO_PUBLISH_KEY=vch_" + "a" * 43 + "\n")


def test_portal_plan_lowers_the_line(home, monkeypatch):
    _keyed(home)
    calls = _portal(monkeypatch, {"2026-12": {"total": 12500, "platforms": {"meta": 11000, "google_ads": 1200},
                                             "at": "x", "by": "nobody"}})
    fr.save_plan(home, "cd", "2026-12", [{"name": "Search", "platform": "google_ads", "channel": "SEARCH",
                                          "budget": 1500, "target_cpl": 15}], "PEN")
    r = fr.run(Reg(home, FakeSrc(), FakeGC()), "cd", today=DEC9)
    assert calls[0][0] == "https://crowbar.pe/api/publish/plan" and calls[0][1] == {"slug": "cd"}
    assert calls[0][2]["Authorization"].startswith("Bearer vch_")
    ln = r["lines"][0]
    assert ln["plan_budget"] == 1200 and ln["plan_budget_local"] == 1500
    assert ln["daily_cap_today"] == round(600 / 23, 2)
    assert any("las ajusto al portal" in q for q in r["questions"])
    assert r["portal_plan"]["source"] == "portal"
    md = (home / "reports/freeroam/cd/2026-12-09_dry_run.md").read_text(encoding="utf-8")
    assert "Plan del portal" in md and "Ajustada al plan del portal" in md
    assert (home / "plans/cd.portal.json").exists()


def test_portal_plan_never_raises_and_falls_back_to_copy(home, monkeypatch):
    _keyed(home)
    _portal(monkeypatch, {"2026-12": {"total": None, "platforms": {"google_ads": 3000}}})
    fr.save_plan(home, "cd", "2026-12", [{"name": "Search", "platform": "google_ads", "channel": "SEARCH",
                                          "budget": 1500, "target_cpl": 15}], "PEN")
    r = fr.run(Reg(home, FakeSrc(), FakeGC()), "cd", today=DEC9)
    assert r["lines"][0]["plan_budget"] == 1500 and any("manda la cifra más baja" in x for x in r["skipped"])
    # portal down → last copy, with a note
    _portal(monkeypatch, {}, status=0)
    r = fr.run(Reg(home, FakeSrc(), FakeGC()), "cd", today=DEC9)
    assert r["portal_plan"]["source"] == "copia local"
    assert any("Uso la última copia" in x for x in r["skipped"])


def test_portal_plan_without_publish_key_is_ignored(home, monkeypatch):
    calls = _portal(monkeypatch, {})
    fr.save_plan(home, "cd", "2026-12", [{"name": "Search", "platform": "google_ads", "channel": "SEARCH",
                                          "budget": 1500, "target_cpl": 15}], "PEN")
    r = fr.run(Reg(home, FakeSrc(), FakeGC()), "cd", today=DEC9)
    assert not calls and "portal_plan" not in r and r["lines"][0]["plan_budget"] == 1500


def test_no_local_plan_mentions_portal_amount(home, monkeypatch):
    _keyed(home)
    _portal(monkeypatch, {"2026-12": {"platforms": {"google_ads": 1500}}})
    r = fr.run(Reg(home, FakeSrc(), FakeGC()), "cd", today=DEC9)
    assert any("El portal ya tiene 1500.00 para Google Ads" in q for q in r["questions"])


def test_portal_clean_drops_bad_values():
    from vacho.portal_plan import _clean
    out = _clean({"2026-12": {"total": -1, "platforms": {"meta": 100, "Bad Key": 5, "google_ads": "x"}},
                  "2026-13": {"total": 5}, "2027-01": {"platforms": {}}})
    assert out == {"2026-12": {"total": None, "platforms": {"meta": 100.0}, "at": None}}


def test_missed_days_are_flagged_and_only_real_runs_count(home):
    fr.save_plan(home, "cd", "2026-12", [{"name": "Search", "platform": "google_ads", "channel": "SEARCH",
                                          "budget": 1500, "target_cpl": 15}], "PEN")
    d = fr.report_dir(home, "cd")
    d.mkdir(parents=True)
    for name in ("2026-11-30_execute.json", "2026-12-10_execute.json", "2026-12-12_dry_run.json"):
        (d / name).write_text("{}")
    assert fr.missed_days(home, "cd", date(2026, 12, 13)) == [date(2026, 12, 11), date(2026, 12, 12)]
    assert fr.missed_days(home, "cd", date(2026, 12, 11)) == []
    assert fr.missed_days(home, "cd", date(2026, 12, 1)) == []  # last month's run does not count
    r = fr.run(Reg(home, FakeSrc(), FakeGC()), "cd", execute=True, today=date(2026, 12, 13))
    assert r["missed_days"] == ["2026-12-11", "2026-12-12"]
    assert r["health"][0]["type"] == "free_roam_missed" and "11, 12" in r["health"][0]["message"]
    assert "no corrió el 11, 12" in (d / "2026-12-13_execute.md").read_text(encoding="utf-8")
    assert [a for a in r["actions"] if a["type"] == "budget"]  # the warning does not stop the catch-up
    dry = fr.run(Reg(home, FakeSrc(), FakeGC()), "cd", execute=False, today=date(2026, 12, 15))
    assert "missed_days" not in dry


def test_scheduled_sync_runs_free_roam_once_a_day(home, monkeypatch, capsys):
    from vacho import cli
    calls = []
    monkeypatch.setattr(fr, "run", lambda reg, c, execute, **kw: calls.append(c) or
                        {"mode": "execute", "actions": [], "questions": []})
    reg = Registry(ClientConfigs(home))
    from datetime import datetime
    from zoneinfo import ZoneInfo
    today = datetime.now(ZoneInfo(reg.settings("cd").timezone)).date()
    assert cli._freeroam(reg, ["cd"], True, None, once_per_day=True) and calls == ["cd"]
    d = fr.report_dir(home, "cd")
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{today.isoformat()}_execute.json").write_text("{}")
    cli._freeroam(reg, ["cd"], True, None, once_per_day=True)
    assert calls == ["cd"] and "ya corrió hoy" in capsys.readouterr().out
    cli._freeroam(reg, ["cd"], True, None)  # a manual run is never skipped
    assert calls == ["cd", "cd"]


def test_platform_filter_names_what_runs(home):
    fr.save_plan(home, "cd", "2026-12", [{"name": "Search", "platform": "google_ads", "channel": "SEARCH",
                                          "budget": 1500, "target_cpl": 15},
                                         {"name": "Meta", "platform": "meta", "budget": 800}], "PEN")
    r = fr.run(Reg(home, FakeSrc(), FakeGC()), "cd", today=DEC9, platforms=["google_ads"])
    assert r["title"] == "Free Roam · Google Ads" and not any("Meta" in x for x in r["skipped"])
    assert [ln["line"] for ln in r["lines"]] == ["Search"]
    assert "Free Roam · Google Ads · cliente: cd" in (home / "reports/freeroam/cd/2026-12-09_dry_run.md").read_text(
        encoding="utf-8")
    meta = fr.run(Reg(home, FakeSrc(), FakeGC()), "cd", today=DEC9, platforms=["meta"])
    assert meta["title"] == "Free Roam · Meta" and not meta["actions"] and any("Meta" in x for x in meta["skipped"])
    assert fr.run(Reg(home, FakeSrc(), FakeGC()), "cd", today=DEC9)["title"] == "Free Roam · Google Ads + Meta"
    with pytest.raises(InputError):
        fr.run(Reg(home, FakeSrc(), FakeGC()), "cd", today=DEC9, platforms=["tiktok"])


def test_cli_line_says_the_change_in_words():
    from vacho.cli import _freeroam_line
    assert _freeroam_line({"type": "budget", "campaign": "Search", "before": 34.56, "after": 41.47, "ok": True}) \
        == "Search: presupuesto diario 34.56 → 41.47"
    assert "rechazó" in _freeroam_line({"type": "add_keyword", "keyword": "x", "ok": False, "google_says": "policy"})


def test_report_table_survives_pipes_and_has_bom_for_windows(tmp_path):
    r = {"banner": fr.BANNER, "client": "cd", "date": "2026-12-14", "mode": "dry_run", "lines": [], "questions": [],
         "skipped": [], "actions": [{"type": "budget", "campaign": "TM | Search | Lima", "before": 34.56,
                                     "after": 41.47, "why": "ritmo", "ok": True}]}
    md = fr.to_markdown(r)
    row = next(x for x in md.splitlines() if x.startswith("| budget"))
    assert "TM \\| Search \\| Lima" in row and row.count(" | ") == 4
    fr._save(tmp_path, dict(r))
    raw = (tmp_path / "reports/freeroam/cd/2026-12-14_dry_run.md").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
