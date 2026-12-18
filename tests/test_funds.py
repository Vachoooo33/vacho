from datetime import date, datetime, timedelta

import pytest

from vacho import funds, parte as pt
from vacho.config import ClientConfigs
from vacho.errors import APIError
from vacho.registry import Registry

TODAY = date(2026, 12, 15)
Y = TODAY - timedelta(days=1)
NOW = datetime(2026, 12, 15, 9, 30)


@pytest.mark.parametrize("text,want", [
    ("Saldo disponible (S/1.234,56 PEN)", 1234.56),
    ("Available balance ($1,234.56 USD)", 1234.56),
    ("Saldo disponible (S/ 500 PEN)", 500.0),
    ("Saldo disponible (S/1.234 PEN)", 1234.0),
    ("Fondos (S/.85,30 PEN)", 85.30),
    ("Visa *1234", None),          # a card: its digits are never money
    ("", None), (None, None),
])
def test_parse_amount_reads_the_number_in_parentheses(text, want):
    assert funds.parse_amount(text) == want


def test_meta_prepaid_balance():
    f = funds.from_meta({"currency": "PEN", "is_prepay_account": True, "spend_cap": "0", "amount_spent": "999",
                         "funding_source_details": {"display_string": "Saldo disponible (S/320,50 PEN)", "type": 20}})
    assert (f["kind"], f["remaining"], f["detail"]) == ("prepago", 320.5, "Saldo disponible (S/320,50 PEN)")


def test_meta_spending_limit_in_minor_units_and_the_smaller_one_wins():
    lim = funds.from_meta({"currency": "PEN", "spend_cap": "100000", "amount_spent": "62550",
                           "funding_source_details": {"display_string": "Visa *1234"}})
    assert (lim["kind"], lim["remaining"], lim["limit"], lim["spent"]) == ("limite", 374.5, 1000.0, 625.5)
    assert lim["detail"] is None  # a card's text stays out of the store
    both = funds.from_meta({"currency": "PEN", "is_prepay_account": True, "spend_cap": "100000",
                            "amount_spent": "62550",
                            "funding_source_details": {"display_string": "Saldo disponible (S/120,00 PEN)"}})
    assert (both["kind"], both["remaining"]) == ("prepago", 120.0)
    jpy = funds.from_meta({"currency": "JPY", "spend_cap": "5000", "amount_spent": "1000"})
    assert jpy["remaining"] == 4000.0  # offset-1 currency


def test_meta_without_limit_or_unreadable_prepaid():
    assert funds.from_meta({"currency": "PEN", "spend_cap": "0", "amount_spent": "5"})["kind"] == "sin_limite"
    f = funds.from_meta({"currency": "PEN", "is_prepay_account": True,
                         "funding_source_details": {"display_string": "Saldo disponible"}})
    assert (f["kind"], f["remaining"]) == ("prepago", None)


def budget(start, end=None, limit=1500, served=1200.5, forever=False, infinite=False):
    return {"account_budget.approved_start_date_time": start, "account_budget.approved_end_date_time": end,
            "account_budget.approved_end_time_type": "FOREVER" if forever else None,
            "account_budget.approved_spending_limit_micros": int(limit * 1e6),
            "account_budget.approved_spending_limit_type": "INFINITE" if infinite else None,
            "account_budget.adjusted_spending_limit_micros": None, "account_budget.adjusted_spending_limit_type": None,
            "account_budget.amount_served_micros": int(served * 1e6)}


def test_google_active_account_budget():
    recs = [budget("2026-11-01 00:00:00", "2026-11-30 23:59:59", limit=900, served=900),  # ended
            budget("2026-12-01 00:00:00", forever=True)]
    f = funds.from_gads(recs, "PEN", NOW)
    assert (f["kind"], f["remaining"], f["limit"]) == ("presupuesto_cuenta", 299.5, 1500.0)
    assert funds.from_gads([budget("2026-12-01 00:00:00", forever=True, infinite=True)], "PEN", NOW)["kind"] == \
        "sin_limite"
    none = funds.from_gads([budget("2027-01-01 00:00:00", forever=True)], "PEN", NOW)
    assert none["kind"] == "no_disponible" and "Facturación" in none["detail"]


def test_lasts_and_billing_link():
    assert funds.lasts(300, 100) == 3 and funds.lasts(None, 100) is None and funds.lasts(300, 0) is None
    assert funds.billing_link("meta", "act_868") == \
        "https://business.facebook.com/billing_hub/accounts/details/?asset_id=868"


# ---- parte -----------------------------------------------------------------------------------
def view(remaining, kind="prepago", avg=100.0, plan_left=None, old=False):
    return {"platform": "meta", "name": "Meta", "kind": kind, "currency": "PEN", "remaining": remaining,
            "avg_day": avg, "days": funds.lasts(remaining, avg), "plan_left": plan_left, "detail": None,
            "checked": "2026-12-12", "old": old}


def test_parte_warns_when_the_money_lasts_three_days_or_less():
    ojo, tec = pt.funds_lines(view(250.0))
    assert tec is None and ojo.startswith("Meta: quedan S/ 250.00 de saldo prepago") and "~2.5 días" in ojo
    ojo, _ = pt.funds_lines(view(0.0, kind="limite"))
    assert "llegó a S/ 0.00" in ojo and "se detienen" in ojo


def test_parte_technical_line_with_what_the_plan_still_needs():
    ojo, tec = pt.funds_lines(view(1000.0, plan_left=1600.0))
    assert ojo is None
    assert tec == ("Meta, saldo: S/ 1,000.00 (saldo prepago, alcanza ~10 días con el gasto de 7 días); para terminar "
                   "el plan del mes faltan S/ 1,600.00: carga S/ 600.00 más.")
    assert pt.funds_lines(view(None, kind="sin_limite")) == (None, None)
    assert pt.funds_lines(view(None, kind="no_disponible")) == (None, None)
    assert "(dato del 2026-12-12)" in pt.funds_lines(view(1000.0, old=True))[1]


# ---- sync, store and the live check ------------------------------------------------------------
class FakeMetaSrc:
    def __init__(self, got=None, fail=False):
        self.got, self.fail = got or {}, fail

    def funds_raw(self):
        if self.fail:
            raise APIError("(#100) Tried accessing nonexisting field", platform="Meta")
        return self.got


class FundsRegistry(Registry):
    def __init__(self, home, meta):
        super().__init__(ClientConfigs(home))
        self.fake = meta

    def meta(self, s):
        s.require_meta()
        return self.fake


@pytest.fixture
def home(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / "clients/cd.env").write_text("META_ACCESS_TOKEN=t\nMETA_AD_ACCOUNT_ID=868\nVACHO_TIMEZONE=America/Lima\n")
    return tmp_path


def _spend(reg, per_day=50.0):
    with reg.store.connect() as con:
        for i in range(7):
            con.execute("INSERT INTO fact_daily (client, platform, account_id, level, entity_kind, date, entity_id, "
                        "campaign_id, campaign_name, currency, spend, clicks, results, synced_at) VALUES ('cd', "
                        "'meta', 'act_868', 'campaign', 'campaign', ?, '7', '7', 'Mensajes', 'PEN', ?, 30, 2, now())",
                        [Y - timedelta(days=i), per_day])


def test_check_reads_saves_and_the_parte_uses_it(home):
    reg = FundsRegistry(home, FakeMetaSrc({"currency": "PEN", "is_prepay_account": True,
                                           "funding_source_details": {"display_string": "Saldo (S/100,00 PEN)"}}))
    _spend(reg)
    out = funds.check(reg, "cd", today=TODAY)
    (acc,) = out["accounts"]
    assert (acc["status"], acc["remaining"], acc["avg_day_7d"], acc["days"]) == ("ok", 100.0, 50.0, 2.0)
    assert acc["billing"].endswith("asset_id=868")
    p = pt.client_parte(reg, "cd", today=TODAY)
    assert p["funds"][0]["remaining"] == 100.0 and p["funds"][0]["days"] == 2.0
    assert any("quedan S/ 100.00 de saldo prepago" in x for x in pt.lines(p)["ojo"])


def test_check_reports_a_failing_platform_without_raising(home):
    reg = FundsRegistry(home, FakeMetaSrc(fail=True))
    (acc,) = funds.check(reg, "cd", today=TODAY)["accounts"]
    assert acc["status"] == "error" and "nonexisting field" in acc["error"]


def test_sync_keeps_the_reading_and_never_fails_for_it(home):
    from vacho.store.sync import Syncer
    reg = FundsRegistry(home, FakeMetaSrc({"currency": "PEN", "spend_cap": "50000", "amount_spent": "10000"}))
    syncer = Syncer(reg, today=TODAY)
    with reg.store.connect() as con:
        assert syncer._funds(con, reg.settings("cd"), "meta", reg.fake, "act_868") == \
            {"status": "ok", "kind": "limite", "remaining": 400.0, "currency": "PEN"}
        assert reg.store.funds(con, "cd")[0]["spend_limit"] == 500.0
        reg.fake.fail = True
        assert syncer._funds(con, reg.settings("cd"), "meta", reg.fake, "act_868")["status"] == "error"
        assert syncer._funds(con, reg.settings("cd"), "meta", object(), "act_868") == {"status": "skipped"}


def test_meta_source_reads_field_by_field_when_one_is_refused():
    from vacho.sources.meta import MetaSource

    fields = {"currency": "PEN", "spend_cap": "1000", "amount_spent": "250", "is_prepay_account": False}

    class Client:
        def get(self, path, params):
            if "funding_source_details" in params["fields"]:
                raise APIError("(#200) Requires business_management permission", platform="Meta")
            return {f: fields[f] for f in params["fields"].split(",")}

    got = MetaSource(Client(), "act_1", []).funds_raw()
    assert got == {"currency": "PEN", "spend_cap": "1000", "amount_spent": "250", "is_prepay_account": False}
    assert funds.from_meta(got)["remaining"] == 7.5

    class Refuses:
        def get(self, path, params):
            raise APIError("(#100) no", platform="Meta")

    with pytest.raises(APIError):
        MetaSource(Refuses(), "act_1", []).funds_raw()
