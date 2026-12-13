from datetime import date, timedelta

import pytest

from vacho import notes
from vacho.cli import run
from vacho.errors import InputError

from .test_store import TODAY, FakeMeta, FakeRegistry, home, meta_raw, syncer  # noqa: F401

BREAK, BOOST = date(2026, 11, 25), date(2026, 11, 15)
ACTIVITY = {"event_type": "update_campaign_budget", "event_time": "2026-11-25T10:00:00-0500",
            "object_name": "Navidad_WA", "object_type": "CAMPAIGN",
            "translated_event_type": "Presupuesto de la campaña actualizado",
            "extra_data": '{"old_value":100,"new_value":300}'}


class Graph:
    def __init__(self):
        self.calls = []

    def get_all(self, path, params):
        self.calls.append((path, params))
        return [ACTIVITY, {**ACTIVITY, "event_time": "2026-10-01T10:00:00-0500"}]


class StepMeta(FakeMeta):
    """c1 triples its spend on BREAK (same results); campaign c2 'Boost' starts on BOOST."""

    def __init__(self):
        super().__init__()
        self.client, self.account = Graph(), "act_222"

    def raw(self, dr, level, daily):
        out, d = [], dr.start
        while d <= dr.end:
            out.append(meta_raw(level, d.isoformat(), 300.0 if d >= BREAK else 100.0))
            if level == "campaign" and d >= BOOST:
                out.append({**meta_raw(level, d.isoformat(), 100.0), "campaign_id": "c2",
                            "campaign_name": "Boost"})
            d += timedelta(days=1)
        return out


@pytest.fixture
def reg(home):
    (home / ".env").write_text("VACHO_BACKFILL_DAYS=40\n")
    r = FakeRegistry(home)
    r.fake_meta = StepMeta()
    syncer(r).sync("clinica_demo", platforms=["meta"])
    return r


def test_suggest_finds_breaks_with_their_cause(reg):
    out = notes.suggest(reg, "clinica_demo", 40, today=TODAY)
    by = {(s["kind"], s["date"]): s for s in out["suggestions"]}
    cost = by[("cost", "2026-11-25")]
    assert cost["numbers"]["before"] == 10 and cost["numbers"]["after"] == 20
    assert cost["draft"] == ("Meta Ads: desde el 25/11 el costo por mensaje o formulario pasó de S/10.00 a S/20.00 (x2.0). "
                             "Desde el 25/11 la inversión diaria pasó de ~S/200 a ~S/400.")  # merged
    assert [x["kind"] for x in cost["also"]] == ["spend"]
    assert [(s["kind"], s["date"]) for s in out["suggestions"]] == \
        [("campaign_start", "2026-11-15"), ("cost", "2026-11-25")]  # no break where the data begins
    assert cost["line"].startswith("2026-11-25.. | Meta Ads:")
    assert not cost["needs_reason"]
    assert cost["evidence"][0]["what"] == "Presupuesto de la campaña actualizado"
    boost = by[("campaign_start", "2026-11-15")]
    assert "Boost" not in boost["draft"] and boost["numbers"]["campaign"] == "Boost"  # names stay out of drafts
    assert out["history"]["meta"]["status"] == "ok"
    path, params = reg.fake_meta.client.calls[0]
    assert path == "act_222/activities" and "actor" not in params["fields"]  # never who did it


def test_approved_lines_are_saved_and_not_suggested_again(reg, home):
    line = notes.suggest(reg, "clinica_demo", 40, today=TODAY)["suggestions"][-1]["line"]
    with pytest.raises(InputError):
        notes.add_notes(reg, "clinica_demo", [line, "sin fecha"])
    assert not (home / "notes/clinica_demo.txt").exists()  # one bad line: nothing written
    out = notes.add_notes(reg, "clinica_demo", [line, line.replace("..", "")[:10] + " | otra"])
    assert len(out["added"]) == 2
    assert notes.add_notes(reg, "clinica_demo", [line])["already_there"] == 1
    again = notes.suggest(reg, "clinica_demo", 40, today=TODAY)["suggestions"]
    assert line not in [s["line"] for s in again]
    assert len(notes.list_notes(reg, "clinica_demo")["notes"]) == 2


def test_cli_notes(home, monkeypatch, capsys):
    monkeypatch.chdir(home)
    monkeypatch.delenv("VACHO_HOME", raising=False)
    assert run(["notes", "add", "--client", "clinica_demo", "--line", "* | siempre"]) == 0
    assert run(["notes", "list", "--client", "clinica_demo"]) == 0
    assert '"siempre"' in capsys.readouterr().out
    assert run(["notes", "add", "--client", "clinica_demo", "--line", "mala"]) == 2


class Gads:
    def __init__(self, rows):
        self.rows = rows

    def records(self, q):
        return self.rows


def conv(cid, name, primary, status="ENABLED"):
    return {"conversion_action.id": cid, "conversion_action.name": name, "conversion_action.status": status,
            "conversion_action.primary_for_goal": primary, "conversion_action.category": "CONTACT"}


def test_conversion_snapshot_records_when_an_action_stops_counting(home):
    (home / "clients/clinica_demo.env").write_text(
        "GOOGLE_ADS_CUSTOMER_ID=123\nGOOGLE_ADS_CLIENT_ID=x\nGOOGLE_ADS_CLIENT_SECRET=y\nGOOGLE_ADS_REFRESH_TOKEN=z\n")
    r = FakeRegistry(home, gads=Gads([conv(1, "Clic WhatsApp", True), conv(2, "Formulario", True)]))
    s = r.settings("clinica_demo")
    assert notes.snapshot_conversions(r, s, date(2026, 10, 8))["first_snapshot"]
    r.fake_gads.rows = [conv(1, "Clic WhatsApp", False), conv(2, "Formulario", True)]
    assert notes.snapshot_conversions(r, s, date(2026, 10, 9))["changes"] == 1
    got, info = notes._gads_changes(r, s, date(2026, 10, 1), date(2026, 10, 12), date(2026, 10, 12), {})
    snap = [c for c in got if c["via"] == "snapshot between syncs"]
    assert snap == [{"platform": "google_ads", "from": "2026-10-08", "to": "2026-10-09",
                     "what": "conversion action no longer primary (stops counting as conversion)",
                     "object": "Clic WhatsApp", "fields": [], "via": "snapshot between syncs"}]


def test_parse_line():
    assert notes.parse_line("2026-01-01.. | a  b") == (date(2026, 1, 1), None, "a b")
    assert notes.parse_line("* | x") == (None, None, "x")
    for bad in ("x", "2026-13-01 | a", "2026-02-01..2026-01-01 | a", "2026-01-01 |  "):
        with pytest.raises(ValueError):
            notes.parse_line(bad)
