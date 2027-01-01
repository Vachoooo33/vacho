import csv
import re
from urllib.parse import parse_qs

import pytest
import responses

from vacho.errors import AuthError, GuardrailError, InputError
from vacho.writes.changelog import Changelog
from vacho.writes.meta_write import MetaWriteClient, MetaWriter

from .conftest import NOSLEEP

G = "https://graph.facebook.com/v24.0"
ADSET = {"id": "555", "name": "Lima 25-44", "status": "ACTIVE", "effective_status": "ACTIVE",
         "account_id": "123", "campaign_id": "1", "daily_budget": "10000"}  # 100.00


@pytest.fixture
def log(tmp_path):
    return Changelog(tmp_path / "changes.csv")


def month(projection=900.0, plan=1000.0):
    """Stands in for month_guard.project."""
    def f(client, obj, new, currency, **how):
        return {"projection": projection, "plan": plan, "pct": round(projection / plan * 100) if plan and projection else None,
                "over": plan is not None and projection is not None and projection > plan}
    return f


def writer(log, max_pct=20.0, guard=None):
    return MetaWriter(MetaWriteClient("write-tok", sleep=NOSLEEP), "act_123", log, "tienda_demo", max_pct, guard)


def get_entity(**over):
    responses.get(f"{G}/555", json={**ADSET, **over})
    responses.get(f"{G}/act_123", json={"currency": "PEN", "timezone_name": "America/Lima"})  # earlier ones win



def posts():
    return [c for c in responses.calls if c.request.method == "POST"]


@responses.activate
def test_dry_run_is_default_and_never_posts(log):
    get_entity()
    out = writer(log).set_status("adset", "555", "PAUSED")
    assert out["dry_run"] and out["before"] == "ACTIVE" and out["after"] == "PAUSED"
    assert not posts() and not log.path.exists()


def test_execute_without_confirm_or_reason_is_blocked(log):
    with pytest.raises(GuardrailError, match="confirm=True"):
        writer(log).set_status("adset", "555", "PAUSED", dry_run=False)
    with pytest.raises(GuardrailError, match="reason"):
        writer(log).set_status("adset", "555", "PAUSED", dry_run=False, confirm=True, reason=" ")


@pytest.mark.parametrize("status", ["DELETED", "ARCHIVED", "delete"])
def test_delete_and_archive_are_impossible(log, status):
    with pytest.raises(GuardrailError, match="not allowed"):
        writer(log).set_status("ad", "555", status, dry_run=False, confirm=True, reason="x")


def test_write_client_allow_list():
    c = MetaWriteClient("t")
    with pytest.raises(GuardrailError):
        c.post("555", {"name": "renamed"})
    with pytest.raises(GuardrailError):
        c.post("555", {"status": "DELETED"})
    assert not hasattr(c, "delete")


@responses.activate
def test_execute_pause_logs_changelog_with_verified_after(log):
    get_entity()
    responses.post(f"{G}/555", json={"success": True})
    get_entity(status="PAUSED")
    out = writer(log).set_status("adset", "555", "PAUSED", dry_run=False, confirm=True,
                                 reason="CPA 2x above benchmark for 5 days")
    assert out["executed"] and out["verified_after"] == "PAUSED"
    body = parse_qs(posts()[0].request.body)
    assert body["status"] == ["PAUSED"] and body["access_token"] == ["write-tok"]
    rows = list(csv.DictReader(log.path.open()))
    assert rows[0]["entity_id"] == "555" and rows[0]["before"] == "ACTIVE"
    assert rows[0]["after"] == "PAUSED" and rows[0]["client"] == "tienda_demo"
    assert rows[0]["reason"].startswith("CPA 2x")


@responses.activate
def test_entity_from_other_ad_account_is_blocked(log):
    get_entity(account_id="999")
    with pytest.raises(GuardrailError, match="not this client's"):
        writer(log).set_status("adset", "555", "PAUSED")


@responses.activate
def test_budget_within_20pct_dry_run(log):
    get_entity()
    out = writer(log).set_daily_budget("adset", "555", 120)
    assert out["before"] == 100 and out["after"] == 120 and out["change_vs_start_of_day_pct"] == 20
    assert out["max_today_without_override"] == 120 and not posts()


@responses.activate
def test_budget_over_limit_blocked_even_in_dry_run(log):
    get_entity()
    with pytest.raises(GuardrailError, match=r"\+25.0%.*\+20%/day"):
        writer(log).set_daily_budget("adset", "555", 125)


@responses.activate
def test_a_cut_is_never_stopped_only_explained(log):
    """0.61: lowering spend must be immediate."""
    get_entity()
    responses.post(f"{G}/555", json={"success": True})
    get_entity(daily_budget="5000")
    out = writer(log).set_daily_budget("adset", "555", 50, dry_run=False, confirm=True, reason="cash")
    assert out["executed"] and "go back up to 100.00" in out["warnings"][0]
    row = list(csv.DictReader(log.path.open()))[0]
    assert (row["action"], row["before"], row["after"]) == ("change_daily_budget", "100.00", "50.00")
    # the same day it can return to where it started, not above
    get_entity(daily_budget="5000")
    assert writer(log).set_daily_budget("adset", "555", 100)["change_vs_start_of_day_pct"] == 0


@responses.activate
def test_override_needs_a_yes_and_respects_the_plan(log):
    """0.61: 20-50% is one yes, over 50% two, over the month's plan never."""
    get_entity()
    responses.post(f"{G}/555", json={"success": True})
    w = writer(log, guard=month())
    dry = w.set_daily_budget("adset", "555", 140, override_limit=True)
    assert dry["risk"]["level"] == "medium" and not dry["risk"]["second_confirmation"] and dry["month"]["pct"] == 90
    assert "override_limit=True" in dry["message"] and not posts()
    big = w.set_daily_budget("adset", "555", 200, override_limit=True)
    assert big["risk"]["level"] == "high" and "confirm_high_risk=True" in big["message"]
    with pytest.raises(GuardrailError, match="second yes"):
        w.set_daily_budget("adset", "555", 200, override_limit=True, dry_run=False, confirm=True, reason="x")
    with pytest.raises(GuardrailError, match="not even with override"):
        writer(log, guard=month(1200)).set_daily_budget("adset", "555", 140, override_limit=True)
    with pytest.raises(GuardrailError, match="could not be read"):
        writer(log, guard=month(None)).set_daily_budget("adset", "555", 140, override_limit=True)
    with pytest.raises(GuardrailError, match="automatic"):
        w.set_daily_budget("adset", "555", 140, override_limit=True, automatic=True)
    assert not posts()
    w.set_daily_budget("adset", "555", 200, override_limit=True, confirm_high_risk=True, dry_run=False, confirm=True,
                       reason="launch week")
    row = list(csv.DictReader(log.path.open()))[0]
    assert row["action"] == "change_daily_budget_override" and row["reason"] == \
        "launch week [override, high risk, +100%]"


@responses.activate
def test_override_without_a_plan_asks_twice(log):
    get_entity()
    out = writer(log, guard=month(plan=None)).set_daily_budget("adset", "555", 130, override_limit=True)
    assert out["risk"]["second_confirmation"] and "no plan saved" in out["risk"]["why"]


@responses.activate
def test_expired_ad_set_is_called_out(log):
    """0.61: Meta says ACTIVE after the end date; nothing is spent, and a budget or a turn-on will not fix it."""
    get_entity(end_time="2026-12-01T23:59:00-0500")
    out = writer(log).set_status("adset", "555", "ACTIVE")
    assert out["no_op"] and "meta_set_schedule" in out["ended_warning"]
    assert "past its end date" in writer(log).set_daily_budget("adset", "555", 110)["warnings"][0]
    assert "ended" not in writer(log).set_status("adset", "555", "PAUSED")


@responses.activate
def test_expired_sets_inside_a_campaign_or_above_an_ad(log):
    responses.get(f"{G}/555", json={**ADSET, "status": "PAUSED", "adset_id": "77"})
    responses.get(f"{G}/555/adsets", json={"data": [
        {"id": "1", "name": "Viejo", "status": "ACTIVE", "end_time": "2026-12-01T23:59:00-0500"},
        {"id": "2", "name": "Pausado", "status": "PAUSED", "end_time": "2026-12-01T23:59:00-0500"},
        {"id": "3", "name": "Sigue", "status": "ACTIVE", "end_time": "2099-12-01T23:59:00-0500"}]})
    responses.get(f"{G}/77", json={"id": "77", "name": "Padre", "end_time": "2026-12-01T23:59:00-0500"})
    assert [x["name"] for x in writer(log).set_status("campaign", "555", "ACTIVE")["ended"]] == ["Viejo"]
    assert [x["name"] for x in writer(log).set_status("ad", "555", "ACTIVE")["ended"]] == ["Padre"]


@responses.activate
def test_schedule_moves_the_end_and_reads_it_back(log):
    for _ in range(2):  # the dry run and the execution both read it first
        get_entity(start_time="2026-12-01T00:00:00-0500", end_time="2026-12-31T23:59:00-0500")
    responses.post(f"{G}/555", json={"success": True})
    get_entity(start_time="2026-12-01T00:00:00-0500", end_time="2099-01-31T23:59:00-0500")
    w = writer(log, guard=month())
    dry = w.set_schedule("555", "2099-01-31")
    assert dry["after"]["end"] == "2099-01-31T23:59:00-05:00" and dry["month"]["pct"] == 90 and not posts()
    out = w.set_schedule("555", "2099-01-31", dry_run=False, confirm=True, reason="sigue enero")
    assert parse_qs(posts()[0].request.body)["end_time"] == ["2099-01-31T23:59:00-05:00"]
    assert out["verified_after"]["end"].startswith("2099-01-31") and "mismatch" not in out
    row = list(csv.DictReader(log.path.open()))[0]
    assert (row["action"], row["field"], row["before"]) == ("change_schedule", "end_time", "2026-12-31T23:59:00-0500")


@responses.activate
def test_schedule_says_when_it_starts_spending_again(log):
    get_entity(start_time="2026-11-01T00:00:00-0500", end_time="2026-12-01T23:59:00-0500")
    out = writer(log, guard=month()).set_schedule("555", "2099-01-31 18:00")
    assert out["after"]["end"] == "2099-01-31T18:00:00-05:00" and "starts spending again at once (PEN 100.00" in \
        out["warnings"][0]


@responses.activate
def test_schedule_guardrails(log):
    get_entity(start_time="2026-12-01T00:00:00-0500", end_time="2099-12-31T23:59:00-0500")
    w = writer(log, guard=month(1200))
    with pytest.raises(InputError, match="Give end"):
        w.set_schedule("555")
    with pytest.raises(InputError, match="Invalid date"):
        w.set_schedule("555", "31/01/2099")
    with pytest.raises(GuardrailError, match="future"):
        w.set_schedule("555", "2026-12-02")
    with pytest.raises(GuardrailError, match="already started"):
        w.set_schedule("555", start="2099-01-01")
    assert w.set_schedule("555", "2099-12-31 23:59")["no_op"]
    assert "warnings" not in w.set_schedule("555", "2099-11-30")  # ending sooner never costs more
    assert "Over the month's plan" in w.set_schedule("555", "2100-01-31")["warnings"][0]
    with pytest.raises(GuardrailError, match="over_plan_ok"):
        w.set_schedule("555", "2100-01-31", dry_run=False, confirm=True, reason="x")
    blind = writer(log, guard=lambda *a, **k: {"projection": None, "plan": 1000, "pct": None, "over": False})
    with pytest.raises(GuardrailError, match="could not be read"):
        blind.set_schedule("555", "2100-01-31", dry_run=False, confirm=True, reason="x")
    assert not posts()


@responses.activate
def test_start_moves_only_before_it_begins(log):
    get_entity(start_time="2099-02-01T00:00:00-0500", end_time="2099-02-28T23:59:00-0500", effective_status="PAUSED")
    w = writer(log, guard=month())
    assert w.set_schedule("555", start="2099-02-05")["after"]["start"] == "2099-02-05T00:00:00-05:00"
    with pytest.raises(GuardrailError, match="before the end"):
        w.set_schedule("555", start="2099-03-05")


@responses.activate
def test_budget_limit_is_cumulative_per_day(log):
    """+20% then another +20% the same day must be blocked (baseline = start of day)."""
    get_entity()
    responses.post(f"{G}/555", json={"success": True})
    get_entity(daily_budget="12000")
    w = writer(log)
    w.set_daily_budget("adset", "555", 120, dry_run=False, confirm=True, reason="scale winner")
    assert list(csv.DictReader(log.path.open()))[0]["after"] == "120.00"
    get_entity(daily_budget="12000")
    with pytest.raises(GuardrailError, match="start-of-day budget 100.00"):
        w.set_daily_budget("adset", "555", 144)
    get_entity(daily_budget="12000")
    assert w.set_daily_budget("adset", "555", 110)["change_vs_start_of_day_pct"] == 10


@responses.activate
def test_budget_rejected_when_cbo_or_lifetime(log):
    get_entity(daily_budget=None, lifetime_budget="500000")
    with pytest.raises(GuardrailError, match="lifetime budget"):
        writer(log).set_daily_budget("adset", "555", 100)


@responses.activate
def test_failed_write_is_logged_and_raised(log):
    get_entity()
    responses.post(f"{G}/555", status=400, json={"error": {"code": 200, "message": "no permission"}})
    with pytest.raises(AuthError):
        writer(log).set_status("adset", "555", "PAUSED", dry_run=False, confirm=True, reason="x")
    row = list(csv.DictReader(log.path.open()))[0]
    assert row["status"] == "failed" and re.search("no permission", row["error"])


@responses.activate
def test_zero_decimal_currency_not_multiplied(log):
    responses.get(f"{G}/act_123", json={"currency": "COP"})
    get_entity(daily_budget="150000")  # COP has offset 1: 150,000 COP
    responses.post(f"{G}/555", json={"success": True})
    get_entity(daily_budget="165000")
    out = writer(log).set_daily_budget("adset", "555", 165000, dry_run=False, confirm=True,
                                       reason="scale")
    assert out["max_today_without_override"] == 180000  # 0.61: it used to come out 100 times off
    assert out["before"] == 150000 and out["currency"] == "COP"
    assert parse_qs(posts()[0].request.body)["daily_budget"] == ["165000"]
