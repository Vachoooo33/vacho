"""0.60: each client points at its own results sheet(s); Vacho finds the tabs and columns. Invented data."""
import json
from datetime import date, timedelta

import pytest

from vacho import results_sheet, tools
from vacho.config import env_values
from vacho.connect import ConnectApp
from vacho.errors import ConfigError, InputError
from vacho.google_auth import upsert_env
from vacho.health import sheet_checks
from vacho.sources import crm

from .test_crm import TS, FakeRespondio, contact
from .test_store import FakeRegistry, home, syncer  # noqa: F401  (fixture)

NEW, OLD = "N" * 44, "V" * 44
LINK = f"https://docs.google.com/spreadsheets/d/{NEW}/edit?gid=0#gid=0"
ENTRIES = ["REGISTRADO EL", "FECHA DE LA CITA", "TIPO", "SEDE", "MONTO (S/)", "CLIENTE", "TELÉFONO", "ASESORA",
           "ANUNCIO ORIGEN", "ID CONTACTO"]
RESULTS = ["REGISTRADO EL", "TELÉFONO", "CLIENTE", "SEDE", "¿ACUDIÓ?", "MONTO PAGADO (S/)", "ASESORA", "ID CONTACTO"]


class Book:
    """A Google Sheet with several tabs."""
    def __init__(self, tabs):
        self.t = tabs

    def tabs(self):
        return list(self.t)

    def values(self, rng=None):
        name = rng.rsplit("!", 1)[0].strip("'").replace("''", "'") if "!" in rng else list(self.t)[0]
        return self.t[name]


class Reg(FakeRegistry):
    def __init__(self, home, books, items=()):
        super().__init__(home)
        self.books, self.items = books, list(items)

    def respondio(self, s):
        s.require_respondio()
        return FakeRespondio(self.items)

    def crm_sheet(self, s, conf=None):
        return self.books[(conf or s.crm_sheets[0]).sheet_id]


def entry(day, visit, phone="", ref="", kind="Consulta", amount="50"):
    return [f"{day} 10:15", visit, kind, "Norte", amount, "Persona Inventada", phone, "Ana", "", ref]


def result(day, yes, phone="", ref="", amount=""):
    return [f"{day} 18:00", phone, "Persona Inventada", "Norte", yes, amount, "Ana", ref]


def new_book(**extra):
    return Book({
        "Cómo funciona": [["Esta hoja se llena sola"], ["No borres columnas"]],
        "Citas": [ENTRIES,
                  entry("02/12/2026", "2026-12-03", "900100100", "1"),
                  entry("03/12/2026", "2026-12-04", "", "2"),               # no phone: joins by contact id
                  entry("04/12/2026", "2026-12-30", "900300300", "3"),      # still to come
                  entry("05/12/2026", "2026-12-06", "900400400", "")],
        "Asistencias": [RESULTS,
                        result("03/12/2026", "Sí", "900100100", "1", "80"),
                        result("04/12/2026", "No", "", "2")],
        "Presupuestos": [["REGISTRADO EL", "TELÉFONO", "CLIENTE", "MONTO (S/)"],
                         ["04/12/2026", "900100100", "Persona Inventada", "900"]],
        **extra})


def old_book():
    return Book({"TURNO DÍA": [["FECHA", "NÚMERO DEL CLIENTE", "¿PROGRAMÓ? (SI O NO)", "¿ACUDIÓ? (SI O NO)"],
                               ["29/11/2026", "900500500", "SI", "SI"], ["30/11/2026", "900600600", "SI", ""],
                               ["02/12/2026", "900100100", "SI", ""]]})  # also in the new one, same day


def profile(home, text):
    with (home / "clients/cliente_demo.env").open("a", encoding="utf-8") as f:
        f.write(text)


def test_link_or_id():
    assert crm.sheet_id_from(LINK) == NEW
    assert crm.sheet_id_from(f"https://docs.google.com/spreadsheets/u/1/d/{NEW}/edit") == NEW
    assert crm.sheet_id_from(NEW) == NEW and crm.sheet_id_from("") is None
    assert crm.sheet_id_from("https://docs.google.com/spreadsheets/d/e/2PACX-1vX/pubhtml") is None


def test_tab_names_with_semicolons_and_quotes_do_not_split():
    assert crm.sheet_ranges("'A; B'!A1:Z; 'L''Oro'!A1:Z ;Hoja1!A1:Z") == ["'A; B'!A1:Z", "'L''Oro'!A1:Z", "Hoja1!A1:Z"]
    assert crm.sheet_ranges(None) == ["A1:Z"] and crm.sheet_ranges(None, None) == []


def test_look_picks_entries_and_results_and_names_the_rest(home):
    out = results_sheet.setup(Reg(home, {NEW: new_book()}), "cliente_demo", LINK)
    use = {t["tab"]: t["use"] for t in out["tabs"]}
    assert use == {"Cómo funciona": None, "Citas": "entries", "Asistencias": "results", "Presupuestos": None}
    tab = {t["tab"]: t for t in out["tabs"]}
    assert tab["Citas"]["columns"]["date"] == "REGISTRADO EL" and tab["Citas"]["columns"]["event_date"] == "FECHA DE LA CITA"
    assert tab["Citas"]["rows"] == 4 and tab["Citas"]["last_entry"] == "2026-12-05"
    assert "no está claro" in tab["Presupuestos"]["why"]
    assert out["counts"]["entries"] == 4 and out["counts"]["with_final_step"] == 1
    assert out["dry_run"] and "Persona" not in json.dumps(out) and "900" not in json.dumps(out["tabs"])
    assert not (env_values(home / "clients/cliente_demo.env").get("CRM_SHEET_ID"))  # nothing written


def test_new_sheet_is_added_and_the_old_one_keeps_its_history(home):
    profile(home, f"RESPONDIO_API_TOKEN=r\nCRM_SHEET_ID={OLD}\nCRM_SHEET_RANGE=\"'TURNO DÍA'!A1:Z\"\n")
    people = [contact(1, "900100100", ad="Video a1"), contact(2, None, ad="Video a1"),  # 2 wrote from Instagram
              contact(3, "900300300", ad="Video a2"), contact(5, "900500500", ad="Video a2")]
    reg = Reg(home, {NEW: new_book(), OLD: old_book()}, people)
    out = results_sheet.setup(reg, "cliente_demo", LINK, confirm=True)
    assert out["ok"] and "se suma" in out["previous_sheets"]
    s = reg.settings("cliente_demo")
    assert [(c.slot, c.sheet_id, len(c.ranges), len(c.result_ranges)) for c in s.crm_sheets] == [(1, OLD, 1, 0), (2, NEW, 1, 1)]

    got = syncer(reg).sync("cliente_demo")["platforms"]["crm"]
    assert got["sheet"]["status"] == "ok" and got["sheet"]["duplicates_dropped"] == 1
    assert got["sheet"]["results"] == {"joined": 2, "without_entry": 0, "repeated": 0, "blank": 0}
    assert got["respondio"]["with_phone"] == 3
    f = reg.store.crm_funnel("cliente_demo", date(2026, 11, 28), date(2026, 12, 7), "ad", today=date(2026, 12, 8))
    rows = {r["origin"]: r for r in f["rows"]}
    assert (rows["Video a1"]["booked"], rows["Video a1"]["won"], rows["Video a1"]["revenue"]) == (2, 1, 80)
    assert (rows["Video a2"]["booked"], rows["Video a2"]["won"]) == (2, 1)
    assert f["totals"]["booked"] == 6 and f["data_quality"]["entries_still_to_come"] == 1
    assert f["totals"]["won_unknown"] == 2  # 30-11 and 05-12: their day passed and nobody marked them
    saved = reg.store.query("SELECT * EXCLUDE (contact_key, synced_at) FROM crm_outcomes")["rows"]
    assert len(saved) == 6 and "Persona" not in repr(saved) and "900" not in repr(saved)


def test_replace_leaves_only_the_new_one_and_forgets_its_headers(home):
    profile(home, f"CRM_SHEET_ID={OLD}\nCRM_SHEET_COL_DATE==DÍA\nCRM_SHEET_2_ID={'X' * 44}\n")
    reg = Reg(home, {NEW: new_book()})
    out = results_sheet.setup(reg, "cliente_demo", LINK, replace=True, confirm=True)
    sheets = reg.settings("cliente_demo").crm_sheets
    assert [c.sheet_id for c in sheets] == [NEW] and "reemplaza" in out["previous_sheets"]
    assert sheets[0].cols["date"] == crm.DEFAULT_SHEET_COLS["date"]


def test_other_businesses_ask_when_a_header_is_unknown(home):
    book = Book({"Alumnos": [["Día", "Contacto del alumno", "¿Se matriculó?"], ["02/12/2026", "900100100", "Sí"]]})
    reg = Reg(home, {NEW: book})
    out = results_sheet.setup(reg, "cliente_demo", LINK, confirm=True)
    assert out["ok"] is False and out["tabs"][0]["headers"] == ["Día", "Contacto del alumno", "¿Se matriculó?"]
    assert "CRM_SHEET_ID" not in env_values(home / "clients/cliente_demo.env")
    out = results_sheet.setup(reg, "cliente_demo", LINK, columns={"date": "Día", "phone": "Contacto del alumno"}, confirm=True)
    assert out["ok"] and out["counts"] == {"entries": 1, "with_final_step": 1, "last_entry": "2026-12-02"}
    assert reg.settings("cliente_demo").crm_sheets[0].cols["date"].startswith("=Día|=fecha")
    with pytest.raises(InputError, match="No conozco"):
        results_sheet.setup(reg, "cliente_demo", LINK, columns={"dia": "x"})


def test_a_sheet_without_headers_never_shows_a_row(home):
    book = Book({"Hoja 1": [["Rosa Inventada", "900100100", "02/12/2026"]]})
    out = results_sheet.setup(Reg(home, {NEW: book}), "cliente_demo", LINK)
    assert out["ok"] is False and "headers" not in out["tabs"][0] and "Rosa" not in json.dumps(out)


def test_a_sales_tab_closes_the_quotes_and_odd_names_survive_the_profile(home):
    book = Book({"Cotizaciones; 2026 #1": [["Fecha", "WhatsApp", "¿Cotizó?"], ["01/12/2026", "900100100", "si"],
                                          ["02/12/2026", "900200200", "si"]],
                 "Ventas d'hoy": [["Fecha", "WhatsApp", "Importe"], ["05/12/2026", "900100100", "S/ 1,200"],
                                  ["06/12/2026", "900900900", "S/ 300"]]})  # bought with no quote written down
    reg = Reg(home, {NEW: book})
    out = results_sheet.setup(reg, "cliente_demo", LINK, confirm=True)
    assert {t["tab"]: t["use"] for t in out["tabs"]} == {"Cotizaciones; 2026 #1": "entries", "Ventas d'hoy": "results"}
    assert out["counts"]["results"] == {"joined": 1, "without_entry": 1, "repeated": 0, "blank": 0}
    conf = reg.settings("cliente_demo").crm_sheets[0]
    assert conf.ranges == ["'Cotizaciones; 2026 #1'!A1:AZ"] and conf.result_ranges == ["'Ventas d''hoy'!A1:AZ"]
    syncer(reg).sync("cliente_demo")
    f = reg.store.crm_funnel("cliente_demo", date(2026, 12, 1), date(2026, 12, 7), today=date(2026, 12, 8))
    assert (f["totals"]["booked"], f["totals"]["won"], f["totals"]["revenue"]) == (3, 2, 1500)


def test_the_user_can_choose_the_tabs(home):
    reg = Reg(home, {NEW: new_book()})
    out = results_sheet.setup(reg, "cliente_demo", LINK, entries_tabs=["presupuestos"], results_tabs=["Asistencias"])
    assert {t["tab"] for t in out["tabs"] if t["use"] == "entries"} == {"Presupuestos"}
    with pytest.raises(InputError, match="No existe la pestaña Pagos"):
        results_sheet.setup(reg, "cliente_demo", LINK, entries_tabs=["Pagos"])
    with pytest.raises(InputError, match="no encuentro la fecha"):
        results_sheet.setup(reg, "cliente_demo", LINK, entries_tabs=["Cómo funciona"])
    with pytest.raises(InputError, match="no es el link"):
        results_sheet.setup(reg, "cliente_demo", "la hoja de siempre")


def _row(n, day, key="k", won=None, visit=None, amount=None, kind=None):
    return {"row_num": n, "date": day, "contact_key": key, "won": won, "event_date": visit, "amount": amount,
            "kind": kind, "booked": None}


def test_each_result_closes_the_right_entry():
    D = date(2026, 12, 1)
    d = lambda n: D + timedelta(days=n)  # noqa: E731
    first, second = _row(1, d(0), visit=d(2)), _row(2, d(1), visit=d(9))
    out, info = crm.close_with_results([first, second], [_row(10, d(9), won=True, amount=70.0)])
    assert first["won"] is None and second["won"] is True and second["amount"] == 70  # by its own date
    # no-show, then came another day with no new entry: one person, one entry, won
    e = _row(1, d(0))
    out, info = crm.close_with_results([e], [_row(10, d(1), won=False), _row(11, d(5), won=True)])
    assert out == [e] and e["won"] is True and info["joined"] == 1
    # the same yes written twice the same day is one; another day is another
    e = _row(1, d(0))
    out, info = crm.close_with_results([e], [_row(10, d(1), won=True), _row(11, d(1), won=True), _row(12, d(8), won=True)])
    assert len(out) == 2 and info == {"joined": 1, "without_entry": 1, "repeated": 1, "blank": 0}
    # a result from before the entry is not its result; a blank mark says nothing
    e = _row(1, d(5))
    out, info = crm.close_with_results([e], [_row(10, d(1), won=False), _row(11, d(6))])
    assert e["won"] is None and info["blank"] == 1


def test_two_things_booked_the_same_day_are_two_entries():
    D = date(2026, 12, 1)
    kept, dup = crm.drop_repeated([_row(1, D, kind="consulta"), _row(2, D, kind="tratamiento"), _row(3, D, won=True)])
    assert len(kept) == 2 and dup == 1 and kept[0]["won"] is True  # what only the repeated row had is kept


def test_phone_in_one_tab_and_contact_id_in_another_are_the_same_person():
    secret = b"k" * 32
    phone = crm.contact_key("900100100", secret)
    rows = [{"contact_ref": "7", "contact_key": None}, {"contact_ref": "7", "contact_key": phone},
            {"contact_ref": None, "contact_key": phone}]
    crm.identify(rows, {}, secret)
    assert len({r["contact_key"] for r in rows}) == 1
    rows = [{"contact_ref": "7", "contact_key": phone}, {"contact_ref": None, "contact_key": phone}]
    crm.identify(rows, {"7": "del-crm"}, secret)  # the CRM contact wins over the phone written by hand
    assert [r["contact_key"] for r in rows] == ["del-crm", "del-crm"]
    assert crm.clean_ref("https://app.crm.io/space/1/inbox/446421270") == crm.clean_ref("446,421,270") == "446421270"


def test_quiet_sheet_follows_each_business_rhythm(home):
    today = date(2026, 12, 28)
    daily = [date(2026, 12, 11) - timedelta(days=i) for i in range(30)]
    weekly = [date(2026, 12, 11) - timedelta(days=10 * i) for i in range(6)]
    assert crm.quiet_days(daily, today) == 17 and crm.quiet_days(weekly, today) is None
    assert crm.quiet_days(daily[:3], today) is None and crm.quiet_days([], today) is None
    assert crm.quiet_days(daily + [date(2027, 11, 3)], today) == 17  # a typo in the future does not hide it
    alerts = []
    sheet_checks(daily, today, alerts)
    assert alerts[0]["check"] == "hoja_sin_filas" and "2026-12-11 (17 días)" in alerts[0]["message"]

    head = [["FECHA", "TELÉFONO"]]
    book = Book({"Hoja": head + [[d.strftime("%d/%m/%Y"), f"9001001{i:02d}"] for i, d in enumerate(daily)]})
    profile(home, f"CRM_SHEET_ID={OLD}\n")
    reg = Reg(home, {OLD: book})
    syncer(reg).sync("cliente_demo", platforms=["crm"])
    ask = lambda a, b: reg.store.crm_funnel("cliente_demo", a, b, today=today)  # noqa: E731
    f = ask(date(2026, 12, 1), date(2026, 12, 27))
    assert "no rows after 2026-12-11" in f["notes"][0] and f["data_quality"]["sheet_last_entry"] == "2026-12-11"
    assert "no rows after" not in ask(date(2026, 11, 20), date(2026, 12, 10))["notes"][0]  # that range is complete


def test_profile_line_in_use_wins_over_a_commented_one(tmp_path):
    p = tmp_path / "c.env"
    p.write_text("# CRM_SHEET_RANGE=A1:Z\nCRM_SHEET_RANGE=\"'Hoja'!A1:Z\"\n# OTRA=1\n")
    upsert_env(p, {"CRM_SHEET_RANGE": "B", "OTRA": "2", "NUEVA": "3"})
    assert env_values(p) == {"CRM_SHEET_RANGE": "B", "OTRA": "2", "NUEVA": "3"}


def test_daily_run_of_a_client_with_nothing_for_the_portal_is_not_an_error(home, monkeypatch, capsys):
    import vacho.cli as cli
    from .test_gsc import GSCRegistry
    (home / "clients/cliente_demo.env").write_text("GSC_SITE_URL=sc-domain:ejemplo.pe\n")
    (home / ".env").write_text("VACHO_BACKFILL_DAYS=10\nVACHO_PUBLISH_KEY=vch_prueba\nVACHO_PUBLISH_URL=https://127.0.0.1:9\n")
    monkeypatch.setattr(cli, "Registry", lambda *a, **k: GSCRegistry(home))
    assert cli.run(["sync", "--publish", "--quiet"]) == 0
    assert '"skipped"' in capsys.readouterr().out


def test_connect_page_saves_the_sheet_and_says_what_counts(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / "clients/tienda.env").write_text("")
    seen = {}

    def check(root, client, link):
        seen.update(client=client, link=link)
        if "mala" in link:
            raise ConfigError("sin permiso")
        return {"ok": True, "previous_sheets": "x", "tabs": [
            {"tab": "Pedidos", "use": "entries", "rows": 12, "columns": {}}, {"tab": "Ventas", "use": "results", "rows": 3, "columns": {}},
            {"tab": "Stock", "use": None}, {"tab": "Cotizaciones", "use": None, "columns": {}}]}
    a = ConnectApp(tmp_path, client="tienda", sheet_check=check, key="k")
    post = lambda body: a.handle("POST", "/k/sheet", {"host": "127.0.0.1:1", "content-type": "application/json"},  # noqa: E731
                                 json.dumps(body).encode(), 1)
    code, _, body = post({"client": "tienda", "link": LINK})
    msg = json.loads(body)["message"]
    assert code == 200 and "Pedidos (12 filas), Ventas (resultado final)" in msg and "No conté Cotizaciones" in msg
    assert "Stock" not in msg and "historia" in msg and seen == {"client": "tienda", "link": LINK}
    code, _, body = post({"client": "tienda", "link": "mala"})
    assert code == 400 and "sin permiso" in json.loads(body)["message"]


def test_real_cost_reads_the_new_sheet(home):
    profile(home, f"RESPONDIO_API_TOKEN=r\nCRM_SHEET_ID={NEW}\nCRM_SHEET_RANGE=\"'Citas'!A1:AZ\"\n"
                  "CRM_SHEET_RESULT_RANGE=\"'Asistencias'!A1:AZ\"\nCRM_STAGE_NAMES=Agendó|Asistió\n")
    reg = Reg(home, {NEW: new_book()}, [contact(1, "900100100", ad="Video a1", created=TS - 2 * 86400),
                                      contact(2, None, ad="Video a1", created=TS - 2 * 86400)])
    syncer(reg).sync("cliente_demo")
    out = tools.real_cost(reg, "cliente_demo", "2026-12", "ad")
    row = next(r for r in out["rows"] if r["origin"] == "Video a1")
    assert row["won"] == 1 and out["stage_names"] == {"booked": "Agendó", "won": "Asistió"}
