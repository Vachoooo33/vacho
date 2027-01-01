"""0.61: changes that run without a chat open (stepped budgets, timed on/off) and the month's projection."""
import csv
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace as NS
from zoneinfo import ZoneInfo

import pytest

from vacho import agenda, schedule
from vacho.config import ClientConfigs
from vacho.errors import GuardrailError, InputError
from vacho.month_guard import project
from vacho.registry import Registry
from vacho.writes.changelog import Changelog
from vacho.writes.meta_write import MetaWriter

LIMA = ZoneInfo("America/Lima")
DAY1 = datetime(2027, 1, 4, 9, 0, tzinfo=LIMA)


class FakeMeta:
    """Keeps one ad set's state, like Meta would."""
    def __init__(self, budget=5500, **over):
        self.obj = {"id": "555", "name": "Ganadores", "status": "ACTIVE", "effective_status": "ACTIVE",
                    "account_id": "123", "daily_budget": str(budget), **over}
        self.posts = []

    def get(self, path, params=None):
        return {"currency": "PEN", "timezone_name": "America/Lima"} if path == "act_123" else dict(self.obj)

    def get_all(self, path, params=None):
        return []

    def post(self, object_id, params):
        self.posts.append(params)
        self.obj.update({k: str(v) for k, v in params.items()})
        if "status" in params:
            self.obj["effective_status"] = params["status"]
        return {"success": True}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("VACHO_ENABLE_WRITES", raising=False)
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("VACHO_ENABLE_WRITES=true\nVACHO_TIMEZONE=America/Lima\n")
    (tmp_path / "clients/demo.env").write_text("META_AD_ACCOUNT_ID=act_123\nMETA_ACCESS_TOKEN=r\n"
                                               "META_WRITE_ACCESS_TOKEN=w\n")
    return tmp_path


def setup(home, meta, plan=10_000.0, other=0.0):
    """Registry whose writer talks to the fake; the clock of the changelog moves with `tick`."""
    reg, log = Registry(ClientConfigs(home)), Changelog(home / "changes.csv")

    def month(client, obj, new, currency, steps=None, **how):
        proj = other + sum(steps or [new] * 20)
        return {"projection": proj, "plan": plan, "pct": round(proj / plan * 100) if plan else None,
                "over": bool(plan and proj > plan)}
    w = MetaWriter(meta, "act_123", log, "demo", 20.0, month)
    reg.meta_writer = lambda s: w
    return reg, w


def days_later(w, n):
    """Yesterday's changes are not today's baseline: move the changelog back instead of the clock."""
    rows = list(csv.DictReader(w.log.path.open()))
    for r in rows:
        r["timestamp"] = (datetime.fromisoformat(r["timestamp"]) - timedelta(days=n)).isoformat()
    with w.log.path.open("w", newline="") as f:
        out = csv.DictWriter(f, fieldnames=rows[0].keys())
        out.writeheader()
        out.writerows(rows)
    return DAY1 + timedelta(days=n)


def test_steps_never_pass_the_daily_limit():
    assert agenda.steps(55, 100, 20) == [66, 79.2, 95.04, 100]
    assert agenda.steps(100, 100, 20) == []
    assert agenda.steps(150_000, 200_000, 20, unit=1.0) == [180_000, 200_000]
    with pytest.raises(InputError, match="too small"):
        agenda.steps(1, 100, 20, unit=1.0)


def test_ramp_climbs_one_step_a_day_and_finishes(home):
    meta = FakeMeta()
    reg, w = setup(home, meta)
    dry = agenda.ramp(reg, "demo", "adset", "555", 100)
    assert [x["daily_budget"] for x in dry["steps"]] == [66, 79.2, 95.04, 100] and not meta.posts
    assert not agenda.path(home, "demo").exists()
    out = agenda.ramp(reg, "demo", "adset", "555", 100, dry_run=False, confirm=True, reason="escala", now=DAY1)
    assert meta.posts == [{"daily_budget": 6600}] and out["item"]["state"] == "pendiente"
    assert agenda.run_due(reg, "demo", DAY1)["changed"] == []  # same day: nothing more
    for n, want in enumerate([7920, 9504, 10000], 1):
        agenda.run_due(reg, "demo", days_later(w, n))
        assert meta.posts[-1] == {"daily_budget": want}
    assert agenda.listing(reg, "demo")["past"][0]["state"] == "hecho"
    assert "[subida gradual" in list(csv.DictReader(w.log.path.open()))[-1]["reason"]
    with pytest.raises(GuardrailError, match="reason"):
        agenda.ramp(reg, "demo", "adset", "555", 200, dry_run=False, confirm=True)


def test_ramp_stops_when_someone_else_touched_it(home):
    meta = FakeMeta()
    reg, w = setup(home, meta)
    agenda.ramp(reg, "demo", "adset", "555", 100, dry_run=False, confirm=True, reason="escala", now=DAY1)
    meta.obj["daily_budget"] = "4000"
    out = agenda.run_due(reg, "demo", days_later(w, 1))
    assert out["changed"][0]["state"] == "se detuvo" and "alguien cambió" in out["changed"][0]["why"]
    assert len(meta.posts) == 1
    assert "se detuvo" in agenda.news(home, "demo", "2027-01-05")[0].lower()
    assert agenda.news(home, "demo", "2027-01-06") == []


def test_ramp_respects_the_plan_and_waits_while_off(home):
    meta = FakeMeta()
    reg, w = setup(home, meta, plan=300)
    with pytest.raises(GuardrailError, match="over the month's plan"):
        agenda.ramp(reg, "demo", "adset", "555", 100)
    reg, w = setup(home, meta)
    agenda.ramp(reg, "demo", "adset", "555", 100, dry_run=False, confirm=True, reason="escala", now=DAY1)
    meta.obj["effective_status"] = "CAMPAIGN_PAUSED"
    for n in (1, 2):
        agenda.run_due(reg, "demo", DAY1 + timedelta(days=n))
        assert agenda.listing(reg, "demo")["pending"]
    agenda.run_due(reg, "demo", DAY1 + timedelta(days=3))
    assert "3 días apagado" in agenda.listing(reg, "demo")["past"][0]["why"] and len(meta.posts) == 1


def test_only_one_ramp_per_budget_and_never_down(home):
    reg, w = setup(home, FakeMeta())
    agenda.ramp(reg, "demo", "adset", "555", 100, dry_run=False, confirm=True, reason="escala", now=DAY1)
    days_later(w, 1)
    with pytest.raises(GuardrailError, match="already a stepped increase"):
        agenda.ramp(reg, "demo", "adset", "555", 120)
    with pytest.raises(InputError, match="cuts"):
        agenda.ramp(reg, "demo", "adset", "555", 40)


def test_holiday_pause_and_back_on(home, monkeypatch):
    made = []
    monkeypatch.setattr(schedule, "install_once", lambda home, at, name: made.append(at) or {"ok": True})
    meta = FakeMeta()
    reg, w = setup(home, meta)
    how = dict(back_at="2027-01-07 07:00", now=DAY1, reason="feriado")
    assert agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-06 00:00", **how)["dry_run"] and not made
    agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-06 00:00", dry_run=False, confirm=True, **how)
    assert [x.isoformat() for x in made] == ["2027-01-06T00:00:00-05:00", "2027-01-07T07:00:00-05:00"]
    assert agenda.run_due(reg, "demo", datetime(2027, 1, 5, 23, 59, tzinfo=LIMA))["changed"] == []
    agenda.run_due(reg, "demo", datetime(2027, 1, 6, 0, 0, 5, tzinfo=LIMA))
    assert meta.posts == [{"status": "PAUSED"}]
    agenda.run_due(reg, "demo", datetime(2027, 1, 7, 7, 1, tzinfo=LIMA))
    assert meta.posts[-1] == {"status": "ACTIVE"} and not agenda.listing(reg, "demo")["pending"]


def test_late_pause_still_runs_but_a_late_turn_on_waits_for_a_person(home):
    meta = FakeMeta()
    reg, w = setup(home, meta)
    for status in ("PAUSED", "ACTIVE"):
        agenda.at_time(reg, "demo", "adset", ["555"], status, "2027-01-05 08:00", dry_run=False, confirm=True,
                       reason="x", now=DAY1, timers=False)
    agenda.run_due(reg, "demo", datetime(2027, 1, 6, 9, 0, tzinfo=LIMA))
    assert meta.posts == [{"status": "PAUSED"}]
    assert {i["state"] for i in agenda.listing(reg, "demo")["past"]} == {"hecho", "no corrió"}


def test_at_time_rejects_bad_dates_and_warns_of_an_end_date(home):
    reg, w = setup(home, FakeMeta(end_time="2027-01-05T23:59:00-0500"))
    with pytest.raises(InputError, match="future"):
        agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-03 00:00", now=DAY1)
    with pytest.raises(InputError, match="back_at after"):
        agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-06 00:00", back_at="2027-01-05 00:00", now=DAY1)
    out = agenda.at_time(reg, "demo", "adset", ["555"], "ACTIVE", "2027-01-06 08:00", now=DAY1)
    assert "past its end date" in out["warnings"][0]


def test_cancel_leaves_everything_as_it_is(home):
    meta = FakeMeta()
    reg, w = setup(home, meta)
    agenda.ramp(reg, "demo", "adset", "555", 100, dry_run=False, confirm=True, reason="escala", now=DAY1)
    item = agenda.listing(reg, "demo")["pending"][0]["id"]
    agenda.cancel(reg, "demo", item)
    assert agenda.run_due(reg, "demo", days_later(w, 1))["changed"] == [] and len(meta.posts) == 1
    with pytest.raises(InputError, match="No pending"):
        agenda.cancel(reg, "demo", item)


def test_one_time_task_scripts(tmp_path):
    at = datetime(2027, 1, 6, 0, 5)
    ps = schedule.once_windows(tmp_path, r"C:\py\python.exe", at, "a1b2c3")
    assert "'Vacho agenda a1b2c3'" in ps and "[datetime]'2027-01-06T00:05:00'" in ps
    assert "EndBoundary = '2027-01-07T00:05:00'" in ps and "agenda --run" in ps
    old = "0 7 * * * cd x # vacho-sync\n5 0 1 1 * cd x # vacho-once-20200101-zz\n"
    tab = schedule.once_crontab(old, tmp_path, "/py", at, "a1b2c3")
    assert "# vacho-sync" in tab and "20200101" not in tab
    assert tab.splitlines()[-1].startswith("5 0 6 1 * cd ") and tab.endswith("# vacho-once-20270106-a1b2c3\n")


def test_month_projection_counts_only_what_still_runs(home, monkeypatch):
    """Spent + the others' daily budgets + this one until its own end. Expired ad sets do not count."""
    from vacho.month import save_plan
    reg = Registry(ClientConfigs(home))
    save_plan(reg, "demo", {"meta": 3000}, "2027-01", currency="PEN")
    now = datetime(2027, 1, 22, 10, 0, tzinfo=LIMA)  # 10 days left, today included

    def sets(path, params=None):
        return [{"id": "1", "effective_status": "ACTIVE", "daily_budget": "10000", "account_id": "123"},
                {"id": "555", "effective_status": "ACTIVE", "daily_budget": "5000", "account_id": "123"},
                {"id": "9", "effective_status": "ACTIVE", "daily_budget": "90000", "account_id": "123",
                 "end_time": "2026-12-31T23:59:00-0500"}]
    client = NS(get=lambda p, q=None: {"data": [{"spend": "1000"}]}, get_all=sets)
    s = reg.settings("demo")
    obj = {"id": "555", "effective_status": "ACTIVE", "end_time": None}
    p = project(reg, s, client, obj, 80, "PEN", old_daily=50, now=now)
    assert (p["spent"], p["other_daily"], p["projection"], p["pct"], p["over"]) == (1000, 100, 2800, 93, False)
    short = project(reg, s, client, obj, 80, "PEN", old_daily=50, now=now, end_time="2027-01-24T23:59:00-0500")
    assert short["own_days"] == 3 and short["projection"] == 2240
    ramp = project(reg, s, client, obj, 60, "PEN", old_daily=50, now=now, steps=[60, 72, 86.4, 100])
    assert ramp["projection"] == round(2000 + 60 + 72 + 86.4 + 700, 2)
    assert project(reg, s, client, obj, 200, "PEN", old_daily=50, now=now)["over"]


def test_daily_note_says_what_ended_and_what_is_about_to():
    from vacho import parte
    today, tz = datetime.now(timezone.utc).date(), ZoneInfo("UTC")

    def at(days):
        return {"name": f"C{days}", "end": datetime.combine(today, datetime.min.time(), timezone.utc)
                + timedelta(days=days), "daily_budget": 50}
    d = parte.dates_view([at(-40), at(-1), at(1), at(9)], today, tz)
    assert [x["name"] for x in d["ended"]] == ["C-1"] and [x["name"] for x in d["ending"]] == ["C1"]
    a, b = parte.dates_lines(d)
    assert "«C-1» sigue prendido pero terminó" in a and "«C1» termina el" in b
    assert parte.dates_lines({"ended": [], "ending": []}) == []


def test_sync_stores_the_dates_and_the_cli_lists_the_agenda(home, capsys):
    from vacho.cli import run
    from vacho.store import Store
    st = Store(home / "data")
    end = datetime(2026, 12, 31, 23, 59, tzinfo=LIMA)
    with st.connect() as con:
        st.save_adset_dates(con, "demo", "act_123", [{"id": "1", "name": "A", "end": end, "daily_budget": 5.5}],
                            datetime(2027, 1, 1))
        assert st.adset_dates(con, "demo") == [{"id": "1", "name": "A", "end": end.astimezone(timezone.utc),
                                                "daily_budget": 5.5}]
        st.save_adset_dates(con, "demo", "act_123", [], datetime(2027, 1, 2))
        assert st.adset_dates(con, "demo") == []
    (home / "agenda").mkdir()
    (home / "agenda/demo.json").write_text(json.dumps({"items": []}))
    import os
    here = os.getcwd()
    try:
        os.chdir(home)
        assert run(["agenda", "--client", "demo"]) == 0
    finally:
        os.chdir(here)
    assert json.loads(capsys.readouterr().out)[0]["pending"] == []
    assert date(2026, 12, 31) == end.date()
