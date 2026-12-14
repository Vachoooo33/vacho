import json
from datetime import date, timedelta

import pytest

from vacho import parte as pt
from vacho.config import ClientConfigs
from vacho.registry import Registry

TODAY = date(2026, 12, 15)  # Tuesday
Y = TODAY - timedelta(days=1)
DAYS = (Y.day, 31)


def rows(days=38, camps=(("A", 20.0, 2.0),), override=None):
    """(date, campaign, spend, results) for every day and campaign; override {(i, name): (spend, results)}."""
    out = []
    for i in range(days):
        d = Y - timedelta(days=i)
        for name, sp, r in camps:
            sp_, r_ = (override or {}).get((i, name), (sp, r))
            out.append((d, name, sp_, r_))
    return out


def test_ceilings_parse_one_number_or_per_platform():
    assert pt.cpl_ceilings("12") == {"*": 12.0}
    assert pt.cpl_ceilings("meta=2,5, google-ads=20") == {"meta": 2.0, "*": 5.0, "google_ads": 20.0}
    assert pt.cpl_ceilings("meta=2.5,google_ads=20") == {"meta": 2.5, "google_ads": 20.0}
    assert pt.cpl_ceilings("x,meta=0,") == {}


def test_quiet_account_has_no_alerts_and_uses_the_30_day_average():
    b = pt.platform_block(rows(), "meta", Y, None, None, DAYS)
    assert b["alerts"] == [] and b["ref_kind"] == "promedio" and b["ref"] == pytest.approx(10)
    assert b["cpr"] == pytest.approx(10)


def test_cost_per_result_spike_against_the_average():
    b = pt.platform_block(rows(override={(0, "A"): (32.0, 2.0)}), "meta", Y, None, None, DAYS)  # 16 vs 10
    assert b["alerts"] and b["alerts"][0][0] == "cpr_alto"
    b = pt.platform_block(rows(override={(0, "A"): (28.0, 2.0)}), "meta", Y, None, None, DAYS)  # 14: under 1.5×
    assert b["alerts"] == []


def test_editable_ceiling_wins_over_the_average():
    b = pt.platform_block(rows(override={(0, "A"): (24.0, 2.0)}), "meta", Y, 11.0, None, DAYS)  # 12 > tope 11
    assert b["ref_kind"] == "tope" and b["alerts"][0][0] == "cpr_alto"


def test_spend_without_results():
    b = pt.platform_block(rows(override={(0, "A"): (25.0, 0.0)}), "meta", Y, None, None, DAYS)
    assert b["alerts"][0][0] == "sin_resultados" and b["cpr"] is None


def test_pacing_against_the_plan():
    r = rows(days=Y.day)  # 20/day since the 1st: 14 days = 280
    b = pt.platform_block(r, "google_ads", Y, None, 620.0, DAYS)  # expected 620*14/31 = 280
    assert b["pace"]["state"] == "en_linea" and b["pace"]["projection"] == pytest.approx(620)
    assert pt.platform_block(r, "google_ads", Y, None, 400.0, DAYS)["pace"]["state"] == "arriba"
    assert pt.platform_block(r, "google_ads", Y, None, 1000.0, DAYS)["pace"]["state"] == "abajo"


def test_opportunities_and_reviews_within_one_platform():
    camps = (("Barata", 30.0, 6.0), ("Normal", 40.0, 4.0), ("Cara", 30.0, 1.0))  # 5, 10, 30; avg 100/11
    b = pt.platform_block(rows(camps=camps), "meta", Y, None, None, DAYS)
    assert [o["campaign"] for o in b["opportunities"]] == ["Barata"]
    assert [r["campaign"] for r in b["reviews"]] == ["Cara"]
    text = pt.lines({"currency": "PEN", "alerts": [], "stale": False, "last_day": Y.isoformat(),
                     "platforms": [b]})
    assert any("Barata" in x and "más barato" in x and "S/ 5.00" in x for x in text["oportunidades"])
    assert any("Cara" in x and "por revisar" in x for x in text["oportunidades"])


def test_one_campaign_is_never_compared_with_itself():
    b = pt.platform_block(rows(camps=(("Sola", 10.0, 5.0),)), "meta", Y, None, None, DAYS)
    assert b["opportunities"] == [] and b["reviews"] == []


def test_weekends_only_when_asked():
    cfg = pt.mail_config({"PARTE": "correo"})
    assert pt.due(cfg, TODAY)[0]
    sat = date(2026, 12, 19)
    assert not pt.due(cfg, sat)[0]
    assert pt.due(pt.mail_config({"PARTE": "correo", "PARTE_FINDE": "true"}), sat)[0]
    assert not pt.due(pt.mail_config({}), TODAY)[0]


def test_mail_config_never_carries_the_password():
    cfg = pt.mail_config({"PARTE": "correo", "PARTE_SMTP_PASSWORD": "secreto", "PARTE_PARA": "a@x.com, b"})
    assert cfg["password_set"] and "secreto" not in json.dumps(cfg) and cfg["to"] == ["a@x.com"]


def test_render_orders_alerts_then_opportunities_then_numbers():
    p = {"client": "c", "name": "Cliente", "currency": "PEN", "alerts": ["GA4: se cayó el evento"], "stale": False,
         "last_day": Y.isoformat(),
         "platforms": [pt.platform_block(rows(), "meta", Y, None, 620.0, DAYS)]}
    m = pt.render([p], TODAY)
    assert m["subject"] == "Vacho · parte del mar 15 dic · 1 cosa para mirar"
    t = m["text"]
    assert t.index("OJO HOY") < t.index("OPORTUNIDADES") < t.index("LO TÉCNICO")
    assert "ritmo del mes" in t and "<li" in m["html"] and "<script" not in m["html"]
    assert "paciente" not in t.lower() and "cita" not in t.lower()


@pytest.fixture
def reg(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / "clients/cd.env").write_text("VACHO_CLIENT_NAME=Cliente Demo\nPARTE_CPL_MAX=meta=11\n"
                                            "PARTE_SMTP_PASSWORD=no-debe-leerse\n")
    (tmp_path / ".env").write_text("PARTE=correo\nPARTE_PARA=yo@x.com\nPARTE_SMTP_USER=yo@x.com\n")
    return Registry(ClientConfigs(tmp_path))


def _fill(reg, days=38, yesterday=(24.0, 2.0)):
    with reg.store.connect() as con:
        for i in range(days):
            sp, r = yesterday if i == 0 else (20.0, 2.0)
            con.execute("INSERT INTO fact_daily (client, platform, account_id, level, entity_kind, date, entity_id, "
                        "campaign_id, campaign_name, currency, spend, clicks, results, synced_at) VALUES ('cd', "
                        "'meta', '1', 'campaign', 'campaign', ?, '7', '7', 'Mensajes', 'PEN', ?, 30, ?, now())",
                        [Y - timedelta(days=i), sp, r])


def test_run_from_the_store_previews_without_sending(reg, monkeypatch):
    _fill(reg)
    sent = []
    monkeypatch.setattr(pt, "send_mail", lambda base, msg: sent.append(msg) or {"sent_to": 1})
    out = pt.run(reg, ["cd"], today=TODAY)
    assert out["parte"] == "vista previa" and not sent
    assert "Cliente Demo" in out["text"] and "tope S/ 11.00" in out["text"] and "S/ 12.00 c/u" in out["text"]
    assert (reg.configs.root / "reports/parte/2026-12-15.md").exists()


def test_send_once_per_day_and_password_only_from_root(reg, monkeypatch):
    _fill(reg)
    sent = []
    monkeypatch.setattr(pt, "send_mail", lambda base, msg: sent.append(base) or {"sent_to": 1})
    assert pt.run(reg, ["cd"], send=True, today=TODAY, scheduled=True)["parte"] == "enviado"
    assert pt.run(reg, ["cd"], send=True, today=TODAY, scheduled=True)["parte"] == "ya se envió hoy"
    assert pt.run(reg, ["cd"], send=True, force=True, today=TODAY)["parte"] == "enviado"
    assert len(sent) == 2 and not sent[0].get("PARTE_SMTP_PASSWORD")  # the client file's password is ignored
    assert "PARTE_SMTP_PASSWORD" not in str(reg.settings("cd").__dict__.get("parte_cpl_max"))


def test_scheduled_run_skips_the_weekend(reg):
    _fill(reg)
    out = pt.run(reg, ["cd"], send=True, today=date(2026, 12, 20), scheduled=True)
    assert out["parte"] == "no se envía" and "fin de semana" in out["why"]


def test_stale_store_says_so(reg):
    _fill(reg)
    out = pt.run(reg, ["cd"], today=TODAY + timedelta(days=2))
    assert "el sync de hoy no trajo ayer" in out["text"]


def test_missing_mail_settings_name_what_is_missing(reg):
    from vacho.errors import ConfigError
    with pytest.raises(ConfigError) as e:
        pt.send_mail({"PARTE_PARA": "a@x.com"}, {"subject": "s", "text": "t", "html": "h"})
    assert "PARTE_SMTP_USER" in str(e.value) and "PARTE_SMTP_PASSWORD" in str(e.value)


def test_big_ratios_read_as_times_not_percent():
    assert pt._dearer(1.5) == "50% más caro" and pt._dearer(4.71) == "4,7 veces"
    b = pt.platform_block(rows(override={(0, "A"): (60.0, 2.0)}), "meta", Y, None, None, DAYS)  # 30 vs 10
    ojo = pt.lines({"currency": "PEN", "alerts": [], "stale": False, "last_day": Y.isoformat(), "platforms": [b]})["ojo"]
    assert ojo == ["Meta: ayer cada resultado costó S/ 30.00, 3,0 veces el promedio de 30 días (S/ 10.00)."]


def test_pacing_far_from_plan_goes_to_ojo_with_the_daily_fix():
    r = rows(days=Y.day, camps=(("A", 20.25, 2.0),))  # 14 days × 20.25 = 283.50; 17 days left (Dec has 31)
    ojo = lambda plan: pt.lines({"currency": "PEN", "alerts": [], "stale": False, "last_day": Y.isoformat(),  # noqa: E731
                                 "platforms": [pt.platform_block(r, "google_ads", Y, None, plan, DAYS)]})["ojo"]
    assert ojo(1500.0) == ["Google Ads va por debajo del plan: a este ritmo cierra en S/ 627.75 de S/ 1,500.00. "
                           "Para llegar, necesita S/ 71.56/día los 17 días que quedan (hoy promedia S/ 20.25/día)."]
    assert ojo(500.0)[0].startswith("Google Ads va por encima del plan") and "baja a S/ 12.74/día" in ojo(500.0)[0]
    assert ojo(620.0) == []  # 627.75 vs 620: inside 10%
    assert ojo(200.0) == ["Google Ads ya gastó S/ 283.50, todo el plan del mes (S/ 200.00), y quedan 17 días."]
    p = {"client": "c", "name": "C", "currency": "PEN", "alerts": [], "stale": False, "last_day": Y.isoformat(),
         "platforms": [pt.platform_block(r, "google_ads", Y, None, 1500.0, DAYS)]}
    assert "1 cosa para mirar" in pt.render([p], TODAY)["subject"]


# ---- 0.49: why it spiked, and setup by conversation -------------------------------------------
def rows6(days=38, base=(20.0, 2.0, 1000.0, 40.0), y=None):
    return [(Y - timedelta(days=i), "A", *((y if (i == 0 and y) else base))) for i in range(days)]


def test_spike_names_the_factor_that_moved():
    # CTR halves (20 clicks instead of 40), same CPM and click → result: cost per result doubles
    b = pt.platform_block(rows6(y=(20.0, 1.0, 1000.0, 20.0)), "meta", Y, None, None, DAYS)
    assert b["why"]["factor"] == "ctr"
    line = pt.lines({"currency": "PEN", "alerts": [], "stale": False, "last_day": Y.isoformat(), "platforms": [b]})["ojo"][0]
    assert line.endswith("Lo que más pesó: menos gente hizo clic (CTR −50%).")
    b = pt.platform_block(rows6(y=(40.0, 2.0, 1000.0, 40.0)), "meta", Y, None, None, DAYS)  # same audience, 2× CPM
    assert b["why"]["factor"] == "cpm" and "costó 100% más (CPM)" in pt.why_line(b["why"])
    b = pt.platform_block(rows6(y=(20.0, 1.0, 1000.0, 40.0)), "meta", Y, None, None, DAYS)  # clicks stop converting
    assert b["why"]["factor"] == "cvr"


def test_no_results_with_clicks_points_at_the_form():
    b = pt.platform_block(rows6(y=(45.0, 0.0, 2000.0, 60.0)), "meta", Y, None, None, DAYS)
    line = pt.lines({"currency": "PEN", "alerts": [], "stale": False, "last_day": Y.isoformat(), "platforms": [b]})["ojo"][0]
    assert "Tuvo 60 clics y ningún resultado" in line


def test_old_four_column_rows_still_work():
    assert pt.platform_block(rows(), "meta", Y, None, None, DAYS)["alerts"] == []


def test_configure_is_a_dry_run_until_confirmed_and_never_takes_a_password(reg):
    out = pt.configure(reg, to=["yo@x.com", "otro@x.com"], sender="envia@x.com", weekends=True, on=True,
                       ceilings={"cd": "meta=2.5"})
    assert out["dry_run"] and out["changes"][".env"]["PARTE_FINDE"] == "true" and not out["errors"]
    env = (reg.configs.root / ".env").read_text()
    assert "PARTE_FINDE" not in env
    out = pt.configure(reg, to=["yo@x.com"], weekends=False, ceilings={"cd": ""}, confirm=True)
    assert out["saved"] == [".env", "clients/cd.env"]
    assert "PARTE_FINDE=false" in (reg.configs.root / ".env").read_text()
    assert "PARTE_CPL_MAX=\n" in (reg.configs.root / "clients/cd.env").read_text()
    bad = pt.configure(reg, to=["no-es-correo"], ceilings={"cd": "caro", "zz": "1"}, confirm=True)
    assert len(bad["errors"]) == 3 and "saved" not in bad


def test_status_and_password_from_the_terminal(reg):
    st = pt.status(reg)
    assert not st["password_set"] and st["missing"] == ["PARTE_SMTP_PASSWORD"] and not st["ready"]
    assert st["ceilings"] == {"cd": "meta=11"}
    pt.save_password(reg, "abcd efgh ijkl mnop")
    assert "PARTE_SMTP_PASSWORD=abcdefghijklmnop" in (reg.configs.root / ".env").read_text()
    st = pt.status(reg)
    assert st["ready"] and "abcdefghijklmnop" not in json.dumps(st)
    with pytest.raises(Exception):
        pt.save_password(reg, "corta")


def test_parte_tools_dry_run_first(reg):
    import asyncio

    from fastmcp import Client

    from vacho.server import build_server

    async def go():
        async with Client(build_server(reg)) as c:
            names = {t.name for t in await c.list_tools()}
            st = (await c.call_tool("parte_status", {})).data
            dry = (await c.call_tool("parte_setup", {"weekends": True})).data
            send = (await c.call_tool("parte_send", {})).data
            return names, st, dry, send
    names, st, dry, send = asyncio.run(go())
    assert {"parte_status", "parte_setup", "parte_preview", "parte_send"} <= names
    assert st["missing"] == ["PARTE_SMTP_PASSWORD"] and dry["dry_run"]
    assert "PARTE_FINDE" not in (reg.configs.root / ".env").read_text()
    assert send.get("dry_run") or "confirm" in str(send)
