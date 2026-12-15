"""0.22: monthly Meta launch from the trafficker sheet. Fake Google + fake Meta, no network."""
import json
from pathlib import Path

import pytest

from vacho import launch as la
from vacho.config import ClientConfigs
from vacho.errors import ConfigError, GuardrailError
from vacho.registry import Registry

HEADER = ["Campana", "Objetivo", "Número de conversion", "Fecha de anadido", "Tipo de Asset",
          "Nombre de Asset (Como se vera en Plataforma) ", "Fecha de Finalización", "Link drive:",
          "Textos Principales", "Segundaje", "Live Date", "Status", "Comentarios", "Preview Link"]
DRV = "https://drive.google.com/file/d/1sYwLLFrka6GzH18RDyrXg9mZY-qhya_J/view?usp=sharing"
DRV2 = "https://drive.google.com/file/d/1UAgIx8_hGo-oT9ZZJApZnGv7ZxOFDAPo/view?usp=drive_link"


def sheet():
    return [["Equipo", "", "", "", "", "", "", "", "", "", "Medios"], HEADER,
            ["AON Noviembre", "Conv", "9", "06/11/2026", "Dark post", "Viejo", "30/11/2026", DRV, "1. a"],
            ["AON DICIEMBRE", "Conv", "9", "07/12/2026", "Dark post", "Demo producto", "31/12/2026", DRV,
             "1. ¿Ondas focales o radiales?👀 Cada lesión es distinta🎯\n\n2. ¿Qué diferencia a las ondas?\n\n"
             "3. ¿Qué diferencia a las ondas? 🦵\n\n4. ¿Te duele el hombro al dormir?"],
            ["AON DICIEMBRE", "Conv", "9", "07/12/2026", "Dark post", "Progreso", "31/12/2026", DRV2,
             "1. ¿Cómo medimos tu progreso?📈"],
            ["AON DICIEMBRE", "Conv", "9", "10/12/2026", "Dark post", "Promo", "31/12/2026", DRV2,
             "1. \n\n2. \n\n3."],
            ["AON DICIEMBRE", "Conv", "9", "07/12/2026", "Dark post", "Ya subido", "31/12/2026", DRV2, "1. hola"],
            ["AON DICIEMBRE", "Conv", "9", "07/12/2025", "Dark post", "Año pasado", "31/12/2025", DRV2, "1. x"]]


class Resp:
    def __init__(self, data=None, status=200, body=b""):
        self._d, self.status_code, self.body = data, status, body

    def json(self):
        return self._d

    def iter_content(self, n):
        yield self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeGoogle:
    def __init__(self, values):
        self.values, self.writes = values, []

    def get(self, url, params=None, timeout=None, stream=False):
        if "sheets.googleapis.com" in url:
            return Resp({"values": self.values})
        fid = url.rsplit("/", 1)[1]
        if params and params.get("alt") == "media":
            return Resp(body=b"VIDEO")
        return Resp({"id": fid, "name": "pieza.mp4", "mimeType": "video/mp4", "size": "5"})

    def post(self, url, json=None, timeout=None):
        self.writes.append(json)
        return Resp({})


class FakeMeta:
    """Stands in for LaunchClient."""
    def __init__(self, existing=("Ya subido",)):
        self.existing, self.calls, self.ready = set(existing), [], True

        class R:
            def __init__(s2, outer):
                s2.o = outer

            def get_all(s2, path, params):
                if path.endswith("/ads"):
                    return [{"name": n} for n in s2.o.existing]
                return [{"id": "500", "name": "AON | Noviembre | WhatsApp", "account_id": "868",
                         "created_time": "2026-11-05"},
                        {"id": "400", "name": "AON | Octubre | WhatsApp", "account_id": "868",
                         "created_time": "2026-10-05"}]
        self.read = R(self)

    def get(self, path, params=None):
        if params and params.get("fields") == "account_id":
            return {"account_id": "868"}
        if params and str(params.get("fields", "")).startswith("id,name,account_id"):
            return {"id": path, "name": f"Social OCTUBRE AON | Wave14 | {path}",
                    "account_id": "999" if path == "777" else "868"}
        if params and params.get("fields") == "preview_shareable_link":
            return {"preview_shareable_link": f"https://fb.me/adspreview/{path}"}
        return {}

    def copy_adset(self, adset_id, start, end):
        self.calls.append(("copy", adset_id, end))
        return "600"

    def rename(self, oid, name):
        self.calls.append(("rename", oid, name))

    def upload_video(self, path, name):
        self.calls.append(("video", name))
        return "700"

    def upload_image(self, path):
        return "h"

    def video_ready(self, vid):
        return "https://thumb" if self.ready else None

    def create_creative(self, params):
        self.calls.append(("creative", params))
        return "800"

    def create_ad(self, name, adset_id, creative_id):
        self.calls.append(("ad", name, adset_id, creative_id))
        return str(900 + sum(1 for c in self.calls if c[0] == "ad"))


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("VACHO_ENABLE_WRITES", raising=False)
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("VACHO_ENABLE_WRITES=true\n")
    (tmp_path / "clients/cd.env").write_text(
        "META_AD_ACCOUNT_ID=act_868\nMETA_ACCESS_TOKEN=r\nMETA_WRITE_ACCESS_TOKEN=w\nMETA_PAGE_ID=111\n"
        "META_IG_USER_ID=222\nMETA_LAUNCH_ENABLED=true\nTRACKER_SHEET_ID=abc\nTRACKER_WRITE=true\n")
    return tmp_path


def reg(home):
    return Registry(ClientConfigs(home))


def test_split_texts_and_checks():
    assert la.split_texts("1. A\n\n2. B\n\n3, C") == ["A", "B", "C"]
    assert la.split_texts("1. \n\n2. \n\n3.") == []
    assert la.drive_id(DRV) == "1sYwLLFrka6GzH18RDyrXg9mZY-qhya_J"
    assert la.drive_id("REEL 1 FASCITIS.mov") is None
    cols, rows = la.month_rows(sheet(), "2026-12")
    assert [r["asset"] for r in rows] == ["Demo producto", "Progreso", "Promo", "Ya subido"]  # not 2025
    c = la.check_row(rows[0], "2026-12", set())
    msgs = " | ".join(i["msg"] for i in c["issues"])
    assert "repite el 2" in msgs and "copy sensible" in msgs and c["ready"]
    assert len(c["texts"]) == 3  # the repeated one is dropped
    assert not la.check_row(rows[2], "2026-12", set())["ready"]           # empty copy
    assert not la.check_row(rows[3], "2026-12", {"Ya subido"})["ready"]   # already in Meta


def test_rename_for_month_keeps_case_and_year():
    assert la.rename_for_month("AON | Noviembre | WhatsApp", "noviembre", "2026-12") == "AON | Diciembre | WhatsApp"
    assert la.rename_for_month("AON NOVIEMBRE", "noviembre", "2026-12") == "AON DICIEMBRE"
    assert la.rename_for_month("AON Diciembre 2026", "diciembre", "2027-01") == "AON Enero 2027"
    assert la.rename_for_month("Sin mes", "noviembre", "2026-12") is None


def test_creative_text_options_whatsapp_and_opt_out():
    media = {"kind": "video", "video_id": "7", "thumbnail": "https://t"}
    p = la.build_creative("111", "222", "Ondas", ["A", "B"], media)
    assert p["asset_feed_spec"]["bodies"] == [{"text": "A"}, {"text": "B"}]
    # the full ad lives in object_story_spec (button with link, Meta subcode 2061015); feed = text options
    vd = p["object_story_spec"]["video_data"]
    assert p["object_story_spec"]["instagram_user_id"] == "222" and vd["message"] == "A"
    assert vd["call_to_action"]["value"] == {"link": "https://api.whatsapp.com/send", "app_destination": "WHATSAPP"}
    assert set(p["asset_feed_spec"]) == {"bodies", "optimization_type"}
    feats = p["degrees_of_freedom_spec"]["creative_features_spec"]
    assert all(v == {"enroll_status": "OPT_OUT"} for v in feats.values()) and "text_optimizations" in feats
    one = la.build_creative("111", None, "X", ["A"], media)
    vd = one["object_story_spec"]["video_data"]
    assert vd["message"] == "A" and vd["call_to_action"]["value"]["link"] and "asset_feed_spec" not in one


def test_dry_run_plans_and_writes_nothing(home):
    g, m = FakeGoogle(sheet()), FakeMeta()
    r = la.run(reg(home), "cd", "2026-12", google=g, meta=m)
    assert r["mode"] == "dry_run" and not g.writes and not m.calls
    assert r["adset"]["copy_from"]["id"] == "500" and r["adset"]["new_name"] == "AON | Diciembre | WhatsApp"
    assert [c["asset"] for c in r["rows"] if c["ready"]] == ["Demo producto", "Progreso"]
    assert Path(r["saved_to"]).exists()


def test_execute_needs_confirm_reason_and_flag(home):
    with pytest.raises(GuardrailError):
        la.run(reg(home), "cd", "2026-12", execute=True, google=FakeGoogle(sheet()), meta=FakeMeta())
    env = home / "clients/cd.env"
    env.write_text(env.read_text().replace("META_LAUNCH_ENABLED=true", ""))
    with pytest.raises(ConfigError):
        la.run(reg(home), "cd", "2026-12", execute=True, confirm=True, reason="dic",
               google=FakeGoogle(sheet()), meta=FakeMeta())


def test_execute_copies_adset_creates_paused_ads_and_fills_vacho_columns(home):
    g, m = FakeGoogle(sheet()), FakeMeta()
    r = la.run(reg(home), "cd", "2026-12", execute=True, confirm=True, reason="Diciembre", google=g, meta=m)
    kinds = [c[0] for c in m.calls]
    assert kinds[:2] == ["copy", "rename"] and m.calls[1][2] == "AON | Diciembre | WhatsApp"
    assert m.calls[0][2].startswith("2026-12-31T23:59")
    assert kinds.count("ad") == 2 and all(c[2] == "600" for c in m.calls if c[0] == "ad")
    assert [x["asset"] for x in r["created"]] == ["Demo producto", "Progreso"]
    cells = {d["range"]: d["values"][0][0] for w in g.writes for d in w["data"]}
    assert cells["'Meta Ads'!O2"] == "Nombre en plataforma (Vacho)" and cells["'Meta Ads'!P2"] == "Notas Vacho"
    assert cells["'Meta Ads'!L4"] == la.STATUS_DONE and cells["'Meta Ads'!N4"].startswith("https://fb.me")
    assert cells["'Meta Ads'!O4"] == "Demo producto"
    assert "copy vacío" in cells["'Meta Ads'!P6"]           # the empty promo row gets a note
    team = {k for k in cells if k.split("!")[1][0] in "ABCDEFGHIJK"}
    assert not team
    log = (home / "changelog/vacho_changes.csv").read_text()
    assert "launch_copy_adset" in log and log.count("launch_create_ad") == 2
    # second run resumes: no new copy, no duplicate ads
    m2 = FakeMeta()
    la.run(reg(home), "cd", "2026-12", execute=True, confirm=True, reason="otra vez", google=FakeGoogle(sheet()),
           meta=m2)
    assert not [c for c in m2.calls if c[0] in ("copy", "video", "creative", "ad")]


def test_video_still_processing_resumes_later(home):
    m = FakeMeta()
    m.ready = False
    r = la.run(reg(home), "cd", "2026-12", execute=True, confirm=True, reason="dic", google=FakeGoogle(sheet()),
               meta=m)
    assert not r["created"] and any("procesa" in (c.get("result") or "") for c in r["rows"])
    m2 = FakeMeta()
    r2 = la.run(reg(home), "cd", "2026-12", execute=True, confirm=True, reason="dic", google=FakeGoogle(sheet()),
                meta=m2)
    assert not [c for c in m2.calls if c[0] == "video"]  # reuses the uploaded video
    assert len(r2["created"]) == 2


def test_launch_client_only_posts_paused_and_allowed_edges():
    class S:
        def __init__(self):
            self.posts = []

        def post(self, url, data=None, files=None, timeout=None):
            self.posts.append((url, data))
            return Resp({"id": "123", "copied_adset_id": "456"})

        def get(self, url, params=None, timeout=None):
            return Resp({})
    s = S()
    c = la.LaunchClient("w", None, "v24.0", "act_868", session=s, sleep=lambda x: None)
    c.create_ad("A", "600", "800")
    url, data = s.posts[-1]
    assert url.endswith("/act_868/ads") and data["status"] == "PAUSED"
    assert json.loads(data["creative"]) == {"creative_id": "800"}
    c.copy_adset("500", "a", "b")
    assert s.posts[-1][1]["status_option"] == "PAUSED"
    assert not hasattr(c, "delete") and not hasattr(c, "set_status")


def test_tracker_note_only_in_vacho_column(home):
    g = FakeGoogle(sheet())
    out = la.write_note(reg(home), "cd", "2026-12", 4, "Texto 4: cambiar", google=g)
    assert out["cell"] == "P4"
    with pytest.raises(Exception):
        la.write_note(reg(home), "cd", "2026-12", 3, "fila de noviembre", google=g)


def test_read_tracker_without_meta(home):
    r = la.read_tracker(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()))
    assert [x["asset"] for x in r["rows"]] == ["Demo producto", "Progreso", "Promo", "Ya subido"]


def test_name_key_ignores_punctuation_accents_and_extension():
    assert la.name_key("¿Te suena el hombro? - Dra. Ana Ruiz") == la.name_key("Te suena el hombro - Dra. Ana Ruiz.MP4")
    assert la.name_key("Síndrome piramidal - Lic. Aura.mov") == "sindrome piramidal lic aura"
    assert la.fill_month("Videos {Mes}", "2026-12") == "Videos Diciembre"


class DriveFolderGoogle(FakeGoogle):
    """Tracker rows without links; pieces live in the Drive folder 'Videos Diciembre'."""
    def get(self, url, params=None, timeout=None, stream=False):
        if url == la.DRIVE_URL:
            q = params["q"]
            if "mimeType = 'application/vnd.google-apps.folder'" in q:
                assert "Videos Diciembre" in q
                return Resp({"files": [{"id": "FOLDER", "name": "Videos Diciembre"}]})
            return Resp({"files": [
                {"id": "F1aaaaaaaaaaaaaaaaaaaa", "name": "Demo producto.mp4", "mimeType": "video/mp4"},
                {"id": "F2aaaaaaaaaaaaaaaaaaaa", "name": "Sin fila.mp4", "mimeType": "video/mp4"}]})
        return super().get(url, params, timeout, stream)


def test_pieces_found_by_name_in_drive_folder_and_local_first(home):
    rows = sheet()
    for r in rows[2:]:
        r[7] = ""  # no links in the tracker
    g = DriveFolderGoogle(rows)
    r = la.run(reg(home), "cd", "2026-12", google=g, meta=FakeMeta())
    by = {c["asset"]: c for c in r["rows"]}
    assert by["Demo producto"]["ready"] and by["Demo producto"]["piece"]["from"] == "drive"
    assert not by["Progreso"]["ready"] and "no encontré la pieza" in by["Progreso"]["issues"][-1]["msg"]
    assert any("Sin fila.mp4" in q for q in r["questions"])
    # a local file with the same name wins and is not downloaded
    d = home / "creativos/cd/2026-12"
    d.mkdir(parents=True)
    (d / "Progreso.mov").write_bytes(b"x")
    r = la.run(reg(home), "cd", "2026-12", google=DriveFolderGoogle(rows), meta=FakeMeta())
    assert {c["asset"]: c for c in r["rows"]}["Progreso"]["piece"]["from"] == "local"
    m = FakeMeta()
    la.run(reg(home), "cd", "2026-12", execute=True, confirm=True, reason="dic", google=DriveFolderGoogle(rows), meta=m)
    assert [c[1] for c in m.calls if c[0] == "video"] == ["Demo producto", "Progreso"]


def test_sensitive_symptom_questions():
    from vacho.launch import SENSITIVE
    flagged = [
        "¿Te levantas de una silla y sientes dolor en el glúteo?",
        "¿Dolor en el glúteo al levantarte?",
        "¿Tu hombro hace chasquidos al moverlo?",
        "¿Te cruje el hombro al levantar el brazo?",
    ]
    for t in flagged:
        assert any(rx.search(t) for rx, _ in SENSITIVE), t
    clean = ["Descubre cómo tratamos el hombro en Clínica Demo.",
             "El dolor de glúteo al levantarse puede estar relacionado con el síndrome piramidal."]
    for t in clean:
        assert not any(rx.search(t) for rx, _ in SENSITIVE), t


class TabGoogle(FakeGoogle):
    """FakeGoogle + spreadsheet metadata, tab creation and per-tab values."""
    def __init__(self, values, tabs=("Meta Ads",)):
        super().__init__(values)
        self.tabs, self.tab_values = list(tabs), {}

    def get(self, url, params=None, timeout=None, stream=False):
        if params and "sheets.properties" in str(params.get("fields", "")):
            return Resp({"sheets": [{"properties": {"title": t, "sheetId": i}} for i, t in enumerate(self.tabs)]})
        if "sheets.googleapis.com" in url and "/values/" in url:
            from urllib.parse import unquote
            tab = unquote(url.split("/values/")[1]).split("'!")[0].lstrip("'").replace("''", "'")
            return Resp({"values": self.tab_values.get(tab, self.values)})
        return super().get(url, params, timeout, stream)

    def post(self, url, json=None, timeout=None):
        self.writes.append(json)
        for r in (json or {}).get("requests", []):
            if "addSheet" in r:
                self.tabs.append(r["addSheet"]["properties"]["title"])
        for d in (json or {}).get("data", []):
            if d["range"].endswith("!A1"):
                tab = d["range"].split("'!")[0].lstrip("'")
                self.tab_values[tab] = d["values"]
        return Resp({})


def test_review_tab_copies_month_with_fixes_and_inactive_status(home):
    g = TabGoogle(sheet())
    edits = [{"row": 4, "texts": ["Ondas focales o radiales: cada lesión es distinta 🎯",
                                  "Dolor de hombro al dormir: cuándo revisarlo"],
              "titles": ["Demo producto", "Agenda por WhatsApp"], "why": "repetido; 3a persona"}]
    out = la.review_tab(reg(home), "cd", "2026-12", edits, google=g)
    assert out["tab"] == "Diciembre 2026 · Vacho" and out["tab"] in g.tabs
    vals = g.tab_values[out["tab"]]
    hdr = vals[0]
    assert "Títulos" in hdr and "Textos del equipo (original)" in hdr and "Cambios Vacho" in hdr
    assert len(vals) == 5  # header + 4 December 2026 rows, nothing from November or 2025
    st = hdr.index("Status")
    assert all(r[st] == "Inactivo" for r in vals[1:])
    first = vals[1]
    assert first[hdr.index("Textos Principales")].startswith("1. Ondas focales")
    assert "¿Te duele" in first[hdr.index("Textos del equipo (original)")]
    assert first[hdr.index("Cambios Vacho")] == "repetido; 3a persona"
    assert vals[2][hdr.index("Cambios Vacho")] == "sin cambios"
    assert out["rows"][0]["warnings"] == []
    # the team's tab got no value writes
    assert not any("Meta Ads" in d["range"] for w in g.writes for d in (w or {}).get("data", []))
    # reading and launching from the review tab uses its texts and titles
    r = la.read_tracker(reg(home), "cd", "2026-12", google=g, tab=out["tab"])
    assert r["rows"][0]["titles"] == ["Demo producto", "Agenda por WhatsApp"]
    assert r["rows"][0]["status"] == "Inactivo"
    rep = la.run(reg(home), "cd", "2026-12", google=g, meta=FakeMeta(), tab=out["tab"])
    assert rep["tab"] == out["tab"]
    # a second run needs replace=True; never over the team's tab
    with pytest.raises(Exception):
        la.review_tab(reg(home), "cd", "2026-12", edits, google=g)
    la.review_tab(reg(home), "cd", "2026-12", edits, google=g, replace=True)
    with pytest.raises(GuardrailError):
        la.review_tab(reg(home), "cd", "2026-12", edits, tab_name="Meta Ads", google=g)
    with pytest.raises(Exception):
        la.review_tab(reg(home), "cd", "2026-12", [{"row": 3, "texts": ["noviembre"]}], google=g,
                      replace=True)


def test_creative_titles():
    media = {"kind": "video", "video_id": "v", "thumbnail": "t"}
    one = la.build_creative("p", None, "A", ["x"], media, titles=["Título"])
    assert one["object_story_spec"]["video_data"]["title"] == "Título"
    many = la.build_creative("p", None, "A", ["x", "y"], media, titles=["T1", "T2"])
    assert many["asset_feed_spec"]["titles"] == [{"text": "T1"}, {"text": "T2"}]
    two_titles = la.build_creative("p", None, "A", ["x"], media, titles=["T1", "T2"])
    assert "asset_feed_spec" in two_titles


def test_version_info():
    from vacho import __version__
    from vacho.server import _version_info

    class R:
        def __init__(self, v):
            self.status_code, self.v = 200, v

        def json(self):
            return {"version": self.v}
    assert _version_info(lambda u, timeout: R(__version__), {})["up_to_date"] is True
    old = _version_info(lambda u, timeout: R("99.0.0"), {})
    assert old["up_to_date"] is False and "update" in old

    def boom(u, timeout):
        raise OSError("offline")
    assert _version_info(boom, {}) == {"installed": __version__, "latest": None, "channel": "estable",
                                       "up_to_date": None}


class NoMonthMeta(FakeMeta):
    def __init__(self):
        super().__init__()
        outer = self

        class R:
            def get_all(s2, path, params):
                if path.endswith("/ads"):
                    return [{"name": n} for n in outer.existing]
                return [{"id": "600", "name": "Social OCTUBRE AON | Wave14 | Q42026 OCT - Copia", "account_id": "868",
                         "created_time": "2026-11-09", "effective_status": "ACTIVE"}]
        self.read = R()


def test_adset_not_found_lists_candidates_and_user_can_choose(home):
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=NoMonthMeta())
    assert r["adset_candidates"][0]["id"] == "600"
    assert any("adset_candidates" in q for q in r["questions"])
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=NoMonthMeta(),
               source_adset_id="600", adset_name="Social DICIEMBRE AON | Wave15")
    assert r["adset"]["copy_from"]["id"] == "600" and r["adset"]["new_name"] == "Social DICIEMBRE AON | Wave15"
    m = NoMonthMeta()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, execute=True, confirm=True,
               reason="test", source_adset_id="600", adset_name="Social DICIEMBRE AON | Wave15")
    assert m.calls[0][:2] == ("copy", "600") and m.calls[1] == ("rename", "600", "Social DICIEMBRE AON | Wave15")
    assert r["created"]
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=NoMonthMeta(), target_adset_id="600")
    assert r["adset"]["existing"]["id"] == "600" and r["adset"]["copy_from"] is None
    with pytest.raises(GuardrailError):
        la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=NoMonthMeta(), target_adset_id="777")
    # without a name, the copy's name follows the account's naming: month swapped, next free Wave
    la.state_path(reg(home).configs.root, "cd", "2026-12").unlink()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=NoMonthMeta(), source_adset_id="600")
    assert r["adset"]["new_name"] == "Social DICIEMBRE AON | Wave15 | 600"


class BriefMeta(NoMonthMeta):
    """+ currency, ad set details (ABO, active, S/420/day), month spend and IG accounts."""
    def __init__(self, spend="5000", week="2940"):
        super().__init__()
        self.spend, self.week, outer = spend, week, self
        # on now: the source ABO ad set (S/420) + one paused today (not counted) + a CBO campaign seen twice
        self.budgets = [{"id": "600", "effective_status": "ACTIVE", "daily_budget": "42000", "account_id": "868",
                         "campaign": {"id": "c1"}},
                        {"id": "601", "effective_status": "PAUSED", "daily_budget": "14900", "account_id": "868",
                         "campaign": {"id": "c1"}}]
        base = self.read

        class R:
            def get_all(s2, path, params):
                if path.endswith("/instagram_accounts"):
                    return [{"id": "222", "username": "clinica"}, {"id": "333", "username": "doctor"}]
                if "daily_budget" in str(params.get("fields", "")):
                    return outer.budgets
                return base.get_all(path, params)
        self.read = R()

    def get(self, path, params=None):
        f = str((params or {}).get("fields", ""))
        if f == "currency":
            return {"currency": "PEN"}
        if path.endswith("/insights"):
            mtd = json.loads(params["time_range"])["since"].endswith("-01")
            return {"data": [{"spend": self.spend if mtd else self.week}]}
        if f.startswith("id,name,account_id,campaign_id,effective_status,daily_budget"):
            return {"id": path, "name": "Social OCTUBRE AON | Wave14 | Q42026 OCT - Copia", "account_id": "868",
                    "effective_status": "ACTIVE", "daily_budget": "42000", "optimization_goal": "CONVERSATIONS",
                    "campaign": {"id": "c1", "name": "CD | AON | Whatsapp", "objective": "OUTCOME_ENGAGEMENT"}}
        return super().get(path, params)

    def set_copy_budget(self, adset_id, minor):
        self.calls.append(("budget", adset_id, minor))


@pytest.fixture
def plan(monkeypatch):
    from vacho import portal_plan
    monkeypatch.setattr(portal_plan, "current",
                        lambda reg, client, month: ({"total": 15000, "platforms": {"meta": 11000}}, None))


def test_brief_draft_prefills_and_contrasts_with_plan(home, plan):
    from datetime import date
    from vacho import brief
    d = brief.draft(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=BriefMeta(),
                    today=date(2026, 12, 12))
    assert d["currency"] == "PEN" and d["days_left"] == 20
    assert d["structure"]["adset"]["daily_budget"] == 420.0 and d["structure"]["adset"]["campaign"]["budget"] == "ABO"
    # the account already runs S/420/day (the old ad set): with it on, nothing fits; paused, S/300 fits
    assert d["budget"]["running_daily"] == 420.0
    assert d["budget"]["fit_daily"] == 0.0 and d["budget"]["fit_daily_if_previous_paused"] == 300.0
    assert d["budget"]["if_same_budget"]["projection"] == 5000 + 20 * 840
    assert any("agota el plan" in w for w in d["warnings"])
    assert any("pausas o conviven" in q for q in d["questions"])
    assert any("@doctor" in q for q in d["questions"])
    assert any("% del plan" in w for w in d["warnings"])


def test_brief_save_guards_and_launch_uses_it(home, plan):
    from datetime import date
    from vacho import brief
    t = date(2026, 12, 12)
    ans = {"mode": "copy", "source_adset_id": "600", "adset_name": "Social DICIEMBRE AON | Wave15",
           "daily_budget": 300, "previous": "keep"}
    with pytest.raises(GuardrailError):  # 5000 + 20*(300+420) = 19,400 vs 11,000
        brief.save(reg(home), "cd", "2026-12", ans, meta=BriefMeta(), today=t)
    with pytest.raises(GuardrailError):  # > 3x the source budget
        brief.save(reg(home), "cd", "2026-12", {**ans, "daily_budget": 2000, "previous": "pause"},
                   meta=BriefMeta(), today=t)
    with pytest.raises(Exception):  # identity not connected
        brief.save(reg(home), "cd", "2026-12", {**ans, "previous": "pause", "row_identity": {"4": "999"}},
                   meta=BriefMeta(), today=t)
    b = brief.save(reg(home), "cd", "2026-12", {**ans, "previous": "pause", "row_identity": {"4": "333"}},
                   meta=BriefMeta(), today=t)
    assert b["contrast"]["projection"] == 11000 and b["contrast"]["pct"] == 100
    m = BriefMeta()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, execute=True, confirm=True,
               reason="test")
    assert r["adset"]["chosen_by"] == "brief" and r["adset"]["new_name"] == "Social DICIEMBRE AON | Wave15"
    assert ("budget", "600", 30000) in m.calls
    creatives = [c[1] for c in m.calls if c[0] == "creative"]
    igs = [c["object_story_spec"].get("instagram_user_id") for c in creatives]
    assert igs[0] == "333" and all(i == "222" for i in igs[1:])
    assert any("pausa «Social OCTUBRE" in q for q in r["questions"])
    # over plan accepted only with a reason
    b = brief.save(reg(home), "cd", "2026-12", {**ans, "over_plan_reason": "Gerencia aprobó campaña navidad"},
                   meta=BriefMeta(), today=t)
    assert b["over_plan_reason"]


def test_brief_running_uses_budgets_on_now_not_last_week(home, plan):
    """A pause made today must lower the projection right away (last 7 days' spend still has it)."""
    from datetime import date
    from vacho import brief
    m = BriefMeta(week=str(7 * 569))  # last week the account spent S/569/day, incl. an ad set paused today
    m.budgets += [{"id": "700", "effective_status": "ACTIVE", "account_id": "868",
                   "campaign": {"id": "c9", "daily_budget": "10000", "effective_status": "ACTIVE"}},
                  {"id": "701", "effective_status": "ACTIVE", "account_id": "868",
                   "campaign": {"id": "c9", "daily_budget": "10000", "effective_status": "ACTIVE"}}]
    d = brief.draft(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, today=date(2026, 12, 12))
    assert d["budget"]["running_daily"] == 520.0 and d["budget"]["spent_daily_7d"] == 569.0


def test_copy_rejected_explains_manual_duplicate(home):
    from vacho.errors import APIError

    class Rejects(FakeMeta):
        def copy_adset(self, adset_id, start, end):
            raise APIError("Invalid parameter", platform="Meta")
    with pytest.raises(APIError) as e:
        la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=Rejects(), execute=True,
               confirm=True, reason="t")
    assert "mode='target'" in str(e.value)


def test_copy_rejected_for_attribution_recreates_adset_paused(home, plan):
    from datetime import date
    from vacho import brief
    from vacho.errors import APIError

    class AttrMeta(BriefMeta):
        def copy_adset(self, adset_id, start, end):
            raise APIError("The attribution window you selected is not supported; only 1-day click",
                           platform="Meta")

        def get(self, path, params=None):
            if (params or {}).get("fields") == la.LaunchClient.RECREATE_FIELDS:
                return {"account_id": "868", "campaign_id": "c1", "targeting": {"geo_locations": {}},
                        "optimization_goal": "CONVERSATIONS", "destination_type": "WHATSAPP",
                        "attribution_spec": [{"event_type": "CLICK_THROUGH", "window_days": 7}]}
            return super().get(path, params)

        def create_adset_like(self, src, name, start, end, minor, attr, whatsapp=None):
            self.calls.append(("recreate", name, minor, attr, src["destination_type"]))
            return "650"
    brief.save(reg(home), "cd", "2026-12", {"mode": "copy", "source_adset_id": "600", "adset_name": "DIC | Wave16",
                                            "daily_budget": 300, "previous": "pause"},
               meta=BriefMeta(), today=date(2026, 12, 12))
    m = AttrMeta()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, execute=True, confirm=True,
               reason="t")
    assert ("recreate", "DIC | Wave16", 30000, la.ATTRIBUTION_FALLBACK, "WHATSAPP") in m.calls
    assert r["adset"]["id"] == "650" and r["adset"]["recreated"]
    assert not any(c[0] in ("rename", "budget") for c in m.calls)  # name and budget went in at creation
    assert all(c[2] == "650" for c in m.calls if c[0] == "ad")


def test_create_adset_like_posts_paused_to_account():
    class S:
        def __init__(self):
            self.posts = []

        def post(self, url, data=None, files=None, timeout=None):
            self.posts.append((url, data))
            return Resp({"id": "123"})

        def get(self, url, params=None, timeout=None):
            return Resp({})
    s = S()
    c = la.LaunchClient("w", None, "v24.0", "act_868", session=s, sleep=lambda x: None)
    c.create_adset_like({"campaign_id": "c1", "targeting": {"a": 1}, "daily_budget": "3000",
                         "lifetime_budget": "9"}, "N", "a", "b", 4000, la.ATTRIBUTION_FALLBACK)
    url, data = s.posts[-1]
    assert url.endswith("/act_868/adsets") and data["status"] == "PAUSED" and data["daily_budget"] == 4000
    assert "lifetime_budget" not in data and json.loads(data["attribution_spec"]) == la.ATTRIBUTION_FALLBACK


def test_upload_video_in_chunks_to_graph_video(tmp_path):
    f = tmp_path / "v.mov"
    f.write_bytes(b"x" * 25)

    class S:
        def __init__(self):
            self.posts = []

        def post(self, url, data=None, files=None, timeout=None):
            self.posts.append((url, data, files))
            ph = data["upload_phase"]
            if ph == "start":
                return Resp({"upload_session_id": "s1", "video_id": "777", "start_offset": "0", "end_offset": "10"})
            if ph == "transfer":
                lo = int(data["start_offset"]) + 10
                return Resp({"start_offset": str(min(lo, 25)), "end_offset": str(min(lo + 10, 25))})
            return Resp({"success": True})

        def get(self, url, params=None, timeout=None):
            return Resp({})
    s = S()
    c = la.LaunchClient("w", None, "v24.0", "act_868", session=s, sleep=lambda x: None)
    assert c.upload_video(f, "Hombro") == "777"
    assert all("graph-video.facebook.com" in u and u.endswith("/act_868/advideos") for u, _, _ in s.posts)
    chunks = [fl["video_file_chunk"][1] for _, d, fl in s.posts if d["upload_phase"] == "transfer"]
    assert b"".join(chunks) == b"x" * 25 and len(chunks) == 3
    assert s.posts[-1][1]["upload_phase"] == "finish"


def test_dry_run_reuses_adset_from_previous_launch(home):
    import json as _j
    sp = la.state_path(reg(home).configs.root, "cd", "2026-12")
    sp.parent.mkdir(parents=True, exist_ok=True)
    sp.write_text(_j.dumps({"adset": "650", "rows": {}}), encoding="utf-8")
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=NoMonthMeta(),
               source_adset_id="600", adset_name="Social DICIEMBRE AON | Wave16")
    assert r["adset"]["existing"]["id"] == "650" and r["adset"]["copy_from"] is None
    assert r["adset_reused"]["why"].startswith("ya lo creó")


def test_dry_run_reuses_adset_with_same_name(home):
    class Named(NoMonthMeta):
        def __init__(self):
            super().__init__()
            base = self.read

            class R:
                def get_all(s2, path, params):
                    rows = base.get_all(path, params)
                    if path.endswith("/adsets"):
                        rows = rows + [{"id": "651", "name": "Social DICIEMBRE AON | Wave16", "account_id": "868",
                                        "created_time": "2026-12-11"}]
                    return rows
            self.read = R()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=Named(),
               source_adset_id="600", adset_name="Social DICIEMBRE AON | Wave16")
    assert r["adset"]["existing"]["id"] == "651"


def test_preflight_flags_known_failures(home, plan, tmp_path):
    from datetime import date
    from vacho import brief

    class PFMeta(BriefMeta):
        def get(self, path, params=None):
            if (params or {}).get("fields") == "attribution_spec,optimization_goal,promoted_object":
                return {"attribution_spec": [{"event_type": "CLICK_THROUGH", "window_days": 7}],
                        "promoted_object": {"page_id": "111", "whatsapp_phone_number": "51900600600"}}
            return super().get(path, params)
    brief.save(reg(home), "cd", "2026-12", {"mode": "copy", "source_adset_id": "600", "adset_name": "DIC",
                                            "daily_budget": 300, "previous": "pause",
                                            "whatsapp_number": "+51 900 500 500"},
               meta=BriefMeta(), today=date(2026, 12, 12))
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=PFMeta())
    checks = {(p["check"], p["status"]) for p in r["preflight"]}
    assert ("atribución", "warn") in checks and ("whatsapp", "warn") in checks
    msgs = " ".join(p["msg"] for p in r["preflight"])
    assert "51900600600" in msgs and "900500500" in msgs


def test_create_adset_like_sets_whatsapp_at_creation():
    class S:
        def __init__(self):
            self.posts = []

        def post(self, url, data=None, files=None, timeout=None):
            self.posts.append((url, data))
            return Resp({"id": "123"})

        def get(self, url, params=None, timeout=None):
            return Resp({})
    s = S()
    c = la.LaunchClient("w", None, "v24.0", "act_868", session=s, sleep=lambda x: None)
    c.create_adset_like({"campaign_id": "c1", "targeting": {"a": 1},
                         "promoted_object": {"page_id": "111", "whatsapp_phone_number": "51900600600"}},
                        "N", "a", "b", None, la.ATTRIBUTION_FALLBACK, whatsapp="+51 900 500 500")
    assert json.loads(s.posts[-1][1]["promoted_object"]) == {"page_id": "111",
                                                             "whatsapp_phone_number": "51900500500"}


class WaMeta(BriefMeta):
    """Source 600 sends to 986…; ad set 650 (made by an earlier launch) too."""
    def get(self, path, params=None):
        f = (params or {}).get("fields")
        if f == "promoted_object" and str(path) in ("600", "650"):
            return {"promoted_object": {"page_id": "111", "whatsapp_phone_number": "51900600600"}}
        if f == "promoted_object":
            return {"promoted_object": {"page_id": "111", "whatsapp_phone_number": "51900500500"}}
        if f == la.LaunchClient.RECREATE_FIELDS:
            return {"account_id": "868", "campaign_id": "c1", "targeting": {"geo_locations": {}},
                    "destination_type": "WHATSAPP", "promoted_object": {"page_id": "111"},
                    "attribution_spec": [{"event_type": "CLICK_THROUGH", "window_days": 7}]}
        return super().get(path, params)

    def create_adset_like(self, src, name, start, end, minor, attr, whatsapp=None):
        self.calls.append(("recreate", name, minor, attr, whatsapp))
        return "660"


def _wa_brief(home):
    from datetime import date
    from vacho import brief
    brief.save(reg(home), "cd", "2026-12", {"mode": "copy", "source_adset_id": "600", "adset_name": "DIC | Wave16",
                                            "daily_budget": 300, "previous": "pause",
                                            "whatsapp_number": "+51 900 500 500"},
               meta=BriefMeta(), today=date(2026, 12, 12))


def test_execute_creates_adset_with_brief_whatsapp_instead_of_copying(home, plan):
    _wa_brief(home)
    m = WaMeta()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, execute=True, confirm=True,
               reason="t")
    assert ("recreate", "DIC | Wave16", 30000, la.ATTRIBUTION_FALLBACK, "+51900500500") in m.calls
    assert not any(c[0] in ("copy", "rename") for c in m.calls)
    assert r["adset"]["recreated"]["whatsapp"] and all(c[2] == "660" for c in m.calls if c[0] == "ad")


def test_existing_adset_with_locked_wrong_number_blocks_then_new_adset_replaces(home, plan):
    import json as _j
    _wa_brief(home)
    sp = la.state_path(reg(home).configs.root, "cd", "2026-12")
    sp.write_text(_j.dumps({"adset": "650", "rows": {}}), encoding="utf-8")
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=WaMeta())
    assert any(p["check"] == "whatsapp" and p["status"] == "error" and "new_adset" in p["msg"]
               for p in r["preflight"])
    with pytest.raises(la.GuardrailError):
        la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=WaMeta(), execute=True,
               confirm=True, reason="t")
    m = WaMeta()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, execute=True, confirm=True,
               reason="t", new_adset=True)
    assert r["adset_replaced"]["id"] == "650" and r["adset"]["id"] == "660"
    st = _j.loads(sp.read_text(encoding="utf-8"))
    assert st["adset"] == "660" and st["replaced"] == ["650"]
    # running again reuses the new one (its number matches): no third ad set
    m2 = WaMeta()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m2, new_adset=True)
    assert r["adset"]["existing"]["id"] == "660" and not r.get("adset_replaced")


def test_new_adset_needs_brief_whatsapp(home):
    with pytest.raises(la.InputError):
        la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=NoMonthMeta(), new_adset=True)


def test_create_creative_drops_or_renames_refused_features():

    class S:
        def __init__(self):
            self.bodies = []

        def post(self, url, data=None, files=None, timeout=None):
            dof = json.loads(data.get("degrees_of_freedom_spec") or "{}").get("creative_features_spec", {})
            self.bodies.append(sorted(dof))
            if "music" in dof:
                return Resp({"error": {"message": "(#100) Param key 'music' in degrees_of_freedom_spec"
                                                  "[creative_features_spec] must be one of {IMAGE_ANIMATION, "
                                                  "PRODUCT_BROWSING}", "code": 100}}, status=400)
            if "image_touchups" in dof:
                return Resp({"error": {"message": "(#100) Param key 'image_touchups' in degrees_of_freedom_spec"
                                                  "[creative_features_spec] must be one of {IMAGE_TOUCHUPS}",
                                       "code": 100}}, status=400)
            return Resp({"id": "800"})

        def get(self, url, params=None, timeout=None):
            return Resp({})
    s = S()
    c = la.LaunchClient("w", None, "v24.0", "act_868", session=s, sleep=lambda x: None)
    params = la.build_creative("p", None, "A", ["x"], {"kind": "image", "hash": "h"})
    assert c.create_creative(params) == "800"
    assert c.dropped_features == {"music"}
    assert "IMAGE_TOUCHUPS" in s.bodies[-1] and "music" not in s.bodies[-1]


def test_pieces_from_media_library_skip_upload(home):
    class Lib(FakeMeta):
        def __init__(self):
            super().__init__(existing=())
            base = self.read

            class R:
                def get_all(s2, path, params):
                    if path.endswith("/advideos"):
                        return [{"id": "555", "title": "Demo producto.mov"}]
                    if path.endswith("/adimages"):
                        return [{"name": "Progreso.png", "hash": "hh"}]
                    return base.get_all(path, params)
            self.read = R()
    m = Lib()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, execute=True, confirm=True,
               reason="t")
    assert r["pieces"]["library_files"] == 2
    assert not any(c[0] == "video" for c in m.calls if c[1] in ("Demo producto",))
    cr = [c[1] for c in m.calls if c[0] == "creative"]
    assert any((x.get("asset_feed_spec") or {}).get("videos", [{}])[0].get("video_id") == "555" or
               (x["object_story_spec"].get("video_data") or {}).get("video_id") == "555" for x in cr)
    assert any((x["object_story_spec"].get("link_data") or {}).get("image_hash") == "hh" or
               (x.get("asset_feed_spec") or {}).get("images", [{}])[0].get("hash") == "hh" for x in cr)


def test_execute_refuses_when_existing_ads_cannot_be_read(home):
    from vacho.errors import APIError

    class Limited(FakeMeta):
        def __init__(self):
            super().__init__()
            base = self.read

            class R:
                def get_all(s2, path, params):
                    if path.endswith("/ads"):
                        raise APIError("(#17) User request limit reached", platform="Meta")
                    return base.get_all(path, params)
            self.read = R()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=Limited())
    assert any("No pude leer" in q for q in r["questions"])
    m = Limited()
    with pytest.raises(GuardrailError) as e:
        la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, execute=True, confirm=True, reason="t")
    assert "15–30 minutos" in str(e.value) and not any(c[0] in ("ad", "creative", "copy") for c in m.calls)


def test_rate_limit_mid_launch_stops_instead_of_hammering(home, plan):
    from vacho.errors import RateLimitError

    class Limited(BriefMeta):
        def create_ad(self, name, adset_id, creative_id):
            self.calls.append(("ad_try", name))
            raise RateLimitError("Rate limited: (code 17)", platform="Meta")
    m = Limited()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, execute=True, confirm=True,
               reason="t", source_adset_id="600", adset_name="DIC | Wave16")
    assert len([c for c in m.calls if c[0] == "ad_try"]) == 1
    assert any("limitó" in q for q in r["questions"])


def test_dev_mode_app_stops_and_retry_remakes_creatives(home, plan):
    from vacho.errors import APIError

    class Dev(BriefMeta):
        live = False

        def create_ad(self, name, adset_id, creative_id):
            self.calls.append(("ad_try", name, creative_id))
            if not self.live:
                raise APIError("La publicación se creó con una app en modo de desarrollo (subcode 1885183)",
                               platform="Meta")
            return super().create_ad(name, adset_id, creative_id)
    m = Dev()
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m, execute=True, confirm=True,
               reason="t", source_adset_id="600", adset_name="DIC | Wave16")
    assert len([c for c in m.calls if c[0] == "ad_try"]) == 2  # one row, retried once with a new creative
    assert any("Live" in q for q in r["questions"]) and not r["created"]
    m2 = Dev()
    m2.live = True
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=m2, execute=True, confirm=True,
               reason="t", source_adset_id="600", adset_name="DIC | Wave16")
    assert r["created"] and not any(c[0] == "copy" for c in m2.calls)  # same ad set, new creatives


def test_creative_never_sends_deprecated_standard_enhancements():
    p = la.build_creative("111", "222", "A", ["t"], {"kind": "image", "hash": "h"})
    assert "standard_enhancements" not in p["degrees_of_freedom_spec"]["creative_features_spec"]

    class S:
        def __init__(self):
            self.posts = []

        def post(self, url, data=None, files=None, timeout=None):
            self.posts.append(data)
            return Resp({"id": "55"})

        def get(self, url, params=None, timeout=None):
            return Resp({})
    s = S()
    c = la.LaunchClient("w", None, "v24.0", "act_868", session=s, sleep=lambda x: None)
    c.create_creative({"name": "A", "degrees_of_freedom_spec": {"creative_features_spec": {
        "standard_enhancements": {"enroll_status": "OPT_OUT"}, "music": {"enroll_status": "OPT_OUT"}}}})
    spec = json.loads(s.posts[-1]["degrees_of_freedom_spec"])["creative_features_spec"]
    assert spec == {"music": {"enroll_status": "OPT_OUT"}}


def test_adset_from_proposal_sets_the_button_and_lines_need_a_column(home):
    """0.54: ads in an ad set built from the month's proposal get the button of its destination."""
    import json as _j
    sp = la.state_path(reg(home).configs.root, "cd", "2026-12")
    sp.parent.mkdir(parents=True, exist_ok=True)
    sp.write_text(_j.dumps({"adset": "650", "rows": {}, "structure": {"adset": "650", "destination": "WEBSITE"}}))
    r = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=NoMonthMeta())
    assert r["adset"]["from_proposal"]["button"] == "LEARN_MORE"
    assert any(p["check"] == "destino" and p["status"] == "error" for p in r["preflight"])  # no META_LAUNCH_LINK
    env = home / "clients/cd.env"
    env.write_text(env.read_text() + "META_LAUNCH_LINK=https://landing.pe\n")
    m = NoMonthMeta()
    la.run(reg(home), "cd", "2026-12", execute=True, confirm=True, reason="Dic", google=FakeGoogle(sheet()), meta=m)
    cr = [c[1] for c in m.calls if c[0] == "creative"]
    assert cr and all(c["object_story_spec"]["video_data"]["call_to_action"] ==
                      {"type": "LEARN_MORE", "value": {"link": "https://landing.pe"}} for c in cr)
    r2 = la.run(reg(home), "cd", "2026-12", google=FakeGoogle(sheet()), meta=NoMonthMeta(), line=2)
    assert any("«Línea»" in q for q in r2["questions"]) and not r2["rows"]
