import json
from datetime import date, timedelta

import pytest
import responses
from responses import matchers

from vacho.errors import AuthError, BusyError, RateLimitError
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


STUMBLE = {"error": {"code": 2, "error_subcode": 1504044, "error_user_msg": "Se produjo un error inesperado."}}


@responses.activate
def test_a_stumble_on_metas_side_is_tried_again(dr):
    """0.60.2: Meta answers "unexpected error" (code 2) with HTTP 400; one hiccup must not stop a sync."""
    responses.get(BASE, status=400, json=STUMBLE)
    responses.get(BASE, json={"data": [ROW]})
    assert len(source().performance(dr)) == 1 and len(responses.calls) == 2


@responses.activate
def test_a_range_meta_cannot_take_is_asked_in_halves(dr):
    """0.60.2: every day once, none twice, when Meta only answers a week or less at a time."""
    def answer(req):
        tr = json.loads(req.params["time_range"])
        a, b = date.fromisoformat(tr["since"]), date.fromisoformat(tr["until"])
        if (b - a).days + 1 > 8:
            return 400, {}, json.dumps(STUMBLE)
        return 200, {}, json.dumps({"data": [{**ROW, "date_start": str(a + timedelta(days=i)),
                                              "date_stop": str(a + timedelta(days=i))} for i in range((b - a).days + 1)]})
    responses.add_callback(responses.GET, BASE, callback=answer)
    days = [r["date_start"] for r in source().raw(dr, "campaign", daily=True)]
    assert days == [str(dr.start + timedelta(days=i)) for i in range(30)]
    assert len(source().age_raw(dr)) == 30 and len(source().segment_raw(dr, "gender")) == 30


@responses.activate
def test_a_whole_period_is_never_added_up_from_halves(dr):
    responses.get(BASE, status=400, json=STUMBLE)
    with pytest.raises(BusyError, match="not your keys"):
        source().performance(dr)  # reach over the period: 4 tries, no halves
    assert len(responses.calls) == 4


@responses.activate
def test_when_meta_is_down_it_gives_up_soon(dr):
    responses.get(BASE, status=400, json=STUMBLE)
    with pytest.raises(BusyError):
        source().raw(dr, "campaign", daily=True)
    assert len(responses.calls) <= 24  # one path down to a single day, not every half


@responses.activate
def test_a_sync_leaves_out_the_day_meta_refuses_and_says_which(dr):
    """0.60.2: two syncs in a row died on the same week; one stuck day must not hide the months after it."""
    bad = dr.start + timedelta(days=11)

    def answer(req):
        tr = json.loads(req.params["time_range"])
        a, b = date.fromisoformat(tr["since"]), date.fromisoformat(tr["until"])
        if a <= bad <= b:
            return 400, {}, json.dumps(STUMBLE)
        return 200, {}, json.dumps({"data": [{**ROW, "date_start": str(a + timedelta(days=i))} for i in range((b - a).days + 1)]})
    responses.add_callback(responses.GET, BASE, callback=answer)
    src = source()
    with pytest.raises(BusyError):
        src.raw(dr, "campaign", daily=True)  # outside a sync nothing is left out in silence
    src.missed = {}
    assert len(src.raw(dr, "campaign", daily=True)) == 29 and src.missed == {"campaign": [bad]}


@responses.activate
def test_a_sync_with_meta_down_is_an_error_not_a_list_of_days(dr):
    responses.get(BASE, status=400, json=STUMBLE)
    src = source()
    src.missed = {}
    with pytest.raises(BusyError):
        src.raw(dr, "campaign", daily=True)


def meta_that_breaks(breaks):
    """Answers a row per day and campaign (c1, c2, c3), and stumbles when breaks(fields, campaigns, days) is true."""
    def answer(req):
        q = req.params
        tr = json.loads(q["time_range"])
        a, b = date.fromisoformat(tr["since"]), date.fromisoformat(tr["until"])
        ids = json.loads(q["filtering"])[0]["value"] if "filtering" in q else ["c1", "c2", "c3"]
        days = [a + timedelta(days=i) for i in range((b - a).days + 1)]
        if breaks(q["fields"].split(","), ids, days):
            return 400, {}, json.dumps(STUMBLE)
        return 200, {}, json.dumps({"data": [{**ROW, "campaign_id": c, "date_start": str(d)} for d in days for c in ids]})
    responses.add_callback(responses.GET, BASE, callback=answer)
    responses.get(BASE.replace("insights", "campaigns"), json={"data": [{"id": c} for c in ("c1", "c2", "c3")]})
    return source()


@responses.activate
def test_a_field_that_breaks_on_metas_side_is_left_out_not_the_data(dr):
    """0.60.2: the same vague error comes when one field breaks from some day on."""
    since = dr.start + timedelta(days=3)
    src = meta_that_breaks(lambda f, ids, days: "video_thruplay_watched_actions" in f and days[-1] >= since)
    src.missed = {}
    rows = src.raw(dr, "campaign", daily=True)
    assert len(rows) == 90 and src.missed == {} and src.refused == {"video_thruplay_watched_actions"}
    n = len(responses.calls)
    assert len(src.raw(dr, "adset", daily=True)) == 90 and len(responses.calls) == n + 1  # learnt: asked once


@responses.activate
@pytest.mark.parametrize("breaks, says", [
    (lambda f, ids, days: "action_values" in f, "estos campos: action_values."),
    (lambda f, ids, days: "c2" in ids, "esta campaña: c2."),
    (lambda f, ids, days: True, "cuenta entera"),
    (lambda f, ids, days: len(days) > 10, "14 días juntos no"),
    (lambda f, ids, days: len(f) > 12, "tamaño del pedido"),
    (lambda f, ids, days: False, "pasajero"),
])
def test_after_a_failed_sync_the_cause_is_named(dr, breaks, says):
    from vacho.meta_probe import MAX_CALLS, probe
    out = probe(meta_that_breaks(breaks), dr.end)
    assert says in out["conclusion"] and len(responses.calls) <= MAX_CALLS + 2
    text = json.dumps(out)
    assert "TiendaDemo" not in text and "tok" not in text  # ids and counts only
    if "pasajero" not in says:
        assert any("code 2" in x.get("error", "") for x in out["tests"])


# What Meta really sent on 2026-12-29: HTTP 400, code 2, and a body that is not clean JSON
UNAVAILABLE = ('{"error":{"message":"Service temporarily unavailable","code":2,"type":"OAuthException","error_subcode":1504044,'
               '"is_transient":false,"error_user_msg":"Se produjo un error inesperado.","error_user_title":"Error"}}')


@responses.activate
@pytest.mark.parametrize("status, body", [
    (400, UNAVAILABLE + UNAVAILABLE), (400, UNAVAILABLE[:-12]), (200, UNAVAILABLE), (200, '{"data":[{"spend":'), (503, "<html>"),
])
def test_a_hiccup_is_recognised_even_when_its_answer_arrives_broken(dr, status, body):
    responses.get(BASE, status=status, body=body)
    responses.get(BASE, json={"data": [ROW]})
    assert len(source().raw(dr, "campaign", daily=True)) == 1 and len(responses.calls) == 2


@responses.activate
def test_the_message_of_a_broken_answer_is_still_readable(dr):
    responses.get(BASE, status=400, body=UNAVAILABLE[:-12])
    with pytest.raises(BusyError) as exc:
        source().raw(dr, "campaign", daily=False)
    assert "Se produjo un error inesperado. (HTTP 400, code 2, subcode 1504044" in str(exc.value) and '"error"' not in str(exc.value)
