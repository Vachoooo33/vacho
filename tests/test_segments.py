"""0.56: spend by gender and place vs the business's audience, and saving that audience. Fakes, no network."""
from datetime import date, timedelta
from types import SimpleNamespace as NS

import pytest

from vacho import parte as pt
from vacho import segments as sg
from vacho.config import ClientConfigs
from vacho.dates import DateRange
from vacho.errors import InputError
from vacho.registry import Registry
from vacho.sources.google_ads import GoogleAdsSource
from vacho.store import Syncer

from .conftest import FakeGAdsClient, FakeGAdsService
from .test_ages import FakeMeta as AgeMeta

TODAY = date(2026, 12, 15)
RESULTS = ["onsite_conversion.messaging_conversation_started_7d"]
BY = {"gender": {"female": (60, 12), "male": (35, 3), "unknown": (5, 0)},
      "region": {"Lima Region": (70, 14), "Arequipa": (10, 2), "Cusco": (15, 1), "Piura": (5, 0)}}


class FakeMeta(AgeMeta):
    def segment_raw(self, dr, dim):
        out, d = [], dr.start
        while d <= dr.end:
            for v, (sp, res) in BY[dim].items():
                out.append({"date_start": d.isoformat(), "campaign_id": "c1", "campaign_name": "Mensajes", dim: v,
                            "spend": str(sp), "impressions": "100", "clicks": "2",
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
        f"META_ACCESS_TOKEN=t\nMETA_AD_ACCOUNT_ID=222\nMETA_RESULT_ACTIONS={RESULTS[0]}\n")
    return tmp_path


def reg(home):
    return Reg(ClientConfigs(home))


def save(home, **kw):
    return sg.save_targets(reg(home), "tienda", confirm=True, **kw)


def test_save_targets_previews_then_saves_and_validates(home):
    out = sg.save_targets(reg(home), "tienda", ages="25-45", gender="mujeres", places=["Lima", "Arequipa"])
    assert out["dry_run"] and out["in_words"] == {"edades": "25–45", "género": "mujeres", "ubicaciones": "Lima, Arequipa"}
    assert "EDADES_OBJETIVO" not in (home / "clients/tienda.env").read_text()
    save(home, ages="25-45", gender="mujeres", places=["Lima", "Arequipa"])
    s = reg(home).settings("tienda")
    assert (s.target_ages, s.target_gender, s.target_places) == ("25-45", "mujeres", "Lima,Arequipa")
    for bad in ({"ages": "viejos"}, {"gender": "otros"}, {"places": ["Lima, Callao"]}, {}):
        with pytest.raises(InputError):
            sg.save_targets(reg(home), "tienda", **bad)


def test_sync_stores_gender_and_region_and_parte_warns(home):
    save(home, gender="mujeres", places=["Lima", "Arequipa"])
    r = reg(home)
    out = Syncer(r, today=TODAY).sync("tienda", platforms=["meta"])
    assert out["platforms"]["meta"]["gender"]["status"] == "ok" and out["platforms"]["meta"]["region"]["rows"] == 40
    g = sg.breakdown(r, "tienda", "gender", today=TODAY)["platforms"]["meta"]
    assert g["outside_values"] == ["hombres"] and g["outside_share"] == pytest.approx(35 / 95, abs=0.001)
    assert g["unknown_share"] == 0.05 and "Advantage+" in g["advice"]
    reg_b = sg.breakdown(r, "tienda", "region", today=TODAY)["platforms"]["meta"]
    assert reg_b["outside_values"] == ["Cusco", "Piura"] and reg_b["outside_share"] == pytest.approx(0.2)
    ojo = pt.lines(pt.client_parte(r, "tienda", today=TODAY))["ojo"]
    gl = next(x for x in ojo if "hombres" in x)
    assert "el 37% del gasto" in gl and "el público del negocio es mujeres" in gl and "Y ahí cada resultado costó" in gl
    rl = next(x for x in ojo if "fuera de Lima, Arequipa" in x)
    assert "(a Cusco, Piura)" in rl and "viven o estuvieron recientemente" in rl


def test_without_audience_it_asks(home):
    r = reg(home)
    Syncer(r, today=TODAY).sync("tienda", platforms=["meta"])
    b = sg.breakdown(r, "tienda", "region", today=TODAY)
    assert "¿En qué ciudades" in b["ask"] and "outside_share" not in b["platforms"]["meta"]
    assert not [x for x in pt.lines(pt.client_parte(r, "tienda", today=TODAY))["ojo"] if "gasto de los últimos" in x]


def test_places_match_without_accents_or_region_words():
    assert sg._inside("region", "Lima Region", ["lima"]) == "dentro"
    assert sg._inside("region", "Región Junín", ["Junin"]) == "dentro"
    assert sg._inside("region", "Cusco", ["Lima"]) == "fuera"
    assert sg._inside("region", "desconocido", ["Lima"]) is None
    assert sg.value("gender", "FEMALE") == "mujeres" and sg.value("gender", "UNDETERMINED") == "desconocido"


def test_google_gender_and_region_with_names():
    def row(**kw):
        return NS(segments=NS(date="2026-12-14", geo_target_region=kw.get("region")), campaign=NS(id=7, name="B"),
                  ad_group_criterion=NS(gender=NS(type=NS(name=kw.get("g", "FEMALE")))),
                  metrics=NS(cost_micros=int(kw.get("cost", 10) * 1e6), impressions=10, clicks=1, conversions=1))
    geo = NS(geo_target_constant=NS(resource_name="geoTargetConstants/20750", name="Lima"))
    svc = FakeGAdsService([[[row(g="FEMALE"), row(g="MALE", cost=5)]],
                           [[row(region="geoTargetConstants/20750"), row(region="geoTargetConstants/20750")]],
                           [[geo]]])
    src = GoogleAdsSource(FakeGAdsClient(svc), "123")
    dr = DateRange(date(2026, 12, 14), date(2026, 12, 14), "x")
    recs, _ = src.segment_records(dr, "gender")
    rows = {r["value"]: r["spend"] for r in sg.gads_rows("t", "123", "gender", recs, None)}
    assert rows == {"mujeres": 10, "hombres": 5} and "FROM gender_view" in svc.queries[0][1]
    recs, names = src.segment_records(dr, "region")
    assert names == {"geoTargetConstants/20750": "Lima"} and "FROM user_location_view" in svc.queries[1][1]
    # Google refuses this view when it filters by a field that is not selected
    assert "campaign.status" in svc.queries[1][1].split(" FROM ")[0] and "campaign.status !=" in svc.queries[1][1]
    rows = sg.gads_rows("t", "123", "region", recs, None, names)
    assert [(r["value"], r["spend"]) for r in rows] == [("Lima", 20)]


def test_zero_client_gets_the_saved_audience_and_history_is_compared(home, monkeypatch):
    from vacho import launch as la, launch_structure as ls, month
    from .test_launch_structure import FakeMeta as SMeta
    env = home / "clients/tienda.env"
    env.write_text(env.read_text().replace("META_AD_ACCOUNT_ID=222", "META_AD_ACCOUNT_ID=act_868")
                   + "META_WRITE_ACCESS_TOKEN=w\nMETA_PAGE_ID=111\nMETA_LAUNCH_ENABLED=true\n")
    (home / ".env").write_text("VACHO_ENABLE_WRITES=true\n")
    save(home, ages="25-45", gender="mujeres", places=["Lima"])
    month.save_proposal(reg(home), "tienda", [{"platform": "meta", "combo": "leads.whatsapp.conversations",
                                               "budget": 1600}], "2026-12")
    out = ls.build(reg(home), "tienda", "2026-12", meta=SMeta(), today=TODAY + timedelta(days=1))
    assert out["audience_found"]["vs_saved"] == ["edades 25–65 y el público guardado es 25–45",
                                                 "género todos y el público guardado es mujeres"]
    monkeypatch.setattr(la, "_find_adsets", lambda m, s, mo: (None, None))
    out = ls.build(reg(home), "tienda", "2026-12", meta=SMeta(), today=TODAY + timedelta(days=1),
                   whatsapp_number="+51900500500")
    assert out["suggested_audience"] == {"age_min": 25, "age_max": 45, "gender": "mujeres", "places": ["Lima"]}
    assert any("público guardado" in m for m in out["missing"])


def test_first_steps_offers_the_audience_step(home):
    from vacho.welcome import first_steps
    out = first_steps(ClientConfigs(home), [], None, today=TODAY)
    st = {s["key"]: s for s in out["steps"]}
    assert st["publico"]["optional"] and st["publico"]["detail"] == {"sin_publico": ["tienda"]}
