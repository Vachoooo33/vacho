import calendar
from datetime import date

import pytest
import responses

from vacho import tools
from vacho.errors import AuthError, ConfigError
from vacho.sources import crm
from vacho.sources.crm import RespondioSource

from .test_store import FakeRegistry, home, syncer  # noqa: F401  (fixture)

SECRET = b"k" * 32
LIST = "https://api.respond.io/v2/contact/list"
# 2026-12-03 12:00 Lima = 17:00 UTC
TS = calendar.timegm((2026, 12, 3, 17, 0, 0))


def contact(i, phone, ad=None, campaign="Navidad_WA", created=TS, lifecycle="Agendado"):
    fields = [{"name": "Campaña origen", "value": campaign if ad else None},
              {"name": "Anuncio origen", "value": ad}]
    return {"id": i, "firstName": "Nombre", "phone": phone, "email": "x@y.z",
            "created_at": created, "lifecycle": lifecycle, "custom_fields": fields}


SHEET = [
    ["Reporte de citas"],
    ["FECHA", "NÚMERO DEL\nPACIENTE", "NOMBRE DEL PACIENTE", "¿SOBRE QUÉ CONSULTÓ?", "SEDE",
     "¿DE QUÉ VIDEO VINO?", "¿PROGRAMÓ UNA CITA? (SI O NO)", "OBSERVACIONES",
     "¿PACIENTE ACUDIÓ? (SI O NO)", "FECHA PRIMERA REVISIÓN"],
    ["04/12/2026", "900 100 100", "Paciente Uno", "CONSULTA MÉDICA", "SEDE NORTE", "CRM", "SI",
     "llamar luego", "SI", "10/12/2026"],
    ["05/12/2026", "+51 900-200-200", "Paciente Dos", "INICIO DE TTO", "SEDE SUR", "CRM", "SI",
     "", "", "14/12/2026"],
    ["06/12/2026", "+34 645 70 38 12", "Paciente Tres", "CONSULTA MÉDICA", "SEDE NORTE", "", "NO"],
    ["", "", ""],
    ["sin fecha", "911 111 111"],
]


def test_normalisers():
    assert crm.norm_phone("900 100 100") == crm.norm_phone("+51 900-100-100") == "51900100100"
    assert crm.norm_phone("0034 645 70 38 12") == "34645703812"
    assert crm.norm_phone("123") is None
    assert crm.contact_key("900100100", SECRET) == crm.contact_key("+51900100100", SECRET)
    assert crm.contact_key("900100100", SECRET) != crm.contact_key("900100100", b"o" * 32)
    assert [crm.yes_no(v) for v in ("SI", "Sí", " no ", "", "tal vez")] == [True, True, False, None, None]
    assert crm.parse_day("08/12/2026") == crm.parse_day("2026-12-08") == date(2026, 12, 8)
    assert crm.parse_day("08/12/2026 10:30") == date(2026, 12, 8) and crm.parse_day("x") is None


def test_sheet_rows_find_messy_headers_and_drop_personal_data():
    rows, info = crm.sheet_rows("c", SHEET, crm.DEFAULT_SHEET_COLS, SECRET, None)
    assert info["header_row"] == 2 and info["rows_without_date"] == 1
    assert {"date", "phone", "booked", "attended", "first_visit"} <= set(info["columns_found"])
    assert [(r["row_num"], r["booked"], r["attended"]) for r in rows] == \
        [(3, True, True), (4, True, None), (5, False, None)]
    assert rows[0]["first_visit"] == date(2026, 12, 10) and rows[0]["branch"] == "SEDE NORTE"
    blob = repr(rows)
    assert "Paciente" not in blob and "967" not in blob and "llamar" not in blob


def test_sheet_without_phone_column_is_a_config_error():
    with pytest.raises(ConfigError):
        crm.resolve_columns([["FECHA", "NOMBRE"]], crm.DEFAULT_SHEET_COLS)


@responses.activate
def test_respondio_paginates_and_maps_auth_errors():
    responses.post(LIST, json={"items": [contact(1, "+51900100100")],
                               "pagination": {"next": f"{LIST}?cursorId=55&limit=100"}})
    responses.post(LIST, json={"items": [contact(2, "")], "pagination": {"next": None}})
    src = RespondioSource("tok")
    assert [c["id"] for c in src.contacts()] == [1, 2]
    assert responses.calls[1].request.url.endswith("cursorId=55")
    assert responses.calls[0].request.headers["Authorization"] == "Bearer tok"
    assert src.created_day(TS) == date(2026, 12, 3)
    assert src.created_day("2026-12-03T02:00:00Z") == date(2026, 12, 2)  # 21:00 in Lima
    responses.post(LIST, status=401)
    with pytest.raises(AuthError):
        src.contacts()


class FakeRespondio(RespondioSource):
    def __init__(self, items):
        super().__init__("tok")
        self.items = items

    def contacts(self):
        return self.items


class FakeSheet:
    def __init__(self, values):
        self.v = values

    def values(self):
        return self.v


class CRMRegistry(FakeRegistry):
    def __init__(self, home, items, sheet):
        super().__init__(home)
        self.items, self.sheet = items, sheet

    def respondio(self, s):
        s.require_respondio()
        return FakeRespondio(self.items)

    def crm_sheet(self, s):
        s.require_crm_sheet()
        return FakeSheet(self.sheet)


def test_crm_skipped_without_config(home):
    out = syncer(FakeRegistry(home)).sync("clinica_demo", platforms=["crm"])
    assert out["platforms"]["crm"]["status"] == "skipped"
    with pytest.raises(ConfigError):
        tools.crm_funnel(FakeRegistry(home), "clinica_demo", "2026-11-29..2026-12-07")


def test_crm_sync_and_funnel(home):
    with (home / "clients/clinica_demo.env").open("a") as f:
        f.write("RESPONDIO_API_TOKEN=r\nCRM_SHEET_ID=s\n")
    items = [contact(1, "900100100", ad="Video a1"),        # booked + attended
             contact(2, "+51 900 200 200", ad="VIDEO A1 "),  # booked, attended unknown
             contact(3, "999888777", ad="Video a2"),         # lead only
             contact(4, "988777666")]                        # no origin
    reg = CRMRegistry(home, items, SHEET)
    out = syncer(reg).sync("clinica_demo")
    c = out["platforms"]["crm"]
    assert c["status"] == "ok" and c["respondio"]["rows"] == 4 and c["respondio"]["with_origin"] == 3
    assert c["sheet"]["rows"] == 3
    q = reg.store.query("SELECT * FROM crm_contacts")
    # Hash and timestamps are random digits: only the readable fields must hold no phone or name
    readable = repr([{k: v for k, v in r.items() if k not in ("contact_key", "synced_at")} for r in q["rows"]])
    assert "967" not in readable and "Nombre" not in readable
    assert all(len(r["contact_key"]) == 32 for r in q["rows"])
    assert (home / "data/.crm_key").is_file()

    f = tools.crm_funnel(reg, "clinica_demo", "2026-11-29..2026-12-07", "ad")
    rows = {r["origin"]: r for r in f["rows"]}
    a1 = rows["Video a1"]  # matched despite case/space differences
    assert (a1["leads"], a1["booked"], a1["attended"], a1["attended_unknown"]) == (2, 2, 1, 1)
    assert a1["spend"] == 450 and a1["cost_per_attended"] == 450 and a1["cost_per_booked"] == 225
    assert rows["Video a2"]["leads"] == 1 and rows["Video a2"]["booked"] == 0
    assert rows["(sin origen de anuncio)"]["leads"] == 1
    assert rows["(cita sin contacto en Respond.io)"]["appointments"] == 1  # the +34 patient
    t = f["totals"]
    assert (t["leads"], t["appointments"], t["booked"], t["attended"]) == (4, 3, 2, 1)
    assert f["currency"] == "PEN" and f["data_quality"]["leads_without_origin_pct"] == 25.0
    assert f["data_quality"]["appointments_not_found_in_respondio_pct"] == 33.33

    camp = tools.crm_funnel(reg, "clinica_demo", "2026-11-29..2026-12-07", "campaign")
    assert {r["origin"] for r in camp["rows"]} >= {"Navidad_WA"}
    status = reg.store.status("clinica_demo")
    assert {r["level"] for r in status["coverage"] if r["platform"] == "crm"} == {"contact", "appointment"}


def test_sheets_uses_google_login_when_no_service_account(tmp_path):
    from types import SimpleNamespace

    from vacho.errors import ConfigError
    from vacho.sources.crm import build_sheets_session
    s = SimpleNamespace(gads_client_id="i", gads_client_secret="x", gads_refresh_token="r")
    sess = build_sheets_session(None, s)
    # 0.29.2: no scope on refresh; google-auth grants `spreadsheets`, and asking for
    # `spreadsheets.readonly` made Google answer invalid_scope.
    assert sess.credentials.refresh_token == "r" and not sess.credentials.scopes
    with pytest.raises(ConfigError):
        build_sheets_session(str(tmp_path / "missing.json"), SimpleNamespace(
            gads_client_id=None, gads_client_secret=None, gads_refresh_token=None))


@responses.activate
def test_respondio_retries_rate_limits():
    responses.post(LIST, status=429, headers={"Retry-After": "1"})
    responses.post(LIST, status=502)
    responses.post(LIST, json={"items": [contact(1, "+51900100100")], "pagination": {"next": None}})
    waits = []
    src = RespondioSource("tok", sleep=waits.append)
    assert [c["id"] for c in src.contacts()] == [1] and waits == [1.0, 4]


@responses.activate
def test_respondio_stops_if_the_api_repeats_a_page():
    page = {"items": [contact(1, "+51900100100")], "pagination": {"next": f"{LIST}?cursorId=7&limit=100"}}
    for _ in range(5):
        responses.post(LIST, json=page)
    assert len(RespondioSource("tok", sleep=lambda s: None).contacts()) == 2


def test_sheet_failure_does_not_hide_respondio(home):
    from google.auth.exceptions import RefreshError

    class BadSheet:
        def values(self):
            raise RefreshError("invalid_scope: Bad Request")

    class Reg(CRMRegistry):
        def crm_sheet(self, s):
            return BadSheet()

    with (home / "clients/clinica_demo.env").open("a") as f:
        f.write("RESPONDIO_API_TOKEN=r\nCRM_SHEET_ID=s\n")
    out = syncer(Reg(home, [contact(1, "900100100")], SHEET)).sync("clinica_demo")["platforms"]["crm"]
    assert out["respondio"]["status"] == "ok" and out["sheet"]["status"] == "error"
    assert out["status"] == "partial"  # Respond.io worked: not the whole CRM is broken


@responses.activate
def test_sheet_missing_scope_is_a_clear_auth_error():
    from google.auth.exceptions import RefreshError

    from vacho.sources.crm import SheetSource

    class Sess:
        def get(self, *a, **k):
            raise RefreshError("('invalid_scope: Bad Request', {})")
    with pytest.raises(AuthError) as e:
        SheetSource("id", "A1:Z", Sess()).values()
    assert "google-auth" in (e.value.hint or "")


@responses.activate
def test_sheet_404_says_which_tab_is_missing_and_lists_tabs():
    import requests as rq

    from vacho.sources.crm import SHEETS_URL, SheetSource
    responses.get(f"{SHEETS_URL}/sid/values/%27AsGENDADOS%20TURNO%20D%C3%8DA%27%21A1%3AZ", status=404,
                  json={"error": {"message": "Requested entity was not found."}})
    responses.get(f"{SHEETS_URL}/sid", json={"sheets": [{"properties": {"title": "PACIENTES"}},
                                                        {"properties": {"title": "AGENDADOS TURNO DÍA"}}]})
    with pytest.raises(ConfigError) as e:
        SheetSource("sid", "'AsGENDADOS TURNO DÍA'!A1:Z", rq.Session()).values()
    assert "AsGENDADOS" in str(e.value) and "AGENDADOS TURNO DÍA" in e.value.hint


@responses.activate
def test_sheet_404_with_unknown_id_says_the_sheet_is_not_visible():
    import requests as rq

    from vacho.sources.crm import SHEETS_URL, SheetSource
    responses.get(f"{SHEETS_URL}/bad/values/A1%3AZ", status=404, json={"error": {"message": "not found"}})
    responses.get(f"{SHEETS_URL}/bad", status=404)
    with pytest.raises(AuthError) as e:
        SheetSource("bad", "A1:Z", rq.Session()).values()
    assert "cannot find the sheet 'bad'" in str(e.value) and "xlsx" in e.value.hint


def test_sheet_dates_in_us_order_are_detected():
    from vacho.sources import crm
    head = [["FECHA", "NÚMERO DEL PACIENTE"]]
    us = head + [["6/1/2026", "900100100"], ["6/13/2026", "900100101"], ["11/2/2026", "900100102"]]
    rows, info = crm.sheet_rows("c", us, {"date": "=fecha", "phone": "numero"}, b"k", None)
    assert info["date_order"] == "mdy" and info["rows_without_date"] == 0
    assert [r["date"] for r in rows] == [date(2026, 6, 1), date(2026, 6, 13), date(2026, 11, 2)]
    pe = head + [["13/06/2026", "900100100"], ["02/11/2026", "900100101"]]
    rows, info = crm.sheet_rows("c", pe, {"date": "=fecha", "phone": "numero"}, b"k", None)
    assert info["date_order"] == "dmy" and rows[1]["date"] == date(2026, 11, 2)
    amb = head + [["02/11/2026", "900100100"]]
    rows, info = crm.sheet_rows("c", amb, {"date": "=fecha", "phone": "numero"}, b"k", None, "mdy")
    assert rows[0]["date"] == date(2026, 2, 11) and info["date_order_from"] == "CRM_SHEET_DATE_ORDER"


def test_several_tabs_are_read_and_repeated_appointments_dropped():
    from vacho.sources import crm
    head = ["FECHA", "NÚMERO DEL PACIENTE"]
    tabs = {"'TURNO DÍA'!A1:Z": [head, ["11/2/2026", "900100100"], ["11/13/2026", "900200200"]],
            "'SEGUIMIENTO'!A1:Z": [head, ["11/2/2026", "900 100 100"], ["11/20/2026", "911111111"]]}
    ranges = crm.sheet_ranges("'TURNO DÍA'!A1:Z ; 'SEGUIMIENTO'!A1:Z")
    assert ranges == list(tabs)
    rows, info = crm.multi_sheet_rows("c", tabs.get, ranges, {"date": "=fecha", "phone": "numero"},
                                      b"k", None)
    assert len(rows) == 3 and info["duplicates_dropped"] == 1
    assert [t["rows"] for t in info["tabs"]] == [2, 1]
    assert len({r["row_num"] for r in rows}) == 3  # unique key across tabs
    one, info1 = crm.multi_sheet_rows("c", tabs.get, ranges[:1], {"date": "=fecha", "phone": "numero"},
                                      b"k", None)
    assert info1["range"] == ranges[0] and "tabs" not in info1


DAY = 86400


@responses.activate
def test_respondio_stops_early_only_when_newest_first():
    new, old = TS, TS - 60 * DAY
    responses.post(LIST, json={"items": [contact(1, "", created=new), contact(2, "", created=new - DAY)],
                               "pagination": {"next": f"{LIST}?cursorId=2"}})
    responses.post(LIST, json={"items": [contact(3, "", created=old)], "pagination": {"next": f"{LIST}?cursorId=3"}})
    responses.post(LIST, json={"items": [contact(4, "", created=old - DAY)], "pagination": {"next": None}})
    src = RespondioSource("tok", sleep=lambda s: None)
    out = src.contacts(stop_before=date(2026, 11, 1))
    assert [c["id"] for c in out] == [1, 2, 3] and src.partial
    # Not newest-first: reads everything
    responses.reset()
    responses.post(LIST, json={"items": [contact(1, "", created=old)], "pagination": {"next": f"{LIST}?cursorId=1"}})
    responses.post(LIST, json={"items": [contact(2, "", created=new)], "pagination": {"next": None}})
    out = src.contacts(stop_before=date(2026, 11, 1))
    assert len(out) == 2 and not src.partial


def test_crm_incremental_upserts_and_keeps_older_contacts(home):
    from datetime import date as d

    from vacho.store.sync import Syncer

    class IncRespondio(FakeRespondio):
        def contacts(self, stop_before=None):
            self.partial = stop_before is not None
            return self.items[:1] if stop_before else self.items

    class Reg(CRMRegistry):
        def respondio(self, s):
            return IncRespondio(self.items)

    with (home / "clients/clinica_demo.env").open("a") as f:
        f.write("RESPONDIO_API_TOKEN=r\n")
    reg = Reg(home, [contact(1, "900100100", lifecycle="Nuevo"), contact(2, "999888777")], SHEET)
    first = Syncer(reg, today=d(2026, 12, 9)).sync("clinica_demo", platforms=["crm"])["platforms"]["crm"]
    assert first["respondio"]["mode"] == "completo"
    reg.items = [contact(1, "900100100", lifecycle="Agendado"), contact(2, "999888777")]
    again = Syncer(reg, today=d(2026, 12, 10)).sync("clinica_demo", platforms=["crm"])["platforms"]["crm"]
    assert again["respondio"]["mode"].startswith("incremental")
    rows = {r["contact_id"]: r for r in reg.store.query("SELECT * FROM crm_contacts")["rows"]}
    assert len(rows) == 2 and rows["1"]["lifecycle"] == "Agendado"
    sunday = Syncer(reg, today=d(2026, 12, 13)).sync("clinica_demo", platforms=["crm"])["platforms"]["crm"]
    assert sunday["respondio"]["mode"] == "completo"


def test_renamed_ad_sets_join_by_id_history():
    from datetime import date

    from vacho.sources.crm import norm_text
    from vacho.store.db import COPY_SUFFIX, name_aliases
    hist = [("10", "Wave14 | Lima - Copia", date(2026, 11, 20)),   # duplicated, then renamed
            ("10", "Wave14 | Lima", date(2026, 12, 6)),
            ("20", "Wave12", date(2026, 12, 6)),
            ("30", "Mismo nombre", date(2026, 12, 1)), ("31", "Mismo nombre", date(2026, 12, 2))]
    alias, current = name_aliases(hist, norm_text)
    assert alias == {"wave14 lima copia": "wave14 lima"}   # the shared name is left alone
    assert current["wave14 lima"] == "Wave14 | Lima" and "wave12" in current
    # a CRM name with Meta's duplicate suffix that never existed in Meta falls back to the bare name
    assert COPY_SUFFIX.sub("", norm_text("Wave12 - Copia 2")) == "wave12"
