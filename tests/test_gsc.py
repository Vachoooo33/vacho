from datetime import date, timedelta

import pytest

from vacho import gsc
from vacho.config import ClientConfigs
from vacho.connect import gsc_site
from vacho.dates import DateRange
from vacho.errors import ConfigError, InputError
from vacho.registry import Registry
from vacho.sources.gsc import PAGE, GSCSource
from vacho.store.sync import Syncer

TODAY = date(2026, 12, 18)
Y = TODAY - timedelta(days=1)


class Resp:
    def __init__(self, status=200, data=None, text=""):
        self.status_code, self._data, self.text = status, data or {}, text

    def json(self):
        return self._data


class Session:
    def __init__(self, answers):
        self.answers, self.calls = list(answers), []

    def request(self, method, url, json=None, timeout=None):
        self.calls.append((method, url, json))
        return self.answers.pop(0)


def test_query_pages_until_a_short_page_and_maps_dimensions():
    full = [{"keys": ["2026-12-01", f"q{i}"], "clicks": 1, "impressions": 10, "position": 3.0} for i in range(PAGE)]
    s = Session([Resp(data={"rows": full}), Resp(data={"rows": full[:2]})])
    src = GSCSource(s, "sc-domain:ejemplo.pe", sleep=lambda x: None)
    out = src.query(DateRange(date(2026, 12, 1), date(2026, 12, 1), "custom"), ["date", "query"])
    assert len(out) == PAGE + 2 and out[0] == {"date": "2026-12-01", "query": "q0", "clicks": 1.0,
                                               "impressions": 10.0, "position": 3.0}
    assert s.calls[0][1].endswith("/sites/sc-domain%3Aejemplo.pe/searchAnalytics/query")
    assert s.calls[1][2]["startRow"] == PAGE and s.calls[0][2]["dataState"] == "all"


@pytest.mark.parametrize("status,msg,hint", [
    (403, "Request had insufficient authentication scopes.", "google-auth"),
    (403, "User does not have sufficient permission for site 'sc-domain:x.pe'.", "Users and permissions"),
    (404, "Not found", "sc-domain:example.com"),
    (403, "Google Search Console API has not been used in project 123 before or it is disabled.",
     "searchconsole.googleapis.com"),
])
def test_errors_say_what_to_do(status, msg, hint):
    src = GSCSource(Session([Resp(status, {"error": {"message": msg}})]), "sc-domain:x.pe", sleep=lambda x: None)
    with pytest.raises(ConfigError) as e:
        src.sites()
    assert hint in (e.value.hint or "")


def test_server_errors_are_retried():
    s = Session([Resp(503, {"error": {"message": "backend"}}), Resp(data={"siteEntry": [{"siteUrl": "x"}]})])
    assert GSCSource(s, "x", sleep=lambda x: None).sites() == [{"siteUrl": "x"}]


@pytest.mark.parametrize("raw,want", [
    ("sc-domain:Ejemplo.pe", "sc-domain:ejemplo.pe"), ("www.ejemplo.pe", "sc-domain:ejemplo.pe"),
    ("https://www.ejemplo.pe", "https://www.ejemplo.pe/"), ("https://www.ejemplo.pe/blog/", "https://www.ejemplo.pe/blog/"),
    ("", ""), ("no es un sitio", False), ("sc-domain:", False),
])
def test_site_is_written_as_search_console_writes_it(raw, want):
    assert gsc_site(raw) == want


# ---- sync and analysis ---------------------------------------------------------------------------
class FakeGSC:
    """Every day: brand query on top, a non-brand query in position 8, and a page seen a lot with few clicks."""

    def __init__(self, clicks=10.0):
        self.clicks = clicks

    def totals(self, dr):
        return [{"date": (dr.start + timedelta(days=i)).isoformat(), "clicks": self.clicks * 2, "impressions": 400.0,
                 "position": 6.0} for i in range(dr.days)]

    def detail(self, dr):
        out = []
        for i in range(dr.days):
            d = (dr.start + timedelta(days=i)).isoformat()
            out += [{"date": d, "query": "clínica ejemplo", "page": "https://ejemplo.pe/", "country": "per",
                     "device": "MOBILE", "clicks": self.clicks, "impressions": 20.0, "position": 1.2},
                    {"date": d, "query": "dolor de rodilla", "page": "https://ejemplo.pe/rodilla", "country": "per",
                     "device": "MOBILE", "clicks": 1.0, "impressions": 60.0, "position": 8.0},
                    {"date": d, "query": "precio terapia", "page": "https://ejemplo.pe/precios", "country": "per",
                     "device": "DESKTOP", "clicks": 0.0, "impressions": 15.0, "position": 4.5}]
        return out


class GSCRegistry(Registry):
    def __init__(self, home):
        super().__init__(ClientConfigs(home))
        self.fake = FakeGSC()

    def gsc(self, s):
        s.require_gsc()
        return self.fake


@pytest.fixture
def reg(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("VACHO_BACKFILL_DAYS=56\n")
    (tmp_path / "clients/cd.env").write_text("GSC_SITE_URL=sc-domain:ejemplo.pe\nGSC_MARCA=Clínica Ejemplo\n")
    return GSCRegistry(tmp_path)


def test_sync_stores_totals_and_detail_and_skips_without_property(reg, tmp_path):
    out = Syncer(reg, today=TODAY).sync("cd", platforms=["gsc"])["platforms"]["gsc"]
    assert out["status"] == "ok" and out["rows"] == {"days": 56, "query_page_rows": 168}
    st = reg.store.status("cd")["coverage"]
    assert any(r["platform"] == "gsc" and r["last_date"] == Y.isoformat() for r in st)
    (tmp_path / "clients/otro.env").write_text("META_ACCESS_TOKEN=t\n")
    assert Syncer(reg, today=TODAY).sync("otro", platforms=["gsc"])["platforms"]["gsc"]["status"] == "skipped"


def test_search_performance_totals_brand_and_opportunities(reg):
    Syncer(reg, today=TODAY).sync("cd", platforms=["gsc"])
    out = gsc.search_performance(reg, "cd", "last_28d", "query", today=TODAY)
    assert out["totals"] == {"clicks": 560, "impressions": 11200, "ctr": 0.05, "position": 6.0}
    assert out["change"] == {"clicks": 0.0, "impressions": 0.0, "position": 0.0}
    assert out["detail_covers"] == 0.55  # 11 of 20 clicks a day are explained by the breakdown
    assert out["brand"]["brand"]["clicks"] == 280 and out["brand"]["non_brand"]["clicks"] == 28
    assert [o["query"] for o in out["opportunities"]] == ["dolor de rodilla", "precio terapia"]
    assert out["rows"][0]["query"] == "clínica ejemplo" and out["row_count"] == 3
    assert [p["page"] for p in out["low_ctr_pages"]] == ["https://ejemplo.pe/precios"]  # 420 impr., position 4.5, 0 clicks
    pages = gsc.search_performance(reg, "cd", "last_28d", "page", contains="rodilla", today=TODAY)
    assert [r["page"] for r in pages["rows"]] == ["https://ejemplo.pe/rodilla"]


def test_previous_period_change_and_no_brand_words(reg, tmp_path):
    Syncer(reg, today=TODAY).sync("cd", platforms=["gsc"])
    reg.fake.clicks = 20.0
    Syncer(reg, today=TODAY).sync("cd", date_range="last_28d", platforms=["gsc"])
    (tmp_path / "clients/cd.env").write_text("GSC_SITE_URL=sc-domain:ejemplo.pe\n")
    out = gsc.search_performance(reg, "cd", "last_28d", "device", today=TODAY)
    assert out["change"]["clicks"] == 1.0 and "brand" not in out and "brand_note" in out
    assert {r["device"] for r in out["rows"]} == {"MOBILE", "DESKTOP"}
    assert [o["query"] for o in out["opportunities"]] == ["dolor de rodilla", "precio terapia"]


def test_search_performance_needs_data_and_a_valid_by(reg):
    with pytest.raises(InputError):
        gsc.search_performance(reg, "cd", by="keyword", today=TODAY)
    with pytest.raises(ConfigError):
        gsc.search_performance(reg, "cd", today=TODAY)


def test_setup_is_a_dry_run_until_confirmed(reg, tmp_path):
    dry = gsc.save_settings(reg, "cd", site="www.otro.pe", brand="Otro, Otro Perú")
    assert dry["dry_run"] and dry["would_set"] == {"GSC_SITE_URL": "sc-domain:otro.pe", "GSC_MARCA": "Otro,Otro Perú"}
    assert "otro.pe" not in (tmp_path / "clients/cd.env").read_text()
    gsc.save_settings(reg, "cd", site="www.otro.pe", confirm=True)
    assert "GSC_SITE_URL=sc-domain:otro.pe" in (tmp_path / "clients/cd.env").read_text()
    with pytest.raises(InputError):
        gsc.save_settings(reg, "cd", site="no válido", confirm=True)
