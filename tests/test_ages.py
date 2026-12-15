"""0.55: spend by age vs the client's target ages, Meta and Google. Fakes only, no network."""
from datetime import date, timedelta
from types import SimpleNamespace as NS

import pytest

from vacho import ages
from vacho import parte as pt
from vacho.config import ClientConfigs
from vacho.registry import Registry
from vacho.sources.google_ads import GoogleAdsSource
from vacho.store import Syncer

from .conftest import FakeGAdsClient, FakeGAdsService

TODAY = date(2026, 12, 15)
RESULTS = ["onsite_conversion.messaging_conversation_started_7d"]
SPLIT = {"18-24": (5, 1), "25-34": (40, 8), "35-44": (30, 6), "55-64": (20, 2), "65+": (5, 0)}  # spend, results


class FakeMeta:
    """Normal daily rows (enough for the sync) plus the age breakdown."""
    def raw(self, dr, level, daily):
        out, d = [], dr.start
        while d <= dr.end:
            r = {"account_currency": "PEN", "campaign_id": "c1", "campaign_name": "Mensajes", "spend": "100",
                 "impressions": "1000", "clicks": "10", "date_start": d.isoformat(),
                 "actions": [{"action_type": RESULTS[0], "value": "23"}]}
            if level in ("adset", "ad"):
                r.update(adset_id="s1", adset_name="S")
            if level == "ad":
                r.update(ad_id="a1", ad_name="A")
            out.append(r)
            d += timedelta(days=1)
        return out

    def age_raw(self, dr):
        out, d = [], dr.start
        while d <= dr.end:
            for age, (sp, res) in SPLIT.items():
                out.append({"date_start": d.isoformat(), "campaign_id": "c1", "campaign_name": "Mensajes",
                            "age": age, "spend": str(sp), "impressions": "100", "clicks": "2",
                            "actions": [{"action_type": RESULTS[0], "value": str(res)}]})
            d += timedelta(days=1)
        return out


class Reg(Registry):
    def meta(self, s):
        s.require_meta()
        return FakeMeta()


@pytest.fixture
def home(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("VACHO_BACKFILL_DAYS=10\n")
    (tmp_path / "clients/tienda.env").write_text(
        "META_ACCESS_TOKEN=t\nMETA_AD_ACCOUNT_ID=222\nEDADES_OBJETIVO=25-45\n"
        f"META_RESULT_ACTIONS={RESULTS[0]}\n")
    return tmp_path


def test_target_and_buckets():
    assert ages.target("25-45") == (25, 45) and ages.target("25+") == (25, 200) and ages.target("25-65") == (25, 200)
    assert ages.target("25") is None and ages.target("45-25") is None
    assert ages.bucket("AGE_RANGE_25_34") == "25-34" and ages.bucket("AGE_RANGE_65_UP") == "65+"
    assert ages.bucket("AGE_RANGE_UNDETERMINED") == "desconocida" and ages.bucket("65+") == "65+"
    t = (25, 45)
    assert [ages.where(b, t) for b in ("18-24", "25-34", "35-44", "45-54", "65+")] == \
        ["fuera", "dentro", "dentro", "en parte", "fuera"]


def test_sync_stores_ages_and_breakdown_says_what_went_outside(home):
    reg = Reg(ClientConfigs(home))
    out = Syncer(reg, today=TODAY).sync("tienda", platforms=["meta"])
    assert out["platforms"]["meta"]["ages"] == {"status": "ok", "rows": 50}  # 10 days × 5 ages
    b = ages.breakdown(reg, "tienda", 7, today=TODAY)
    m = b["platforms"]["meta"]
    assert b["target"] == "25–45" and m["total_spend"] == 700
    assert m["outside_ages"] == ["18-24", "55-64", "65+"] and m["outside_share"] == pytest.approx(0.3)
    assert m["outside_cpr"] == pytest.approx(10.0) and m["inside_cpr"] == pytest.approx(5.0)
    assert m["advice"].startswith("Si el conjunto tiene Advantage+")


def test_parte_warns_and_flags_cheaper_results_outside(home):
    global SPLIT
    reg = Reg(ClientConfigs(home))
    Syncer(reg, today=TODAY).sync("tienda", platforms=["meta"])
    p = pt.client_parte(reg, "tienda", today=TODAY)
    ojo = [x for x in pt.lines(p)["ojo"] if "edades" in x]
    assert ojo and "el 30% del gasto de los últimos 7 días" in ojo[0] and "18-24, 55-64, 65+" in ojo[0]
    assert "cada resultado costó" in ojo[0]
    old = SPLIT
    SPLIT = {"25-34": (40, 4), "55-64": (60, 20)}  # outside is cheaper: check the CRM first
    try:
        Syncer(reg, today=TODAY).sync("tienda", "2026-12-08..2026-12-14", platforms=["meta"])
        ojo = [x for x in pt.lines(pt.client_parte(reg, "tienda", today=TODAY))["ojo"] if "edades" in x]
        assert "salió más barato" in ojo[0] and "CRM" in ojo[0]
    finally:
        SPLIT = old


def test_without_target_it_asks_and_the_parte_stays_quiet(home):
    env = home / "clients/tienda.env"
    env.write_text(env.read_text().replace("EDADES_OBJETIVO=25-45\n", ""))
    reg = Reg(ClientConfigs(home))
    Syncer(reg, today=TODAY).sync("tienda", platforms=["meta"])
    b = ages.breakdown(reg, "tienda", today=TODAY)
    assert "EDADES_OBJETIVO" in b["ask"] and "outside_share" not in b["platforms"]["meta"]
    assert not [x for x in pt.lines(pt.client_parte(reg, "tienda", today=TODAY))["ojo"] if "edades" in x]


def test_google_age_rows_are_added_up_per_campaign_day_and_age():
    def row(ag, age, cost, conv):
        return NS(segments=NS(date="2026-12-14"), campaign=NS(id=7, name="Búsqueda"),
                  ad_group_criterion=NS(age_range=NS(type=NS(name=age))),
                  metrics=NS(cost_micros=int(cost * 1e6), impressions=10, clicks=1, conversions=conv))
    svc = FakeGAdsService([[[row(1, "AGE_RANGE_25_34", 10, 1), row(2, "AGE_RANGE_25_34", 5, 1),
                             row(1, "AGE_RANGE_65_UP", 3, 0), row(1, "AGE_RANGE_UNDETERMINED", 2, 0)]]])
    src = GoogleAdsSource(FakeGAdsClient(svc), "123")
    from vacho.dates import DateRange
    recs = src.age_records(DateRange(date(2026, 12, 14), date(2026, 12, 14), "x"))
    assert "FROM age_range_view" in svc.queries[0][1]
    rows = {r["age"]: r for r in ages.gads_rows("tienda", "123", recs, None)}
    assert rows["25-34"]["spend"] == 15 and rows["25-34"]["results"] == 2 and set(rows) == {"25-34", "65+", "desconocida"}
    b = ages.platform_ages([(r["age"], r["spend"], r["results"]) for r in rows.values()], (25, 45))
    assert b["unknown_share"] == 0.1 and b["outside_share"] == pytest.approx(3 / 18, abs=0.001)
    assert ages.alert_line("google_ads", b, (25, 45), str) is None  # 17%: under the 20% line


def test_sync_survives_a_platform_without_age_support(home):
    class Old(FakeMeta):
        age_raw = None
    class R(Registry):
        def meta(self, s):
            return Old()
    out = Syncer(R(ClientConfigs(home)), today=TODAY).sync("tienda", platforms=["meta"])
    assert out["platforms"]["meta"]["status"] == "ok" and out["platforms"]["meta"]["ages"] == {"status": "skipped"}
