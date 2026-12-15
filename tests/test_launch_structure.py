"""0.54: lanzar-mes builds the month's Meta structure from the approved proposal. Fake Meta, no network."""
import json
from datetime import date

import pytest

from vacho import launch as la
from vacho import launch_structure as ls
from vacho import month
from vacho.config import ClientConfigs
from vacho.errors import GuardrailError
from vacho.lab import LabClient, Rejected
from vacho.registry import Registry

TODAY = date(2026, 12, 16)  # 16 days left in December
SRC = {"id": "500", "name": "AON | Noviembre | WhatsApp", "account_id": "868", "campaign_id": "50",
       "optimization_goal": "CONVERSATIONS", "destination_type": "WHATSAPP",
       "promoted_object": {"page_id": "111", "whatsapp_phone_number": "51900500500"},
       "targeting": {"geo_locations": {"cities": [{"key": "1"}]}, "age_min": 25, "targeting_automation": {"x": 1}}}


class FakeMeta:
    account = "act_868"
    create_adset = LabClient.create_adset

    def __init__(self, objective="OUTCOME_ENGAGEMENT", refuse=None, validator=True):
        self.posts, self.objective, self.refuse, self.validator = [], objective, refuse or {}, validator
        outer = self

        class R:
            def get_all(self, path, params):
                if path.endswith("/campaigns"):
                    return [{"id": "77", "objective": "OUTCOME_LEADS"}] if outer.validator else []
                return [{"id": "500", "name": SRC["name"], "account_id": "868", "created_time": "2026-11-05"}]
        self.read = R()

    def get(self, path, params=None):
        f = (params or {}).get("fields", "")
        if path == "act_868":
            return {"currency": "PEN"}
        if f.startswith("id,name,account_id,campaign_id,optimization_goal"):
            return dict(SRC)
        if f.startswith("id,name,account_id"):
            return {"id": path, "name": SRC["name"], "account_id": "868"}
        if f.startswith("id,name,objective"):
            return {"id": "50", "objective": self.objective, "special_ad_categories": []}
        if f.startswith("name,status"):
            return {"effective_status": "PAUSED", "optimization_goal": "CONVERSATIONS", "destination_type": "WHATSAPP"}
        return {}

    def _post(self, path, data):
        self.posts.append((path, data))
        kind = "campaign" if path.endswith("/campaigns") else "adset"
        if kind in self.refuse:
            code, sub, msg = self.refuse[kind]
            raise Rejected(code, sub, msg)
        if "execution_options" in data:
            return {"success": True}
        return {"id": "61" if kind == "campaign" else "62"}


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("VACHO_ENABLE_WRITES", raising=False)
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("VACHO_ENABLE_WRITES=true\n")
    (tmp_path / "clients/cd.env").write_text(
        "META_AD_ACCOUNT_ID=act_868\nMETA_ACCESS_TOKEN=r\nMETA_WRITE_ACCESS_TOKEN=w\nMETA_PAGE_ID=111\n"
        "META_LAUNCH_ENABLED=true\n")
    return tmp_path


def reg(home):
    return Registry(ClientConfigs(home))


def propose(home, *combos, client="cd"):
    lines = [{"platform": "meta", "combo": c, "budget": 1600} for c in combos]
    month.save_proposal(reg(home), client, lines + [{"platform": "google_ads", "combo": "search.manual_cpc",
                                                     "budget": 500}], "2026-12")


def test_without_proposal_asks_to_build_the_month_first(home):
    out = ls.build(reg(home), "cd", "2026-12", meta=FakeMeta(), today=TODAY)
    assert "arma el mes" in out["ask"] and "plan" not in out


def test_several_meta_lines_ask_which_one(home):
    propose(home, "leads.whatsapp.conversations", "awareness.none.reach")
    out = ls.build(reg(home), "cd", "2026-12", meta=FakeMeta(), today=TODAY)
    assert [x["combo"] for x in out["lines"]] == ["leads.whatsapp.conversations", "awareness.none.reach"]


def test_same_combo_as_last_month_means_copy_as_always(home):
    propose(home, "engagement.whatsapp.conversations")
    m = FakeMeta()
    out = ls.build(reg(home), "cd", "2026-12", meta=m, today=TODAY)
    assert out["match"] is True and "copia" in out["next"] and not m.posts


def test_new_combo_is_validated_by_meta_and_nothing_is_created(home):
    propose(home, "leads.whatsapp.conversations")
    m = FakeMeta()
    out = ls.build(reg(home), "cd", "2026-12", meta=m, today=TODAY)
    assert out["match"] is False and out["dry_run"]
    a = out["plan"]["adset"]
    assert a["daily_budget"] == 100.0 and a["days"] == 16 and a["promoted_object"]["whatsapp_phone_number"] == "51900500500"
    assert a["targeting"].startswith("copiada")
    assert out["meta_check"] == {"campaign": {"ok": True}, "adset": {"ok": True}}
    assert all(d.get("execution_options") == ["validate_only"] for _, d in m.posts)
    adset = next(d for p, d in m.posts if p.endswith("/adsets"))
    assert adset["campaign_id"] == "77" and adset["status"] == "PAUSED" and adset["daily_budget"] == 10000
    assert adset["targeting"] == SRC["targeting"]  # same audience, never invented
    assert not la.state_path(home, "cd", "2026-12").exists()


def test_meta_setup_refusal_comes_with_its_fix(home):
    propose(home, "leads.whatsapp.conversations")
    m = FakeMeta(refuse={"adset": (100, 1487246, "Este número de WhatsApp no está vinculado")})
    out = ls.build(reg(home), "cd", "2026-12", meta=m, today=TODAY)
    assert out["meta_check"]["adset"]["ok"] is False and out["meta_check"]["adset"]["fix"]
    assert "no aceptó adset" in out["next"]


def test_no_validator_campaign_falls_back_to_the_lab_word(home):
    propose(home, "leads.whatsapp.conversations")
    out = ls.build(reg(home), "cd", "2026-12", meta=FakeMeta(validator=False), today=TODAY)
    assert out["meta_check"]["adset"]["ok"] is None and "laboratorio" in out["meta_check"]["adset"]["note"]


def test_execute_creates_paused_and_hands_the_adset_to_lanzar_mes(home):
    propose(home, "leads.whatsapp.conversations")
    with pytest.raises(GuardrailError):
        ls.build(reg(home), "cd", "2026-12", execute=True, meta=FakeMeta(), today=TODAY)
    m = FakeMeta()
    out = ls.build(reg(home), "cd", "2026-12", execute=True, confirm=True, reason="Diciembre", meta=m, today=TODAY)
    assert out["created"]["campaign"] == "61" and out["created"]["adset"] == "62"
    assert all(d["status"] == "PAUSED" and "execution_options" not in d for _, d in m.posts)
    st = json.loads(la.state_path(home, "cd", "2026-12").read_text())
    assert st["adset"] == "62" and st["structure"]["destination"] == "WHATSAPP"
    log = (home / "changelog/vacho_changes.csv").read_text()
    assert "launch_create_campaign" in log and "launch_create_adset" in log
    again = ls.build(reg(home), "cd", "2026-12", execute=True, confirm=True, reason="x", meta=FakeMeta(), today=TODAY)
    assert again["already"]["adset"] == "62"
    assert ls.ad_destination(st, "62") == (True, "WHATSAPP")


def test_missing_whatsapp_number_without_source_is_asked(home, monkeypatch):
    propose(home, "leads.whatsapp.conversations")
    monkeypatch.setattr(la, "_find_adsets", lambda meta, s, m: (None, None))
    out = ls.build(reg(home), "cd", "2026-12", meta=FakeMeta(), today=TODAY)
    assert any("WhatsApp" in x for x in out["missing"]) and any("país" in x for x in out["missing"])
    out = ls.build(reg(home), "cd", "2026-12", meta=FakeMeta(), today=TODAY, whatsapp_number="+51900500500",
                   country="pe")
    assert out["plan"]["adset"]["targeting"].startswith("país PE")


def test_lab_profile_names_with_prefix_and_registers_for_archive(home):
    (home / "clients/lab_meta.env").write_text(
        "META_AD_ACCOUNT_ID=act_868\nMETA_ACCESS_TOKEN=r\nMETA_WRITE_ACCESS_TOKEN=w\nMETA_PAGE_ID=111\n"
        "META_LAUNCH_ENABLED=true\nMETA_LAB_ENABLED=true\nMETA_LAB_WHATSAPP=51900500500\n")
    propose(home, "leads.whatsapp.conversations", client="lab_meta")
    out = ls.build(reg(home), "lab_meta", "2026-12", execute=True, confirm=True, reason="Prueba C",
                   meta=FakeMeta(), today=TODAY)
    assert out["plan"]["campaign"]["name"].startswith("VACHO LAB")
    from vacho import lab
    created = lab.load(reg(home).configs, "lab_meta")["created"]
    assert {x["type"] for x in created} == {"campaign", "adset"} and all(x["from"] == "lanzar-mes" for x in created)


def test_button_by_destination(home):
    s = reg(home).settings("cd")
    assert ls.creative_button(s, "WHATSAPP")[:2] == ("WHATSAPP_MESSAGE", None)
    assert ls.creative_button(s, "WEBSITE")[2]  # no META_LAUNCH_LINK
    assert ls.creative_button(s, "MESSENGER")[2]
    (home / "clients/cd.env").write_text((home / "clients/cd.env").read_text() + "META_LAUNCH_LINK=https://x.pe\n")
    assert ls.creative_button(reg(home).settings("cd"), "WEBSITE") == ("LEARN_MORE", "https://x.pe", None)
    p = la.build_creative("111", None, "A", ["hola"], {"kind": "image", "hash": "h"}, "LEARN_MORE",
                          link="https://x.pe")
    assert p["object_story_spec"]["link_data"]["link"] == "https://x.pe"
    assert p["object_story_spec"]["link_data"]["call_to_action"] == {"type": "LEARN_MORE", "value": {"link": "https://x.pe"}}


def test_line_state_and_tracker_line_column(home):
    assert la.state_path(home, "cd", "2026-12", 2).name == "2026-12-linea2.json"
    assert la.state_path(home, "cd", "2026-12", 1).name == "2026-12.json"
    hdr = ["Campaña", "Nombre de Asset", "Textos principales", "Línea"]
    cols, rows = la.month_rows([hdr, ["AON Diciembre", "A", "1. x", "2"], ["AON Diciembre", "B", "1. y", ""]],
                               "2026-12")
    assert "line" in cols and [r["line"] for r in rows] == ["2", ""]
