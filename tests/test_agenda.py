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


# ---- 0.61, second review: what could turn on, repeat or overspend ------------------------------------------------

GO = dict(dry_run=False, confirm=True, reason="feriado", now=DAY1, timers=False)


def at(day, hour=0, minute=1):
    return datetime(2027, 1, day, hour, minute, tzinfo=LIMA)


def past(reg):
    return [i["why"] for i in agenda.listing(reg, "demo")["past"]]


def test_a_holiday_never_turns_on_what_was_already_off(home):
    meta = FakeMeta(status="PAUSED", effective_status="PAUSED")
    reg, w = setup(home, meta)
    dry = agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-06 00:00", back_at="2027-01-07 00:00", now=DAY1)
    assert "already PAUSED" in dry["warnings"][0]
    agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-06 00:00", back_at="2027-01-07 00:00", **GO)
    agenda.run_due(reg, "demo", at(6))
    agenda.run_due(reg, "demo", at(7))
    assert meta.posts == [] and "no lo hizo Vacho" in past(reg)[1]


def test_cancelling_the_pause_cancels_its_way_back(home):
    meta = FakeMeta()
    reg, w = setup(home, meta)
    agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-06 00:00", back_at="2027-01-07 00:00", **GO)
    first = agenda.listing(reg, "demo")["pending"][0]["id"]
    assert len(agenda.cancel(reg, "demo", first)["also_cancelled"]) == 1
    assert not agenda.listing(reg, "demo")["pending"]


def test_the_newest_of_several_due_changes_wins(home):
    """PC off from 7:00 to 14:00, the pause saved first: it has to end paused."""
    meta = FakeMeta(status="PAUSED", effective_status="PAUSED")
    reg, w = setup(home, meta)
    agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-06 12:00", **GO)
    agenda.at_time(reg, "demo", "adset", ["555"], "ACTIVE", "2027-01-06 08:00", **GO)
    agenda.run_due(reg, "demo", at(6, 14))
    assert meta.posts == [] and meta.obj["status"] == "PAUSED"
    agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-08 08:00", back_at="2027-01-08 12:00", **GO)
    meta.obj.update(status="ACTIVE", effective_status="ACTIVE")
    agenda.run_due(reg, "demo", at(8, 14))
    assert meta.posts == [] and "no hizo falta" in " ".join(past(reg))
    for late in (14, 30):  # the whole holiday went by with the PC off, even by more than half a day: nothing to do
        agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-09 08:00", back_at="2027-01-09 12:00", **GO)
        agenda.run_due(reg, "demo", at(9) + timedelta(hours=late))
        assert meta.posts == [] and not agenda.listing(reg, "demo")["pending"]


def test_a_pause_before_a_missed_holiday_still_counts(home):
    """Pause at 12:00 for good, and a holiday pair at 13:00-14:00, all found at 15:00: it has to end paused."""
    meta = FakeMeta()
    reg, w = setup(home, meta)
    agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-06 13:00", back_at="2027-01-06 14:00", **GO)
    agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-06 12:00", **GO)
    agenda.run_due(reg, "demo", at(6, 15))
    assert meta.posts == [{"status": "PAUSED"}] and not agenda.listing(reg, "demo")["pending"]


def test_a_deleted_ad_set_ends_its_agenda(home):
    meta = FakeMeta()
    reg, w = setup(home, meta)
    agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-06 13:00", **GO)
    meta.obj["status"] = "ARCHIVED"
    agenda.run_due(reg, "demo", at(6, 15))
    assert meta.posts == [] and "ARCHIVED" in past(reg)[0]


def test_something_cancelled_while_running_does_not_run(home, monkeypatch):
    """The user cancels from the chat when the run already saw it was due, but has not taken it yet."""
    from contextlib import contextmanager
    meta = FakeMeta(status="PAUSED", effective_status="PAUSED")
    reg, w = setup(home, meta)
    agenda.at_time(reg, "demo", "adset", ["555"], "ACTIVE", "2027-01-06 08:00", **GO)
    item, mine = agenda.listing(reg, "demo")["pending"][0]["id"], agenda._mine

    @contextmanager
    def between(root, client):
        monkeypatch.setattr(agenda, "_mine", mine)
        agenda.cancel(reg, "demo", item)
        with mine(root, client):
            yield
    monkeypatch.setattr(agenda, "_mine", between)
    agenda.run_due(reg, "demo", at(6, 10))
    assert meta.posts == [] and agenda.load(home, "demo")[0]["state"] == "cancelled"


def test_two_runs_at_once_do_it_once(home):
    import threading
    import time as clock
    meta = FakeMeta()
    reg, w = setup(home, meta)
    agenda.ramp(reg, "demo", "adset", "555", 100, dry_run=False, confirm=True, reason="escala", now=DAY1)
    day = days_later(w, 1)
    post = meta.post
    meta.post = lambda oid, p: (clock.sleep(0.2), post(oid, p))[1]
    runs = [threading.Thread(target=agenda.run_due, args=(reg, "demo", day)) for _ in range(3)]
    [t.start() for t in runs]
    [t.join() for t in runs]
    assert [p["daily_budget"] for p in meta.posts] == [6600, 7920]
    assert agenda.listing(reg, "demo")["pending"]


def test_a_cut_after_meta_took_it_is_not_repeated(home):
    meta = FakeMeta(status="PAUSED", effective_status="PAUSED")
    reg, w = setup(home, meta)
    agenda.at_time(reg, "demo", "adset", ["555"], "ACTIVE", "2027-01-06 08:00", **GO)
    w.log.append = lambda **k: (_ for _ in ()).throw(KeyboardInterrupt())  # the PC dies right after the change
    with pytest.raises(KeyboardInterrupt):
        agenda.run_due(reg, "demo", at(6, 8))
    assert meta.posts == [{"status": "ACTIVE"}]
    meta.obj.update(status="PAUSED", effective_status="PAUSED")  # the user pauses it by hand
    reg, w = setup(home, meta)
    agenda.run_due(reg, "demo", at(6, 9))
    assert len(meta.posts) == 1 and "quedó a medias" in past(reg)[0]


def test_a_pause_keeps_trying_and_the_note_says_so(home):
    from vacho.errors import APIError
    meta, waits = FakeMeta(), []
    reg, w = setup(home, meta)
    agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-06 08:00", **GO)
    post = meta.post
    meta.post = lambda oid, p: (_ for _ in ()).throw(APIError("unexpected error", platform="Meta"))
    for _ in range(4):
        out = agenda.run_due(reg, "demo", at(6, 9), waits=(60, 180, 300), sleep=waits.append)
    assert out["errors"] and waits[:3] == [60, 180, 300] and agenda.listing(reg, "demo")["pending"]
    assert "sigo intentando" in agenda.news(home, "demo", "2027-01-06")[0]
    meta.post = post
    assert "errors" not in agenda.run_due(reg, "demo", at(6, 20)) and meta.posts == [{"status": "PAUSED"}]


def test_a_ramp_never_climbs_blind(home):
    meta = FakeMeta()
    reg, w = setup(home, meta)
    agenda.ramp(reg, "demo", "adset", "555", 100, dry_run=False, confirm=True, reason="escala", now=DAY1)
    day, known = days_later(w, 1), w.month
    w.month = lambda *a, **k: {"projection": None, "plan": 5000, "pct": None, "over": False}
    assert "No pude leer el gasto" in agenda.run_due(reg, "demo", day)["errors"][0]["error"] and len(meta.posts) == 1
    w.month = known
    agenda.run_due(reg, "demo", day)
    assert len(meta.posts) == 2  # the same day, once it can be checked
    w.month = lambda *a, **k: {"projection": 3000, "plan": None, "pct": None, "over": False}  # a new month, no plan yet
    agenda.run_due(reg, "demo", days_later(w, 1) + timedelta(days=1))
    assert len(meta.posts) == 2 and "no tiene plan" in past(reg)[0]


def test_changelog_survives_excel(tmp_path, monkeypatch):
    log = Changelog(tmp_path / "c.csv")
    log.append(client="demo", entity_id="1", field="daily_budget", before="10", status="executed")
    write = Changelog._write
    monkeypatch.setattr("vacho.writes.changelog.time.sleep", lambda s: None)

    def busy(path, rows):
        if path == log.path:
            raise PermissionError(13, "open in Excel")
        write(path, rows)
    monkeypatch.setattr(Changelog, "_write", staticmethod(busy))
    log.append(client="demo", entity_id="2", field="daily_budget", before="55", status="executed")
    assert log.late[0].exists() and log.start_of_day_value("demo", "2", "daily_budget") == "55"
    monkeypatch.setattr(Changelog, "_write", staticmethod(write))
    log.append(client="demo", entity_id="3", field="status", status="executed")
    assert [r["entity_id"] for r in log.rows()] == ["1", "2", "3"] and not log.late[0].exists()


def test_changelog_with_both_files_open_neither_repeats_nor_loses(tmp_path, monkeypatch):
    log, write, unlink = Changelog(tmp_path / "c.csv"), Changelog._write, type(tmp_path).unlink
    monkeypatch.setattr("vacho.writes.changelog.time.sleep", lambda s: None)
    open_now = {log.path, log.late[0]}

    def busy(path, rows):
        if path in open_now:
            raise PermissionError(13, "open in Excel")
        write(path, rows)

    def stuck(self, missing_ok=False):
        if self in open_now:
            raise PermissionError(13, "open in Excel")
        unlink(self, missing_ok=missing_ok)
    monkeypatch.setattr(Changelog, "_write", staticmethod(busy))
    monkeypatch.setattr(type(tmp_path), "unlink", stuck)
    log.append(client="demo", entity_id="1", status="executed")
    assert log.late[1].exists()
    open_now.discard(log.late[0])
    log.append(client="demo", entity_id="2", status="executed")
    open_now.clear()
    open_now.add(log.late[0])  # the real one is free again, and the waiting one is being looked at
    for n in "345":
        log.append(client="demo", entity_id=n, status="executed")
    assert sorted(r["entity_id"] for r in log.rows()) == ["1", "2", "3", "4", "5"]
    assert sorted(r["entity_id"] for r in log._read(log.path)) == ["1", "2", "3", "4", "5"]


def test_projection_sees_every_kind_of_budget(home):
    """A CBO campaign with its ad sets off, and lifetime budgets, used to hide spend from the plan."""
    from vacho.month import save_plan
    reg = Registry(ClientConfigs(home))
    save_plan(reg, "demo", {"meta": 4000}, "2027-01", currency="PEN")
    now, s = datetime(2027, 1, 22, 10, 0, tzinfo=LIMA), reg.settings("demo")
    others = [
        {"id": "1", "effective_status": "ACTIVE", "daily_budget": "10000", "account_id": "123"},
        {"id": "2", "effective_status": "ACTIVE", "daily_budget": "10000", "account_id": "123",
         "end_time": "2027-01-23T23:59:00-0500"},  # two days, not ten
        {"id": "3", "effective_status": "ACTIVE", "lifetime_budget": "90000", "budget_remaining": "40000",
         "account_id": "123", "end_time": "2027-01-30T10:00:00-0500"}]
    client = NS(get=lambda p, q=None: {"data": [{"spend": "1000"}]}, get_all=lambda p, q=None: others)
    camp = {"id": "77", "effective_status": "ACTIVE", "daily_budget": "10000"}  # ACTIVE, but its ad sets are off
    p = project(reg, s, client, camp, 150, "PEN", old_daily=100, now=now)
    assert p["projection"] == 1000 + 1000 + 200 + 400 + 1500 and p["over"]


def test_lab_clients_and_odd_errors_do_not_stop_the_rest(home, monkeypatch, capsys):
    from vacho import cli
    agenda.save(home, "lab", [{"id": "a", "kind": "ramp", "state": "pending"}])
    agenda.save(home, "demo", [{"id": "b", "kind": "ramp", "state": "pending"}])
    agenda.save(home, "quiet", [{"id": "c", "kind": "ramp", "state": "done"}])
    seen = []

    def run_due(reg, c, waits=()):
        seen.append(c)
        if c == "demo":
            raise PermissionError("locked")
        return {"client": c, "changed": [1]}
    monkeypatch.setattr(agenda, "run_due", run_due)
    assert cli._agenda(Registry(ClientConfigs(home)), None, None) is False
    assert seen == ["demo", "lab"] and "locked" in capsys.readouterr().out


def test_removing_the_daily_task_removes_the_timers(monkeypatch):
    kept = []
    tab = "0 1 * * * backup.sh\n0 7 * * * x # vacho-sync\n5 0 6 1 * y # vacho-once-20270106-a1\n"

    def run(cmd, stdin=None):
        kept.append(stdin)
        return NS(returncode=0, stdout=tab, stderr="")
    monkeypatch.setattr(schedule, "_run", run)
    monkeypatch.setattr(schedule.sys, "platform", "linux")
    schedule.remove()
    assert kept[-1] == "0 1 * * * backup.sh\n"


# ---- 0.61, third review ------------------------------------------------------------------------------------------

class Month(FakeMeta):
    """One ad set to change, its campaign, the other ad sets of the account and what it already spent."""
    def __init__(self, spent=900, campaign=None, siblings=(), others=(), **over):
        super().__init__(**over)
        self.spent, self.campaign, self.siblings, self.others = spent, campaign, list(siblings), list(others)

    def get(self, path, params=None):
        if path.endswith("/insights"):
            return {"data": [{"spend": str(self.spent)}]}
        if path == "77":
            return {"id": "77", "name": "CBO", "status": "ACTIVE", "effective_status": "ACTIVE", **self.campaign}
        return super().get(path, params)

    def get_all(self, path, params=None):
        return self.siblings if path == "77/adsets" else self.others


@pytest.fixture
def jan10(monkeypatch):
    now = datetime(2027, 1, 10, 9, 0, tzinfo=LIMA)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now.astimezone(tz) if tz else now.replace(tzinfo=None)
    for m in ("dates", "month_guard", "writes.meta_write"):
        monkeypatch.setattr(f"vacho.{m}.datetime", Clock)
    return now


def real(home, meta, plan=1000):
    """The writer with the real projection behind, not a stand-in."""
    from vacho.month import save_plan
    reg = Registry(ClientConfigs(home))
    save_plan(reg, "demo", {"meta": plan}, "2027-01", currency="PEN")
    s = reg.settings("demo")
    return MetaWriter(meta, "act_123", Changelog(home / "changes.csv"), "demo", 20.0,
                      lambda client, obj, new, cur, **how: project(reg, s, client, obj, new, cur, **how))


DO = dict(dry_run=False, confirm=True, reason="sigue")
OVER = dict(end_time="2027-01-09T23:59:00-0500", start_time="2026-12-01T00:00:00-0500")


@pytest.mark.parametrize("budget", [
    dict(daily_budget="5000", lifetime_budget="0"),                                   # "0" means it has none
    dict(daily_budget="0", lifetime_budget="600000", budget_remaining="500000")])     # 5,000 still to spend
def test_dates_check_the_plan_whatever_the_budget_is(home, jan10, budget):
    meta = Month()
    meta.obj.update(OVER, **budget)
    w = real(home, meta)
    assert any("Over the month's plan" in x for x in w.set_schedule("555", "2027-01-25")["warnings"])
    with pytest.raises(GuardrailError, match="over_plan_ok"):
        w.set_schedule("555", "2027-01-25", **DO)
    assert not meta.posts
    assert w.set_schedule("555", "2027-01-25", over_plan_ok=True, **DO)["executed"]


def test_dates_of_a_campaign_budget_ad_set_count_the_campaign(home, jan10):
    """The ad set has no budget of its own: reviving it makes its whole campaign spend again."""
    meta = Month(campaign=dict(daily_budget="5000", lifetime_budget="0"), campaign_id="77")
    meta.obj.update(OVER, daily_budget=None)
    w = real(home, meta)
    with pytest.raises(GuardrailError, match="over_plan_ok"):
        w.set_schedule("555", "2027-01-25", **DO)
    meta.siblings = [{"id": "8", "status": "ACTIVE", "end_time": "2027-01-12T23:59:00-0500"}]
    with pytest.raises(GuardrailError, match="over_plan_ok"):  # the other one ends first: the campaign runs longer
        w.set_schedule("555", "2027-01-25", **DO)
    meta.siblings = [{"id": "8", "status": "ACTIVE"}]  # the campaign was spending anyway: nothing changes
    assert w.set_schedule("555", "2027-01-25", **DO)["executed"]


def test_a_shorter_lifetime_budget_spends_more_this_month(home, jan10):
    meta = Month(spent=500)
    meta.obj.update(daily_budget=None, lifetime_budget="100000", budget_remaining="100000",
                    end_time="2027-03-10T23:59:00-0500")
    with pytest.raises(GuardrailError, match="over_plan_ok"):  # 1,000 in two months → all of it in January
        real(home, meta).set_schedule("555", "2027-01-31", **DO)


def test_projection_counts_campaigns_and_zeros(home):
    from vacho.month import save_plan
    reg = Registry(ClientConfigs(home))
    save_plan(reg, "demo", {"meta": 4000}, "2027-01", currency="PEN")
    camp = {"id": "77", "effective_status": "ACTIVE", "daily_budget": "10000", "lifetime_budget": "0"}
    others = [{"id": str(n), "effective_status": "ACTIVE", "account_id": "123", "campaign": camp} for n in (1, 2)] + [
        {"id": "3", "effective_status": "ACTIVE", "daily_budget": "0", "lifetime_budget": "90000", "account_id": "123",
         "budget_remaining": "40000", "end_time": "2027-01-30T10:00:00-0500", "campaign": {"id": "9", "daily_budget": "0"}},
        {"id": "4", "effective_status": "ACTIVE", "lifetime_budget": "90000", "budget_remaining": "0", "account_id": "123"}]
    client = NS(get=lambda p, q=None: {"data": [{"spend": "1000"}]}, get_all=lambda p, q=None: others)
    p = project(reg, reg.settings("demo"), client, {"id": "555"}, 0, "PEN", now=datetime(2027, 1, 22, 10, 0, tzinfo=LIMA))
    assert p["projection"] == 1000 + 1000 + 400 and p["other_daily"] == 100 + 50


def test_a_pause_always_runs_whoever_turned_it_on(home):
    """Turn on Friday, pause Sunday. The PC was off on Friday and the user did it by hand: Sunday still pauses it."""
    for early in (False, True):
        meta = FakeMeta(status="PAUSED", effective_status="PAUSED")
        reg, w = setup(home, meta)
        agenda.at_time(reg, "demo", "adset", ["555"], "ACTIVE", "2027-01-08 18:00", back_at="2027-01-10 23:00", **GO)
        if early:
            meta.obj.update(status="ACTIVE", effective_status="ACTIVE")
        agenda.run_due(reg, "demo", at(8, 19) if early else at(9, 10))
        assert meta.posts == []
        meta.obj.update(status="ACTIVE", effective_status="ACTIVE")
        agenda.run_due(reg, "demo", at(10, 23))
        assert meta.posts == [{"status": "PAUSED"}]


@pytest.mark.parametrize("second,back,on_26,on_31", [
    ("2027-01-25 00:00", "2027-01-31 00:00", False, True),   # one holiday starts inside the other
    ("2027-01-25 00:00", None, False, False),                # paused for good meanwhile
    ("2027-01-26 00:00", "2027-01-31 00:00", False, True)])  # one right after the other
def test_overlapping_pauses_stay_off_until_the_last_one_ends(home, second, back, on_26, on_31):
    meta = FakeMeta()
    reg, w = setup(home, meta)
    agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-24 00:00", back_at="2027-01-26 00:00", **GO)
    out = agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", second, back_at=back, **GO)
    assert "Already saved" in out["warnings"][0]
    for day, on in ((24, False), (25, False), (26, on_26), (31, on_31)):
        agenda.run_due(reg, "demo", at(day))
        assert (meta.obj["status"] == "ACTIVE") == on, day
    assert not agenda.listing(reg, "demo")["pending"]


def test_a_first_step_that_landed_is_never_forgotten(home):
    """55 → 66 reached Meta and the answer was lost: asking again the same day must not take 66 as the start."""
    from vacho.errors import LostAnswer, RateLimitError
    meta = FakeMeta()
    reg, w = setup(home, meta)
    go, post, read = dict(dry_run=False, confirm=True, reason="escala", now=DAY1), meta.post, meta.get
    seen = []

    def lost(oid, params):
        seen.append(agenda.load(home, "demo")[0]["trying"])  # the note is there before asking Meta
        post(oid, params)
        meta.get = lambda path, params=None: (_ for _ in ()).throw(RateLimitError("limit", platform="Meta"))
        raise LostAnswer("timeout", platform="Meta")
    meta.post = lost
    with pytest.raises(Exception, match="stays saved"):
        agenda.ramp(reg, "demo", "adset", "555", 100, **go)
    meta.post, meta.get = post, read
    assert seen == [66] and w.log.start_of_day_value("demo", "555", "daily_budget") == "55.00"
    with pytest.raises(GuardrailError):
        agenda.ramp(reg, "demo", "adset", "555", 100, **go)
    assert agenda.run_due(reg, "demo", DAY1)["changed"] and len(meta.posts) == 1  # recognised, no second step today
    agenda.run_due(reg, "demo", days_later(w, 1))
    assert meta.posts[-1] == {"daily_budget": 7920}


def test_a_first_step_meta_refuses_leaves_nothing_saved(home):
    from vacho.errors import APIError
    meta = FakeMeta()
    reg, w = setup(home, meta)
    meta.post = lambda oid, p: (_ for _ in ()).throw(APIError("no", platform="Meta"))
    with pytest.raises(APIError):
        agenda.ramp(reg, "demo", "adset", "555", 100, dry_run=False, confirm=True, reason="x", now=DAY1)
    assert agenda.load(home, "demo") == []


def test_a_lost_answer_is_looked_up_before_calling_it_a_failure(home):
    from vacho.errors import LostAnswer
    meta = FakeMeta()
    reg, w = setup(home, meta)
    agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-06 08:00", **GO)
    post = meta.post
    meta.post = lambda oid, p: (post(oid, p), (_ for _ in ()).throw(LostAnswer("timeout", platform="Meta")))
    assert "errors" not in agenda.run_due(reg, "demo", at(6, 8))
    assert len(meta.posts) == 1 and agenda.listing(reg, "demo")["past"][0]["state"] == "hecho"
    assert w.log.rows()[-1]["status"] == "executed"


def test_the_lock_works_between_processes(tmp_path):
    import subprocess
    import sys
    from pathlib import Path

    from vacho.files import Taken, locked
    code = ("import sys; from vacho.files import locked\n"
            "with locked(sys.argv[1]):\n    print('in', flush=True); sys.stdin.read()")
    other = subprocess.Popen([sys.executable, "-c", code, str(tmp_path / "x.lock")], stdin=subprocess.PIPE,
                             stdout=subprocess.PIPE, text=True, cwd=Path(__file__).parents[1])
    try:
        assert other.stdout.readline().strip() == "in"
        with pytest.raises(Taken):
            with locked(tmp_path / "x.lock", wait=0.2):
                pass
        other.kill()  # it dies without letting go: the system does it
        other.wait()
        with locked(tmp_path / "x.lock", wait=5):
            pass
    finally:
        other.kill()
        other.communicate()


def test_a_busy_agenda_is_tried_again_not_given_up(home, monkeypatch):
    from vacho.files import Taken
    meta, waits, mine = FakeMeta(), [], agenda._mine
    reg, w = setup(home, meta)
    agenda.at_time(reg, "demo", "adset", ["555"], "PAUSED", "2027-01-06 08:00", **GO)

    def busy(root, client):
        raise Taken("busy", platform="Meta")
    monkeypatch.setattr(agenda, "_mine", busy)

    def sleep(seconds):
        waits.append(seconds)
        if len(waits) == 2:
            monkeypatch.setattr(agenda, "_mine", mine)
    out = agenda.run_due(reg, "demo", at(6, 8), waits=(60, 180, 300), sleep=sleep)
    assert waits == [60, 180] and "errors" not in out and meta.posts == [{"status": "PAUSED"}]


def test_a_turn_on_waits_its_turn_while_others_run(home, monkeypatch):
    """Between one change and the next the lock is free: a timer that waits gets in."""
    freed = []
    monkeypatch.setattr(agenda.time, "sleep", lambda s: freed.append(agenda._mine))
    reg, w = setup(home, FakeMeta())
    agenda.save(home, "demo", [{"id": str(n), "kind": "status", "entity_type": "adset", "entity_id": str(n), "name": "x",
                                "status": "ACTIVE", "at": "2027-01-06T08:00:00-05:00", "reason": "x",
                                "state": "pending"} for n in range(3)])
    agenda.run_due(reg, "demo", at(6, 8))
    assert len(freed) == 2


def test_an_unreadable_agenda_never_stops_the_daily_run(home, monkeypatch, capsys):
    from vacho import cli
    monkeypatch.setattr("vacho.files.time.sleep", lambda s: None)
    (home / "agenda").mkdir()
    (home / "agenda/demo.json").write_text("{")
    assert cli._agenda(Registry(ClientConfigs(home)), None, None) is False
    assert "dañado" in capsys.readouterr().out
