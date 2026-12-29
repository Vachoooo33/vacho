"""Google Ads lab (0.51): guard, plan, results file, archive. No network: a fake lab client."""
import json

import pytest

from vacho import gads_lab
from vacho.config import ClientConfigs
from vacho.errors import ConfigError, GuardrailError
from vacho.registry import Registry

GADS = ("GOOGLE_ADS_CLIENT_ID=c\nGOOGLE_ADS_CLIENT_SECRET=s\nGOOGLE_ADS_REFRESH_TOKEN=r\n"
        "GOOGLE_ADS_CUSTOMER_ID=973-408-6195\nGOOGLE_ADS_LOGIN_CUSTOMER_ID=628-746-3686\n")


@pytest.fixture
def home(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("VACHO_ENABLE_WRITES=true\n")
    (tmp_path / "clients/lab_google.env").write_text(GADS + "GOOGLE_ADS_LAB_ENABLED=true\n")
    (tmp_path / "clients/real.env").write_text(GADS)
    return tmp_path


def reg_of(home):
    return Registry(ClientConfigs(home))


class Fake:
    def __init__(self, test=True, manager=False, refuse=None):
        self.cid = "9734086195"
        self.test, self.manager, self.refuse = test, manager, refuse or {}
        self.calls = []

    def records(self, query):
        if "FROM customer" in query:
            return [{"customer.id": 9734086195, "customer.descriptive_name": "Vacho Lab",
                     "customer.currency_code": "PEN", "customer.test_account": self.test,
                     "customer.manager": self.manager}]
        return [{"campaign.status": "PAUSED", "campaign.bidding_strategy_type": "MANUAL_CPC",
                 "campaign.advertising_channel_type": "SEARCH"}]

    def mutate(self, ops, validate):
        self.calls.append((ops, validate))
        create = ops[-1].get("campaign_operation", {}).get("create") or {}
        name = create.get("name", "")
        for combo, err in self.refuse.items():
            if f"· {combo} ·" in name:
                raise gads_lab.Rejected(*err)
        if validate:
            return ["", ""]
        n = len(self.calls)
        return [f"customers/{self.cid}/campaignBudgets/{n}", f"customers/{self.cid}/campaigns/{n}"]


def test_combos_are_unique_and_every_strategy_is_known():
    assert len(gads_lab.COMBO_IDS) == len(gads_lab.COMBOS) == 38
    for c in gads_lab.COMBOS:
        assert c["strategy"] in gads_lab.STRATEGIES and c["type"] in gads_lab.TYPE_WORDS


def test_operations_parse_as_real_google_requests():
    from google.ads.googleads.v26.services.types.google_ads_service import MutateGoogleAdsRequest
    from google.protobuf import json_format
    for n, c in enumerate(gads_lab.COMBOS, start=1):
        ops = gads_lab.operations("9734086195", c, n, "2026-12-15 00:00:00", "123456")
        pb = json_format.ParseDict({"customer_id": "9734086195", "mutate_operations": ops, "validate_only": True},
                                   MutateGoogleAdsRequest.pb()())
        camp = MutateGoogleAdsRequest(pb).mutate_operations[1].campaign_operation.create
        assert type(camp).pb(camp).WhichOneof("campaign_bidding_strategy")
        assert camp.status.name == "PAUSED" and camp.campaign_budget.endswith(f"/-{n}")


def test_rejection_reads_googles_error_and_stops_on_auth():
    from google.ads.googleads.v26.errors.types.errors import GoogleAdsFailure
    from google.protobuf import json_format

    class Exc(Exception):
        request_id = "r"

    def exc(code):
        f = GoogleAdsFailure.pb()()
        json_format.ParseDict({"errors": [{"error_code": code, "message": "no",
                                           "location": {"field_path_elements": [{"field_name": "operations"}]}}]}, f)
        e = Exc()
        e.failure = GoogleAdsFailure(f)
        return e

    r = gads_lab.rejection(exc({"bidding_error": "BIDDING_STRATEGY_AND_BUDGET_MUST_BE_ALIGNED"}))
    assert isinstance(r, gads_lab.Rejected)
    assert (r.code, r.subcode, r.field) == ("bidding_error", "BIDDING_STRATEGY_AND_BUDGET_MUST_BE_ALIGNED", "operations")
    assert not isinstance(gads_lab.rejection(exc({"authorization_error": "USER_PERMISSION_DENIED"})), gads_lab.Rejected)


def test_only_a_lab_profile_runs(home):
    with pytest.raises(ConfigError):
        gads_lab.run(reg_of(home), "real", gads=Fake())


def test_refuses_an_account_google_does_not_call_test(home):
    reg = reg_of(home)
    plan = gads_lab.run(reg, "lab_google", gads=Fake(test=False))
    assert plan["dry_run"] and plan["blocked"] and not plan["account"]["ok"]
    with pytest.raises(GuardrailError):
        gads_lab.run(reg, "lab_google", execute=True, confirm=True, reason="x", gads=Fake(test=False))
    with pytest.raises(GuardrailError):
        gads_lab.run(reg, "lab_google", execute=True, confirm=True, reason="x", gads=Fake(manager=True))


def test_plan_first_then_validate_records_answers(home):
    reg = reg_of(home)
    fake = Fake(refuse={"search.target_impression_share": ("bidding_error", "X_NOT_ALLOWED", "no va", "operations")})
    plan = gads_lab.run(reg, "lab_google", ["search"], gads=fake)
    assert plan["dry_run"] and len(plan["plan"]) == 7 and not fake.calls
    with pytest.raises(GuardrailError):
        gads_lab.run(reg, "lab_google", ["search"], execute=True, confirm=True, reason="", gads=fake)
    out = gads_lab.run(reg, "lab_google", ["search"], execute=True, confirm=True, reason="prueba", gads=fake)
    assert out["result"] == {"ok": 6, "rejected": 1, "setup": 0}
    assert all(validate for _, validate in fake.calls)  # validar never creates
    data = json.loads((home / "data/lab/google/lab_google.json").read_text(encoding="utf-8"))
    assert data["results"]["search.target_impression_share"]["subcode"] == "X_NOT_ALLOWED"
    assert data["created"] == []
    m = gads_lab.matrix_export(reg, "lab_google")
    assert m["results"]["search.manual_cpc"]["status"] == "ok"
    changed = {x["id"] for x in m["changed"]}
    assert "search.target_impression_share" in changed and "search.manual_cpc" not in changed


def test_crear_leaves_paused_campaigns_and_archive_removes_only_its_own(home):
    reg = reg_of(home)
    fake = Fake()
    out = gads_lab.run(reg, "lab_google", ["pmax"], "crear", execute=True, confirm=True, reason="crear", gads=fake)
    assert out["result"]["ok"] == 4 and not any(v for _, v in fake.calls)
    for ops, _ in fake.calls:
        assert ops[1]["campaign_operation"]["create"]["status"] == "PAUSED"
    assert out["results"][0]["stored"]["status"] == "PAUSED"
    preview = gads_lab.archive(reg, "lab_google", gads=fake)
    assert preview["dry_run"] and len(preview["to_remove"]) == 4
    fake.calls.clear()
    done = gads_lab.archive(reg, "lab_google", execute=True, confirm=True, reason="limpiar", gads=fake)
    assert len(done["removed"]) == 4
    removed = [op for ops, _ in fake.calls for op in ops if "campaign_operation" in op]
    assert {o["campaign_operation"]["remove"] for o in removed} == set(preview["to_remove"])
    assert gads_lab.archive(reg, "lab_google", gads=fake)["to_remove"] == []


def test_lab_profiles_are_skipped_by_the_daily_jobs(home):
    from vacho.cli import _not_lab
    assert _not_lab(reg_of(home), ["lab_google", "real"]) == ["real"]


def test_cli_routes_a_google_lab_profile(home, monkeypatch, capsys):
    from vacho import cli
    seen = {}
    monkeypatch.setattr(gads_lab, "run", lambda reg, client, types, mode, **k: seen.update(
        client=client, types=types, mode=mode, **k) or {"ok": True})
    monkeypatch.setattr(cli, "Registry", lambda: reg_of(home))
    assert cli.run(["lab", "--client", "lab_google", "--tipo", "search"]) == 0
    assert seen == {"client": "lab_google", "types": ["search"], "mode": "validar", "execute": False,
                    "confirm": False, "reason": ""}


def test_conversion_refusals_read_as_setup_with_the_fix():
    old = {"status": "rejected", "subcode": "CONVERSION_TRACKING_NOT_ENABLED"}
    r = gads_lab._setup(old)
    assert r["status"] == "setup" and "--preparar" in r["fix"]
    rows = {x["id"]: x for x in gads_lab.guide()}
    assert rows["search.manual_cpc"]["status"] == "arranca"
    assert rows["search.maximize_conversions"]["status"] == "arranca"  # with a conversion action (--preparar)
    assert rows["demand_gen.target_roas_std"]["status"] == "requiere configuración"
    assert "historial" in rows["demand_gen.target_roas_std"]["arreglo"]
    assert rows["display.target_cpa"]["status"] == "rechazado"
    assert rows["display.target_cpa"]["en_su_lugar"] == "CPA objetivo (como estrategia propia)"
    assert rows["display.target_cpa_std"]["status"] == "arranca"
    assert sum(x["status"] == "arranca" for x in rows.values()) == 21
    assert set(gads_matrix_ids()) <= gads_lab.COMBO_IDS
    assert set(gads_matrix_ids()) <= gads_lab.COMBO_IDS


def gads_matrix_ids():
    from vacho.gads_matrix import RESULTS
    return RESULTS.keys()


class PrepFake(Fake):
    def __init__(self, existing=()):
        super().__init__()
        self.existing = list(existing)

    def records(self, query):
        if "FROM conversion_action" in query:
            return [{"conversion_action.id": 1, "conversion_action.name": n} for n in self.existing]
        return super().records(query)

    def mutate(self, ops, validate):
        self.calls.append((ops, validate))
        return ["customers/9734086195/conversionActions/77"]


def test_prepare_creates_one_test_conversion_only_when_missing(home):
    reg = reg_of(home)
    fake = PrepFake()
    plan = gads_lab.prepare(reg, "lab_google", gads=fake)
    assert plan["dry_run"] and plan["plan"]["conversion_action_operation"]["create"]["name"] == gads_lab.PREP_NAME
    assert not fake.calls
    out = gads_lab.prepare(reg, "lab_google", execute=True, confirm=True, reason="preparar", gads=fake)
    assert out["created"].endswith("/77") and len(fake.calls) == 1 and fake.calls[0][1] is False
    done = gads_lab.prepare(reg, "lab_google", gads=PrepFake(existing=["Compra"]))
    assert "nada que preparar" in done["note"] and "plan" not in done
    with pytest.raises(GuardrailError):
        gads_lab.prepare(reg, "lab_google", execute=True, confirm=True, reason="x", gads=Fake(test=False))


def test_video_combos_and_the_google_guide_points_to_what_google_takes():
    assert {c["id"] for c in gads_lab.COMBOS if c["type"] == "VIDEO"} == {
        "video.target_cpm", "video.target_cpv", "video.manual_cpv", "video.maximize_conversions", "video.target_cpa_std"}
    g = gads_lab.objectives_guide("quiero más llamadas y formularios de gente que busca el servicio")
    assert g["suggested"][0] == "leads"
    leads = next(x for x in g["goals"] if x["goal"] == "leads")
    assert "acción de conversión" in leads["needs"] and leads["picks"][0]["status"] == "arranca"
    for goal in gads_lab.GOALS.values():
        assert set(goal["picks"]) <= gads_lab.COMBO_IDS
    text = json.dumps(gads_lab.GOALS, ensure_ascii=False).lower()
    assert "paciente" not in text and "cita " not in text  # business-neutral


def test_plan_match_puts_plan_goal_and_both_labs_together(home, monkeypatch):
    from vacho import match, portal_plan, publish
    (home / "clients/cliente.env").write_text(GADS + "META_ACCESS_TOKEN=r\nMETA_AD_ACCOUNT_ID=123\n")
    monkeypatch.setattr(publish, "publish_configured", lambda reg: True)
    monkeypatch.setattr(portal_plan, "current", lambda reg, c, m: (
        {"total": 1000, "platforms": {"meta": 600, "google_ads": 400}, "currency": "PEN", "source": "portal"}, None))
    out = match.match(reg_of(home), "cliente", "más mensajes por WhatsApp que terminen en ventas", "2026-12")
    meta, google = out["platforms"]["meta"], out["platforms"]["google_ads"]
    assert meta["budget"] == 600 and meta["share"] == 60 and meta["suggestions"]
    assert google["share"] == 40 and google["suggestions"] and out["plan"]["currency"] == "PEN"
    assert all(s["status"] != "rechazado" for s in meta["suggestions"] + google["suggestions"])
    empty = match.match(reg_of(home), "cliente", None, "2026-12")
    assert empty["ask"] and empty["goal"] is None
