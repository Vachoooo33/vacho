"""0c: stored performance and the quick view measure each Meta campaign by its own goal."""

from datetime import date

from vacho import tools
from vacho.dates import parse_date_range

from .test_store import FakeRegistry, home, syncer  # noqa: F401  (fixture)

D0, D1 = date(2026, 11, 28), date(2026, 12, 7)


def boosted(home, extra="json_object('optimization_goal', 'THRUPLAY', 'thruplays', 50, 'actions', json_object())"):
    """c1 optimises for conversations; c2 (s2, a3) is a ThruPlay boost: S/20 and 50 ThruPlays a day, 0 results."""
    reg = FakeRegistry(home)
    syncer(reg).sync("cliente_demo")
    with reg.store.connect() as con:
        con.execute("UPDATE fact_daily SET extra = json_object('optimization_goal', 'CONVERSATIONS', 'actions', "
                    "json_object()) WHERE client = 'cliente_demo'")
        for lvl, eid in (("campaign", "c2"), ("adset", "s2"), ("ad", "a3")):
            con.execute(f"""INSERT INTO fact_daily SELECT * REPLACE ('{eid}' AS entity_id, 'c2' AS campaign_id,
                            'Boost' AS entity_name, 20.0 AS spend, 0.0 AS results, 4000 AS impressions, {extra} AS extra)
                            FROM fact_daily WHERE client = 'cliente_demo' AND level = '{lvl}'
                            AND entity_id IN ('c1', 's1', 'a1')""")
    return reg


def pin_today(monkeypatch):
    """The quick view reads "the last 7/15/30 days": pin today right after the fixture's data, not the real clock."""
    monkeypatch.setattr("vacho.tools._dr", lambda reg, s, v: parse_date_range(v, today=date(2026, 12, 8)))


def perf(reg, level="campaign"):
    return reg.store.performance("cliente_demo", D0, D1, level)


def test_boost_is_measured_in_thruplays_and_left_out_of_cost_per_result(home):
    reg = boosted(home)
    out = perf(reg)
    rows = {r["entity_id"]: r for r in out["rows"]}
    assert "goal" not in rows["c1"]
    assert rows["c2"]["goal"] == {"unit": "thruplays", "count": 500.0, "cost_per": 0.4}
    (meta,) = out["totals_by_platform"]
    assert meta["spend"] == 1200 and meta["results"] == 100
    assert meta["cost_per_result"] == 10.0 and meta["results_spend"] == 1000  # not 12: the boost has no conversations
    assert meta["by_goal"] == {"thruplays": {"spend": 200.0, "count": 500.0, "cost_per": 0.4}}
    assert "goal_note" in out and "resync_hint" not in out
    adsets = {r["entity_id"]: r for r in perf(reg, "adset")["rows"]}
    assert adsets["s2"]["goal"]["unit"] == "thruplays" and "goal" not in adsets["s1"]


def test_quick_view_shows_the_goal_unit(home, monkeypatch):
    pin_today(monkeypatch)
    reg = boosted(home)
    out = tools.quick_view(reg, "cliente_demo")
    row = next(r for r in out["rows"] if r["name"] == "Boost")
    assert row["result_type"] == "thruplays" and row["30d"]["results"] == 500.0 and row["30d"]["cost_per_result"] == 0.4
    assert row.get("trend") != "gasta sin resultados en 7 días"
    assert out["totals_by_platform"]["meta"]["30d"]["by_goal"]["thruplays"]["count"] == 500.0


def test_synced_before_037_asks_for_a_resync_instead_of_zero(home, monkeypatch):
    pin_today(monkeypatch)
    reg = boosted(home, "json_object('optimization_goal', 'THRUPLAY', 'actions', json_object())")
    out = perf(reg)
    c2 = next(r for r in out["rows"] if r["entity_id"] == "c2")
    assert c2["goal"]["count"] is None and c2["goal"]["needs_resync"] and "resync_hint" in out
    assert out["totals_by_platform"][0]["by_goal"]["thruplays"]["incomplete"]
    row = next(r for r in tools.quick_view(reg, "cliente_demo")["rows"] if r["name"] == "Boost")
    assert row["trend"] == "sin datos de su objetivo: re-sincroniza Meta"


def test_reach_campaign_reads_as_cpm(home):
    out = perf(boosted(home, "json_object('optimization_goal', 'REACH', 'actions', json_object())"))
    c2 = next(r for r in out["rows"] if r["entity_id"] == "c2")
    assert c2["goal"] == {"unit": "impressions", "count": 40000.0, "cost_per": 5.0, "per": 1000}


def test_no_goal_campaigns_change_nothing(home):
    reg = FakeRegistry(home)
    syncer(reg).sync("cliente_demo")
    out = perf(reg)
    assert "goal_note" not in out and "by_goal" not in out["totals_by_platform"][0]
    assert out["totals_by_platform"][0]["cost_per_result"] == 10.0
