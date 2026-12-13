from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

import responses

from vacho import attention as at
from vacho.sources.crm import RespondioSource

Z = ZoneInfo("America/Lima")
T0 = datetime(2026, 12, 8, 1, 0, tzinfo=Z).timestamp()  # Tue 01:00 Lima (madrugada)


def m(kind, t, text="", user=None):
    mid = int(t * 1e6)
    if kind == "contact":
        return {"messageId": mid, "traffic": "incoming", "sender": {"source": "contact"}, "message": {"text": text}}
    src = {"ai": "ai_agent", "human": "user", "echo": "echo", "bot": "workflow"}[kind]
    return {"messageId": mid, "traffic": "outgoing", "sender": {"source": src, "userId": user},
            "message": {"text": text}, "status": [{"value": "pending", "timestamp": int(t * 1000)}]}


def conv_a():  # handoff at 01:00, agent 7 answers 10:00; patient writes 10:30, agent 8 answers 10:40
    return [m("contact", T0 - 60, "hola"), m("ai", T0, "Precio S/100. En breve le brindamos los horarios"),
            m("human", T0 + 9 * 3600, "horarios", 7), m("contact", T0 + 9.5 * 3600, "el lunes"),
            m("contact", T0 + 9.6 * 3600, "porfa"), m("human", T0 + 9.5 * 3600 + 600, "listo", 8)]


def conv_b():  # handoff answered from the phone app; then the AI answers a question: not counted
    return [m("ai", T0, "En breve le brindamos los horarios"), m("echo", T0 + 120, "hola"),
            m("contact", T0 + 600, "?"), m("ai", T0 + 660, "respuesta")]


def conv_c():  # handoff never answered by a person
    return [m("ai", T0, "en breve LE BRINDAMOS los horarios")]


def test_waits_by_type_and_who_answered():
    w = at.waits(list(reversed(conv_a())))  # the API gives newest first
    assert [(x["type"], x["user"], round((x["end"] - x["start"]) / 60)) for x in w] == [
        ("handoff", 7, 540), ("reply", 8, 10)]
    b = at.waits(conv_b())
    assert [(x["type"], x["user"]) for x in b] == [("handoff", at.OUTSIDE)]
    assert at.waits(conv_c())[0]["end"] is None


def test_analyze_per_agent_shift_unanswered_and_range():
    convs = {1: conv_a(), 2: conv_b(), 3: conv_c(), 4: conv_a()}
    created = int(T0)
    contacts = [{"id": 1, "created_at": created, "assignee": {"id": 7}},
                {"id": 2, "created_at": created, "assignee": None},
                {"id": 3, "created_at": created, "assignee": {"id": 8}},
                {"id": 4, "created_at": created - 30 * 86400}]  # outside the range
    rep = at.analyze(contacts, convs.get, {7: "Agente 1", 8: "Agente 2"}, start=date(2026, 12, 1),
                     end=date(2026, 12, 10), now=T0 + 3 * 86400)
    assert rep["contacts"] == 3 and rep["waits"] == 3 and rep["sin_respuesta"] == 1
    a1 = rep["por_agente"]["Agente 1"]
    assert a1["derivacion"]["n"] == 1 and a1["derivacion"]["mediana_min"] == 540
    assert a1["por_turno"]["madrugada"]["n"] == 1
    assert rep["por_agente"]["Agente 2"]["respuesta"]["mediana_min"] == 10
    assert rep["por_agente"]["Agente 2"]["sin_respuesta"] == 1  # assigned now
    assert rep["mas_largas"][0]["contacto"] == 1 and rep["mas_largas"][0]["horas"] == 9.0
    # Recent unanswered waits (< 24 h) are not counted yet
    assert at.analyze(contacts[2:3], convs.get, {}, now=T0 + 3600)["sin_respuesta"] == 0


def test_report_has_no_message_text():
    rep = at.analyze([{"id": 1, "created_at": int(T0)}], {1: conv_a()}.get, {7: "Agente 1", 8: "Agente 2"},
                     start=date(2026, 12, 1), end=date(2026, 12, 10), now=T0 + 86400)
    md = at.markdown(rep, "clinica")
    assert "Agente 1" in md and "| 1 |" in md
    for txt in ("hola", "horarios disponibles", "el lunes", "porfa", "listo", "S/100"):
        assert txt not in md


def test_msg_time_falls_back_to_the_message_id():
    assert at.msg_time({"messageId": 1796872707894000}) == 1796872707.894
    assert at.msg_time({"messageId": "x"}) is None


@responses.activate
def test_respondio_users_and_messages_paginate():
    base = "https://api.respond.io/v2"
    responses.get(f"{base}/space/user", json={"items": [{"id": 7, "firstName": "Agente", "lastName": "1"}],
                                              "pagination": {"next": None}})
    url = f"{base}/contact/id:5/message/list"
    responses.get(url, json={"items": [{"messageId": 2}], "pagination": {"next": f"{url}?cursorId=2&limit=50"}})
    responses.get(url, json={"items": [{"messageId": 1}], "pagination": {"next": None}})
    src = RespondioSource("tok", sleep=lambda s: None)
    assert src.users() == {7: "Agente 1"}
    assert [x["messageId"] for x in src.messages(5)] == [2, 1]
    assert responses.calls[2].request.url.endswith("cursorId=2&limit=50") or "cursorId=2" in responses.calls[2].request.url


def test_reading_conversations_needs_a_written_authorisation():
    import pytest

    from vacho.config import Settings
    from vacho.errors import ConfigError

    today = date(2026, 12, 11)
    for raw, msg in ((None, "falta SENSITIVE_DATA_AUTH"), ("Ana", "mal escrito"),
                     ("Ana|31-01-2027", "mal escrito"), ("Ana|2026-12-10", "venció")):
        with pytest.raises(ConfigError, match=msg):
            Settings.from_values({"SENSITIVE_DATA_AUTH": raw}).require_sensitive_data(today)
    ok = Settings.from_values({"SENSITIVE_DATA_AUTH": " Ana P | 2027-01-31 "}).require_sensitive_data(today)
    assert ok["by"] == "Ana P" and ok["until"] == "2027-01-31" and ok["days_left"] == 51
    assert "DATOS SENSIBLES" in ok["reminder"] and "vence en" not in ok["reminder"]
    soon = Settings.from_values({"SENSITIVE_DATA_AUTH": "Ana|2026-12-20"}).require_sensitive_data(today)
    assert "vence en 9 días" in soon["reminder"]


def test_run_stops_before_reading_anything_without_authorisation():
    import pytest

    from vacho.config import Settings
    from vacho.errors import ConfigError

    class Reg:
        def settings(self, client):
            return Settings.from_values({"RESPONDIO_API_TOKEN": "x"}, client="c")

        def respondio(self, s):  # must never be reached
            raise AssertionError("conversations read without authorisation")

    with pytest.raises(ConfigError):
        at.run(Reg(), "c", date(2026, 12, 1), date(2026, 12, 10))


H = 3600


def test_week_metrics_first_reply_handoff_silence_and_followup():
    convs = [
        conv_a(),  # AI first at T0 and the patient writes after it; handoff 540 min
        [m("ai", T0, "hola"), m("bot", T0 + 13 * H, "seguimiento")],  # silent 3 days, followed up
        [m("ai", T0, "en breve le brindamos"), m("human", T0 + 600, "hola")],  # silent, no follow-up
        conv_c(),  # handoff never answered
    ]
    w = at.week_metrics(convs, now=T0 + 3 * 86400)
    assert w["contacts"] == 4 and w["first_reply_pct"] == 25
    assert w["handoffs"] == 2 and w["handoff_median"] == round((540 + 10) / 2, 1)
    assert w["handoff_over1h_pct"] == 50 and w["unanswered"] == 1
    # silences: conv_a's last reply, conv 2, conv 3, conv_c → only conv 2 has a later outgoing message
    assert w["silences"] == 4 and w["followed_pct"] == 25
    assert at.week_metrics([])["first_reply_pct"] is None


def test_silences_count_contacts_once_and_skip_the_ones_that_booked():
    many = [m("ai", T0, "hola"), m("contact", T0 + 30 * H, "ok"), m("bot", T0 + 31 * H, "?"),
            m("bot", T0 + 45 * H, "seguimiento")]  # two silences in one conversation, the 2nd followed
    quiet = [m("ai", T0, "hola")]
    w = at.week_metrics([many, quiet], now=T0 + 4 * 86400)
    assert w["silences"] == 2 and w["followed_pct"] == 50  # contacts, not pauses
    w = at.week_metrics([many, quiet], now=T0 + 4 * 86400, booked=[False, True])
    assert w["silences"] == 1 and w["followed_pct"] == 100 and w["contacts"] == 2


def test_recontacts_and_reactivated():
    burst = [m("ai", T0, "hola"), m("ai", T0 + 60, "opciones")]               # bot burst: not a re-contact
    back = [m("ai", T0, "hola"), m("human", T0 + 3 * H, "¿sigues ahí?"), m("contact", T0 + 4 * H, "sí")]
    gone = [m("ai", T0, "hola"), m("contact", T0 + H, "info"), m("human", T0 + 2 * H, "precio"),
            m("human", T0 + 5 * H, "¿te separo un horario?")]                  # re-contacted, no answer
    answered = [m("contact", T0, "hola"), m("human", T0 + 3 * H, "hola")]      # a reply, not a re-contact
    w = at.week_metrics([burst, back, gone, answered], now=T0 + 3 * 86400)
    assert w["recontacted"] == 2 and w["reactivated_pct"] == 50
    assert at.week_metrics([burst], now=T0 + 86400)["reactivated_pct"] is None


def test_weeks_due_backfill_refresh_and_final():
    today = date(2026, 12, 16)  # Wed; last complete week ends Sun 12-13
    assert at.weeks_due({}, today) == [date(2026, 11, 22), date(2026, 11, 29), date(2026, 12, 6), date(2026, 12, 13)]
    stored = {date(2026, 11, 22): {"final": True, "computed": date(2026, 12, 1)},
              date(2026, 11, 29): {"final": True, "computed": date(2026, 12, 8)},
              date(2026, 12, 6): {"final": False, "computed": date(2026, 12, 13)},   # now 10 days old → final
              date(2026, 12, 13): {"final": False, "computed": date(2026, 12, 15)}}  # refreshed yesterday
    assert at.weeks_due(stored, today, metrics_from=date(2026, 1, 1)) == [date(2026, 12, 6)]
    # weeks computed before the metrics changed (0.33.1) are recomputed once, even if final
    assert at.weeks_due(stored, today, metrics_from=date(2026, 12, 14)) == [
        date(2026, 11, 22), date(2026, 11, 29), date(2026, 12, 6)]


def test_weekly_groups_contacts_by_creation_week():
    tue = int(T0)  # Tue 12-08 → week ending 12-13
    contacts = [{"id": 1, "created_at": tue}, {"id": 2, "created_at": tue - 7 * 86400},
                {"id": 3, "created_at": tue - 21 * 86400}]  # not asked for
    convs = {1: conv_a(), 2: conv_c(), 3: conv_a()}
    out = at.weekly(contacts, convs.get, [date(2026, 12, 6), date(2026, 12, 13)], now=T0 + 3 * 86400)
    assert out[date(2026, 12, 13)]["contacts"] == 1 and out[date(2026, 12, 6)]["unanswered"] == 1
    seen = []
    at.weekly(contacts, convs.get, [date(2026, 12, 6), date(2026, 12, 13)], now=T0 + 3 * 86400,
              progress=seen.append, workers=2)
    booked = at.weekly(contacts, convs.get, [date(2026, 12, 13)], now=T0 + 3 * 86400, booked_ids={"1"})
    assert booked[date(2026, 12, 13)]["silences"] == 0
