import pytest
from google.api_core import exceptions as gexc

from vacho.errors import AuthError, InputError
from vacho.sources.ga4 import GA4Source, resolve_dimensions

from .conftest import NOSLEEP, FakeGA4Client, ga4_response

DIMS = ["sessionSource", "sessionMedium", "sessionCampaignName"]
METS = ["sessions", "totalUsers", "keyEvents"]


def test_paginates_with_offset(dr):
    page1 = ga4_response(DIMS, METS, [["facebook", "paid", "TiendaDemo_Navidad_WA", 100, 90, 5]], row_count=2)
    page2 = ga4_response(DIMS, METS, [["google", "cpc", "Search_Brand", 50, 45, 3]], row_count=2)
    client = FakeGA4Client([page1, page2])
    rows = GA4Source(client, "123", sleep=NOSLEEP).performance(dr)
    assert [r.campaign for r in rows] == ["TiendaDemo_Navidad_WA", "Search_Brand"]
    assert rows[0].spend is None and rows[0].results == 5 and rows[0].extra["sessions"] == 100
    assert [r["offset"] for r in client.requests] == [0, 1]
    assert client.requests[0]["property"] == "properties/123"


def test_key_event_breakdown_metrics(dr):
    mets = METS + ["keyEvents:generate_lead"]
    client = FakeGA4Client([ga4_response(DIMS, mets, [["fb", "paid", "X", 10, 9, 2, 1]])])
    row = GA4Source(client, "123", ["generate_lead"]).performance(dr)[0]
    assert row.extra["keyEvents:generate_lead"] == 1
    assert {"name": "keyEvents:generate_lead"} in client.requests[0]["metrics"]


def test_retries_quota_then_succeeds(dr):
    client = FakeGA4Client([gexc.ResourceExhausted("quota"), ga4_response(DIMS, METS, [])])
    assert GA4Source(client, "123", sleep=NOSLEEP).performance(dr) == []


def test_permission_denied_has_hint(dr):
    client = FakeGA4Client([gexc.PermissionDenied("no access")])
    with pytest.raises(AuthError, match="service account"):
        GA4Source(client, "123", sleep=NOSLEEP).performance(dr)


def test_dimension_aliases_and_validation():
    assert resolve_dimensions(["source", "medium", "date"]) == ["sessionSource", "sessionMedium", "date"]
    with pytest.raises(InputError):
        resolve_dimensions(["drop table;"])


def test_totals_without_impressions_has_no_ctr():
    """GA4 rows have sessions but no impressions: totals() must not crash and CTR is None, not 0."""
    from vacho.schema import PerfRow, totals
    rows = [PerfRow("ga4", "google / cpc", "2026-12-08", None, None, 151, 10.0),
            PerfRow("ga4", "(direct) / (none)", "2026-12-08", None, None, 100, 0.0)]
    t = totals(rows)
    assert t["ctr_pct"] is None and t["results"] == 10.0 and t["spend"] is None
    meta = [PerfRow("meta", "c", "2026-12-08", 10.0, 1000, 25, 2.0)]
    assert totals(meta)["ctr_pct"] == 2.5
