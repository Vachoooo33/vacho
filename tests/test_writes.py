import csv
import re
from urllib.parse import parse_qs

import pytest
import responses

from vacho.errors import AuthError, GuardrailError
from vacho.writes.changelog import Changelog
from vacho.writes.meta_write import MetaWriteClient, MetaWriter

from .conftest import NOSLEEP

G = "https://graph.facebook.com/v24.0"
ADSET = {"id": "555", "name": "Lima 25-44", "status": "ACTIVE", "effective_status": "ACTIVE",
         "account_id": "123", "campaign_id": "1", "daily_budget": "10000"}  # 100.00


@pytest.fixture
def log(tmp_path):
    return Changelog(tmp_path / "changes.csv")


def writer(log, max_pct=20.0):
    return MetaWriter(MetaWriteClient("write-tok", sleep=NOSLEEP), "act_123", log, "tienda_demo", max_pct)


def get_entity(**over):
    responses.get(f"{G}/555", json={**ADSET, **over})
    responses.get(f"{G}/act_123", json={"currency": "PEN"})  # earlier registrations win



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
    assert out["allowed_range_today"] == [80, 120] and not posts()


@responses.activate
def test_budget_over_limit_blocked_even_in_dry_run(log):
    get_entity()
    with pytest.raises(GuardrailError, match=r"\+25.0%.*±20%"):
        writer(log).set_daily_budget("adset", "555", 125)
    with pytest.raises(GuardrailError, match="-50.0%"):
        writer(log).set_daily_budget("adset", "555", 50)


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
    assert out["before"] == 150000 and out["currency"] == "COP"
    assert parse_qs(posts()[0].request.body)["daily_budget"] == ["165000"]
