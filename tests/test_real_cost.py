"""Real cost per final result per ad set for a month's leads (cohort), with a verdict per ad set."""

import re
from datetime import date, timedelta

import pytest

from vacho import tools
from vacho.sources.crm import parse_amount, sheet_rows

from .test_crm import SECRET
from .test_store import FakeRegistry, home, syncer  # noqa: F401  (fixture)


def seed(home, amounts=True):
    """Nov 2026 leads: Wave1 S/600, 6 people (one came twice); Wave2 S/900, 3 people; Wave3 S/450, none.
    Noise that must not count: an October lead who came in November, a November lead who came 70 days
    later, a November lead who booked but did not come. October: Wave1 S/500, 1 person."""
    reg = FakeRegistry(home)
    syncer(reg).sync("cliente_demo")
    n = [0]

    def lead(adset, created, visits=(), booked_only=False):
        n[0] += 1
        key = f"k{n[0]:04d}"
        con.execute("INSERT INTO crm_contacts VALUES ('cliente_demo', ?, ?, ?, 'Agendado', 'AON', ?, NULL, now())",
                    [str(n[0]), key, created, adset])
        for i, d in enumerate(visits):
            con.execute("INSERT INTO crm_outcomes VALUES ('cliente_demo', ?, ?, ?, NULL, NULL, NULL, NULL, "
                        "TRUE, ?, NULL, now(), 'consulta', ?, NULL)",
                        [n[0] * 10 + i, d, key, not booked_only, 100.0 if amounts else None])

    with reg.store.connect() as con:
        con.execute("DELETE FROM fact_daily WHERE level = 'adset'")
        for name, sid, spend, day in (("Wave1", "s1", 600, date(2026, 11, 10)), ("Wave2", "s2", 900, date(2026, 11, 10)),
                                      ("Wave3", "s3", 450, date(2026, 11, 10)), ("Wave1", "s1", 500, date(2026, 10, 10))):
            con.execute(f"""INSERT INTO fact_daily SELECT * REPLACE ('{sid}' AS entity_id, '{sid}' AS adset_id,
                            '{name}' AS adset_name, '{name}' AS entity_name, {spend} AS spend, DATE '{day}' AS date)
                            FROM fact_daily WHERE level = 'ad' LIMIT 1""")
            con.execute("UPDATE fact_daily SET level = 'adset', entity_kind = 'adset' WHERE entity_id = ? AND date = ?",
                        [sid, day])
        d = date(2026, 11, 5)
        for i in range(6):
            lead("Wave1", d, [d + timedelta(days=3)] + ([d + timedelta(days=20)] if i == 0 else []))
        for _ in range(4):
            lead("Wave1", d)
        for i in range(10):
            lead("Wave2", d, [d + timedelta(days=5)] if i < 3 else [])
        lead("Wave2", d, [d + timedelta(days=2)], booked_only=True)
        for _ in range(8):
            lead("Wave3", d)
        lead("Wave3", d, [d + timedelta(days=70)])               # outside the 60-day horizon
        lead("Wave1", date(2026, 10, 20), [date(2026, 11, 8)])   # October's cohort
    return reg


def test_real_cost_by_ad_set_with_verdicts(home):
    out = tools.real_cost(seed(home), "cliente_demo", "2026-11")
    rows = {r["origin"]: r for r in out["rows"]}
    w1, w2, w3 = rows["Wave1"], rows["Wave2"], rows["Wave3"]
    assert (w1["leads"], w1["won"], w1["cost_per_won"]) == (10, 6, 100.0)  # the repeat visit counts once
    assert (w2["leads"], w2["booked"], w2["won"], w2["cost_per_won"]) == (11, 4, 3, 300.0)
    assert (w3["leads"], w3["won"]) == (9, 0)
    assert out["average_cost_per_won"] == round(1950 / 9, 2)
    assert (w1["verdict"], w2["verdict"], w3["verdict"]) == ("better", "costlier", "no_wins")
    assert not re.search(r"attended|appointment|patient|paciente", repr(out))  # no clinic words: any business
    assert out["stage_names"] == {"booked": "Agendó", "won": "Concretó"}
    assert w1["revenue"] == 700.0 and w1["roas"] == round(700 / 600, 2)
    assert out["totals"]["revenue"] == 1000.0  # Wave1 7 visits + Wave2 3; the no-show's MONTO doesn't count
    assert out["maturing"]["complete_on"] == "2027-01-29"
    assert out["month"] == "2026-11" and out["previous"]["month"] == "2026-10"
    assert w1["prev_cost_per_won"] == 500.0  # October: S/500 and one final result


def test_small_sample_and_no_revenue_column(home):
    out = tools.real_cost(seed(home, amounts=False), "cliente_demo", "2026-11", horizon=4)
    rows = {r["origin"]: r for r in out["rows"]}
    assert rows["Wave1"]["won"] == 6 and rows["Wave2"]["won"] == 0  # Wave2 came on day 5
    assert rows["Wave2"]["verdict"] == "no_wins" and "revenue" not in rows["Wave1"] and "roas" not in out["totals"]


def test_month_must_be_well_formed(home):
    from vacho.errors import InputError
    with pytest.raises(InputError):
        tools.real_cost(seed(home), "cliente_demo", "noviembre")


def test_sheet_reads_tipo_and_monto():
    values = [["FECHA", "NÚMERO", "¿PROGRAMÓ?", "¿ACUDIÓ?", "TIPO", "MONTO"],
              ["04/12/2026", "900100100", "SI", "SI", "Tratamiento", "S/ 1,250.00"],
              ["05/12/2026", "900200200", "SI", "NO", "Consulta", ""]]
    rows, info = sheet_rows("c", values, {"date": "=fecha", "phone": "numero", "booked": "programo",
                                          "won": "acudio", "kind": "=tipo", "amount": "monto"}, SECRET, None)
    assert [(r["kind"], r["amount"]) for r in rows] == [("tratamiento", 1250.0), ("consulta", None)]


@pytest.mark.parametrize("raw, value", [("S/ 1,250.50", 1250.5), ("1.250,50", 1250.5), ("S/. 80", 80.0),
                                        ("350", 350.0), ("1,250", 1250.0), ("80,5", 80.5), ("", None),
                                        ("no pagó", None), ("-5", None)])
def test_parse_amount(raw, value):
    assert parse_amount(raw) == value


def test_stage_names_use_the_business_words(home):
    with (home / "clients/cliente_demo.env").open("a") as f:
        f.write("CRM_STAGE_NAMES=Visitó|Compró\n")
    out = tools.real_cost(seed(home), "cliente_demo", "2026-11")
    assert out["stage_names"] == {"booked": "Visitó", "won": "Compró"}


def test_old_crm_table_is_renamed_in_place_with_its_rows(tmp_path):
    """A store from 0.40 or earlier (crm_appointments, attended, branch, first_visit) opens as
    crm_outcomes (won, location, first_date) and keeps its rows."""
    import duckdb
    from vacho.store.db import Store
    store = Store(tmp_path / "data")
    store.dir.mkdir(parents=True)
    con = duckdb.connect(str(store.path))
    con.execute("""CREATE TABLE crm_appointments (client VARCHAR NOT NULL, row_num INTEGER NOT NULL,
        date DATE NOT NULL, contact_key VARCHAR, branch VARCHAR, reason VARCHAR, origin_note VARCHAR,
        confirm_status VARCHAR, booked BOOLEAN, attended BOOLEAN, first_visit DATE,
        synced_at TIMESTAMP NOT NULL, PRIMARY KEY (client, row_num))""")
    con.execute("INSERT INTO crm_appointments VALUES ('c', 1, DATE '2026-11-02', 'k', 'Norte', NULL, NULL, "
                "NULL, TRUE, TRUE, NULL, now())")
    con.close()
    for _ in range(2):  # the second open finds nothing to rename
        with store.connect() as con:
            assert con.execute("SELECT location, won FROM crm_outcomes").fetchall() == [("Norte", True)]
            assert not con.execute("SELECT * FROM information_schema.tables "
                                   "WHERE table_name = 'crm_appointments'").fetchall()


def test_sheet_headers_of_other_businesses_are_found():
    values = [["Fecha", "Teléfono", "¿Cotizó?", "¿Compró?", "Tienda", "Importe"],
              ["04/12/2026", "900100100", "SI", "SI", "Miraflores", "S/ 300"]]
    from vacho.sources.crm import DEFAULT_SHEET_COLS
    rows, info = sheet_rows("c", values, DEFAULT_SHEET_COLS, SECRET, None)
    r = rows[0]
    assert (r["booked"], r["won"], r["location"], r["amount"]) == (True, True, "Miraflores", 300.0)


def test_first_word_wins_over_later_alternatives():
    """'consulto' is tried across the whole row before 'servicio': old sheets keep their column."""
    values = [["FECHA", "NÚMERO", "SERVICIO", "¿SOBRE QUÉ CONSULTÓ?"], ["04/12/2026", "900100100", "a", "b"]]
    from vacho.sources.crm import DEFAULT_SHEET_COLS
    rows, _ = sheet_rows("c", values, DEFAULT_SHEET_COLS, SECRET, None)
    assert rows[0]["reason"] == "b"


def test_profile_keys_from_before_0_41_still_work(home):
    from vacho.config import ClientConfigs
    with (home / "clients/cliente_demo.env").open("a") as f:
        f.write("CRM_SHEET_ID=s\nCRM_SHEET_COL_ATTENDED=¿VINO?\nCRM_SHEET_COL_BRANCH=LOCAL\n")
    cols = ClientConfigs(home).settings("cliente_demo").crm_sheets[0].cols
    assert (cols["won"], cols["location"]) == ("¿VINO?", "LOCAL")


def test_portal_gets_real_cost_per_month_with_the_business_words(home):
    from vacho.publish import build_real_cost
    reg = seed(home)
    with (home / "clients/cliente_demo.env").open("a") as f:
        f.write("CRM_STAGE_NAMES=Visitó|Compró\n")
    s = reg.settings("cliente_demo")
    out = build_real_cost(reg.store, s, date(2026, 12, 3))  # December is not over: Nov, Oct, Sep
    assert out["stages"] == ["Visitó", "Compró"] and out["horizon"] == 60
    nov, oct_ = out["months"][0], out["months"][1]
    assert (nov["month"], oct_["month"]) == ("2026-11", "2026-10")
    w1 = next(r for r in nov["rows"] if r[0] == "Wave1")
    assert w1[1:5] == [600, 10, 6, 6] and w1[5] == 700.0 and w1[6] == "better"
    assert nov["totals"][0] == 1950 and nov["avg"] == round(1950 / 9, 2)
    assert nov["complete_on"] == "2027-01-29"  # still maturing
    assert all(len(r) == 7 for m in out["months"] for r in m["rows"])
    assert not re.search(r"\\d{9}|k\\d{4}", repr(out))  # no phones or contact keys
    assert build_real_cost(reg.store, s, date(2026, 11, 30))["months"][0]["month"] == "2026-11"


def _stages(home, reg, sheet=True):
    """CRM stages as the source of outcomes (0.43): accents and case don't matter."""
    with (home / "clients/cliente_demo.env").open("a") as f:
        f.write("CRM_BOOKED_STAGES=Agendado,No asistió a consulta\n"
                "CRM_WON_STAGES=En evaluacion,EN TRATAMIENTO\n")
    with reg.store.connect() as con:
        if not sheet:
            con.execute("DELETE FROM crm_outcomes")
        con.execute("UPDATE crm_contacts SET lifecycle = 'Contactado'")
        for key, stage in (("k0001", "En evaluación"), ("k0002", "En evaluación"), ("k0003", "En evaluación"),
                           ("k0004", "Agendado"), ("k0005", "No asistió a consulta"),
                           ("k0007", "En evaluación"), ("k0011", "En tratamiento"),
                           ("k0021", "En evaluación")):
            con.execute("UPDATE crm_contacts SET lifecycle = ? WHERE contact_key = ?", [stage, key])


def test_real_cost_from_crm_stages_without_a_sheet(home):
    reg = seed(home)
    _stages(home, reg, sheet=False)
    out = tools.real_cost(reg, "cliente_demo", "2026-11")
    rows = {r["origin"]: r for r in out["rows"]}
    w1, w2 = rows["Wave1"], rows["Wave2"]
    assert (w1["leads"], w1["booked"], w1["won"], w1["cost_per_won"]) == (10, 6, 4, 150.0)
    assert (w2["booked"], w2["won"]) == (2, 2)  # k0011 en tratamiento, k0021 en evaluación
    assert out["outcome_source"] == "stages" and "revenue" not in w1
    assert any("current CRM stage" in n for n in out["notes"])
    from vacho.publish import build_real_cost
    nov = build_real_cost(reg.store, reg.settings("cliente_demo"), date(2026, 11, 30))["months"][0]
    assert next(r for r in nov["rows"] if r[0] == "Wave1")[1:5] == [600, 10, 6, 4]


def test_the_sheet_wins_over_the_crm_stage(home):
    """With both, a contact that has sheet rows is counted from the sheet only; the rest by stage."""
    reg = seed(home)
    _stages(home, reg)
    out = tools.real_cost(reg, "cliente_demo", "2026-11")
    rows = {r["origin"]: r for r in out["rows"]}
    assert rows["Wave1"]["won"] == 7  # 6 from the sheet + k0007 by stage
    assert rows["Wave2"]["won"] == 3  # k0021 booked but didn't come in the sheet: its stage doesn't count
    assert out["outcome_source"] == "sheet+stages"


def test_without_stage_settings_only_the_sheet_counts(home):
    reg = seed(home)
    with reg.store.connect() as con:
        con.execute("UPDATE crm_contacts SET lifecycle = 'En evaluación'")
    out = tools.real_cost(reg, "cliente_demo", "2026-11")
    assert out["outcome_source"] == "sheet" and {r["origin"]: r for r in out["rows"]}["Wave1"]["won"] == 6
