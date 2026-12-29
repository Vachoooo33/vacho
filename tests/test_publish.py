import json
from datetime import date

import pytest
import responses

from vacho import publish, schedule
from vacho.cli import run
from vacho.errors import ConfigError, InputError

from .test_store import FakeRegistry, home, syncer  # noqa: F401  (fixture)

URL = "https://crowbar.pe/api/publish"
KEY = "vch_" + "x" * 43


def seeded(home, key=True, name=None):
    env = "VACHO_BACKFILL_DAYS=10\n" + (f"VACHO_PUBLISH_KEY={KEY}\n" if key else "")
    (home / ".env").write_text(env)
    if name:
        with (home / "clients/cliente_demo.env").open("a") as f:
            f.write(f"VACHO_CLIENT_NAME={name}\n")
    reg = FakeRegistry(home)
    syncer(reg).sync("cliente_demo")
    with reg.store.connect() as con:  # two GA4 rows on one day, one on the last stored day
        con.executemany(
            "INSERT INTO ga4_daily VALUES ('cliente_demo','p1',?,?,'cpc','x','1',5,4,?,NULL,now())",
            [(date(2026, 12, 6), "google", 2.0), (date(2026, 12, 6), "meta", 1.0),
             (date(2026, 12, 7), "google", 3.0)])
    return reg


def test_build_workspace_matches_portal_contract(home):
    reg = seeded(home, name="Clínica Demo <b>")
    ws = publish.build_workspace(reg, "cliente_demo", days=14)["workspace"]
    assert ws["id"] == "cliente_demo" and ws["currency"] == "PEN"
    assert ws["updated"] == "2026-12-07" and ws["start"] == "2026-11-24" and ws["days"] == 14
    assert ws["utm_gaps"] is None and ws["name"] == "Clínica Demo <b>"  # the portal escapes
    meta, ga4 = ws["accounts"]
    assert (meta["platform"], meta["label"], meta["result"]) == ("meta", "Meta Ads", "messages_leads")
    assert all(len(v) == 14 for v in meta["daily"].values())
    assert meta["daily"]["spend"][:4] == [0, 0, 0, 0]  # before the backfill: zero, not missing
    assert sum(meta["daily"]["spend"]) == 1000 and sum(meta["daily"]["results"]) == 100
    assert ga4 == {"platform": "ga4", "label": "GA4", "result": "key_events",
                   "daily": {"results": [0.0] * 12 + [3.0, 3.0]}}
    blob = json.dumps(ws)
    assert "Navidad_WA" not in blob and "222" not in blob  # no campaign names or account ids


def test_result_kind_mapping():
    assert publish._result_kind("meta", "onsite_conversion.messaging_conversation_started_7d") == "messages"
    assert publish._result_kind("meta", "lead+offsite_conversion.fb_pixel_lead") == "leads"
    assert publish._result_kind("google_ads", "conversions (primary)") == "conversions"
    assert publish._result_kind("meta", "onsite_conversion.messaging_conversation_started_7d+lead") == "messages_leads"
    assert publish._labels([("meta", "1"), ("meta", "2"), ("ga4", "p")]) == \
        {("meta", "1"): "Meta Ads 1", ("meta", "2"): "Meta Ads 2", ("ga4", "p"): "GA4"}


def test_build_errors(home):
    reg = FakeRegistry(home)
    with pytest.raises(InputError):
        publish.build_workspace(reg, "cliente_demo")  # empty store
    reg = seeded(home)
    with pytest.raises(InputError):
        publish.build_workspace(reg, "cliente_demo", days=401)


@responses.activate
def test_publish_sends_bearer_and_body(home):
    reg = seeded(home)
    responses.post(URL, json={"ok": True, "id": "abc-cliente_demo", "published_at": "t"})
    out = publish.publish(reg, "cliente_demo", days=10)
    assert out["published"] and out["portal_id"] == "abc-cliente_demo"
    call = responses.calls[0].request
    assert call.headers["Authorization"] == f"Bearer {KEY}"
    body = json.loads(call.body)
    assert body["workspace"]["days"] == 10 and KEY not in call.body.decode()
    assert KEY not in json.dumps(out)


@responses.activate
def test_dry_run_sends_nothing_and_errors_are_clear(home):
    reg = seeded(home)
    out = publish.publish(reg, "cliente_demo", dry_run=True)
    assert out["dry_run"] and out["accounts"][0]["spend"] == 1000 and not responses.calls
    responses.post(URL, status=401, json={"error": "unauthorized"})
    with pytest.raises(ConfigError, match="rejected"):
        publish.publish(reg, "cliente_demo")


def test_key_only_from_root_env(home, monkeypatch):
    monkeypatch.setenv("VACHO_PUBLISH_KEY", KEY)
    with (home / "clients/cliente_demo.env").open("a") as f:
        f.write(f"VACHO_PUBLISH_KEY={KEY}\n")
    reg = FakeRegistry(home)
    assert not publish.publish_configured(reg)
    (home / ".env").write_text(f"VACHO_PUBLISH_KEY={KEY}\nVACHO_PUBLISH_URL=http://example.com\n")
    with pytest.raises(ConfigError, match="https"):
        publish._target(FakeRegistry(home))


@responses.activate
def test_cli_sync_publish_logs_status(home, monkeypatch, tmp_path):
    seeded(home)
    monkeypatch.setenv("VACHO_HOME", str(home))
    monkeypatch.setattr("vacho.cli.Registry", lambda: FakeRegistry(home))
    responses.post(URL, json={"ok": True, "id": "abc-cliente_demo"})
    log = tmp_path / "sync.log"
    run(["sync", "--client", "cliente_demo", "--publish", "--log", str(log)])
    line = json.loads(log.read_text().splitlines()[-1])
    assert line["publish"] == {"status": "ok", "portal_id": "abc-cliente_demo"}
    assert KEY not in log.read_text()


def test_schedule_adds_publish_flag():
    from pathlib import Path
    assert schedule.cron_line(Path("/v"), "/py", "07:00", publish=True).count("--publish") == 1
    assert "--publish" not in schedule.windows_script(Path("C:/v"), "py", "07:00")
    assert "--publish" in schedule.windows_script(Path("C:/v"), "py", "07:00", publish=True)


def test_detail_breakdown_is_sparse_linked_and_separate(home):
    reg = seeded(home)
    built = publish.build_workspace(reg, "cliente_demo", days=14)
    assert "Navidad_WA" not in json.dumps(built["workspace"])  # names only in detail
    det = built["detail"]
    assert det["level"] == "ad" and det["omitted"] == {}
    (acc,) = det["accounts"]
    assert acc["account"] == 0  # index into workspace.accounts (Meta), never GA4
    ents = acc["entities"]
    levels = [e[0] for e in ents]
    assert levels == sorted(levels, key="csa".index)  # parents always come first
    camp = ents.index(next(e for e in ents if e[0] == "c"))
    assert ents[camp][2:] == ["Navidad_WA", "c1"]
    for e in ents:
        if e[0] == "s":
            assert e[1] == camp
        if e[0] == "a":
            assert ents[e[1]][0] == "s"
    rows = acc["rows"]
    assert all(0 <= r[1] < 14 for r in rows) and all(len(r) == 6 for r in rows)
    camp_spend = sum(r[2] for r in rows if r[0] == camp)
    meta = built["workspace"]["accounts"][0]
    assert camp_spend == sum(meta["daily"]["spend"])  # campaign rows add up to the account


def test_detail_levels_caps_and_summary(home, monkeypatch):
    reg = seeded(home)
    assert "detail" not in publish.build_workspace(reg, "cliente_demo", detail="none")
    camp_only = publish.build_workspace(reg, "cliente_demo", detail="campaign")["detail"]
    assert {e[0] for e in camp_only["accounts"][0]["entities"]} == {"c"}
    with pytest.raises(InputError):
        publish.build_workspace(reg, "cliente_demo", detail="keyword")
    monkeypatch.setitem(publish.MAX_ENTITIES, "adset", 0)  # cutting a set drops its ads too
    cut = publish.build_workspace(reg, "cliente_demo")["detail"]
    assert {e[0] for e in cut["accounts"][0]["entities"]} == {"c"}
    assert cut["omitted"]["adset"] >= 1
    out = publish.publish(reg, "cliente_demo", days=14, dry_run=True)
    assert out["detail"]["entities"]["campaign"] == 1 and out["detail"]["rows"] > 0
    assert 0 < out["payload_kb"] < 50
    monkeypatch.setattr(publish, "MAX_ROWS", 1)
    with pytest.raises(InputError, match="rows"):
        publish.build_workspace(reg, "cliente_demo")


def test_phase_b_blocks_are_aggregates_only(home):
    reg = seeded(home)
    with (home / "clients/cliente_demo.env").open("a") as f:
        f.write("GA4_KEY_EVENTS=generate_lead,click_whatsapp\n"
                "GA4_EVENT_LABELS=generate_lead=Formulario,click_whatsapp=WhatsApp\n"
                "CRM_FUNNEL=Contactado,Calificado,Agendado\n")
    reg = FakeRegistry(home)
    with reg.store.connect() as con:
        con.executemany(
            "INSERT INTO ga4_daily VALUES ('cliente_demo','p1',?,?,?,'y','2',5,4,?,?,now())",
            [(date(2026, 12, 7), "google", "cpc", 3.0, '{"keyEvents:generate_lead": 2, "keyEvents:click_whatsapp": 1}'),
             (date(2026, 12, 7), "(direct)", "(none)", 4.0, '{"keyEvents:generate_lead": 1, "keyEvents:click_whatsapp": 3}')])
        con.executemany(
            "INSERT INTO crm_contacts VALUES ('cliente_demo',?,?,?,?,?,NULL,NULL,now())",
            [("c1", "51999000111", date(2026, 12, 6), "Agendado", "Navidad_WA"),
             ("c2", "51999000222", date(2026, 12, 7), "Contactado", None),
             ("c3", "51999000333", date(2026, 12, 7), "Contactado", "Navidad_WA"),
             ("c4", "51999000444", date(2026, 12, 7), "Spam", None),
             ("c5", "51999000555", date(2026, 12, 7), None, None),
             ("c6", "51999000666", date(2026, 10, 1), "Agendado", None)])  # outside the window
    ws = publish.build_workspace(reg, "cliente_demo", days=14)["workspace"]
    lead, wa = ws["events"]
    assert (lead["name"], lead["label"], wa["label"]) == ("generate_lead", "Formulario", "WhatsApp")
    assert lead["total"][-1] == 3 and lead["paid"][-1] == 2 and wa["total"][-1] == 4 and wa["paid"][-1] == 1
    assert len(lead["total"]) == 14
    crm = ws["crm"]
    assert crm["ordered"] == 2 and [x["name"] for x in crm["stages"]] == ["Contactado", "Agendado", "Spam"]
    assert [sum(x["daily"]) for x in crm["stages"]] == [2, 1, 1] and crm["stages"][0]["daily"][-1] == 2
    assert len(crm["stages"][0]["daily"]) == 14
    assert crm["new"][-2:] == [1, 4] and crm["from_ads"][-2:] == [1, 1]
    assert isinstance(ws["alerts"], list)
    blob = json.dumps(ws)
    for pii in ("c1", "51999"):
        assert pii not in blob
    # the CRM origin only names campaigns here, so cost per booking goes by campaign (Meta's names)
    assert ws["bookings"]["level"] == "campaign"
    assert "Navidad_WA" not in json.dumps({k: v for k, v in ws.items() if k != "bookings"})


def test_crm_markers_go_with_the_funnel(home):
    reg = seeded(home)
    with (home / "clients/cliente_demo.env").open("a") as f:
        f.write("CRM_FUNNEL=Contactado,Agendado\n"
                "CRM_MARKERS=2026-12-05=Capacitación asesoras,2026-01-01=Fuera,diciembre=Mal\n")
    reg = FakeRegistry(home)
    with reg.store.connect() as con:
        con.execute("INSERT INTO crm_contacts VALUES ('cliente_demo','c1','51999000111',?,'Agendado',NULL,"
                    "NULL,NULL,now())", [date(2026, 12, 6)])
    built = publish.build_workspace(reg, "cliente_demo", days=14)
    assert built["workspace"]["crm"]["markers"] == [{"date": "2026-12-05", "label": "Capacitación asesoras"}]
    assert [x["reason"] for x in built["skipped"]] == ["CRM_MARKERS: diciembre is not YYYY-MM-DD"]


def test_alerts_keep_client_checks_only(home, monkeypatch):
    from vacho import health
    reg = seeded(home)
    monkeypatch.setattr(health, "check", lambda *a, **k: {"alerts": [
        {"severity": "alta", "check": "datos_viejos", "platform": "meta", "message": "x", "evidence": {}},
        {"severity": "alta", "check": "evento_caido", "platform": "ga4", "message": "x",
         "evidence": {"event": "generate_lead"}},
        {"severity": "media", "check": "gasto_bajo", "platform": "google_ads", "message": "x", "evidence": {}}]})
    ws = publish.build_workspace(reg, "cliente_demo", days=14)["workspace"]
    assert ws["alerts"] == [{"level": "high", "check": "evento_caido", "platform": "ga4", "event": "generate_lead"},
                            {"level": "medium", "check": "gasto_bajo", "platform": "google_ads"}]
    monkeypatch.setattr(health, "check", lambda *a, **k: 1 / 0)
    assert publish.build_workspace(reg, "cliente_demo", days=14)["workspace"]["alerts"] == []


def test_publish_start_cuts_every_publish(home):
    reg = seeded(home)
    with (home / "clients/cliente_demo.env").open("a") as f:
        f.write("VACHO_PUBLISH_START=2026-12-05\n")
    reg = FakeRegistry(home)
    out = publish.build_workspace(reg, "cliente_demo", days=180)
    ws = out["workspace"]
    assert ws["start"] == "2026-12-05" and ws["days"] == 3
    assert all(len(v) == 3 for a in ws["accounts"] for v in a["daily"].values())
    assert all(r[1] < 3 for a in out.get("detail", {"accounts": []})["accounts"] for r in a["rows"])
    with (home / "clients/cliente_demo.env").open("a") as f:
        f.write("VACHO_PUBLISH_START=2027-01-01\n")
    with pytest.raises(InputError):
        publish.build_workspace(FakeRegistry(home), "cliente_demo")


def test_publish_days_and_detail_come_from_the_client_profile():
    from vacho.config import Settings
    s = Settings.from_values({"VACHO_PUBLISH_DAYS": "365", "VACHO_PUBLISH_DETAIL": "AdSet"}, "c")
    assert s.publish_days == 365 and s.publish_detail == "adset"
    d = Settings.from_values({}, "c")
    assert d.publish_days == 180 and d.publish_detail == "ad"


def test_campaign_type_goes_with_each_campaign(home):
    reg = seeded(home)
    with reg.store.connect() as con:  # ad sets of c1 optimise for conversations; one ThruPlay set spent less
        con.execute("UPDATE fact_daily SET extra = json_object('optimization_goal', 'CONVERSATIONS', "
                    "'objective', 'OUTCOME_ENGAGEMENT') WHERE client = 'cliente_demo' AND platform = 'meta'")
        con.execute("INSERT INTO fact_daily SELECT * REPLACE ('x9' AS entity_id, 0.01 AS spend, "
                    "json_object('optimization_goal', 'THRUPLAY') AS extra) FROM fact_daily "
                    "WHERE client = 'cliente_demo' AND level = 'adset' LIMIT 1")
    det = publish.build_workspace(reg, "cliente_demo", days=14)["detail"]
    (acc,) = det["accounts"]
    camps = [e for e in acc["entities"] if e[0] == "c"]
    assert camps and all(e[4] == "CONVERSATIONS" for e in camps)
    assert all(len(e) == 4 for e in acc["entities"] if e[0] != "c")  # only campaigns carry a type


def test_each_campaign_is_measured_by_its_own_goal(home):
    reg = seeded(home)
    with reg.store.connect() as con:  # every Meta campaign optimises for ThruPlay: 7 per row, synced with 0.37
        con.execute("UPDATE fact_daily SET extra = json_object('optimization_goal', 'THRUPLAY', 'thruplays', 7, "
                    "'actions', json_object('video_view', 30)) WHERE client = 'cliente_demo' AND platform = 'meta'")
    det = publish.build_workspace(reg, "cliente_demo", days=14)["detail"]
    (acc,) = det["accounts"]
    camps = {i for i, e in enumerate(acc["entities"]) if e[0] == "c"}
    assert camps and all(acc["entities"][i][4:] == ["THRUPLAY", "thruplays"] for i in camps)
    assert all(len(e) == 4 for e in acc["entities"] if e[0] != "c")
    assert acc["rows"] and all(len(r) == 7 and r[6] == 7 for r in acc["rows"])  # ad sets and ads too
    assert det["by_goal"] == {"campaigns": len(camps), "needs_resync": []}

    with reg.store.connect() as con:  # synced before 0.37: no ThruPlays stored → no unit, ask for a re-sync
        con.execute("UPDATE fact_daily SET extra = json_object('optimization_goal', 'THRUPLAY', 'actions', "
                    "json_object()) WHERE client = 'cliente_demo' AND platform = 'meta'")
    det = publish.build_workspace(reg, "cliente_demo", days=14)["detail"]
    (acc,) = det["accounts"]
    assert all(len(e) == 5 for e in acc["entities"] if e[0] == "c") and all(len(r) == 6 for r in acc["rows"])
    assert det["by_goal"]["campaigns"] == 0 and det["by_goal"]["needs_resync"]

    with reg.store.connect() as con:  # awareness: impressions, always in the store
        con.execute("UPDATE fact_daily SET extra = json_object('optimization_goal', 'REACH') "
                    "WHERE client = 'cliente_demo' AND platform = 'meta'")
    det = publish.build_workspace(reg, "cliente_demo", days=14)["detail"]
    (acc,) = det["accounts"]
    assert all(r[6] == r[3] for r in acc["rows"])


def test_meta_rows_keep_thruplays_and_zero_when_meta_leaves_them_out():
    from vacho.dates import DateRange
    from vacho.sources.meta import BASE_FIELDS, normalize_meta_row
    assert "video_thruplay_watched_actions" in BASE_FIELDS
    dr = DateRange(date(2026, 12, 1), date(2026, 12, 1), "x")
    row = {"campaign_id": "1", "spend": "3", "video_thruplay_watched_actions": [{"action_type": "video_view", "value": "12"}]}
    assert normalize_meta_row(row, "campaign", [], dr, True).extra["thruplays"] == 12
    assert normalize_meta_row({"campaign_id": "1"}, "campaign", [], dr, True).extra["thruplays"] == 0


def test_campaign_types_google_channel_and_meta_objective_fallback():
    import duckdb
    con = duckdb.connect()
    con.execute("CREATE TABLE fact_daily (client VARCHAR, platform VARCHAR, account_id VARCHAR, campaign_id VARCHAR, "
                "level VARCHAR, date DATE, spend DOUBLE, extra VARCHAR)")
    d = date(2026, 12, 1)
    con.executemany("INSERT INTO fact_daily VALUES ('c', ?, 'a', ?, ?, ?, ?, ?)", [
        ("google_ads", "g1", "campaign", d, 5, '{"channel_type": "SEARCH"}'),
        ("google_ads", "g2", "campaign", d, 5, '{"channel_type": "UNKNOWN"}'),
        ("meta", "m1", "campaign", d, 5, '{"objective": "OUTCOME_AWARENESS"}'),
        ("meta", "m2", "campaign", d, 5, '{"objective": "OUTCOME_ENGAGEMENT", "optimization_goal": "THRUPLAY"}'),
        ("meta", "m3", "adset", d, 9, '{"optimization_goal": "CONVERSATIONS"}'),
        ("meta", "m3", "adset", d, 1, '{"optimization_goal": "THRUPLAY"}'),
        ("meta", "m4", "campaign", d, 99, '{"objective": "OUTCOME_LEADS", "optimization_goal": "Unknown Optimization Goal"}'),
        ("meta", "m4", "adset", d, 1, '{"optimization_goal": "REPLIES"}'),
    ])
    t = publish.campaign_types(con, "c", d, d)
    assert t == {("google_ads", "a", "g1"): "SEARCH", ("meta", "a", "m1"): "OUTCOME_AWARENESS",
                 ("meta", "a", "m2"): "THRUPLAY", ("meta", "a", "m3"): "CONVERSATIONS",
                 ("meta", "a", "m4"): "REPLIES"}


def test_meta_sync_survives_an_api_without_type_fields():
    from vacho.dates import DateRange
    from vacho.errors import APIError
    from vacho.sources.meta import MetaSource

    class Client:
        calls = []

        def get_all(self, path, params):
            self.calls.append(params["fields"])
            if "objective" in params["fields"]:
                raise APIError("(#100) objective is not a valid field", platform="Meta")
            return [{"campaign_id": "1"}]

    c = Client()
    src = MetaSource(c, "act_1", ["lead"])
    dr = DateRange(date(2026, 12, 1), date(2026, 12, 2), "x")
    assert src.raw(dr) == [{"campaign_id": "1"}] and src.raw(dr) == [{"campaign_id": "1"}]
    assert len(c.calls) == 3 and "objective" not in c.calls[-1]  # retried once, then stays off


def test_complete_to_marks_today_as_partial(home, monkeypatch):
    reg = seeded(home)
    built = publish.build_workspace(reg, "cliente_demo", days=14)
    last = date.fromisoformat(built["workspace"]["updated"])
    monkeypatch.setattr(publish, "today_in", lambda tz: last)  # the last stored day is today: still running
    ws = publish.build_workspace(reg, "cliente_demo", days=14)["workspace"]
    assert ws["complete_to"] == (last - __import__("datetime").timedelta(days=1)).isoformat()
    monkeypatch.setattr(publish, "today_in", lambda tz: last + __import__("datetime").timedelta(days=1))
    assert "complete_to" not in publish.build_workspace(reg, "cliente_demo", days=14)["workspace"]


def test_team_notes_are_published_with_their_days(home):
    reg = seeded(home)
    last = date.fromisoformat(publish.build_workspace(reg, "cliente_demo", days=14)["workspace"]["updated"])
    (home / "notes").mkdir()
    (home / "notes/cliente_demo.txt").write_text(
        "# comentario\n"
        "2020-01-01..2020-02-01 | fuera de lo publicado\n"
        f"..{last.isoformat()} | Google Ads:   hasta hoy   contaba clics\n"
        f"{last.isoformat()} | un día\n"
        "* | siempre\n"
        "2026-13-01 | fecha mala\n"
        "sin separador\n"
        f"{last.isoformat()}..2020-01-01 | al revés\n", encoding="utf-8")
    built = publish.build_workspace(reg, "cliente_demo", days=14)
    notes = built["workspace"]["notes"]
    assert notes == [{"from": None, "to": last.isoformat(), "text": "Google Ads: hasta hoy contaba clics"},
                     {"from": last.isoformat(), "to": last.isoformat(), "text": "un día"},
                     {"from": None, "to": None, "text": "siempre"}]
    reasons = [x["reason"] for x in built["skipped"] if x["platform"] == "notes"]
    assert len(reasons) == 3 and any("line 6" in r for r in reasons)


def test_bookings_cost_per_booking_by_adset_and_week(home):
    reg = seeded(home)
    with reg.store.connect() as con:
        con.execute("INSERT INTO crm_contacts VALUES ('cliente_demo','c1','k1',?,'Agendado','Navidad_WA',"
                    "'lima 25-44',NULL,now())", [date(2026, 12, 2)])
        con.executemany("INSERT INTO crm_outcomes VALUES ('cliente_demo',?,?,?,NULL,NULL,NULL,NULL,?,?,"
                        "NULL,now(),NULL,NULL,NULL)",
                        [(1, date(2026, 12, 3), "k1", True, True),
                         (2, date(2026, 12, 4), "k9", True, None)])  # not in Respond.io
    b = publish.build_workspace(reg, "cliente_demo", days=14)["workspace"]["bookings"]
    assert b["level"] == "adset" and len(b["weeks"]) == publish.BOOKING_WEEKS
    w = b["weeks"][0]  # last stored day is Mon 12-07, so the last full week ends Sun 12-06
    assert w["end"] == "2026-12-06" and w["other"] == 1
    assert w["rows"] == [["Lima 25-44", 700.0, 1, 1, 1]]
    camp = b["parents"][0][1]
    assert b["parents"] == [["Lima 25-44", camp]] and camp  # campaign of the ad set, from Meta
    assert b["weeks"][1]["end"] == "2026-11-29" and b["weeks"][1]["rows"][0][3] == 0
    assert "k1" not in json.dumps(b) and "51999" not in json.dumps(b)


def test_bookings_fall_back_to_campaigns_when_the_crm_has_no_ad_set(home):
    reg = seeded(home)
    with reg.store.connect() as con:
        con.execute("INSERT INTO crm_contacts VALUES ('cliente_demo','c1','k1',?,'Agendado','Navidad_WA',"
                    "NULL,NULL,now())", [date(2026, 12, 2)])
        con.execute("INSERT INTO crm_outcomes VALUES ('cliente_demo',1,?,'k1',NULL,NULL,NULL,NULL,true,"
                    "true,NULL,now(),NULL,NULL,NULL)", [date(2026, 12, 3)])
    b = publish.build_workspace(reg, "cliente_demo", days=14)["workspace"]["bookings"]
    assert b["level"] == "campaign" and "parents" not in b
    assert any(r[3] == 1 for r in b["weeks"][0]["rows"])


def test_no_bookings_without_crm(home):
    reg = seeded(home)
    assert "bookings" not in publish.build_workspace(reg, "cliente_demo", days=14)["workspace"]


def test_attention_board_published_newest_first_without_contacts(home):
    reg = seeded(home)
    assert "attention" not in publish.build_workspace(reg, "cliente_demo", days=14)["workspace"]
    rows = [{"week_end": date(2026, 11, 29), "final": True, "contacts": 120, "first_reply_pct": 61, "handoffs": 80,
             "handoff_median": 9.66, "handoff_over1h_pct": 22, "silences": 50, "followed_pct": 10, "unanswered": 3},
            {"week_end": date(2026, 12, 6), "final": False, "contacts": 0, "first_reply_pct": None, "handoffs": 0,
             "handoff_median": None, "handoff_over1h_pct": None, "silences": 0, "followed_pct": None, "unanswered": 0}]
    with reg.store.connect() as con:
        reg.store.save_attention(con, "cliente_demo", rows)
        reg.store.save_attention(con, "cliente_demo", rows[:1])  # upsert, no duplicate
    a = publish.build_workspace(reg, "cliente_demo", days=14)["workspace"]["attention"]
    assert a["weeks"] == [["2026-12-06", False, 0, None, 0, None, None, 0, None, 0],
                          ["2026-11-29", True, 120, 61, 80, 9.7, 22, 50, 10, 3]]
    assert "recontact" not in a  # weeks computed before 0.35
    with reg.store.connect() as con:  # … are recomputed once
        assert all(v["computed"] == date.min for v in reg.store.attention_stored(con, "cliente_demo").values())
    rows[1].update(recontacted=40, reactivated_pct=35)
    with reg.store.connect() as con:
        reg.store.save_attention(con, "cliente_demo", rows)
    a = publish.build_workspace(reg, "cliente_demo", days=14)["workspace"]["attention"]
    assert a["recontact"] == [[40, 35], [None, None]] and len(a["weeks"][0]) == 10
    with reg.store.connect() as con:
        assert reg.store.attention_stored(con, "cliente_demo")[date(2026, 12, 6)]["computed"] > date.min


def test_a_client_can_stay_off_the_portal(home, monkeypatch, tmp_path):
    """0.60.1: --off closes every door (daily totals, monthly report, deck texts) and --on opens them again."""
    from vacho import deck_notes, report_doc
    seeded(home)
    (home / ".env").open("a").write("\nVACHO_PUBLISH_KEY=vch_" + "a" * 20 + "\n")
    sent = []
    for mod in (publish, report_doc, deck_notes):
        monkeypatch.setattr(mod.requests, "post", lambda *a, **k: sent.append(a) or 1 / 0)
    before = (home / "clients/cliente_demo.env").read_text()
    out = publish.set_portal(FakeRegistry(home), "cliente_demo", False)
    assert out["portal"] == "off" and (home / "clients/cliente_demo.env").read_text().startswith(before.rstrip("\n"))
    reg = FakeRegistry(home)
    page = home / "r.html"
    page.write_text("<!doctype html><html><head><title>x</title></head><body><h1>Informe</h1></body></html>")
    with pytest.raises(publish.PortalOff, match="stays on this PC"):
        publish.publish(reg, "cliente_demo", days=10)
    with pytest.raises(publish.PortalOff):
        report_doc.publish_doc(reg, "cliente_demo", str(page), "2026-11", dry_run=False, confirm=True)
    with pytest.raises(publish.PortalOff):
        deck_notes.publish_deck_notes(reg, "cliente_demo", "2026-11", {}, dry_run=False, confirm=True)
    assert sent == [] and publish.publish(reg, "cliente_demo", days=10, dry_run=True)["portal"].startswith("off")
    publish.set_portal(FakeRegistry(home), "cliente_demo", True)
    with pytest.raises(ZeroDivisionError):
        publish.publish(FakeRegistry(home), "cliente_demo", days=10)
    assert len(sent) == 1
    for bad in (None, "no_existe"):
        with pytest.raises(InputError):
            publish.set_portal(FakeRegistry(home), bad, False)
    assert not (home / "clients/no_existe.env").exists()


def test_an_unclear_portal_switch_means_off():
    from vacho.config import Settings
    on = lambda v: Settings.from_values({"VACHO_PUBLISH": v} if v is not None else {}, "c").publish_on  # noqa: E731
    assert on(None) and on("") and on("true") and on("sí")
    assert not any(on(v) for v in ("false", "no", "0", "off", "flase", "nunca"))


def test_the_daily_run_skips_a_client_kept_off_the_portal(home, monkeypatch, capsys):
    from vacho import cli, tools
    seeded(home)
    publish.set_portal(FakeRegistry(home), "cliente_demo", False)
    monkeypatch.setenv("VACHO_HOME", str(home))
    monkeypatch.setattr(tools, "sync_data", lambda reg, c, *a: {"client": c, "platforms": {"meta": {"status": "ok"}}})
    monkeypatch.setattr(publish.requests, "post", lambda *a, **k: pytest.fail("it reached the portal"))
    code = cli.run(["sync", "--client", "cliente_demo", "--publish", "--quiet"])
    assert '"status": "skipped"' in capsys.readouterr().out and code == 0
