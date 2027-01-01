"""0.26: new versions of existing ads with other texts/titles."""
import pytest

from vacho import adversion as av, copy_rules
from vacho.config import ClientConfigs
from vacho.errors import GuardrailError, RateLimitError
from vacho.registry import Registry


@pytest.fixture
def reg(tmp_path, monkeypatch):
    monkeypatch.delenv("VACHO_ENABLE_WRITES", raising=False)
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("VACHO_ENABLE_WRITES=true\n")
    (tmp_path / "clients/cd.env").write_text("META_AD_ACCOUNT_ID=act_868\nMETA_ACCESS_TOKEN=r\n"
                                             "META_WRITE_ACCESS_TOKEN=w\n")
    return Registry(ClientConfigs(tmp_path))


class M:
    def __init__(self):
        self.calls = []

    def get(self, oid, params=None):
        feed = {"bodies": [{"text": "a"}], "titles": [{"text": "T"}], "videos": [{"video_id": "v"}]}
        story_ad = {"object_story_spec": {"page_id": "111", "instagram_user_id": "222",
                                          "video_data": {"video_id": "v", "image_url": "u", "message": "hola",
                                                         "call_to_action": {"type": "WHATSAPP_MESSAGE"}}}}
        cr = {"object_story_spec": {"page_id": "111"}, "asset_feed_spec": feed,
              "degrees_of_freedom_spec": {"x": 1}} if oid == "900" else story_ad
        return {"id": oid, "name": "Hombro v2" if oid == "901" else "Hombro", "adset_id": "650",
                "account_id": "999" if oid == "777" else "868", "creative": cr}

    def create_creative(self, p):
        self.calls.append(("creative", p))
        return "800"

    def create_ad(self, name, adset, cid):
        self.calls.append(("ad", name, adset, cid))
        return "950"

    def swap_creative(self, ad, cid):
        self.calls.append(("swap", ad, cid))


def test_version_keeps_media_changes_titles_and_creates_paused(reg):
    m = M()
    dry = av.run(reg, "cd", [{"ad_id": "900", "titles": ["Nuevo título"]}], meta=m)
    assert dry["items"][0]["before"]["titles"] == ["T"] and dry["items"][0]["after"]["titles"] == ["Nuevo título"]
    assert dry["items"][0]["after"]["texts"] == ["a"] and not m.calls
    with pytest.raises(GuardrailError):
        av.run(reg, "cd", [{"ad_id": "900", "titles": ["x"]}], execute=True, meta=m)
    out = av.run(reg, "cd", [{"ad_id": "900", "titles": ["Nuevo título"]}], execute=True, confirm=True,
                 reason="títulos", meta=m)
    cr = m.calls[0][1]
    assert cr["asset_feed_spec"]["titles"] == [{"text": "Nuevo título"}] and cr["asset_feed_spec"]["videos"]
    feats = cr["degrees_of_freedom_spec"]["creative_features_spec"]  # 0.61: every automatic enhancement off
    assert feats["video_filtering"] == {"enroll_status": "OPT_OUT"}
    assert m.calls[1] == ("ad", "Hombro v2", "650", "800") and out["done"] == 1


def test_story_ad_with_several_texts_and_swap(reg):
    m = M()
    av.run(reg, "cd", [{"ad_id": "901", "texts": ["uno", "dos"]}], mode="swap", execute=True, confirm=True,
           reason="t", meta=m)
    cr = m.calls[0][1]
    assert [b["text"] for b in cr["asset_feed_spec"]["bodies"]] == ["uno", "dos"]
    assert cr["object_story_spec"]["instagram_user_id"] == "222"
    assert m.calls[1] == ("swap", "901", "800")
    assert av.version_name("Hombro v2") == "Hombro v3" and av.version_name("Hombro") == "Hombro v2"


def test_other_account_refused(reg):
    with pytest.raises(GuardrailError):
        av.run(reg, "cd", [{"ad_id": "777", "texts": ["x"]}], meta=M())


class Month:
    """Many ads, read in one call, with what a real ad carries: link, form, greeting and enhancements left on."""
    def __init__(self, n=30):
        self.calls, self.fail_at, self.deleted = [], None, set()
        self.ads = {str(1000 + i): {
            "id": str(1000 + i), "name": f"Pieza {i}", "adset_id": "650", "account_id": "868", "creative": {
                "object_story_spec": {"page_id": "111", "video_data": {
                    "video_id": f"v{i}", "image_url": f"https://cdn/{i}", "image_hash": f"h{i}", "message": f"texto {i}",
                    "title": f"Título {i}", "page_welcome_message": "{}",
                    "call_to_action": {"type": "LEARN_MORE", "value": {"link": "https://tienda.pe", "lead_gen_form_id": "7"}}}},
                "degrees_of_freedom_spec": {"creative_features_spec": {
                    "IMAGE_TOUCHUPS": {"enroll_status": "OPT_IN"}, "nueva_mejora": {"enroll_status": "OPT_IN"}}}}}
            for i in range(n)}

    def get(self, oid, params=None):
        self.calls.append(("get", oid))
        if not oid and params["fields"] == "effective_status":
            return {i: {"effective_status": "DELETED" if i in self.deleted else "PAUSED"}
                    for i in params["ids"].split(",")}
        return {i: self.ads[i] for i in params["ids"].split(",")} if not oid else self.ads[oid]

    def create_creative(self, p):
        if self.fail_at is not None and sum(c[0] == "creative" for c in self.calls) >= self.fail_at:
            raise RateLimitError("too many calls", platform="Meta")
        self.calls.append(("creative", p))
        return str(8000 + len(self.calls))

    def create_ad(self, name, adset, cid):
        self.calls.append(("ad", name))
        return str(9000 + len(self.calls))


def made(m):
    return [c[1] for c in m.calls if c[0] == "ad"]


def test_only_the_words_change():
    """0.61: the button's link or form, the greeting and the preview must survive a new text."""
    ad = Month().ads["1003"]
    p, d = av.new_creative(ad["creative"], "x", ["nuevo"], None)
    vd = p["object_story_spec"]["video_data"]
    assert vd["call_to_action"]["value"] == {"link": "https://tienda.pe", "lead_gen_form_id": "7"}
    assert vd["page_welcome_message"] == "{}" and vd["message"] == "nuevo" and vd["title"] == "Título 3"
    assert vd["image_hash"] == "h3" and "image_url" not in vd and "asset_feed_spec" not in p
    feats = p["degrees_of_freedom_spec"]["creative_features_spec"]
    assert {v["enroll_status"] for v in feats.values()} == {"OPT_OUT"}
    assert "nueva_mejora" in feats and "IMAGE_TOUCHUPS" in feats and "image_touchups" not in feats
    assert d["before"] == {"texts": ["texto 3"], "titles": ["Título 3"]}


def test_a_long_list_resumes_where_it_was_cut(reg):
    m, go = Month(), dict(execute=True, confirm=True, reason="textos de enero")
    items = [{"ad_id": i, "texts": [f"nuevo {i}"]} for i in m.ads]
    items[4]["texts"] = ["texto 4"]  # already says it
    dry = av.run(reg, "cd", items, meta=m)
    assert (dry["to_do"], dry["already"]) == (29, 1) and [c for c in m.calls] == [("get", "")]
    m.fail_at = 10
    cut = av.run(reg, "cd", items, meta=m, **go)
    assert (cut["done"], cut["pending"]) == (10, 19) and "15–30" in cut["stopped"]
    m.fail_at = None
    rest = av.run(reg, "cd", items, meta=m, **go)
    assert (rest["done"], rest["pending"], rest["already"]) == (19, 0, 11)
    assert len(made(m)) == len(set(made(m))) == 29
    assert av.run(reg, "cd", items, meta=m, **go)["to_do"] == 0
    first = av.run(reg, "cd", items[:1], meta=m)["items"][0]["skip"]
    m.deleted = {first.split("anuncio ")[1].rstrip(")")}
    assert av.run(reg, "cd", items[:1], meta=m)["to_do"] == 1  # deleted since: it can be made again


def test_client_rules_stop_the_whole_list(reg):
    copy_rules.save(reg.configs.root, "cd", [{"when": "40%", "needs": "marcas seleccionadas"}], True)
    m = Month()
    items = [{"ad_id": "1000", "texts": ["40 % en todo"]}, {"ad_id": "1001", "titles": ["Igual"]},
             {"ad_id": "1002", "titles": ["Igual"]}]
    dry = av.run(reg, "cd", items, meta=m)
    assert "marcas seleccionadas" in dry["items"][0]["blocked"][0] and "2 anuncios" in dry["items"][1]["blocked"][0]
    with pytest.raises(GuardrailError, match="No cambié nada"):
        av.run(reg, "cd", items, execute=True, confirm=True, reason="x", meta=m)
    assert not made(m)


def test_an_ad_meta_made_without_answering_is_not_made_twice(reg):
    from types import SimpleNamespace as NS

    from vacho.errors import APIError
    m, go, inside = Month(1), dict(execute=True, confirm=True, reason="x"), []
    m.read = NS(get_all=lambda path, params: inside)
    ask = m.create_ad

    def lost(name, adset, cid):
        inside.append({"id": "9999", "creative": {"id": cid}})
        raise APIError("read timed out", platform="Meta")
    m.create_ad = lost
    items = [{"ad_id": "1000", "texts": ["nuevo"]}]
    assert av.run(reg, "cd", items, meta=m, **go)["done"] == 0
    m.create_ad = ask
    again = av.run(reg, "cd", items, meta=m, **go)
    assert again["done"] == 1 and not made(m) and "9999" in str(again)


def test_nothing_is_read_before_the_lock(reg):
    from vacho import launch_guard as lg
    m = Month(2)
    with lg.only_one(reg.configs.root, "cd", "lanzamiento"):
        with pytest.raises(GuardrailError, match="en marcha"):
            av.run(reg, "cd", [{"ad_id": "1000", "texts": ["x"]}], meta=m, execute=True, confirm=True, reason="x")
    assert not m.calls


def test_a_stop_given_early_counts_here_too(reg, monkeypatch):
    import time

    from vacho import launch as la
    made_ones = []

    class Client(Month):
        def __init__(self, *a, stop_file=None, **k):
            super().__init__(1)
            self.started, self.stop_file = time.time() + 60, stop_file
            made_ones.append(self)
    monkeypatch.setattr(la, "LaunchClient", Client)
    before = time.time()
    av.run(reg, "cd", [{"ad_id": "1000", "texts": ["x"]}], execute=True, confirm=True, reason="x")
    assert before - 1 <= made_ones[0].started <= time.time() and made_ones[0].stop_file
