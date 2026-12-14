"""0.47: responsive search ad texts — review (read) and AdTextWriter (write) with Google's real types."""
from types import SimpleNamespace as NS

import pytest
from google.ads.googleads.client import GoogleAdsClient

from vacho import rsa
from vacho.errors import GuardrailError, InputError
from vacho.writes.changelog import Changelog
from vacho.writes.gads_write import AdTextWriter

REAL = GoogleAdsClient(credentials=None, developer_token="x", use_proto_plus=True)
EN = REAL.enums
E = lambda name: NS(name=name)  # noqa: E731


def asset(text, label=None, pin=None, approval=None):
    a = REAL.get_type("AdTextAsset")
    a.text = text
    if label:
        a.asset_performance_label = getattr(EN.AssetPerformanceLabelEnum, label)
    if pin:
        a.pinned_field = getattr(EN.ServedAssetFieldTypeEnum, pin)
    if approval:
        a.policy_summary_info.approval_status = getattr(EN.PolicyApprovalStatusEnum, approval)
    return a


H = [asset("Traumatólogo en Lima", "BEST", "HEADLINE_1"), asset("Cita Hoy", "GOOD"), asset("Dolor de Rodilla", "LOW"),
     asset("Atención Rápida", "LEARNING"), asset("¡Cita hoy!")]
D = [asset("Especialistas en lesiones deportivas y fracturas.", "GOOD"), asset("Agenda por WhatsApp.", "LOW")]


class Svc:
    def __init__(self, gc):
        self.gc = gc

    def search_stream(self, customer_id, query):
        self.gc.queries.append(query)
        return [NS(results=self.gc.answer(query))]

    def ad_path(self, c, a):
        return f"customers/{c}/ads/{a}"

    def mutate_ads(self, request):
        self.gc.sent.append(request)
        return NS(results=[NS(resource_name=f"customers/1/ads/{len(self.gc.sent)}")])


class FakeGC:
    def __init__(self, ad_type="RESPONSIVE_SEARCH_AD", status="ENABLED"):
        self.ad_type, self.status = ad_type, status
        self.queries, self.sent = [], []
        self.enums = EN

    def get_type(self, name):
        return REAL.get_type(name)

    def copy_from(self, a, b):
        REAL.copy_from(a, b)

    def get_service(self, name):
        return Svc(self)

    def answer(self, q):
        camp = NS(id=7, name="Search Lima", status=E("ENABLED"), advertising_channel_type=E("SEARCH"))
        if "FROM ad_group WHERE" in q:
            return [NS(ad_group=NS(id=5, name="Traumatologo", status=E("ENABLED")), campaign=camp)]
        if "FROM ad_group_ad" in q:
            ad = NS(id=88, type=E(self.ad_type), responsive_search_ad=NS(headlines=H, descriptions=D))
            return [NS(ad_group_ad=NS(ad=ad, status=E(self.status), ad_strength=E("AVERAGE")))]
        return []


@pytest.fixture
def log(tmp_path):
    return Changelog(tmp_path / "changes.csv")


def W(log, gc=None):
    return AdTextWriter(gc or FakeGC(), "123-456-7890", log, "cliente_demo", 50)


KEEP_H = ["Traumatólogo en Lima", "Cita Hoy", "Atención Rápida"]


def test_dry_run_is_validate_only_keeps_pins_and_mask(log):
    gc = FakeGC()
    out = W(log, gc).update_rsa_texts("5", "88", headlines=KEEP_H + ["Fracturas y Esguinces"])
    req = gc.sent[0]
    assert out["dry_run"] and req.validate_only is True and not log.path.exists()
    op = req.operations[0]
    assert op.update.resource_name == "customers/1234567890/ads/88"
    assert list(op.update_mask.paths) == ["responsive_search_ad.headlines"]
    hs = op.update.responsive_search_ad.headlines
    assert [h.text for h in hs] == KEEP_H + ["Fracturas y Esguinces"]
    assert hs[0].pinned_field == EN.ServedAssetFieldTypeEnum.HEADLINE_1  # old pin kept
    ch = out["preview"]["changes"]["headlines"]
    assert [t["text"] for t in ch["removed"]] == ["Dolor de Rodilla", "¡Cita hoy!"]
    assert [t["text"] for t in ch["added"]] == ["Fracturas y Esguinces"]
    assert out["undo"]["headlines"][0] == {"text": "Traumatólogo en Lima", "pin": "HEADLINE_1"}


def test_pin_can_be_moved_or_removed(log):
    gc = FakeGC()
    out = W(log, gc).update_rsa_texts("5", "88", headlines=[{"text": "Traumatólogo en Lima", "pin": None},
                                                             "Cita Hoy", {"text": "Atención Rápida",
                                                                          "pin": "headline_2"},
                                                             "Dolor de Rodilla", "¡Cita hoy! Ya"])
    hs = gc.sent[0].operations[0].update.responsive_search_ad.headlines
    assert hs[0].pinned_field == EN.ServedAssetFieldTypeEnum.UNSPECIFIED
    assert hs[2].pinned_field == EN.ServedAssetFieldTypeEnum.HEADLINE_2
    pins = {p["text"]: (p["before"], p["after"]) for p in out["preview"]["changes"]["headlines"]["pin_changes"]}
    assert pins == {"Traumatólogo en Lima": ("HEADLINE_1", None), "Atención Rápida": (None, "HEADLINE_2")}


def test_good_texts_are_kept_unless_replace_good(log):
    gc = FakeGC()
    with pytest.raises(GuardrailError, match="BEST or GOOD"):
        W(log, gc).update_rsa_texts("5", "88", headlines=["Traumatólogo en Lima", "Atención Rápida", "Otro más"])
    out = W(log, gc).update_rsa_texts("5", "88", headlines=["Traumatólogo en Lima", "Atención Rápida", "Otro más"],
                                      replace_good=True)
    assert out["preview"]["warnings"]


def test_limits_and_duplicates(log):
    w = W(log)
    with pytest.raises(InputError, match="max 30"):
        w.update_rsa_texts("5", "88", headlines=KEEP_H + ["x" * 31])
    with pytest.raises(InputError, match="repeated"):
        w.update_rsa_texts("5", "88", headlines=KEEP_H + ["cita hoy."])
    with pytest.raises(InputError, match="3 to 15"):
        w.update_rsa_texts("5", "88", headlines=["Traumatólogo en Lima", "Cita Hoy"])
    with pytest.raises(InputError, match="max 90"):
        w.update_rsa_texts("5", "88", descriptions=["Especialistas en lesiones deportivas y fracturas.", "y" * 91])
    with pytest.raises(InputError, match="pin must be"):
        w.update_rsa_texts("5", "88", descriptions=[{"text": "Especialistas en lesiones deportivas y fracturas.",
                                                     "pin": "HEADLINE_1"}, "Otra"])


def test_small_steps_per_call(log):
    with pytest.raises(GuardrailError, match="max 5"):
        W(log).update_rsa_texts("5", "88", replace_good=True, headlines=[f"Titulo nuevo {i}" for i in range(7)])
    with pytest.raises(GuardrailError, match="max 2"):
        W(log).update_rsa_texts("5", "88", replace_good=True, descriptions=["Nueva uno", "Nueva dos", "Nueva tres"])


def test_only_responsive_search_ads_not_removed(log):
    with pytest.raises(GuardrailError, match="only responsive search ads"):
        W(log, FakeGC(ad_type="EXPANDED_TEXT_AD")).update_rsa_texts("5", "88", headlines=KEEP_H)
    with pytest.raises(GuardrailError, match="removed"):
        W(log, FakeGC(status="REMOVED")).update_rsa_texts("5", "88", headlines=KEEP_H)


def test_nothing_to_change_sends_nothing(log):
    gc = FakeGC()
    out = W(log, gc).update_rsa_texts("5", "88", descriptions=["Especialistas en lesiones deportivas y fracturas.",
                                                                "Agenda por WhatsApp."])
    assert out["note"] == "Nothing changes." and not gc.sent
    with pytest.raises(InputError, match="repeated"):  # a near duplicate already in the ad cannot be sent back
        W(log, gc).update_rsa_texts("5", "88", headlines=["Cita Hoy", "¡Cita hoy!", "Otro"])


def test_execute_logs_before_as_undo_and_verifies(log):
    gc = FakeGC()
    with pytest.raises(GuardrailError, match="confirm=True"):
        W(log, gc).update_rsa_texts("5", "88", headlines=KEEP_H, dry_run=False)
    out = W(log, gc).update_rsa_texts("5", "88", headlines=KEEP_H + ["Fracturas y Esguinces"], dry_run=False,
                                      confirm=True, reason="reemplazar Bajo y repetido")
    assert out["executed"] and gc.sent[0].validate_only is False
    row = log.rows()[0]
    assert row["action"] == "update_rsa_texts" and row["entity_type"] == "ad" and "Dolor de Rodilla" in row["before"]
    assert "Fracturas y Esguinces" in row["after"] and out["verified_after"]["strength"] == "AVERAGE"


def test_mutate_ads_is_the_only_new_call():
    from vacho.writes.gads_write import GoogleAdsWriter
    extra = set(AdTextWriter.REQUESTS) - set(GoogleAdsWriter.REQUESTS)
    assert extra == {"mutate_ads"}


# ---- review (read side) ----

class Src:
    def __init__(self, fail_metrics=False):
        self.queries, self.fail_metrics = [], fail_metrics

    def _stream(self, q):
        self.queries.append(q)
        if self.fail_metrics and "metrics." in q:
            raise RuntimeError("metrics down")
        if "action_items" in q:
            item = NS(action_item_type=E("ADD_ASSET"),
                      add_asset_details=NS(asset_field_type=E("HEADLINE"), asset_count=3))
            return [NS(ad_group_ad=NS(ad=NS(id=88), action_items=[item]))]
        if "keyword_view" in q:
            kw = lambda t, imp, rel: NS(ad_group=NS(id=5), metrics=NS(impressions=imp, conversions=1.0),  # noqa: E731
                                        ad_group_criterion=NS(keyword=NS(text=t),
                                                              quality_info=NS(creative_quality_score=E(rel))))
            return [kw("traumatologos lima", 900, "AVERAGE"), kw("especialista en columna", 400, "BELOW_AVERAGE"),
                    kw("dolor de rodilla", 300, "ABOVE_AVERAGE")]
        if "metrics." in q:
            return [NS(ad_group_ad=NS(ad=NS(id=88)), metrics=NS(impressions=1000, clicks=50, conversions=3.0,
                                                                 cost_micros=25_000_000))]
        ad = NS(id=88, responsive_search_ad=NS(headlines=H, descriptions=D), final_urls=["https://x.pe"])
        r = NS(campaign=NS(id=7, name="Search Lima"), ad_group=NS(id=5, name="Traumatologo"),
               ad_group_ad=NS(ad=ad, status=E("ENABLED"), ad_strength=E("AVERAGE"),
                              policy_summary=NS(approval_status=E("APPROVED"))))
        return [r]


def test_review_rates_texts_and_advises():
    src = Src()
    out = rsa.review(src, campaign_id="7")
    assert "campaign.id = 7" in src.queries[0] and "RESPONSIVE_SEARCH_AD" in src.queries[0]
    ad = out["ads"][0]
    assert ad["strength"] == "Promedio" and ad["last_30d"]["ctr_pct"] == 5.0 and ad["last_30d"]["cost"] == 25.0
    assert ad["headlines"][0] == {"text": "Traumatólogo en Lima", "pin": "HEADLINE_1", "label": "BEST",
                                  "rating": "Mejor"}
    adv = ad["advice"]
    assert adv["replace_first"] == {"headlines": ["Dolor de Rodilla"], "descriptions": ["Agenda por WhatsApp."]}
    assert adv["duplicates"] == ["¡Cita hoy!"] and adv["free_slots"] == {"headlines": 10, "descriptions": 2}
    assert out["by_strength"] == {"Promedio": 1} and "not a result" in out["rule"]
    assert adv["keywords_missing_in_headlines"] == ["especialista en columna"]  # plural and "en" ignored elsewhere
    assert adv["low_ad_relevance"] == ["especialista en columna"]
    assert ad["google_asks"] == [{"add": "HEADLINE", "count": 3}]
    assert any("columna" in n for n in adv["notes"])


def test_keyword_in_headlines_ignores_accents_plurals_and_small_words():
    hs = [{"text": "Traumatólogo en Lima"}, {"text": "Médico de Columna"}]
    assert rsa.in_headlines("traumatologos lima", hs) and rsa.in_headlines("medico columna", hs)
    assert not rsa.in_headlines("especialista en columna", hs) and not rsa.in_headlines("de la", hs)


def test_review_survives_missing_metrics_and_rejects_bad_ids():
    out = rsa.review(Src(fail_metrics=True))
    assert out["ads"][0]["last_30d"] is None and "metrics down" in out["metrics_error"]
    assert "keywords_error" in out and out["ads"][0]["advice"]["keywords_missing_in_headlines"] == []
    with pytest.raises(InputError, match="numeric"):
        rsa.review(Src(), ad_group_id="5 OR 1=1")


def test_policy_limited_texts_are_flagged():
    ad = {"headlines": [{"text": "Cura garantizada", "approval": "APPROVED_LIMITED"}], "descriptions": []}
    assert rsa.advice(ad)["policy_issues"] == ["Cura garantizada"]
    assert rsa.text_assets([asset("Cura", approval="APPROVED_LIMITED")])[0]["approval"] == "APPROVED_LIMITED"
