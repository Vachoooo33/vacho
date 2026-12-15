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
       "targeting": {"geo_locations": {"cities": [{"key": "1"}]}, "age_min": 25,
                     "targeting_automation": {"x": 1, "advantage_audience": 1}}}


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


# ---------------------------------------------------------------- audience from words (0.54)

class SearchMeta(FakeMeta):
    def get(self, path, params=None):
        if path == "search":
            q = params["q"]
            if params["type"] == "adgeolocation":
                return {"data": {"Lima": [{"key": "2678090", "name": "Lima", "type": "city", "country_code": "PE",
                                           "region": "Lima Region"},
                                          {"key": "3010", "name": "Lima", "type": "region", "country_code": "PE"}],
                                 "Arequipa": [{"key": "2672345", "name": "Arequipa", "type": "city",
                                               "country_code": "PE", "region": "Arequipa"}]}.get(q, [])}
            return {"data": [{"id": "6003", "name": "Yoga", "audience_size_lower_bound": 1000,
                              "audience_size_upper_bound": 2000}, {"id": "6004", "name": "Yoga (fitness)"}]
                    if q == "yoga" else []}
        if path.endswith("/reachestimate"):
            return {"data": {"users_lower_bound": 300000, "users_upper_bound": 350000}}
        return super().get(path, params)


def test_audience_from_words_narrows_country_and_shows_alternatives():
    from vacho import audience
    out = audience.build(SearchMeta(), {"countries": ["PE"], "places": ["Lima", "Arequipa", "Atlantis"],
                                        "age_min": 25, "age_max": 45, "gender": "mujeres",
                                        "interests": ["yoga", "zzz"], "radius_km": 10})
    t = out["targeting"]
    assert t["geo_locations"] == {"cities": [{"key": "2678090", "radius": 10.0, "distance_unit": "kilometer"},
                                             {"key": "2672345", "radius": 10.0, "distance_unit": "kilometer"}]}
    assert t["genders"] == [2] and t["age_min"] == 25 and t["flexible_spec"] == [{"interests": [
        {"id": "6003", "name": "Yoga"}]}]
    assert out["not_found"] == ["Atlantis", "zzz"] and out["alternatives"]["yoga"] == ["Yoga (fitness)"]
    assert audience.estimate(SearchMeta(), "act_868", t) == {"low": 300000, "high": 350000}
    for bad in ({"places": []}, {"countries": ["PE"], "age_min": 17}, {"countries": ["Peru"]},
                {"countries": ["PE"], "gender": "otros"}):
        with pytest.raises(Exception):
            audience.build(SearchMeta(), bad)


def test_client_from_zero_uses_the_audience_in_words(home, monkeypatch):
    propose(home, "leads.whatsapp.conversations")
    monkeypatch.setattr(la, "_find_adsets", lambda meta, s, m: (None, None))
    out = ls.build(reg(home), "cd", "2026-12", meta=SearchMeta(), today=TODAY, whatsapp_number="+51900500500")
    assert out["client_kind"] == "de cero" and any("A quién" in x for x in out["missing"])
    m = SearchMeta()
    out = ls.build(reg(home), "cd", "2026-12", meta=m, today=TODAY, whatsapp_number="+51900500500",
                   audience={"places": ["Lima"], "age_min": 25, "interests": ["yoga"]})
    assert out["plan"]["adset"]["targeting"].startswith("la que pediste: Lima, 25–65+")
    assert out["audience"]["size"] == {"low": 300000, "high": 350000}
    adset = next(d for p, d in m.posts if p.endswith("/adsets"))
    assert adset["targeting"]["geo_locations"] == {"cities": [{"key": "2678090"}]}


def test_client_with_history_can_change_the_audience_on_purpose(home):
    propose(home, "engagement.whatsapp.conversations")  # same combo as last month
    out = ls.build(reg(home), "cd", "2026-12", meta=SearchMeta(), today=TODAY,
                   audience={"countries": ["PE"], "gender": "hombres"})
    assert out["client_kind"] == "con historial" and out["match"] is False
    assert out["plan"]["adset"]["targeting"].startswith("la que pediste")


# ---------------------------------------------------------------- local tracker + lab end to end (0.54)

def test_lab_sample_tracker_then_launch_reads_it_without_google(home, monkeypatch):
    (home / "clients/lab_meta.env").write_text(
        "META_AD_ACCOUNT_ID=act_868\nMETA_ACCESS_TOKEN=r\nMETA_WRITE_ACCESS_TOKEN=w\nMETA_PAGE_ID=111\n"
        "META_LAUNCH_ENABLED=true\nMETA_LAB_ENABLED=true\nMETA_LAB_WHATSAPP=51900500500\n")
    la.sample_tracker(reg(home), "lab_meta", "2026-12")
    png = home / "creativos/lab_meta/2026-12/Vacho Lab 1.png"
    assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n" and (home / "trackers/lab_meta.csv").exists()
    with pytest.raises(Exception):
        la.sample_tracker(reg(home), "lab_meta", "2026-12")  # never overwrites
    r = la.read_tracker(reg(home), "lab_meta", "2026-12")
    assert [x["asset"] for x in r["rows"]] == ["Vacho Lab 1", "Vacho Lab 2"]
    assert all(x["piece"]["from"] == "local" and not [i for i in x["issues"] if i["level"] == "error"]
               for x in r["rows"])
    # Vacho writes its own columns back into the CSV
    t = la.LocalTracker(home / "trackers/lab_meta.csv")
    t.write({"N2": "https://fb.me/x", "P3": "nota"})
    rows = t.values()
    assert rows[1][13] == "https://fb.me/x" and rows[2][15] == "nota" and rows[0][5] == "Nombre de Asset"


def test_no_tracker_explains_both_ways(home):
    from vacho.errors import ConfigError
    with pytest.raises(ConfigError) as e:
        la.read_tracker(reg(home), "cd", "2026-12")
    assert "--ejemplo" in e.value.hint


def test_lab_full_chain_ads_go_to_the_structure_and_are_archivable(home):
    from tests.test_launch import FakeMeta as LaunchFake
    (home / "clients/lab_meta.env").write_text(
        "META_AD_ACCOUNT_ID=act_868\nMETA_ACCESS_TOKEN=r\nMETA_WRITE_ACCESS_TOKEN=w\nMETA_PAGE_ID=111\n"
        "META_LAUNCH_ENABLED=true\nMETA_LAB_ENABLED=true\nMETA_LAB_WHATSAPP=51900500500\n")
    la.sample_tracker(reg(home), "lab_meta", "2026-12")
    propose(home, "leads.whatsapp.conversations", client="lab_meta")
    ls.build(reg(home), "lab_meta", "2026-12", execute=True, confirm=True, reason="Prueba C", meta=FakeMeta(),
             today=TODAY)
    m = LaunchFake(existing=())
    r = la.run(reg(home), "lab_meta", "2026-12", execute=True, confirm=True, reason="Prueba C", meta=m, google=None)
    assert r["adset"]["existing"]["id"] == "62" and r["adset"]["from_proposal"]["button"] == "WHATSAPP_MESSAGE"
    assert len(r["created"]) == 2 and all(c[2] == "62" for c in m.calls if c[0] == "ad")
    assert r["tracker_written"]
    from vacho import lab
    kinds = [x["type"] for x in lab.load(reg(home).configs, "lab_meta")["created"]]
    assert kinds.count("ad") == 2 and "adset" in kinds and "campaign" in kinds


# ---------------------------------------------------------------- audience found + Advantage+ audience (0.54)

def test_with_history_shows_the_audience_found_in_words(home):
    propose(home, "engagement.whatsapp.conversations")
    out = ls.build(reg(home), "cd", "2026-12", meta=FakeMeta(), today=TODAY)
    assert out["match"] and "audience_found" in out["next"]
    assert out["audience_found"]["edades"] == "25–65+" and out["audience_found"]["advantage_audience"] is True
    from vacho.audience import describe
    d = describe({"geo_locations": {"cities": [{"key": "1", "name": "Lima", "radius": 10, "distance_unit": "kilometer"}]},
                  "age_min": 25, "age_max": 45, "genders": [2],
                  "flexible_spec": [{"interests": [{"id": "6", "name": "Yoga"}]}],
                  "targeting_automation": {"advantage_audience": 0}})
    assert d["en_palabras"] == "Lima (+10 km) · 25–45 · mujeres · intereses: Yoga · Advantage+ audiencia apagado"


def test_turning_advantage_off_builds_a_new_strict_adset(home):
    propose(home, "engagement.whatsapp.conversations")  # same combo, but last month had Advantage+ on
    m = FakeMeta()
    out = ls.build(reg(home), "cd", "2026-12", meta=m, today=TODAY, advantage_audience=False, execute=True,
                   confirm=True, reason="Sin Advantage+")
    assert out["match"] is False and "Advantage+" in out["why_new"]
    adset = next(d for p, d in m.posts if p.endswith("/adsets"))
    assert adset["targeting"]["targeting_automation"] == {"x": 1, "advantage_audience": 0}  # rest kept as is
    assert out["audience_used"]["advantage_audience"] is False and "advantage_risk" not in out


def test_client_preference_and_warning_when_advantage_narrows(home, monkeypatch):
    env = home / "clients/cd.env"
    env.write_text(env.read_text() + "META_ADVANTAGE_AUDIENCE=no\n")
    propose(home, "leads.whatsapp.conversations")
    monkeypatch.setattr(la, "_find_adsets", lambda meta, s, m: (None, None))
    out = ls.build(reg(home), "cd", "2026-12", meta=SearchMeta(), today=TODAY, whatsapp_number="+51900500500",
                   audience={"places": ["Lima"], "age_min": 25, "age_max": 45})
    assert out["audience_used"]["advantage_audience"] is False and "advantage_ask" not in out
    out = ls.build(reg(home), "cd", "2026-12", meta=SearchMeta(), today=TODAY, whatsapp_number="+51900500500",
                   audience={"places": ["Lima"], "age_min": 25, "age_max": 45, "advantage_audience": True})
    assert any("edad máxima" in w for w in out["warnings"]) and out["advantage_risk"]
    env.write_text(env.read_text().replace("META_ADVANTAGE_AUDIENCE=no\n", ""))
    out = ls.build(reg(home), "cd", "2026-12", meta=SearchMeta(), today=TODAY, whatsapp_number="+51900500500",
                   audience={"places": ["Lima"]})
    assert out["advantage_ask"].startswith("¿Advantage+ audiencia")
