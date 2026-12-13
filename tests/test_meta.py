import json

import pytest
import responses
from responses import matchers

from vacho.errors import AuthError, RateLimitError
from vacho.sources.meta import MetaSource
from vacho.sources.meta_http import MetaReadClient

from .conftest import NOSLEEP

BASE = "https://graph.facebook.com/v24.0/act_123/insights"
ROW = {
    "account_currency": "PEN", "campaign_id": "1", "campaign_name": "TiendaDemo_Navidad_WA",
    "spend": "500.00", "impressions": "100000", "reach": "40000", "frequency": "2.5",
    "cpm": "5.0", "ctr": "1.2", "cpc": "0.42", "clicks": "1200", "inline_link_clicks": "900",
    "actions": [{"action_type": "onsite_conversion.messaging_conversation_started_7d", "value": "80"},
                {"action_type": "lead", "value": "20"},
                {"action_type": "link_click", "value": "900"}],
    "cost_per_action_type": [{"action_type": "lead", "value": "25"}],
    "date_start": "2026-11-01", "date_stop": "2026-11-30",
}


def source():
    client = MetaReadClient("tok", app_secret="sec", sleep=NOSLEEP)
    return MetaSource(client, "act_123", ["onsite_conversion.messaging_conversation_started_7d", "lead"])


@responses.activate
def test_normalizes_and_paginates(dr):
    nxt = "https://graph.facebook.com/v24.0/act_123/insights?after=abc"
    responses.get(BASE, json={"data": [ROW], "paging": {"next": nxt}})
    responses.get(nxt, json={"data": [{**ROW, "campaign_name": "Second", "spend": "100"}]})
    rows = source().performance(dr, "campaign")
    assert len(rows) == 2
    r = rows[0]
    assert r.platform == "meta" and r.spend == 500 and r.results == 100
    assert r.cost_per_result == 5.0
    assert r.date == "2026-11-01/2026-11-30"
    assert r.extra["reach"] == 40000 and r.extra["messaging_conversations_started"] == 80
    sent = responses.calls[0].request.params
    assert sent["time_increment"] == "all_days" and "appsecret_proof" in sent
    assert json.loads(sent["time_range"]) == {"since": "2026-11-01", "until": "2026-11-30"}


@responses.activate
def test_adset_level_requests_adset_fields(dr):
    responses.get(BASE, json={"data": [{**ROW, "adset_id": "9", "adset_name": "Lima 25-44"}]},
                  match=[matchers.query_param_matcher({"level": "adset"}, strict_match=False)])
    r = source().performance(dr, "adset")[0]
    assert r.entity_name == "Lima 25-44" and r.level == "adset"
    assert "adset_name" in responses.calls[0].request.params["fields"]


@responses.activate
def test_retries_on_throttle_then_succeeds(dr):
    responses.get(BASE, status=400, json={"error": {"code": 17, "message": "User request limit reached"}})
    responses.get(BASE, json={"data": [ROW]})
    assert len(source().performance(dr)) == 1
    assert len(responses.calls) == 2


@responses.activate
def test_throttle_exhausted_raises_rate_limit(dr):
    for _ in range(4):
        responses.get(BASE, status=400, json={"error": {"code": 80004, "message": "too many calls"}})
    with pytest.raises(RateLimitError, match=r"\[Meta\].*too many calls"):
        source().performance(dr)


@responses.activate
def test_expired_token_is_auth_error_not_retried(dr):
    responses.get(BASE, status=400, json={"error": {"code": 190, "message": "Session expired"}})
    with pytest.raises(AuthError, match="Hint"):
        source().performance(dr)
    assert len(responses.calls) == 1


def test_read_client_has_no_write_methods():
    c = MetaReadClient("tok")
    assert not any(hasattr(c, m) for m in ("post", "delete", "put", "patch"))
