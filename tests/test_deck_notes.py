import json

import pytest
import responses

from vacho import deck_notes
from vacho.cli import run
from vacho.errors import ConfigError, InputError

from .test_store import FakeRegistry, home  # noqa: F401  (fixture)

URL = "https://crowbar.pe/api/publish/deck"
KEY = "vch_" + "x" * 43
NOTES = {"numbers": "  Más leads con  la misma inversión. ", "crm": "El cuello está en agendar.", "next": ""}


def reg_with(home):
    (home / ".env").write_text(f"VACHO_PUBLISH_KEY={KEY}\n")
    return FakeRegistry(home)


def test_check_cleans_and_blocks():
    out = deck_notes.check(NOTES)
    assert out["errors"] == [] and out["notes"] == {"numbers": "Más leads con la misma inversión.",
                                                    "crm": "El cuello está en agendar."}
    assert "Unknown" in deck_notes.check({"portada": "x"})["errors"][0]
    assert deck_notes.check({"top": 3})["errors"]
    assert deck_notes.check({"ads": "El video de rodilla rindió mejor."})["errors"] == []
    assert "320" in deck_notes.check({"top": "x" * 321})["errors"][0]
    bad = deck_notes.check({"crm": "Llamar al 987 654 321"})["errors"][0]
    assert "phone" in bad and "987" not in bad
    assert deck_notes.check({"crm": "escribir a x@clinica.pe"})["errors"]


@responses.activate
def test_dry_run_then_send(home):
    reg = reg_with(home)
    out = deck_notes.publish_deck_notes(reg, "cliente_demo", "2026-11", NOTES)
    assert out["dry_run"] and out["ok"] and [s["key"] for s in out["slides"]] == ["numbers", "crm"]
    assert deck_notes.publish_deck_notes(reg, "cliente_demo", "2026-11", NOTES, dry_run=False)["dry_run"]
    assert len(responses.calls) == 0
    responses.add(responses.POST, URL, json={"ok": True, "id": "abc-cliente_demo", "month": "2026-11",
                                             "replaced": False, "slides": ["numbers", "crm"]})
    sent = deck_notes.publish_deck_notes(reg, "cliente_demo", "2026-11", NOTES, dry_run=False, confirm=True)
    assert sent["sent"] and not sent["replaced"]
    req = responses.calls[0].request
    assert req.headers["Authorization"] == f"Bearer {KEY}"
    assert json.loads(req.body) == {"slug": "cliente_demo", "month": "2026-11",
                                    "notes": {"numbers": "Más leads con la misma inversión.",
                                              "crm": "El cuello está en agendar."}}


@responses.activate
def test_refuses_and_errors(home):
    reg = reg_with(home)
    out = deck_notes.publish_deck_notes(reg, "cliente_demo", "2026-11", {"crm": "x@y.pe"}, dry_run=False, confirm=True)
    assert out["ok"] is False and out["sent"] is False and len(responses.calls) == 0
    with pytest.raises(InputError):
        deck_notes.publish_deck_notes(reg, "cliente_demo", "2026-13", NOTES)
    with pytest.raises(InputError):
        deck_notes.publish_deck_notes(reg, "cliente_demo", "2026-11", None, "no.json")
    assert deck_notes.publish_deck_notes(reg, "cliente_demo", "2026-11", {})["deletes_month"]
    responses.add(responses.POST, URL, status=404, json={"error": "not_found"})
    with pytest.raises(ConfigError):
        deck_notes.publish_deck_notes(reg, "cliente_demo", "2026-11", NOTES, dry_run=False, confirm=True)


@responses.activate
def test_cli_checks_by_default(home, capsys, monkeypatch):
    reg_with(home)
    (home / "n.json").write_text(json.dumps(NOTES), encoding="utf-8")
    monkeypatch.chdir(home)
    code = run(["presentacion", "--client", "cliente_demo", "--month", "2026-11", "--file", str(home / "n.json")])
    assert code == 0 and len(responses.calls) == 0
    assert '"dry_run": true' in capsys.readouterr().out


def test_real_cost_slide_has_its_own_key():
    assert deck_notes.check({"real": "El conjunto Amplio trae cada resultado final 30% más barato."})["errors"] == []
