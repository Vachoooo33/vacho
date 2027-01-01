"""0.61: what a whole month taught: permissions first, rehearsal with Meta, a stop that arrives, waiting out the limit,
the client's text rules and the comparison with last month. No network."""
import json
import os
import time

import pytest

from .test_launch import BriefMeta, FakeGoogle, FakeMeta, Resp, home, reg, sheet  # noqa: F401 - `home` is a fixture
from vacho import copy_rules, launch as la, launch_access, launch_compare, launch_guard as lg
from vacho.errors import APIError, ConfigError, GuardrailError, InputError, RateLimitError

GO = dict(execute=True, confirm=True, reason="enero")
DEV = {"error": {"message": "La publicación se creó con una app en modo de desarrollo", "code": 100, "error_subcode": 1885183}}
NOPAGE = {"error": {"message": "Necesitas acceso para crear anuncios para esta página.", "code": 100,
                    "error_subcode": 1487202}}
LIMIT = {"error": {"message": "User request limit reached", "code": 17, "error_subcode": 2446079}}


class Graph:
    """A little Graph API: answers reads from `data`, refuses writes as told and remembers them."""
    def __init__(self, data=None, refuse=None):
        self.data, self.refuse, self.posts, self.headers = data or {}, refuse or (lambda url, d: None), [], {}

    def get(self, url, params=None, timeout=None):
        path = url.split("/v24.0/", 1)[1]
        hit = self.data.get(path, {})
        return Resp(hit["error_is"], 400) if "error_is" in hit else Resp(hit)

    def post(self, url, data=None, files=None, timeout=None):
        path = url.split("/v24.0/", 1)[1]
        self.posts.append((path, data))
        no = self.refuse(path, data)
        r = Resp(no, 400) if no else Resp({"id": "800", "success": True})
        r.headers, r.text = self.headers, ""
        return r

    def created(self):
        return [p for p, d in self.posts if "execution_options" not in d]


def client(graph, sleeps=None, stop=None):
    return la.LaunchClient("w", None, "v24.0", "act_868", session=graph, stop_file=stop,
                           sleep=(sleeps if sleeps is not None else []).append)


@pytest.fixture(autouse=True)
def _resp_headers(monkeypatch):
    monkeypatch.setattr(Resp, "headers", {}, raising=False)
    monkeypatch.setattr(Resp, "text", "", raising=False)


# ---- limit and stop ---------------------------------------------------------------------------------------

def test_a_limited_write_waits_and_goes_on():
    left = [2]

    def refuse(path, d):
        left[0] -= 1
        return LIMIT if left[0] >= 0 else None
    sleeps = []
    c = client(Graph(refuse=refuse), sleeps)
    assert c.create_ad("A", "6", "8") == "800"
    assert sum(sleeps) == 60 + 120 == c.waited and max(sleeps) <= 15  # short stretches: a stop is obeyed while waiting


def test_it_gives_up_before_waiting_forever():
    sleeps = []
    g = Graph(refuse=lambda p, d: LIMIT)
    with pytest.raises(RateLimitError):
        client(g, sleeps).create_ad("A", "6", "8")
    assert len(g.posts) == 4 and sum(sleeps) <= la.MAX_WAIT


def test_it_slows_down_when_the_account_is_near_its_limit():
    g, sleeps = Graph(), []
    g.headers = {"X-Business-Use-Case-Usage": json.dumps({"868": [{"call_count": 93, "total_time": 10}]})}
    c = client(g, sleeps)
    c.create_ad("A", "6", "8")
    assert not sleeps
    c.create_ad("B", "6", "8")
    assert sum(sleeps) == 30


def test_stop_order_ends_old_runs_and_not_new_ones(tmp_path):
    stop = lg.stop_path(tmp_path)
    g = Graph()
    old = client(g, stop=stop)
    old.started = time.time() - 60
    assert lg.stop(tmp_path)["stopped"]
    with pytest.raises(lg.LaunchStopped, match="sin duplicar"):
        old.create_ad("A", "6", "8")
    assert not g.posts
    os.utime(stop, (time.time() - 5, time.time() - 5))
    assert client(g, stop=stop).create_ad("A", "6", "8") == "800"


def test_stop_in_the_middle_saves_and_resumes(home):
    class Stopped(FakeMeta):
        def create_ad(self, *a):
            if any(c[0] == "ad" for c in self.calls):
                raise lg.LaunchStopped("Paré porque lo pediste", platform="Meta")
            return super().create_ad(*a)
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=Stopped(), **GO)
    assert r["stopped"] and len(r["created"]) == 1
    assert [c["result"] for c in r["rows"] if c["ready"]] == ["creado en pausa", "pendiente: lo paraste"]
    m = FakeMeta()
    again = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, **GO)
    assert [c[1] for c in m.calls if c[0] == "ad"] == ["Progreso"] and len(again["created"]) == 2


def test_cut_right_after_copying_finishes_name_and_budget(home, monkeypatch):
    """The copied ad set must not stay with last month's budget when the run is cut before setting it."""
    from datetime import date
    from vacho import brief, portal_plan
    monkeypatch.setattr(portal_plan, "current",
                        lambda reg, client, month: ({"total": 15000, "platforms": {"meta": 11000}}, None))
    brief.save(reg(home), "cd", "2026-12", {"mode": "copy", "source_adset_id": "600", "adset_name": "DIC | Wave15",
                                            "daily_budget": 300, "previous": "pause"}, meta=BriefMeta(),
               today=date(2026, 12, 12))

    class Cut(BriefMeta):
        def rename(self, oid, name):
            raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt):
        la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=Cut(), **GO)
    m = BriefMeta()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, **GO)
    assert ("rename", "600", "DIC | Wave15") in m.calls and ("budget", "600", 30000) in m.calls and r["created"]
    assert not any(c[0] == "copy" for c in m.calls)
    st = json.loads(la.state_path(home, "cd", "2026-12").read_text())
    assert "setup" not in st and st["budget_set"]


def _brief(home, monkeypatch):
    from datetime import date
    from vacho import brief, portal_plan
    monkeypatch.setattr(portal_plan, "current",
                        lambda reg, client, month: ({"total": 15000, "platforms": {"meta": 11000}}, None))
    brief.save(reg(home), "cd", "2026-12", {"mode": "copy", "source_adset_id": "600", "adset_name": "DIC | Wave15",
                                            "daily_budget": 300, "previous": "pause"}, meta=BriefMeta(),
               today=date(2026, 12, 12))


def test_a_budget_meta_refused_once_is_finished_later(home, monkeypatch):
    """The ads were created; with nothing left to create, the next run still fixes the budget."""
    _brief(home, monkeypatch)

    class Refused(BriefMeta):
        def set_copy_budget(self, adset_id, minor):
            raise APIError("unexpected", platform="Meta")
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=Refused(), **GO)
    assert r["created"] and any("presupuesto del mes pasado" in q for q in r["questions"])
    m = BriefMeta()
    m.existing |= {"Demo producto", "Progreso"}
    la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, **GO)
    assert [c for c in m.calls if c[0] in ("copy", "ad", "budget")] == [("budget", "600", 30000)]
    assert "setup" not in json.loads(la.state_path(home, "cd", "2026-12").read_text())


def test_a_copy_whose_answer_was_lost_is_found_not_repeated(home, monkeypatch):
    from datetime import datetime, timezone
    from vacho.errors import LostAnswer
    _brief(home, monkeypatch)
    born = [{"id": "6999", "name": "Hecho a mano", "source_adset_id": "600", "status": "ACTIVE",
             "created_time": "2099-01-01T00:00:00+0000"}]  # someone's own duplicate, already on

    class Lost(BriefMeta):
        def __init__(self, lose=False):
            super().__init__()
            self.lose, real = lose, self.read.get_all
            self.read.get_all = lambda path, params: born if "source_adset_id" in str(params.get("fields")) else \
                real(path, params)

        def copy_adset(self, adset_id, start, end):
            self.calls.append(("copy", adset_id))
            born.append({"id": "7001", "name": "Noviembre - Copia", "source_adset_id": adset_id,
                         "created_time": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000")})
            raise LostAnswer("timeout", platform="Meta")
    with pytest.raises(APIError):
        la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=Lost(), **GO)
    m = Lost()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, **GO)
    assert len(born) == 2 and r["created"] and ("budget", "7001", 30000) in m.calls
    assert ("rename", "7001", "DIC | Wave15") in m.calls


def test_a_stop_given_while_reading_the_tracker_counts(home, monkeypatch):
    made = []

    class Client(FakeMeta):
        def __init__(self, *a, stop_file=None, **k):
            super().__init__()
            self.started, self.stop_file = time.time() + 60, stop_file
            made.append(self)
    monkeypatch.setattr(la, "LaunchClient", Client)
    before = time.time()
    la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), **GO)
    assert before - 1 <= made[0].started <= time.time() and made[0].stop_file == lg.stop_path(home)


def test_a_damaged_state_is_never_taken_as_nothing_done(home):
    p = la.state_path(home, "cd", "2026-12")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"adset": "600", "ro')
    m = FakeMeta()
    with pytest.raises(ConfigError, match="dañado"):
        la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, **GO)
    assert not m.calls


def test_two_runs_starting_together_only_one_goes(tmp_path):
    import threading
    go, got = threading.Barrier(6), []

    def one():
        go.wait()
        try:
            with lg.only_one(tmp_path, "cd", "x"):
                got.append("in")
                done.wait(5)
        except GuardrailError:
            got.append("no")
            if got.count("no") == 5:
                done.set()
    done = threading.Event()
    runs = [threading.Thread(target=one) for _ in range(6)]
    [t.start() for t in runs]
    [t.join() for t in runs]
    assert sorted(got) == ["in"] + ["no"] * 5


def test_only_one_launch_at_a_time(tmp_path):
    with lg.only_one(tmp_path, "cd", "lanzamiento"):
        assert lg.running(tmp_path)[0]["client"] == "cd"
        with pytest.raises(GuardrailError, match="--parar"):
            with lg.only_one(tmp_path, "cd", "otro"):
                pass
        with lg.only_one(tmp_path, "otro", "x"):
            assert len(lg.running(tmp_path)) == 2
        assert not lg.stop(tmp_path, wait=1, sleep=lambda s: None)["stopped"]
    assert lg.running(tmp_path) == []
    dead = tmp_path / "launch/cd/EN_CURSO.json"  # the process died without cleaning up: it stops counting
    dead.write_text(json.dumps({"client": "cd", "what": "x", "beat": time.time() - 90}))
    with lg.only_one(tmp_path, "cd", "nuevo"):
        pass


# ---- permissions --------------------------------------------------------------------------------------------

def good():
    return {"act_868": {"name": "Cuenta", "account_status": 1},
            "me/assigned_pages": {"data": [{"id": "111", "name": "Mi página", "tasks": ["ADVERTISE", "ANALYZE"]}]},
            "act_868/promote_pages": {"data": [{"id": "111"}]},
            "act_868/instagram_accounts": {"data": [{"id": "222", "username": "x"}]},
            "act_868/adsets": {"data": [{"id": "500", "destination_type": "WHATSAPP", "created_time": "2026-11-05"}]}}


def checks(out):
    return {c["check"]: c["status"] for c in out["checks"]}


def test_access_all_good_creates_nothing(home):
    g = Graph(good())
    out = launch_access.check(reg(home), "cd", client(g))
    assert out["ready"] and set(checks(out).values()) == {"ok"}
    assert [p for p, _ in g.posts] == ["act_868/adcreatives", "act_868/ads"] and not g.created()


def test_access_page_in_another_portfolio(home):
    data = good()
    data["me/assigned_pages"] = {"data": [{"id": "999", "name": "Otra"}]}
    data["act_868/promote_pages"] = {"data": []}
    out = launch_access.check(reg(home), "cd", client(Graph(data, lambda p, d: NOPAGE)))
    page = next(c for c in out["checks"] if c["check"] == "página")
    assert not out["ready"] and "otro portafolio" in page["steps"][0] and "Assign partners" in page["steps"][1]
    assert page["link"].startswith("https://business.facebook.com/settings/")
    out = launch_access.check(reg(home), "cd", client(Graph(data)))  # Meta takes the whole test ad: its list was short
    page = next(c for c in out["checks"] if c["check"] == "página")
    assert out["ready"] and page["status"] == "ok" and "anuncio de prueba" in page["msg"] and "steps" not in page
    data["act_868/promote_pages"] = {"data": [{"id": "111"}]}  # the account sees it: only the user's access is missing
    data["act_868/adsets"] = {"data": []}  # and there is no ad set to test a whole ad with
    page = next(c for c in launch_access.check(reg(home), "cd", client(Graph(data)))["checks"] if c["check"] == "página")
    assert page["status"] == "warn" and "System users" in page["steps"][0]


def test_access_app_in_development(home):
    g = Graph(good(), lambda p, d: DEV if p.endswith("/ads") else None)
    out = launch_access.check(reg(home), "cd", client(g))
    app = next(c for c in out["checks"] if c["check"] == "app publicada")
    assert app["status"] == "error" and any("Privacy policy" in x for x in app["steps"]) and "desarrollo" in out["in_words"]


def test_access_names_what_is_missing_in_the_env(home):
    env = home / "clients/cd.env"
    env.write_text("META_AD_ACCOUNT_ID=act_868\nMETA_ACCESS_TOKEN=r\n")
    out = launch_access.check(reg(home), "cd")
    msg = out["checks"][0]["msg"]
    assert not out["ready"] and all(k in msg for k in ("META_LAUNCH_ENABLED", "META_PAGE_ID", "META_WRITE_ACCESS_TOKEN"))


def test_access_offers_the_page_and_instagram_it_can_use(home):
    env = home / "clients/cd.env"
    env.write_text("META_AD_ACCOUNT_ID=act_868\nMETA_ACCESS_TOKEN=r\nMETA_WRITE_ACCESS_TOKEN=w\n")
    out = launch_access.check(reg(home), "cd", client(Graph(good())))
    assert any("META_PAGE_ID=111" in x for x in out["checks"][0]["steps"])
    env.write_text(env.read_text() + "META_LAUNCH_ENABLED=true\nMETA_PAGE_ID=111\n")
    ig = next(c for c in launch_access.check(reg(home), "cd", client(Graph(good())))["checks"] if c["check"] == "instagram")
    assert ig["status"] == "warn" and ig["steps"] == ["@x → META_IG_USER_ID=222"]


def test_an_error_never_shows_the_key():
    """A dropped connection quotes the address, and Meta's reads carry the key in it."""
    said = str(APIError("Max retries exceeded with url: /v24.0/act_1?fields=id&access_token=abc123&limit=5 (x) "
                        "EAABsbCS1234567890", platform="Meta"))
    assert "abc123" not in said and "EAAB" not in said and "limit=5" in said and "fields=id" in said


def test_page_without_permission_stops_at_the_first_piece(home):
    class NoPage(FakeMeta):
        def create_ad(self, *a):
            self.calls.append(("ad_try",))
            raise APIError("Necesitas acceso para crear anuncios para esta página (code 100, subcode 1487202)",
                           platform="Meta")
    m = NoPage()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, **GO)
    assert len([c for c in m.calls if c[0] == "ad_try"]) == 1 and any("system-users" in q for q in r["questions"])


def test_same_error_three_times_stops(home):
    rows = sheet()[:3] + [["AON DICIEMBRE", "", "", "07/12/2026", "", f"P{i}", "31/12/2026", sheet()[3][7], "1. hola"]
                          for i in range(6)]

    class Bad(FakeMeta):
        def create_creative(self, p):
            self.calls.append(("try",))
            raise APIError(f"Invalid parameter (code 100, fbtrace_id {len(self.calls)})", platform="Meta")
    m = Bad()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(rows), meta=m, **GO)
    assert len([c for c in m.calls if c[0] == "try"]) == 3 and any("3 piezas" in q for q in r["questions"])


# ---- rehearsal ------------------------------------------------------------------------------------------------

def month_data():
    return {**good(), "act_868/ads": {"data": []},
            "act_868/adsets": {"data": [{"id": "500", "name": "AON | Noviembre | WhatsApp", "account_id": "868",
                                         "destination_type": "WHATSAPP", "created_time": "2026-11-05"}]},
            "500": {"id": "500", "account_id": "868", "campaign_id": "c1", "optimization_goal": "CONVERSATIONS",
                    "targeting": {"age_min": 25, "targeting_optimization": "none"}, "daily_budget": "3000"},
            "act_868/advideos": {"data": [{"id": "77", "title": "Otra", "picture": "https://t"}]}}


def test_rehearsal_goes_through_the_real_filters_and_creates_nothing(home):
    def refuse(path, d):
        if path.endswith("/adcreatives") and '"music"' in d.get("degrees_of_freedom_spec", ""):
            return {"error": {"message": "(#100) Param key 'music' in degrees_of_freedom_spec must be one of {X}",
                              "code": 100}}
    g = Graph(month_data(), refuse)
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=client(g), rehearse=True)
    h = r["rehearsal"]
    assert h["passed"] and h["adset"] == "ok" and h["creatives_ok"] == 3 and h["ad"] == "ok" and not g.created()
    assert "aún sin subir" in h["not_covered"][0]
    sent = next(d for p, d in g.posts if p == "act_868/adsets")
    assert json.loads(sent["targeting"]) == {"age_min": 25}  # the field Meta retired does not go out
    ads = [d for p, d in g.posts if p == "act_868/ads"]
    assert all('"music"' not in d["creative"] for d in ads)


def test_rehearsal_says_which_piece_fails(home):
    def refuse(path, d):
        if path.endswith("/adcreatives") and d["name"] == "Progreso":
            return {"error": {"message": "Texto no permitido", "code": 100}}
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=client(Graph(month_data(), refuse)),
               rehearse=True)
    h = r["rehearsal"]
    assert not h["passed"] and [f["asset"] for f in h["failed"]] == ["Progreso"]


def test_copy_refused_for_a_retired_field_is_recreated(home):
    class Old(FakeMeta):
        def copy_adset(self, *a):
            raise APIError("El campo targeting_optimization ya no existe (code 100, subcode 1870197)", platform="Meta")

        def get(self, path, params=None):
            if "targeting" in str((params or {}).get("fields")):
                return month_data()["500"]
            return super().get(path, params)

        def create_adset_like(self, src, name, *a, **k):
            self.calls.append(("like", name))
            return "601"
    m = Old()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, **GO)
    assert ("like", "AON | Diciembre | WhatsApp") in m.calls and r["adset"]["id"] == "601"
    assert any("ajuste viejo" in q for q in r["questions"])


# ---- texts ------------------------------------------------------------------------------------------------------

def test_rules_read_text_and_title_together():
    conf = {"rules": [{"when": "40%", "needs": "marcas seleccionadas|brands"}, {"never": "cura"}], "one_title": False}
    chk = copy_rules.check_ad
    assert "sin decir" in chk(conf, ["Hasta 40 % de descuento"], [])[0]
    assert chk(conf, ["Hasta 40% en marcas seleccionadas"], ["40% hoy"]) == []
    assert "textos 1, 2" in chk(conf, ["Ven hoy", "Te esperamos"], ["40% hoy"])[0]  # the title promises it, no text says it
    assert chk(conf, ["Ven hoy"], ["40% en marcas seleccionadas"]) == []
    assert chk(conf, ["Un 140% más seguro, en zona segura"], []) == []  # whole words only
    assert "prohíbe" in chk(conf, ["Te cura rápido"], [])[0]


def test_one_title_per_ad_across_the_month(home):
    r = reg(home)
    copy_rules.save(home, "cd", None, True)
    rows = sheet()
    rows[1] = [*rows[1], "", "Títulos", "Línea"]

    def row(asset, title, line="1"):
        return ["AON DICIEMBRE", "", "", "07/12/2026", "", asset, "31/12/2026", sheet()[3][7], "1. hola", "", "", "", "",
                "", "", title, line]
    rows[2:] = [row("A", "1. Uno"), row("B", "1. Dos\n\n2. Tres"), row("C", ""), row("A", "1. Uno", "2"), row("D", "1. Viejo")]

    class Old(FakeMeta):
        def __init__(self):
            super().__init__()
            base = self.read

            class R:
                def get_all(s2, path, params):
                    if "creative{" in params.get("fields", "") and path == "act_868/ads":
                        return [{"name": "Anterior", "creative": {"title": "Viejo"}}]
                    return base.get_all(path, params)
            self.read = R()
    out = la.run(r, "cd", "2026-12", google=FakeGoogle(rows), meta=Old())
    said = {c["asset"]: " ".join(i["msg"] for i in c["issues"] if i["level"] == "error") for c in out["rows"]}
    assert "2 anuncios del mes" in said["A"] and "aquí hay 2" in said["B"] and "falta el título" in said["C"]
    assert "ya lo tiene el anuncio «Anterior»" in said["D"] and not any(c["ready"] for c in out["rows"])


def test_bad_rules_are_refused(tmp_path):
    with pytest.raises(InputError):
        copy_rules.save(tmp_path, "x", [{"when": "40%"}], None)
    saved = copy_rules.save(tmp_path, "x", [{"never": "gratis"}], None)
    assert copy_rules.save(tmp_path, "x", None, True)["rules"] == saved["rules"]  # one thing at a time keeps the other


OLD_TEXT = "{} 🔥\n📍 Sede Centro\n✅ Rápido\nVálido hasta el 30/11\nEscríbenos por WhatsApp\nAplican términos"


def test_style_of_last_month_warns_what_is_missing():
    wa = la.welcome_message("Hola, quiero la promo", "¡Hola!")
    ads = [{"creative": {"object_story_spec": {"video_data": {"message": OLD_TEXT.format(i), "title": f"T{i}",
                                                              "page_welcome_message": wa}}}} for i in range(4)]
    st = copy_rules.style(ads)
    assert set(st["usual"]) == set(copy_rules.PARTS) and st["texts"] == 4 and st["model_text"].startswith("0")
    assert st["whatsapp"] == [{"greeting": "¡Hola!", "prefill": "Hola, quiero la promo"}]
    missing = copy_rules.missing_parts(st, [OLD_TEXT.format("x"), "Escríbenos por WhatsApp\n📍 Sede Centro"])
    assert len(missing) == 3 and "hasta cuándo vale en el texto 2 (lo tenían 4 de 4" in " ".join(missing)
    assert copy_rules.missing_parts(copy_rules.style(ads[:2]), ["hola"]) == []  # two texts are not a habit


def test_whatsapp_greeting_travels_in_the_ad():
    media = {"kind": "image", "hash": "h"}
    ld = la.build_creative("1", None, "A", ["t"], media, prefill="Quiero la promo", greeting="Hola")[
        "object_story_spec"]["link_data"]
    d = json.loads(ld["page_welcome_message"])
    assert d["text_format"]["message"] == {"autofill_message": {"content": "Quiero la promo"}, "text": "Hola"}
    web = la.build_creative("1", None, "A", ["t"], media, cta="LEARN_MORE", link="https://x.pe", prefill="Quiero")
    assert "page_welcome_message" not in web["object_story_spec"]["link_data"]


# ---- comparison -----------------------------------------------------------------------------------------------------

def adset(i, **over):
    return {"id": i, "name": f"C{i}", "account_id": "868", "campaign_id": "c", "optimization_goal": "CONVERSATIONS",
            "targeting": {"age_min": 25, "custom_audiences": [{"id": "1"}]}, "daily_budget": "3000", **over}


def ad(title, page="111", on=()):
    return {"name": title, "status": "PAUSED", "creative": {
        "object_story_spec": {"page_id": page, "video_data": {"title": title, "call_to_action": {"type": "WHATSAPP_MESSAGE"}}},
        "degrees_of_freedom_spec": {"creative_features_spec": {k: {"enroll_status": "OPT_IN"} for k in on}}}}


def test_compare_shows_only_what_changed():
    data = {"5": adset("5"), "6": adset("6", daily_budget="5000"), "5/ads": {"data": [ad("a")]},
            "6/ads": {"data": [ad("b"), ad("c")]}}
    out = launch_compare.compare(client(Graph(data)), "act_868", "6", "5")
    assert out["different"] == [] and out["in_words"].startswith("Misma") and out["new"]["paused"] == 2
    data["6"]["targeting"] = {"age_min": 18, "custom_audiences": [{"id": "1"}]}
    data["6/ads"] = {"data": [ad("b", on=("video_filtering",)), ad("b")]}
    out = launch_compare.compare(client(Graph(data)), "act_868", "6", "5")
    assert {d["what"] for d in out["different"]} == {"audiencia: age_min", "anuncios: mejoras prendidas"}
    assert out["new"]["repeated_titles"] == 1
    data["6"]["account_id"] = "1"
    with pytest.raises(GuardrailError):
        launch_compare.compare(client(Graph(data)), "act_868", "6", "5")


def test_a_launch_remembers_where_it_came_from(home):
    la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=FakeMeta(), **GO)
    st = json.loads(la.state_path(home, "cd", "2026-12").read_text(encoding="utf-8"))
    assert (st["source"], st["adset"]) == ("500", "600")
