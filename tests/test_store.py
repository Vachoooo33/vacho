import json
from datetime import date, timedelta

import pytest

from vacho import tools
from vacho.config import ClientConfigs
from vacho.dates import parse_date_range
from vacho.errors import BusyError, InputError
from vacho.registry import Registry
from vacho.sources.google_ads import GoogleAdsSource
from vacho.store import Store, Syncer
from vacho.store.sync import windows

from .conftest import NOSLEEP, FakeGAdsClient, FakeGAdsService, gads_row

TODAY = date(2026, 12, 8)
RESULTS = ["onsite_conversion.messaging_conversation_started_7d", "lead"]


def meta_raw(level, day, spend=100.0, ad="a1"):
    r = {"account_currency": "PEN", "campaign_id": "c1", "campaign_name": "Navidad_WA",
         "spend": str(spend), "impressions": "10000", "reach": "4000", "clicks": "120",
         "inline_link_clicks": "90", "date_start": day, "date_stop": day,
         "actions": [{"action_type": RESULTS[0], "value": "8"}, {"action_type": "lead", "value": "2"}]}
    if level in ("adset", "ad"):
        r.update(adset_id="s1", adset_name="Lima 25-44")
    if level == "ad":
        r.update(ad_id=ad, ad_name=f"Video {ad}")
    return r


class FakeMeta:
    """Returns one row per day per level (two ads at ad level). spend can be bumped."""

    def __init__(self):
        self.calls, self.spend = [], 100.0

    def raw(self, dr, level, daily):
        assert daily is True
        self.calls.append((level, dr.start, dr.end))
        out, d = [], dr.start
        while d <= dr.end:
            if level == "ad":
                out += [meta_raw(level, d.isoformat(), self.spend / 2, "a1"),
                        meta_raw(level, d.isoformat(), self.spend / 2, "a2")]
            else:
                out.append(meta_raw(level, d.isoformat(), self.spend))
            d += timedelta(days=1)
        return out


class FakeRegistry(Registry):
    def __init__(self, home, gads=None):
        super().__init__(ClientConfigs(home))
        self.fake_meta, self.fake_gads = FakeMeta(), gads

    def meta(self, s):
        s.require_meta()
        return self.fake_meta

    def google_ads(self, s):
        s.require_google_ads()
        return self.fake_gads


@pytest.fixture
def home(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("VACHO_BACKFILL_DAYS=10\n")
    (tmp_path / "clients/cliente_demo.env").write_text("META_ACCESS_TOKEN=t\nMETA_AD_ACCOUNT_ID=222\n")
    return tmp_path


def syncer(reg):
    return Syncer(reg, today=TODAY)


def test_windows_split_and_cover_range():
    w = windows(date(2026, 1, 1), date(2026, 3, 5), 31)
    assert [x.start for x in w][0] == date(2026, 1, 1) and w[-1].end == date(2026, 3, 5)
    assert sum(x.days for x in w) == 64


def test_backfill_stores_three_levels_raw_and_normalised(home):
    reg = FakeRegistry(home)
    out = syncer(reg).sync("cliente_demo")
    meta = out["platforms"]["meta"]
    assert meta["status"] == "ok"
    assert meta["range"] == {"start": "2026-11-28", "end": "2026-12-07", "label": "backfill", "days": 10}
    assert meta["rows"] == {"campaign": 10, "adset": 10, "ad": 20}
    # platforms without credentials are skipped, not failed
    assert out["platforms"]["google_ads"]["status"] == "skipped"
    assert out["platforms"]["ga4"]["status"] == "skipped"

    q = reg.store.query("SELECT level, count(*) AS n, sum(spend) AS spend, sum(results) AS r "
                        "FROM fact_daily WHERE client='cliente_demo' GROUP BY level ORDER BY level")
    by = {r["level"]: r for r in q["rows"]}
    assert by["ad"]["spend"] == by["campaign"]["spend"] == 1000
    assert by["campaign"]["r"] == 100  # 8 messages + 2 leads per day
    ad = reg.store.query("SELECT * FROM v_ad_daily WHERE ad_id='a2' ORDER BY date LIMIT 1")["rows"][0]
    assert (ad["campaign_id"], ad["adset_id"], ad["adset_name"], ad["ad_name"]) == \
        ("c1", "s1", "Lima 25-44", "Video a2")
    raw = reg.store.query("SELECT payload FROM raw_rows WHERE entity_kind='ad' LIMIT 1")["rows"][0]
    assert json.loads(raw["payload"])["actions"][1] == {"action_type": "lead", "value": "2"}
    acc = reg.store.query("SELECT sum(spend) AS s FROM v_account_daily")["rows"][0]
    assert acc["s"] == 1000  # campaign level only: ad rows are not double counted


def test_resync_is_idempotent_and_overwrites(home):
    reg = FakeRegistry(home)
    syncer(reg).sync("cliente_demo", "2026-12-01..2026-12-07")
    reg.fake_meta.spend = 300.0
    syncer(reg).sync("cliente_demo", "2026-12-06..2026-12-07")
    rows = reg.store.query("SELECT date, spend FROM v_campaign_daily ORDER BY date")["rows"]
    assert len(rows) == 7
    assert [r["spend"] for r in rows] == [100] * 5 + [300] * 2


def test_incremental_resyncs_lookback_window(home):
    reg = FakeRegistry(home)
    syncer(reg).sync("cliente_demo")
    reg.fake_meta.calls.clear()
    out = syncer(reg).sync("cliente_demo")
    # last stored day 12-07, lookback 7 → 12-01..12-07
    assert out["platforms"]["meta"]["range"]["start"] == "2026-12-01"
    assert out["platforms"]["meta"]["range"]["label"] == "incremental"


def test_google_ads_levels_map_to_adset_and_keep_raw_fields(home):
    (home / "clients/cliente_demo.env").write_text(
        "GOOGLE_ADS_DEVELOPER_TOKEN=d\nGOOGLE_ADS_CLIENT_ID=i\nGOOGLE_ADS_CLIENT_SECRET=s\n"
        "GOOGLE_ADS_REFRESH_TOKEN=r\nGOOGLE_ADS_CUSTOMER_ID=123-456-7890\n")
    from types import SimpleNamespace as NS
    camp = gads_row("Search_Marca", "SEARCH", 50, 1000, 80, 4, 0, cid=7, date="2026-12-07")
    pmax = gads_row("PMax_Ventas", "PERFORMANCE_MAX", 70, 5000, 60, 3, 900, cid=8, date="2026-12-07",
                    asset_group=NS(id=55, name="AG Verano"))
    adg = gads_row("Search_Marca", "SEARCH", 50, 1000, 80, 4, 0, cid=7, date="2026-12-07",
                   ad_group=NS(id=9, name="Marca exacta"))
    ad = gads_row("Search_Marca", "SEARCH", 50, 1000, 80, 4, 0, cid=7, date="2026-12-07",
                  ad_group=NS(id=9, name="Marca exacta"), ad_group_ad=NS(ad=NS(id=321, name="RSA 1")))
    # order of resources in the sync: campaign, ad_group, asset_group, ad
    service = FakeGAdsService([[[camp]], [[adg]], [[pmax]], [[ad]]])
    gads = GoogleAdsSource(FakeGAdsClient(service), "123-456-7890", sleep=NOSLEEP)
    reg = FakeRegistry(home, gads)
    out = syncer(reg).sync("cliente_demo", "yesterday", ["google_ads"])
    assert out["platforms"]["google_ads"]["rows"] == {"campaign": 1, "ad_group": 1,
                                                      "asset_group": 1, "ad": 1}
    rows = reg.store.query("SELECT entity_kind, level, adset_id, adset_name, ad_id, spend "
                           "FROM fact_daily ORDER BY entity_kind")["rows"]
    by = {r["entity_kind"]: r for r in rows}
    assert by["asset_group"]["level"] == "adset" and by["asset_group"]["adset_name"] == "AG Verano"
    assert by["ad"]["ad_id"] == "321" and by["ad"]["adset_id"] == "9"
    raw = reg.store.query("SELECT payload FROM raw_rows WHERE entity_kind='campaign'")["rows"][0]
    payload = json.loads(raw["payload"])
    assert payload["campaign.advertising_channel_type"] == "SEARCH"
    assert payload["metrics.cost_micros"] == 50_000_000


def test_query_is_read_only_and_sandboxed(home):
    reg = FakeRegistry(home)
    syncer(reg).sync("cliente_demo", "yesterday")
    for bad in ("DELETE FROM fact_daily", "SELECT 1; DROP TABLE fact_daily",
                "ATTACH 'x.duckdb'", "COPY fact_daily TO 'x.csv'"):
        with pytest.raises(InputError, match="Only one read statement"):
            reg.store.query(bad)
    (home / "secret.txt").write_text("token=abc\n")
    with pytest.raises(InputError, match="SQL error"):
        reg.store.query(f"SELECT * FROM read_csv('{home / 'secret.txt'}')")
    assert reg.store.query("SELECT count(*) AS n FROM fact_daily")["rows"][0]["n"] == 4
    assert reg.store.query("SELECT * FROM fact_daily", max_rows=2)["truncated"] is True


def test_stored_performance_and_export(home, monkeypatch):
    reg = FakeRegistry(home)
    syncer(reg).sync("cliente_demo")
    monkeypatch.setattr("vacho.tools._dr", lambda reg, s, v: parse_date_range(v, today=TODAY))
    perf = tools.stored_performance(reg, "cliente_demo", "last_7d", "ad")
    assert perf["row_count"] == 2
    assert perf["rows"][0]["spend"] == 350 and perf["rows"][0]["cost_per_result"] == 5  # 10 results per ad-day
    assert perf["totals_by_platform"][0]["spend"] == 700
    out = tools.export_data(reg, "cliente_demo", "ad", "last_7d", "csv")
    assert out["rows"] == 14
    text = open(out["path"]).read()
    assert text.splitlines()[0].startswith("client,platform,account_id,level")
    assert out["path"].startswith(str(home / "data" / "exports"))


def test_status_reports_coverage_and_runs(home):
    reg = FakeRegistry(home)
    assert Store(home / "data").status()["exists"] is False
    syncer(reg).sync("cliente_demo")
    st = tools.data_status(reg, "cliente_demo")
    kinds = {(c["platform"], c["entity_kind"]): c for c in st["coverage"]}
    assert kinds[("meta", "ad")]["rows"] == 20 and kinds[("meta", "ad")]["last_date"] == "2026-12-07"
    assert {r["platform"] for r in st["last_runs"]} == {"meta"}


def test_truncated_read_does_not_block_next_query(home):
    reg = FakeRegistry(home)
    syncer(reg).sync("cliente_demo")
    # ad level has 2 rows; max_rows=1 truncates the first query of performance()
    perf = reg.store.performance("cliente_demo", date(2026, 11, 28), date(2026, 12, 7), "ad",
                                 max_rows=1)
    assert perf["truncated"] is True and perf["totals_by_platform"][0]["spend"] == 1000


def test_server_lists_store_tools(home, monkeypatch):
    import asyncio
    from fastmcp import Client
    from vacho.server import build_server
    reg = FakeRegistry(home)

    async def names():
        async with Client(build_server(reg)) as c:
            return {t.name for t in await c.list_tools()}
    got = asyncio.run(names())
    assert {"sync_data", "data_status", "get_stored_performance", "query_data",
            "export_data", "publish_report", "get_crm_funnel", "audit_google_ads"} <= got


def test_quick_view_7_15_30(home, monkeypatch):
    reg = FakeRegistry(home)
    syncer(reg).sync("cliente_demo")
    monkeypatch.setattr("vacho.tools._dr", lambda reg, s, v: parse_date_range(v, today=TODAY))
    q = tools.quick_view(reg, "cliente_demo")
    row = q["rows"][0]
    assert row["name"] == "Navidad_WA" and row["7d"]["spend"] == 700 and row["trend"] == "estable"
    assert set(q["windows"]) == {"7d", "15d", "30d"} and q["data_until"] == "2026-12-07"
    assert q["totals_by_platform"]["meta"]["7d"]["spend"] == 700


def test_a_first_sync_that_breaks_halfway_goes_on_from_there(home):
    """0.60.2: what was saved stays, the report says so, and the next run brings only what is missing."""
    (home / ".env").write_text("VACHO_BACKFILL_DAYS=60\n")
    reg = FakeRegistry(home)
    good, first = reg.fake_meta.raw, TODAY - timedelta(days=60)
    second = first + timedelta(days=31)

    def raw(dr, level, daily):
        if dr.start >= second:
            raise BusyError("unexpected error", platform="Meta")
        return good(dr, level, daily)
    reg.fake_meta.raw = raw

    class Down:
        def get_all(self, *a, **k):
            raise BusyError("unexpected error (HTTP 400, code 2, subcode 1504044)", platform="Meta")
    reg.fake_meta.client, reg.fake_meta.account = Down(), "act_222"
    m = syncer(reg).sync("cliente_demo")["platforms"]["meta"]
    assert m["diagnosis"]["conclusion"] and m["diagnosis"]["tests"][0]["error"] == "code 2 subcode 1504044"
    last = second - timedelta(days=1)
    assert m["status"] == "error" and m["saved_until"] == last.isoformat() and "sigue desde ahí" in m["note"]
    m = syncer(reg).sync("cliente_demo", f"{first}..{TODAY - timedelta(days=1)}")["platforms"]["meta"]
    assert f"--platform meta --from {second} --to {TODAY - timedelta(days=1)}" in m["note"]  # asked dates: the exact command
    reg.fake_meta.raw = good
    m = syncer(reg).sync("cliente_demo")["platforms"]["meta"]
    assert m["status"] == "ok" and m["range"]["start"] > first.isoformat() and "note" not in m
    with Store(reg.configs.data_dir).connect() as con:
        days = con.execute("SELECT count(DISTINCT date) FROM fact_daily WHERE entity_kind='campaign'").fetchone()[0]
    assert days == 60


def test_a_day_meta_refuses_is_reported_until_it_arrives(home):
    """0.60.2: the rest is saved, what was stored for that day stays, and every total that includes it says so."""
    from vacho import health
    reg, bad = FakeRegistry(home), date(2026, 12, 3)
    syncer(reg).sync("cliente_demo", "2026-12-01..2026-12-02")
    good = reg.fake_meta.raw
    reg.fake_meta.missed, stuck = None, {date(2026, 12, 2), bad}

    class Down:
        def get_all(self, path, *args, **how):
            if path.endswith("/campaigns"):
                return [{"id": "1"}, {"id": "2"}]
            raise BusyError("unexpected error (HTTP 400, code 2, subcode 1504044)", platform="Meta")
    reg.fake_meta.client, reg.fake_meta.account = Down(), "act_222"

    def raw(dr, level, daily):
        rows = good(dr, level, daily)
        for d in stuck if level == "campaign" else ():
            if dr.start <= d <= dr.end:
                reg.fake_meta.missed.setdefault(level, []).append(d)
        return [r for r in rows if level != "campaign" or date.fromisoformat(r["date_start"]) not in stuck]
    reg.fake_meta.raw = raw
    m = syncer(reg).sync("cliente_demo", "2026-12-01..2026-12-07")["platforms"]["meta"]
    assert m["status"] == "partial" and m["missing_days"] == ["2026-12-02", "2026-12-03"]
    assert "--from 2026-12-02 --to 2026-12-03" in m["note"] and reg.fake_meta.missed is None
    assert "cuenta entera" in m["diagnosis"]["conclusion"]  # why, not only which days
    out = tools.stored_performance(reg, "cliente_demo", "2026-12-01..2026-12-07")
    assert out["missing_days"] == {"meta": ["2026-12-02", "2026-12-03"]}
    assert out["rows"][0]["days"] == 6  # the 2nd was already stored: it stays
    assert "missing_days" not in tools.stored_performance(reg, "cliente_demo", "2026-12-01..2026-12-07", level="ad")

    def days():
        return [a["evidence"]["days"] for a in health.check(reg, "cliente_demo", TODAY, save=False)["alerts"]
                if a["check"] == "dias_sin_datos"]
    assert days() == [["2026-12-02", "2026-12-03"]]
    stuck.clear()
    syncer(reg).sync("cliente_demo", "2026-12-02..2026-12-02")
    assert days() == [["2026-12-03"]]
    assert syncer(reg).sync("cliente_demo", "2026-12-03..2026-12-03")["platforms"]["meta"]["status"] == "ok"
    assert days() == [] and "missing_days" not in tools.stored_performance(reg, "cliente_demo", "2026-12-01..2026-12-07")


def test_audio_results_read_the_real_store_by_ad_name(home):
    """0.63: the SQL behind «lo que dice el video, junto a lo que hizo su anuncio» runs on the real tables."""
    from vacho import audio
    reg = FakeRegistry(home)
    syncer(reg).sync("cliente_demo")
    by = audio.results_by_name(reg, "cliente_demo", "2026-12")
    assert set(by) == {"video a1", "video a2"}
    vids = [{"video": "Video a1.mp4"}, {"video": "Video-A2.mov"}]
    out = audio.with_results(vids, by, "2026-12")
    assert vids[0]["results"]["from"] == "2026-12-01" and vids[0]["results"]["to"] == "2026-12-07"
    assert vids[0]["results"]["results"] > 0 and out["compare"]["videos"] == 2
