import json

import pytest
import responses

from vacho import report_doc
from vacho.cli import run
from vacho.errors import InputError

from .test_store import FakeRegistry, home  # noqa: F401  (fixture)

URL = "https://crowbar.pe/api/publish/report"
KEY = "vch_" + "x" * 43
GOOD = ('<!DOCTYPE html><html><head><link href="https://fonts.googleapis.com/css2?family=Inter" rel="stylesheet">'
        '</head><body><h1>Noviembre</h1><p>5,821 leads · S/12,031.57 · 238 agendados · 2026-11-30</p></body></html>')


def reg_with(home, html=GOOD, name="informes/clinica.html"):
    (home / ".env").write_text(f"VACHO_PUBLISH_KEY={KEY}\n")
    f = home / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(html, encoding="utf-8")
    return FakeRegistry(home), name


def test_check_blocks_personal_data_and_bad_files():
    assert report_doc.check(GOOD)["errors"] == []
    bad = report_doc.check(GOOD.replace("Noviembre", "Llamar al 900 500 500 o +51 987654321"))
    assert len(bad["errors"]) == 1 and "phone" in bad["errors"][0] and "900" not in bad["errors"][0]
    assert report_doc.check(GOOD.replace("Noviembre", "x@clinica.pe"))["errors"]
    assert report_doc.check("<p>hola</p>")["errors"]
    warn = report_doc.check(GOOD.replace("</body>", '<img src="https://example.com/a.png"></body>'))
    assert warn["errors"] == [] and "example.com" in warn["warnings"][0]
    assert report_doc.last_month(__import__("datetime").date(2027, 1, 5)) == "2026-12"


@responses.activate
def test_dry_run_sends_nothing_then_sends_with_confirm(home):
    reg, path = reg_with(home)
    out = report_doc.publish_doc(reg, "cliente_demo", path, "2026-11")
    assert out["dry_run"] and out["ok"] and out["month"] == "2026-11" and out["title"] == "Informe comercial"
    assert len(responses.calls) == 0
    # dry_run=False without confirm still sends nothing
    assert report_doc.publish_doc(reg, "cliente_demo", path, "2026-11", dry_run=False)["dry_run"]
    responses.add(responses.POST, URL, json={"ok": True, "id": "abc-cliente_demo", "replaced": True,
                                             "report": {"at": "2026-12-12T10:00:00Z"}})
    sent = report_doc.publish_doc(reg, "cliente_demo", path, "2026-11", dry_run=False, confirm=True)
    assert sent["sent"] and sent["replaced"]
    call = responses.calls[0].request
    assert call.headers["Authorization"] == f"Bearer {KEY}"
    body = json.loads(call.body)
    assert body == {"slug": "cliente_demo", "month": "2026-11", "title": "Informe comercial", "html": GOOD}


@responses.activate
def test_refuses_personal_data_and_bad_input(home):
    reg, path = reg_with(home, GOOD.replace("Noviembre", "paciente 987 654 321"))
    out = report_doc.publish_doc(reg, "cliente_demo", path, "2026-11", dry_run=False, confirm=True)
    assert out["ok"] is False and out["sent"] is False and len(responses.calls) == 0
    with pytest.raises(InputError):
        report_doc.publish_doc(reg, "cliente_demo", path, "2026-13")
    with pytest.raises(InputError):
        report_doc.publish_doc(reg, "cliente_demo", "informes/no-existe.html", "2026-11")


@responses.activate
def test_cli_checks_by_default(home, capsys, monkeypatch):
    reg, path = reg_with(home)
    monkeypatch.chdir(home)
    code = run(["informe", "--client", "cliente_demo", "--file", str(home / path), "--month", "2026-11"])
    assert code == 0 and len(responses.calls) == 0
    assert '"dry_run": true' in capsys.readouterr().out
