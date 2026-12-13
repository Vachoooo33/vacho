from datetime import date
from types import SimpleNamespace as NS

import pytest

from vacho.dates import DateRange

NOSLEEP = lambda s: None  # noqa: E731


@pytest.fixture
def dr():
    return DateRange(date(2026, 11, 1), date(2026, 11, 30), "custom")


# ---- GA4 fakes --------------------------------------------------------------
def ga4_response(dims, mets, rows, row_count=None):
    return NS(
        dimension_headers=[NS(name=d) for d in dims],
        metric_headers=[NS(name=m) for m in mets],
        rows=[NS(dimension_values=[NS(value=v) for v in r[:len(dims)]],
                 metric_values=[NS(value=str(v)) for v in r[len(dims):]]) for r in rows],
        row_count=len(rows) if row_count is None else row_count,
    )


class FakeGA4Client:
    def __init__(self, responses):
        self.responses, self.requests = list(responses), []

    def run_report(self, request):
        self.requests.append(request)
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


# ---- Google Ads fakes ---------------------------------------------------------
def gads_row(name, channel, cost, impr, clicks, conv, value, cid=1, currency="PEN", **extra):
    row = NS(
        customer=NS(currency_code=currency),
        campaign=NS(id=cid, name=name, status=NS(name="ENABLED"),
                    advertising_channel_type=NS(name=channel)),
        metrics=NS(cost_micros=int(cost * 1_000_000), impressions=impr, clicks=clicks,
                   conversions=conv, conversions_value=value),
        segments=NS(date=extra.get("date")),
    )
    for k, v in extra.items():
        if k != "date":
            setattr(row, k, v)
    return row


class FakeGAdsService:
    def __init__(self, batches_or_errors):
        self.queue, self.queries = list(batches_or_errors), []

    def search_stream(self, customer_id, query):
        self.queries.append((customer_id, query))
        r = self.queue.pop(0)
        if isinstance(r, Exception):
            raise r
        return [NS(results=b) for b in r]


class FakeGAdsClient:
    def __init__(self, service):
        self.service = service

    def get_service(self, name):
        assert name == "GoogleAdsService"
        return self.service
