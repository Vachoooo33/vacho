"""0.45: Meta objectives guide + objectives lab. Fake Meta session, no network."""
import asyncio
import csv
import json
import re

import pytest

from vacho import lab, objectives
from vacho.config import ClientConfigs
from vacho.errors import ConfigError, GuardrailError, InputError
from vacho.registry import Registry


class Resp:
    def __init__(self, data=None, status=200):
        self._d, self.status_code, self.text, self.headers = data, status, json.dumps(data), {}

    def json(self):
        return self._d


class FakeMeta:
    """Answers like Graph: the account, campaigns, ad sets (validate_only → success), reject rules by optimization."""

    def __init__(self, account=None, reject=None, campaign_error=None):
        self.account = account or {"name": "Sandbox", "currency": "PEN", "amount_spent": "0", "account_status": 1}
        self.reject, self.campaign_error = reject or {}, campaign_error
        self.posts, self.gets, self.next_id = [], [], 9000
        self.objects = {}
        self.broken, self.insights_spend = set(), None

    def get(self, url, params=None, timeout=None):
        path = url.split("/v24.0/")[-1]
        self.gets.append(path)
        if path == "act_123":
            fields = (params or {}).get("fields", "").split(",")
            if any(f in self.broken for f in fields):
                return Resp({"error": {"code": 2, "is_transient": True, "message": "An unexpected error"}}, 400)
            return Resp({f: self.account[f] for f in fields if f in self.account})
        if path == "act_123/insights":
            if self.insights_spend == "error":
                return Resp({"error": {"code": 2, "message": "An unexpected error"}}, 400)
            return Resp({"data": [{"spend": self.insights_spend}]} if self.insights_spend is not None else {"data": []})
        if path in self.objects:
            return Resp(self.objects[path])
        return Resp({"error": {"code": 100, "message": "Unsupported get request"}}, 400)

    def post(self, url, data=None, files=None, timeout=None):
        path = url.split("/v24.0/")[-1]
        self.posts.append((path, data))
        if path.endswith("/campaigns"):
            if self.campaign_error:
                return Resp({"error": {"code": 100, "error_subcode": 4834011, "message": self.campaign_error}}, 400)
            self.next_id += 1
            self.objects[str(self.next_id)] = {"effective_status": "PAUSED", "objective": data["objective"]}
            return Resp({"id": str(self.next_id)})
        if path.endswith("/adsets"):
            opt = data["optimization_goal"]
            if opt in self.reject:
                return Resp({"error": {"code": 100, "error_subcode": self.reject[opt],
                                       "error_user_title": "Invalid optimization",
                                       "error_user_msg": getattr(self, "reject_message", None)
                                       or f"{opt} not allowed here"}}, 400)
            if "validate_only" in data.get("execution_options", ""):
                return Resp({"success": True})
            self.next_id += 1
            self.objects[str(self.next_id)] = {"optimization_goal": opt, "billing_event": "IMPRESSIONS",
                                               "effective_status": "PAUSED"}
            return Resp({"id": str(self.next_id)})
        if path.isdigit():
            self.objects.setdefault(path, {})["effective_status"] = data["status"]
            return Resp({"success": True})
        raise AssertionError(f"unexpected POST {path}")


LAB_ENV = ("META_ACCESS_TOKEN=r\nMETA_WRITE_ACCESS_TOKEN=w\nMETA_AD_ACCOUNT_ID=123\nMETA_PAGE_ID=555\n"
           "META_LAB_ENABLED=true\nMETA_LAB_WHATSAPP=+51 999 000 111\n")


@pytest.fixture
def home(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("VACHO_ENABLE_WRITES=true\n")
    (tmp_path / "clients/sandbox.env").write_text(LAB_ENV)
    (tmp_path / "clients/real.env").write_text(LAB_ENV.replace("META_LAB_ENABLED=true\n", ""))
    return tmp_path


def client(fake):
    return lab.LabClient("w", None, "v24.0", "act_123", session=fake, sleep=lambda x: None)


def reg_of(home):
    return Registry(ClientConfigs(home))


# --- guide --------------------------------------------------------------------------------------------------
def test_seeds_use_only_values_from_metas_sdk():
    assert set(objectives.OBJECTIVES) == objectives.OBJECTIVE_VALUES
    for c in objectives.SEEDS:
        assert c["objective"] in objectives.OBJECTIVE_VALUES
        assert c["destination"] is None or c["destination"] in objectives.DESTINATION_VALUES
        assert c["optimization"] in objectives.OPTIMIZATION_VALUES
        assert set(c["needs"]) <= set(objectives.NEEDS)
    assert len(objectives.SEED_IDS) == len(objectives.SEEDS)  # ids are unique
    assert {c["objective"] for c in objectives.SEEDS} == objectives.OBJECTIVE_VALUES


def test_guide_is_business_agnostic_and_starts_por_validar(home, monkeypatch):
    from vacho import meta_matrix
    monkeypatch.setattr(meta_matrix, "RESULTS", {})
    g = objectives.guide(reg_of(home))
    assert g["counts"] == {"por validar": len(objectives.SEEDS)}
    text = json.dumps(g, ensure_ascii=False).lower()
    for word in ("paciente", "clínica", "clinica", "doctor", "cita médica"):
        assert word not in text
    assert "platform metric from the business metric" in g["rule"]
    for o in g["objectives"]:
        assert o["success"] and o["diagnostic"] and o["business"]


def test_guide_suggests_from_plain_words_and_filters_one_objective(home):
    g = objectives.guide(reg_of(home), goal="Quiero más ventas en mi tienda online", objective="sales")
    assert g["suggested"][0] == "OUTCOME_SALES"
    assert [o["objective"] for o in g["objectives"]] == ["OUTCOME_SALES"]
    assert objectives.suggest("") == []
    with pytest.raises(InputError):
        objectives.guide(reg_of(home), objective="ventas_magicas")


# --- lab guards ---------------------------------------------------------------------------------------------
def test_lab_flag_only_from_the_client_profile(home):
    (home / ".env").write_text("VACHO_ENABLE_WRITES=true\nMETA_LAB_ENABLED=true\n")
    with pytest.raises(ConfigError, match="not a lab client"):
        lab.run(reg_of(home), "real", meta=client(FakeMeta()))
    assert "META_LAB_ENABLED" in __import__("vacho.config", fromlist=["x"]).CLIENT_ONLY_KEYS


def test_lab_needs_writes_on(home):
    (home / ".env").write_text("")
    with pytest.raises(ConfigError, match="Write tools are disabled"):
        lab.run(reg_of(home), "sandbox", meta=client(FakeMeta()))


@pytest.mark.parametrize("account,why", [
    ({"currency": "PEN", "amount_spent": "1520"}, "registra gasto"),
    ({"currency": "PEN", "amount_spent": "0", "funding_source": "77"}, "medio de pago"),
])
def test_lab_refuses_an_account_that_spent_or_can_pay(home, account, why):
    fake = FakeMeta(account=account)
    plan = lab.run(reg_of(home), "sandbox", meta=client(fake))
    assert plan["dry_run"] and not plan["account"]["ok"] and "blocked" in plan
    assert why in " ".join(plan["account"]["problems"])
    with pytest.raises(GuardrailError, match="refused"):
        lab.run(reg_of(home), "sandbox", execute=True, confirm=True, reason="x", meta=client(fake))
    assert fake.posts == []


def test_dry_run_posts_nothing_and_lists_missing_prerequisites(home):
    fake = FakeMeta()
    plan = lab.run(reg_of(home), "sandbox", meta=client(fake))
    assert plan["dry_run"] and fake.posts == []
    by = {p["id"]: p for p in plan["plan"]}
    assert by["engagement.whatsapp.conversations"]["action"] == "validar"
    assert by["sales.website.offsite_conversions"]["action"] == "omitir"
    assert "META_LAB_PIXEL_ID" in by["sales.website.offsite_conversions"]["missing"]
    assert by["app_promotion.none.app_installs"]["action"] == "omitir"
    sample = plan["sample_params"]
    assert sample["status"] == "PAUSED" and sample["targeting"]["geo_locations"]["countries"] == ["PE"]


def test_execute_needs_confirm_and_reason(home):
    fake = FakeMeta()
    with pytest.raises(GuardrailError, match="confirm"):
        lab.run(reg_of(home), "sandbox", execute=True, confirm=True, reason=" ", meta=client(fake))
    assert fake.posts == []


# --- lab runs -----------------------------------------------------------------------------------------------
def test_validate_run_records_ok_rejected_and_skipped(home):
    fake = FakeMeta(reject={"MESSAGING_APPOINTMENT_CONVERSION": 1885272})
    reg = reg_of(home)
    out = lab.run(reg, "sandbox", ["leads"], execute=True, confirm=True, reason="probar leads", meta=client(fake))
    camps = [p for p in fake.posts if p[0].endswith("/campaigns")]
    adsets = [p for p in fake.posts if p[0].endswith("/adsets")]
    assert len(camps) == 1 and camps[0][1]["status"] == "PAUSED" and camps[0][1]["objective"] == "OUTCOME_LEADS"
    assert all(d["status"] == "PAUSED" and json.loads(d["execution_options"]) == ["validate_only"] for _, d in adsets)
    assert all(not p[0].isdigit() for p in fake.posts)  # no status change, nothing set ACTIVE
    wa = next(d for _, d in adsets if d["optimization_goal"] == "CONVERSATIONS")
    assert json.loads(wa["promoted_object"]) == {"page_id": "555", "whatsapp_phone_number": "51999000111"}
    assert wa["destination_type"] == "WHATSAPP"
    res = {r["id"]: r for r in out["results"]}
    assert res["leads.whatsapp.conversations"]["status"] == "ok"
    bad = res["leads.whatsapp.messaging_appointment_conversion"]
    assert bad["status"] == "rejected" and bad["code"] == 100 and bad["subcode"] == 1885272
    assert "not allowed" in bad["message"]
    assert res["leads.website.offsite_conversions"]["status"] == "skipped"
    # the guide now shows Meta's answers
    g = objectives.guide(reg, objective="leads")
    st = {c["id"]: c["status"] for c in g["objectives"][0]["combos"]}
    assert st["leads.whatsapp.conversations"] == "arranca"
    assert st["leads.whatsapp.messaging_appointment_conversion"] == "rechazado"
    assert st["leads.website.offsite_conversions"] == "arranca"  # a local skip does not hide the matrix answer
    rows = list(csv.DictReader((home / "changelog/vacho_changes.csv").open(encoding="utf-8")))
    assert [r["action"] for r in rows] == ["lab_create"] and rows[0]["reason"] == "probar leads"


def test_second_run_reuses_the_lab_campaign(home):
    fake = FakeMeta()
    reg = reg_of(home)
    lab.run(reg, "sandbox", ["awareness"], execute=True, confirm=True, reason="a", meta=client(fake))
    lab.run(reg, "sandbox", ["awareness"], execute=True, confirm=True, reason="b", meta=client(fake))
    assert len([p for p in fake.posts if p[0].endswith("/campaigns")]) == 1


def test_create_mode_reads_back_and_archive_touches_only_lab_objects(home):
    fake = FakeMeta()
    reg = reg_of(home)
    out = lab.run(reg, "sandbox", ["engagement"], "crear", execute=True, confirm=True, reason="c", meta=client(fake))
    ok = [r for r in out["results"] if r["status"] == "ok"]
    assert ok and all(r["stored"]["effective_status"] == "PAUSED" for r in ok)
    assert all("execution_options" not in d for p, d in fake.posts if p.endswith("/adsets"))
    fake.objects["424242"] = {"effective_status": "ACTIVE"}  # someone else's object
    plan = lab.archive(reg, "sandbox", meta=client(fake))
    assert plan["dry_run"] and plan["to_archive"][0]["type"] == "adset" and plan["to_archive"][-1]["type"] == "campaign"
    with pytest.raises(GuardrailError):
        lab.archive(reg, "sandbox", execute=True, confirm=False, reason="x", meta=client(fake))
    done = lab.archive(reg, "sandbox", execute=True, confirm=True, reason="limpiar", meta=client(fake))
    assert set(done["archived"]) == {x["id"] for x in plan["to_archive"]}
    archived = [p for p, d in fake.posts if p.isdigit()]
    assert "424242" not in archived and all(d == {"status": "ARCHIVED", "access_token": "w"}
                                            for p, d in fake.posts if p.isdigit())
    assert lab.archive(reg, "sandbox", meta=client(fake))["to_archive"] == []


def test_campaign_rejection_marks_its_combos(home):
    fake = FakeMeta(campaign_error="Budget sharing must be set")
    out = lab.run(reg_of(home), "sandbox", ["traffic"], execute=True, confirm=True, reason="t", meta=client(fake))
    tested = [r for r in out["results"] if r["status"] != "skipped"]
    assert tested and all(r["status"] == "rejected" and r["step"] == "campaign" for r in tested)
    assert not [p for p in fake.posts if p[0].endswith("/adsets")]


def test_lab_client_has_no_activate_or_delete():
    c = client(FakeMeta())
    assert not any(hasattr(c, n) for n in ("delete", "set_status", "activate", "create_ad", "create_creative"))


def test_auth_error_stops_the_run(home):
    class Denied(FakeMeta):
        def post(self, url, data=None, files=None, timeout=None):
            self.posts.append((url, data))
            return Resp({"error": {"code": 200, "message": "Requires ads_management"}}, 400)
    from vacho.errors import AuthError
    with pytest.raises(AuthError):
        lab.run(reg_of(home), "sandbox", ["awareness"], execute=True, confirm=True, reason="x", meta=client(Denied()))


def test_tools_registered_only_with_writes(home):
    from fastmcp import Client
    from vacho.server import build_server

    async def names(h):
        async with Client(build_server(reg_of(h))) as c:
            return {t.name for t in await c.list_tools()}
    on = asyncio.run(names(home))
    assert {"meta_objectives_guide", "meta_lab_run", "meta_lab_archive", "google_lab_run", "google_lab_prepare",
            "google_lab_archive", "google_objectives_guide", "objectives_plan_match"} <= on
    (home / ".env").write_text("")
    off = asyncio.run(names(home))
    assert {"meta_objectives_guide", "google_objectives_guide", "objectives_plan_match"} <= off
    assert "meta_lab_run" not in off and "google_lab_run" not in off


def test_daily_sync_skips_lab_profiles(home):
    from vacho.cli import _not_lab
    assert _not_lab(reg_of(home), ["real", "sandbox"]) == ["real"]


def test_guard_reads_each_fact_alone_when_meta_answers_code_2(home):
    # personal account: amount_spent and friends fail with code 2, funding_source answers
    fake = FakeMeta(account={"name": "Prueba", "currency": "PEN", "amount_spent": "0", "funding_source": "248"})
    fake.broken = {"amount_spent", "currency", "account_status", "min_daily_budget"}
    fake.insights_spend = "0"
    acct = lab.check_account(client(fake))
    assert acct["amount_spent"] == "0.0" and acct["name"] == "Prueba"
    assert not acct["ok"] and any("medio de pago" in p for p in acct["problems"])
    fake.account.pop("funding_source")
    fake.account["funding_source"] = None
    assert lab.check_account(client(fake))["ok"]
    fake.insights_spend = "12.5"
    assert "registra gasto" in " ".join(lab.check_account(client(fake))["problems"])


def test_guard_refuses_when_the_payment_method_cannot_be_read(home):
    fake = FakeMeta()
    fake.broken = {"funding_source"}
    acct = lab.check_account(client(fake))
    assert not acct["ok"] and "No se pudo leer si la cuenta tiene medio de pago" in " ".join(acct["problems"])


def test_guard_refuses_when_spend_cannot_be_read(home):
    fake = FakeMeta()
    fake.broken, fake.insights_spend = {"amount_spent"}, "error"
    acct = lab.check_account(client(fake))
    assert not acct["ok"] and "No se pudo leer cuánto gastó" in " ".join(acct["problems"])


def test_guard_shows_metas_reason_when_nothing_can_be_read(home):
    class NoAccess(FakeMeta):
        def get(self, url, params=None, timeout=None):
            return Resp({"error": {"code": 100, "message": "Unsupported get request. Object with ID "
                                   "'act_123' does not exist (token EAAabcdefghijklmnopqrstuv)"}}, 400)
    plan = lab.run(reg_of(home), "sandbox", meta=client(NoAccess()))
    errs = plan["account"]["meta_errors"]
    assert not plan["account"]["ok"] and "does not exist" in errs[0] and "EAAabc" not in errs[0]


def test_setup_refusal_is_not_a_rejected_combo(home):
    """Meta refusing lead ads because the page never accepted the lead ads terms says nothing about the combo."""
    fake = FakeMeta(reject={"LEAD_GENERATION": 1815089})
    reg = reg_of(home)
    out = lab.run(reg, "sandbox", ["leads"], execute=True, confirm=True, reason="probar leads", meta=client(fake))
    res = {r["id"]: r for r in out["results"]}
    r = res["leads.on_ad.lead_generation"]
    assert r["status"] == "setup" and r["subcode"] == 1815089 and "leadgen/tos" in r["fix"]
    assert out["result"]["setup"] >= 1 and out["result"]["rejected"] == 0
    st = {c["id"]: c for c in objectives.guide(reg, objective="leads")["objectives"][0]["combos"]}
    assert st["leads.on_ad.lead_generation"]["status"] == "requiere configuración"
    assert "leadgen/tos" in st["leads.on_ad.lead_generation"]["tested"]["fix"]


def test_unreadable_currency_is_not_shown_as_usd():
    fake = FakeMeta(account={"name": "Prueba", "amount_spent": "0"})
    fake.broken = {"currency"}
    assert lab.check_account(client(fake))["currency"] is None


# --- Vacho's Meta matrix --------------------------------------------------------------------------------------
def test_matrix_ids_are_seeds_and_hold_no_ids():
    from vacho import meta_matrix
    seeds = {c["id"] for c in objectives.SEEDS}
    assert set(meta_matrix.RESULTS) <= seeds
    assert all(r["status"] in ("ok", "rejected", "setup") for r in meta_matrix.RESULTS.values())
    import re
    assert not re.search(r"\d{8,}", json.dumps(meta_matrix.RESULTS).replace("1815089", ""))


def test_every_setup_in_the_matrix_has_a_fix():
    from vacho import meta_matrix
    for cid, r in meta_matrix.RESULTS.items():
        if r["status"] == "setup":
            assert r["subcode"] in objectives.SETUP_SUBCODES, cid


def test_whatsapp_personal_and_value_on_new_business_read_as_setup(home):
    g = objectives.guide(reg_of(home), objective="sales")
    combos = {c["id"]: c for c in g["objectives"][0]["combos"]}
    wa, value = combos["sales.whatsapp.conversations"], combos["sales.website.value"]
    assert wa["status"] == "arranca"  # 0.50.2: tested with a WhatsApp Business number
    personal = objectives._setup({"status": "rejected", "code": 100, "subcode": 2446885})
    assert personal["status"] == "setup" and "WhatsApp Business" in personal["fix"]
    unlinked = objectives._setup({"status": "rejected", "code": 100, "subcode": 1487246})
    assert unlinked["status"] == "setup" and "vinculado a la página" in unlinked["fix"]
    assert value["status"] == "requiere configuración" and "verificas el negocio" in value["tested"]["fix"]
    assert combos["sales.website.offsite_conversions"]["status"] == "arranca"


def test_guide_starts_from_the_matrix_and_names_the_source(home):
    g = objectives.guide(reg_of(home), objective="awareness")
    reach = next(c for c in g["objectives"][0]["combos"] if c["id"] == "awareness.none.reach")
    assert reach["status"] == "arranca" and reach["tested"]["source"] == "matriz de Vacho"
    lead = next(c for c in objectives.guide(reg_of(home), objective="leads")["objectives"][0]["combos"]
                if c["id"] == "leads.on_ad.lead_generation")
    assert lead["status"] == "requiere configuración" and "leadgen/tos" in lead["tested"]["fix"]


def test_local_answer_beats_matrix_but_a_local_skip_does_not(home):
    reg = reg_of(home)
    fake = FakeMeta(reject={"REACH": 1885272})
    lab.run(reg, "sandbox", ["awareness"], execute=True, confirm=True, reason="probar", meta=client(fake))
    combos = {c["id"]: c for c in objectives.guide(reg, objective="awareness")["objectives"][0]["combos"]}
    assert combos["awareness.none.reach"]["status"] == "rechazado"
    assert combos["awareness.none.reach"]["tested"]["source"] == "tu laboratorio"
    # sales combos are skipped on this PC (no pixel): the skip never hides an answer
    assert objectives._better({"status": "skipped", "at": "2099-01-01"}, {"status": "ok", "at": "2020-01-01"}) is False


def test_old_rejected_setup_results_read_as_setup(home):
    reg = reg_of(home)
    d = objectives.lab_dir(reg.configs)
    d.mkdir(parents=True, exist_ok=True)
    (d / "viejo.json").write_text(json.dumps({"results": {"leads.on_ad.quality_lead": {
        "status": "rejected", "code": 100, "subcode": 1815089, "at": "2099-01-01T00:00:00"}}}), encoding="utf-8")
    r = objectives.lab_results(reg.configs)["leads.on_ad.quality_lead"]
    assert r["status"] == "setup" and "leadgen/tos" in r["fix"]


def test_matrix_export_drops_ids_and_lists_changes(home):
    reg = reg_of(home)
    fake = FakeMeta(reject={"IMPRESSIONS": 1885272})
    fake.reject_message = "Page 880078591845044 is not allowed for ad set 120212345678901234"
    lab.run(reg, "sandbox", ["awareness"], execute=True, confirm=True, reason="probar", meta=client(fake))
    out = lab.matrix_export(reg)
    assert set(out["results"]) == {"awareness.none.reach", "awareness.none.impressions",
                                   "awareness.none.ad_recall_lift", "awareness.none.thruplay"}
    imp = out["results"]["awareness.none.impressions"]
    assert imp["status"] == "rejected" and not re.search(r"\d{5,}", imp["message"])
    assert len(imp["at"]) == 10
    assert {"id": "awareness.none.impressions", "before": "ok", "now": "rejected"} in out["changed"]
    assert not any(c["id"] == "awareness.none.reach" for c in out["changed"])
    n = len(fake.posts)
    lab.matrix_export(reg)
    assert len(fake.posts) == n  # read-only


def test_lead_terms_are_read_from_the_api_with_the_page_token_if_needed(home):
    class Pages(FakeMeta):
        def get(self, url, params=None, timeout=None):
            path = url.split("/v24.0/")[-1]
            if path == "555" and (params or {}).get("access_token") != "PAGE":
                return Resp({"error": {"code": 100, "message": "(#100) requires a page access token"}}, 400)
            if path == "555":
                return Resp({"leadgen_tos_accepted": False})
            if path == "me/accounts":
                return Resp({"data": [{"id": "555", "access_token": "PAGE"}]})
            return super().get(url, params, timeout)
    out = lab.run(reg_of(home), "sandbox", ["leads"], meta=client(Pages()))
    assert out["lead_terms"]["leadgen_tos_accepted"] is False and out["lead_terms"]["read_with"] == "token de la página"
    assert "PAGE" not in json.dumps(out)
    assert "lead_terms" not in lab.run(reg_of(home), "sandbox", ["awareness"], meta=client(FakeMeta()))
