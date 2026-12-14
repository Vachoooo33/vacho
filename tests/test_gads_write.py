from types import SimpleNamespace as NS

import pytest
from google.ads.googleads.client import GoogleAdsClient

from vacho.config import ClientConfigs
from vacho.errors import ConfigError, GuardrailError, InputError
from vacho.writes.changelog import Changelog
from vacho.writes.gads_write import GoogleAdsWriter

REAL = GoogleAdsClient(credentials=None, developer_token="x", use_proto_plus=True)
E = lambda name: NS(name=name)  # noqa: E731  enum-like value


class Svc:
    def __init__(self, gc):
        self.gc = gc

    def search_stream(self, customer_id, query):
        self.gc.queries.append(query)
        return [NS(results=self.gc.answer(query))]

    def ad_group_path(self, c, a):
        return f"customers/{c}/adGroups/{a}"

    def campaign_path(self, c, a):
        return f"customers/{c}/campaigns/{a}"

    def ad_group_criterion_path(self, c, a, k):
        return f"customers/{c}/adGroupCriteria/{a}~{k}"

    def _mutate(self, request):
        self.gc.sent.append(request)
        if self.gc.reject:
            raise RuntimeError("POLICY_FINDING: health")
        n = len(request.operations)
        return NS(results=[NS(resource_name=f"x~{900 + i}") for i in range(n)])

    mutate_ad_group_criteria = mutate_campaign_criteria = mutate_campaign_budgets = mutate_campaigns = _mutate


class FakeGC:
    """Real request/operation types and enums; fake network."""

    def __init__(self, channel="SEARCH", existing=(), status="ENABLED"):
        self.channel, self.existing, self.status = channel, existing, status
        self.queries, self.sent, self.reject = [], [], False
        self.enums = REAL.enums

    def get_type(self, name):
        return REAL.get_type(name)

    def copy_from(self, a, b):
        REAL.copy_from(a, b)

    def get_service(self, name):
        return Svc(self)

    def answer(self, q):
        camp = NS(id=7, name="Search Lima", status=E("ENABLED"), advertising_channel_type=E(self.channel))
        if "FROM ad_group WHERE" in q:
            return [NS(ad_group=NS(id=5, name="Electricista", status=E("ENABLED")), campaign=camp)]
        if "FROM campaign WHERE" in q:
            return [NS(campaign=camp)]
        if "criterion_id =" in q:
            return [NS(ad_group_criterion=NS(keyword=NS(text="corte de luz", match_type=E("BROAD")),
                                             status=E(self.status), negative=False))]
        if "keyword.text" in q:
            crit = [NS(keyword=NS(text=t, match_type=E(m)), negative=n) for t, m, n in self.existing]
            key = "ad_group_criterion" if "FROM ad_group_criterion" in q else "campaign_criterion"
            return [NS(**{key: c}) for c in crit]
        return []


@pytest.fixture
def log(tmp_path):
    return Changelog(tmp_path / "changes.csv")


def W(log, gc=None, max_daily=50):
    return GoogleAdsWriter(gc or FakeGC(), "123-456-7890", log, "cliente_demo", max_daily)


def test_dry_run_is_validate_only_and_not_logged(log):
    gc = FakeGC()
    out = W(log, gc).add_keywords("5", ["electricista lima", "Electricista  Lima"])
    assert out["ok"] and out["dry_run"] and out["preview"]["to_add"] == ["electricista lima"]
    assert gc.sent[0].validate_only is True and len(gc.sent[0].operations) == 1
    assert not log.path.exists()


def test_execute_needs_confirm_and_reason(log):
    gc = FakeGC()
    with pytest.raises(GuardrailError, match="confirm=True"):
        W(log, gc).add_keywords("5", ["a b"], dry_run=False)
    with pytest.raises(GuardrailError, match="reason"):
        W(log, gc).add_keywords("5", ["a b"], dry_run=False, confirm=True)
    assert not gc.sent


def test_execute_logs_each_keyword(log):
    gc = FakeGC()
    out = W(log, gc).add_keywords("5", ["electricista lima", "pozo a tierra"], dry_run=False, confirm=True,
                                  reason="terminos que convierten")
    assert out["executed"] and gc.sent[0].validate_only is False
    rows = log.rows()
    assert [r["after"] for r in rows] == ["electricista lima", "pozo a tierra"]
    assert {r["platform"] for r in rows} == {"google_ads"} and rows[0]["status"] == "executed"


def test_only_search_campaigns(log):
    with pytest.raises(GuardrailError, match="Search"):
        W(log, FakeGC(channel="PERFORMANCE_MAX")).add_campaign_negatives("7", ["gratis"])


def test_duplicates_are_skipped(log):
    gc = FakeGC(existing=[("gratis", "PHRASE", True)])
    out = W(log, gc).add_campaign_negatives("7", ["Gratis"])
    assert out["note"] == "Nothing new to add." and not gc.sent


def test_daily_cap(log):
    gc = FakeGC()
    W(log, gc, max_daily=2).add_keywords("5", ["a", "b"], dry_run=False, confirm=True, reason="x")
    with pytest.raises(GuardrailError, match="Daily limit"):
        W(log, gc, max_daily=2).add_keywords("5", ["c"], dry_run=False, confirm=True, reason="x")


def test_rejection_is_reported_and_logged(log):
    gc = FakeGC()
    gc.reject = True
    out = W(log, gc).add_keywords("5", ["cirugia"], dry_run=False, confirm=True, reason="x")
    assert out["ok"] is False and "POLICY" in out["google_says"]
    assert log.rows()[0]["status"] == "failed"


def test_status_pause_only_no_remove(log):
    gc = FakeGC()
    with pytest.raises(GuardrailError, match="removing"):
        W(log, gc).set_keyword_status("5", "33", "REMOVED")
    out = W(log, gc).set_keyword_status("5", "33", "PAUSED")
    op = gc.sent[0].operations[0]
    assert out["ok"] and op.update.resource_name.endswith("5~33") and "status" in op.update_mask.paths


def test_bad_input(log):
    with pytest.raises(InputError):
        W(log).add_keywords("5", ["promo!!"])
    with pytest.raises(InputError):
        W(log).add_keywords("abc", ["x"])
    with pytest.raises(InputError):
        W(log).add_keywords("5", [f"k{i}" for i in range(21)])


def test_allow_list_has_no_budget_or_bid_calls():
    assert set(GoogleAdsWriter.REQUESTS) == {"mutate_ad_group_criteria", "mutate_campaign_criteria"}


def test_write_flag_is_client_only(tmp_path, monkeypatch):
    monkeypatch.delenv("VACHO_ENABLE_WRITES", raising=False)
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("VACHO_ENABLE_WRITES=true\nGOOGLE_ADS_ENABLE_WRITES=true\n")
    (tmp_path / "clients/a.env").write_text("GOOGLE_ADS_CUSTOMER_ID=1234567890\n")
    (tmp_path / "clients/b.env").write_text("GOOGLE_ADS_CUSTOMER_ID=1234567890\nGOOGLE_ADS_ENABLE_WRITES=true\n")
    cfg = ClientConfigs(tmp_path)
    assert cfg.settings("a").gads_enable_writes is False
    assert cfg.settings("b").gads_enable_writes is True
    with pytest.raises(ConfigError):
        cfg.settings("a").require_google_ads_writes()


def test_policy_details_reach_the_user():
    from vacho.writes.gads_write import _error_text
    err = NS(error_code="policy_finding_error: POLICY_FINDING", message="A policy was violated.",
             details=NS(policy_violation_details=None, policy_finding_details=NS(
                 policy_topic_entries=[NS(topic="HEALTH_IN_PERSONALIZED_ADS")])),
             trigger=NS(string_value="consulta en sede sur"))
    txt = _error_text(NS(failure=NS(errors=[err])))
    assert "HEALTH_IN_PERSONALIZED_ADS" in txt and "consulta en sede sur" in txt
