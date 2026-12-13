from types import SimpleNamespace as NS

import pytest
from google.api_core import exceptions as gexc

from vacho.errors import APIError, InputError
from vacho.sources.google_ads import GoogleAdsSource, build_query

from .conftest import NOSLEEP, FakeGAdsClient, FakeGAdsService, gads_row


def test_query_is_select_only_and_dated(dr):
    q = build_query(dr, "campaign", daily=False)
    assert q.startswith("SELECT ") and "BETWEEN '2026-11-01' AND '2026-11-30'" in q
    assert "segments.date," not in q.split("FROM")[0]
    assert "segments.date, " in build_query(dr, "campaign", daily=True)
    assert "FROM asset_group" in build_query(dr, "asset_group", False)
    with pytest.raises(InputError):
        build_query(dr, "keyword; DROP", False)


def test_normalizes_pmax_and_demand_gen(dr):
    svc = FakeGAdsService([[[
        gads_row("PMax_Ventas", "PERFORMANCE_MAX", 1000, 50000, 2000, 40, 8000),
        gads_row("DG_Awareness", "DEMAND_GEN", 300, 90000, 900, 0, 0, cid=2),
        gads_row("Paused_zero", "SEARCH", 0, 0, 0, 0, 0, cid=3),
    ]]])
    rows = GoogleAdsSource(FakeGAdsClient(svc), "123-456-7890").performance(dr)
    assert svc.queries[0][0] == "1234567890"
    assert len(rows) == 2  # all-zero row dropped
    pmax = rows[0]
    assert pmax.spend == 1000 and pmax.results == 40 and pmax.cost_per_result == 25
    assert pmax.extra["channel_type"] == "PERFORMANCE_MAX" and pmax.extra["roas"] == 8.0
    assert rows[1].cost_per_result is None  # no conversions → no CPA, not division by zero


class GoogleAdsException(Exception):  # same class name as the real one
    def __init__(self, code):
        self.failure = NS(errors=[NS(error_code=code, message="boom")])
        self.request_id = "req-1"


def test_retries_transient_grpc_error(dr):
    svc = FakeGAdsService([gexc.ServiceUnavailable("down"), [[gads_row("A", "SEARCH", 1, 1, 1, 1, 1)]]])
    assert len(GoogleAdsSource(FakeGAdsClient(svc), "1", sleep=NOSLEEP).performance(dr)) == 1


def test_quota_error_retried_then_clear_message(dr):
    svc = FakeGAdsService([GoogleAdsException("quota_error: RESOURCE_EXHAUSTED")] * 4)
    with pytest.raises(APIError, match=r"\[Google Ads\] Quota exhausted.*req-1"):
        GoogleAdsSource(FakeGAdsClient(svc), "1", sleep=NOSLEEP).performance(dr)
    assert len(svc.queries) == 4


def test_auth_error_not_retried(dr):
    svc = FakeGAdsService([GoogleAdsException("authorization_error: USER_PERMISSION_DENIED")])
    with pytest.raises(APIError, match="Hint"):
        GoogleAdsSource(FakeGAdsClient(svc), "1", sleep=NOSLEEP).performance(dr)
    assert len(svc.queries) == 1


def test_records_turn_real_google_enums_into_names(monkeypatch):
    """Google's enums are IntEnum (also ints): they must come out as names, not numbers.
    Built with real GoogleAdsRow protos, which the fakes elsewhere never exercised."""
    from google.ads.googleads.client import GoogleAdsClient
    from vacho.sources.google_ads import GoogleAdsSource

    real = GoogleAdsClient(credentials=None, developer_token="x", use_proto_plus=True)
    row = real.get_type("GoogleAdsRow")
    row.campaign.id = 7
    row.campaign.status = real.enums.CampaignStatusEnum.ENABLED
    row.campaign.advertising_channel_type = real.enums.AdvertisingChannelTypeEnum.SEARCH
    row.search_term_view.status = real.enums.SearchTermTargetingStatusEnum.ADDED
    row.metrics.cost_micros = 5_000_000
    row.metrics.search_impression_share = 0.2
    src = GoogleAdsSource(object(), "1234567890")
    monkeypatch.setattr(src, "_stream", lambda q: [row])
    out = src.records("SELECT campaign.id, campaign.status, campaign.advertising_channel_type, "
                      "search_term_view.status, metrics.cost_micros, metrics.search_impression_share "
                      "FROM search_term_view")[0]
    assert out == {"campaign.id": 7, "campaign.status": "ENABLED", "campaign.advertising_channel_type": "SEARCH",
                   "search_term_view.status": "ADDED", "metrics.cost_micros": 5_000_000,
                   "metrics.search_impression_share": 0.2}
