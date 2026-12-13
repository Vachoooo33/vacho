from datetime import date, timedelta

import pytest

from vacho import health as h
from vacho.config import ClientConfigs
from vacho.registry import Registry

TODAY = date(2026, 12, 10)
Y = TODAY - timedelta(days=1)


def series(n=16, spend=20.0, clicks=25, results=1.0, **override):
    days = {Y - timedelta(days=i): {"spend": spend, "clicks": clicks, "results": results} for i in range(n)}
    for i, v in override.items():
        days[Y - timedelta(days=int(i[1:]))].update(v)
    return days


def checks(alerts):
    return {a["check"] for a in alerts}


def test_healthy_account_has_no_alerts():
    a = []
    h.ads_checks(series(), "google_ads", Y, a)
    assert a == []


def test_tracking_break_is_high():
    a = []
    h.ads_checks(series(d0={"results": 0}, d1={"results": 0}), "google_ads", Y, a)
    assert checks(a) == {"tracking"} and a[0]["severity"] == "alta"


def test_spend_zero_low_and_spike():
    for over, expect in (({"spend": 0, "clicks": 0}, "gasto_cero"), ({"spend": 4, "clicks": 5}, "gasto_bajo"),
                         ({"spend": 50, "clicks": 60}, "gasto_alto")):
        a = []
        h.ads_checks(series(d0=over), "google_ads", Y, a)
        assert expect in checks(a)


def test_cpc_spike():
    a = []
    h.ads_checks(series(d0={"spend": 30, "clicks": 12}), "google_ads", Y, a)  # CPC 2.5 vs 0.8
    assert "cpc_alto" in checks(a)


def test_ga4_event_stops_arriving():
    days = {Y - timedelta(days=i): {"sessions": 80, "events": {"generate_lead": 0 if i < 2 else 1}}
            for i in range(16)}
    a = []
    h.ga4_checks(days, ["generate_lead"], Y, a)
    assert checks(a) == {"evento_caido"}


def test_reconcile_and_sync_checks():
    a = []
    h.reconcile(9, 10, "generate_lead", a)
    assert a == []
    h.reconcile(20, 10, "generate_lead", a)
    assert checks(a) == {"conciliacion"}
    b = []
    h.sync_checks([("google_ads", "ok", Y, None), ("ga4", "error", None, "403 permission"),
                   ("ga4", "ok", Y, None), ("meta", "ok", Y - timedelta(days=3), None)], Y, b)
    assert {(x["platform"], x["check"]) for x in b} == {("ga4", "sync_fallo"), ("meta", "datos_viejos")}


@pytest.fixture
def reg(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / "clients/cd.env").write_text("GOOGLE_ADS_CUSTOMER_ID=1\nGA4_PROPERTY_ID=2\n"
                                            "GA4_KEY_EVENTS=generate_lead,tmwhatsapp_click\n")
    return Registry(ClientConfigs(tmp_path))


def test_check_on_real_store(reg):
    with reg.store.connect() as con:
        for i in range(16):
            d = Y - timedelta(days=i)
            res = 0 if i < 2 else 1
            con.execute("INSERT INTO fact_daily (client, platform, account_id, level, entity_kind, date, entity_id, "
                        "campaign_id, spend, clicks, results, synced_at) VALUES ('cd', 'google_ads', '1', "
                        "'campaign', 'campaign', ?, '7', '7', 20, 25, ?, now())", [d, res])
            con.execute("INSERT INTO ga4_daily VALUES ('cd', '2', ?, 'google', 'cpc', 'S', '7', 60, 50, 3, ?, now())",
                        [d, '{"keyEvents:generate_lead": %d, "keyEvents:tmwhatsapp_click": 2}' % res])
        con.execute("INSERT INTO sync_runs VALUES ('cd', 'google_ads', ?, ?, 10, 'ok', NULL, now(), now())", [Y, Y])
    out = h.check(reg, "cd", today=TODAY)
    assert not out["ok"] and {"tracking", "evento_caido"} <= checks(out["alerts"])
    assert out["alerts"][0]["severity"] == "alta"
    assert (reg.configs.root / "reports/health/cd/2026-12-10.md").exists()


def test_unsynced_yesterday_is_not_zero_spend(reg):
    # Published after midnight: the store ends the day before "yesterday". No gasto_cero, no sesiones_bajas.
    with reg.store.connect() as con:
        for i in range(1, 17):
            d = Y - timedelta(days=i)
            con.execute("INSERT INTO fact_daily (client, platform, account_id, level, entity_kind, date, entity_id, "
                        "campaign_id, spend, clicks, results, synced_at) VALUES ('cd', 'google_ads', '1', "
                        "'campaign', 'campaign', ?, '7', '7', 20, 25, 1, now())", [d])
            con.execute("INSERT INTO ga4_daily VALUES ('cd', '2', ?, 'google', 'cpc', 'S', '7', 60, 50, 3, ?, now())",
                        [d, '{"keyEvents:generate_lead": 1}'])
        for p in ("google_ads", "ga4"):
            con.execute("INSERT INTO sync_runs VALUES ('cd', ?, ?, ?, 10, 'ok', NULL, now(), now())",
                        [p, Y - timedelta(days=30), Y - timedelta(days=1)])
    assert checks(h.check(reg, "cd", today=TODAY, save=False)["alerts"]) == set()
    with reg.store.connect() as con:  # once the sync covers yesterday, a real zero day does alert
        con.execute("INSERT INTO sync_runs VALUES ('cd', 'google_ads', ?, ?, 0, 'ok', NULL, now(), now())", [Y, Y])
    assert "gasto_cero" in checks(h.check(reg, "cd", today=TODAY, save=False)["alerts"])


def test_check_on_empty_store_is_ok(reg):
    out = h.check(reg, "cd", today=TODAY, save=False)
    assert out["ok"] and out["alerts"] == []


def test_backfill_of_old_dates_is_not_stale_data():
    from datetime import date, timedelta
    from vacho import health as h
    y = date(2026, 12, 9)
    alerts = []  # newest first: a backfill up to June ran after the daily sync up to yesterday
    h.sync_checks([("google_ads", "ok", date(2026, 6, 11), None), ("google_ads", "ok", y, None),
                   ("ga4", "ok", date(2026, 6, 11), None)], y, alerts)
    assert [a["check"] for a in alerts] == ["datos_viejos"] and alerts[0]["platform"] == "ga4"
