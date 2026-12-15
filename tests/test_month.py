"""0.53: the month's plan saved on this PC and the approved proposal (no ad account is touched)."""

import json

import pytest

from vacho import match, month, publish
from vacho.config import ClientConfigs
from vacho.errors import InputError
from vacho.registry import Registry

META = "META_ACCESS_TOKEN=r\nMETA_AD_ACCOUNT_ID=123\n"


@pytest.fixture
def reg(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("")
    (tmp_path / "clients/tienda.env").write_text(META)
    return Registry(ClientConfigs(tmp_path))


def test_save_plan_merges_months_and_keeps_a_backup(reg, tmp_path):
    out = month.save_plan(reg, "tienda", {"meta": 1500, "google_ads": 1000}, "2026-12", currency="pen")
    assert out["saved"]["total"] == 2500 and out["currency"] == "PEN"
    month.save_plan(reg, "tienda", {"meta": 800}, "2027-01")
    data = json.loads((tmp_path / "plans/tienda.mes.json").read_text())
    assert list(data["months"]) == ["2026-12", "2027-01"] and data["currency"] == "PEN"
    assert (tmp_path / "plans/tienda.mes.json.bak").exists()
    assert not (tmp_path / "plans/tienda.json").exists()  # Free Roam's file is not touched
    assert month.local_plan(tmp_path, "tienda", "2026-12")["source"] == "plan local"


@pytest.mark.parametrize("plats", [{"meta": -1}, {"Meta Ads": 10}, {}, {"meta": "mil"}])
def test_save_plan_refuses_bad_amounts(reg, plats):
    with pytest.raises(InputError):
        month.save_plan(reg, "tienda", plats, "2026-12")


def test_portal_wins_and_local_plan_fills_the_gap(reg, monkeypatch):
    month.save_plan(reg, "tienda", {"meta": 900}, "2026-12")
    plan, note = month.month_plan(reg, "tienda", "2026-12")  # no publishing key: local plan, no portal noise
    assert plan["platforms"] == {"meta": 900} and note is None
    from vacho import portal_plan
    monkeypatch.setattr(publish, "publish_configured", lambda r: True)
    monkeypatch.setattr(portal_plan, "current", lambda r, c, m: (
        {"total": 2000, "platforms": {"meta": 2000}, "source": "portal"}, None) if m == "2026-12" else (None, None))
    assert month.month_plan(reg, "tienda", "2026-12")[0]["source"] == "portal"
    plan, note = month.month_plan(reg, "tienda", "2027-02")
    assert plan is None and "save_month_plan" in note


def test_proposal_takes_only_known_combos_and_no_credentials(reg, tmp_path):
    good = [{"platform": "meta", "combo": "awareness.none.reach", "budget": 500},
            {"platform": "google_ads", "combo": "search.maximize_conversions", "budget": 300, "note": "marca"}]
    out = month.save_proposal(reg, "tienda", good, "2026-12", goal="Más ventas")
    assert out["saved"]["status"] == "aprobada" and len(out["saved"]["lines"]) == 2
    assert month.proposal(tmp_path, "tienda", "2026-12")["goal"] == "Más ventas"
    for bad in ([{"platform": "tiktok", "combo": "x"}], [{"platform": "meta", "combo": "search.manual_cpc"}],
                [{"platform": "meta", "combo": "awareness.none.reach", "note": "token EAA" + "B" * 30}], []):
        with pytest.raises(InputError):
            month.save_proposal(reg, "tienda", bad, "2026-12")


def test_proposal_warns_when_lines_do_not_add_up_to_the_plan(reg):
    month.save_plan(reg, "tienda", {"meta": 1000}, "2026-12")
    out = month.save_proposal(reg, "tienda", [{"platform": "meta", "combo": "awareness.none.reach", "budget": 700}],
                              "2026-12")
    assert out["warnings"] == ["meta: las líneas suman 700.00 y el plan del mes dice 1000.00."]


def test_match_uses_the_local_plan_and_shows_the_saved_proposal(reg):
    month.save_plan(reg, "tienda", {"meta": 1000}, "2026-12", currency="PEN")
    month.save_proposal(reg, "tienda", [{"platform": "meta", "combo": "awareness.none.reach", "budget": 1000}],
                        "2026-12")
    out = match.match(reg, "tienda", "que nos conozcan", "2026-12")
    assert out["plan"] == {"total": 1000, "currency": "PEN", "source": "plan local"}
    assert out["platforms"]["meta"]["budget"] == 1000 and out["saved_proposal"]["lines"]


def test_tools_are_registered_without_writes(reg):
    import asyncio

    from fastmcp import Client
    from vacho.server import build_server

    async def names():
        async with Client(build_server(reg)) as c:
            return {t.name for t in await c.list_tools()}
    assert {"save_month_plan", "save_month_proposal"} <= asyncio.run(names())
