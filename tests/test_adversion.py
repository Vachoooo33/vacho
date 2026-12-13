"""0.26: new versions of existing ads with other texts/titles."""
import pytest

from vacho import adversion as av
from vacho.config import ClientConfigs
from vacho.errors import GuardrailError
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
    assert cr["degrees_of_freedom_spec"] == {"x": 1}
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
