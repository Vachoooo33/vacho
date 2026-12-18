from datetime import date

import pytest

from vacho import competitors as cp
from vacho.config import ClientConfigs
from vacho.errors import InputError
from vacho.registry import Registry

TODAY = date(2026, 12, 18)


@pytest.fixture
def reg(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / "clients/cd.env").write_text("VACHO_CLIENT_NAME=Cliente Demo\n")
    return Registry(ClientConfigs(tmp_path))


def test_set_update_and_remove_keep_an_excel_friendly_csv(reg):
    out = cp.set_competitor(reg, "cd", "Rival Uno", facebook="1234567890", web="https://www.rivaluno.pe/contacto",
                            tiktok="@rivaluno")
    assert out["saved"]["web"] == "rivaluno.pe" and out["saved"]["tiktok"] == "rivaluno"
    assert out["links"]["meta"].endswith("search_type=page&view_all_page_id=1234567890")
    assert "country=PE" in out["links"]["meta"] and "active_status=active" in out["links"]["meta"]
    assert out["links"]["google"] == "https://adstransparency.google.com/?region=PE&domain=rivaluno.pe"
    cp.set_competitor(reg, "cd", "rival uno", notes="Precio bajo")  # same name: update, keeps the rest
    (row,) = cp.read_list(reg.configs, "cd")
    assert row["facebook"] == "1234567890" and row["notas"] == "Precio bajo"
    raw = cp.list_path(reg.configs, "cd").read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf") and b"nombre,facebook,web,tiktok,notas" in raw
    assert cp.set_competitor(reg, "cd", "RIVAL UNO", remove=True)["competitors"] == 0
    with pytest.raises(InputError):
        cp.set_competitor(reg, "cd", "Nadie", remove=True)


def test_links_by_name_when_there_is_no_page_id():
    ln = cp.links({"nombre": "Clínica Sol", "facebook": "", "web": "", "tiktok": ""}, "PE")
    assert "search_type=keyword_unordered&q=Cl%C3%ADnica%20Sol" in ln["meta"] and "meta_note" in ln
    assert "google_note" in ln and "tiktok" not in ln
    assert cp._page_id("https://www.facebook.com/ads/library/?view_all_page_id=998877665") == "998877665"


def test_credentials_are_refused(reg):
    with pytest.raises(InputError):
        cp.set_competitor(reg, "cd", "X", notes="META_ACCESS_TOKEN=abc")


def ad(hook, started, **kw):
    return {"hook": hook, "started": started, **kw}


def test_save_validate_and_summarize_two_readings(reg):
    cp.set_competitor(reg, "cd", "Rival Uno", facebook="1234567890")
    first = [ad("Evaluación gratis", "2026-10-01", format="video", destination="whatsapp", offer="Gratis"),
             ad("Promo diciembre", "2026-11-20", format="imagen", destination="web", price="S/ 99")]
    assert cp.save_ads(reg, "cd", "rival uno", "meta", first, "2026-11-25")["saved"] == 2
    second = [ad("Evaluación gratis", "2026-10-01", format="video", destination="whatsapp", offer="Gratis"),
              ad("Nuevo ángulo", "2026-12-10", format="video", destination="whatsapp", cta="Enviar mensaje"),
              ad("Nuevo ángulo", "2026-12-10", format="video", destination="whatsapp")]  # duplicate counts once
    assert cp.save_ads(reg, "cd", "Rival Uno", "meta", second, "2026-12-18")["saved"] == 2
    ov = cp.overview(reg, "cd", today=TODAY)
    m = ov["competitors"][0]["seen"]["meta"]
    assert (m["active"], m["longest_running_days"], m["new_last_14d"]) == (2, 78, 1)
    assert m["long_runners"][0]["hook"] == "Evaluación gratis" and m["formats"] == {"video": 1.0}
    assert m["vs_previous"] == {"previous_seen_on": "2026-11-25", "new": 1, "gone": 1}
    assert ov["to_review"] == []
    # the same day again replaces that reading
    cp.save_ads(reg, "cd", "Rival Uno", "meta", second[:1], "2026-12-18")
    assert cp.overview(reg, "cd", today=TODAY)["competitors"][0]["seen"]["meta"]["active"] == 1


@pytest.mark.parametrize("bad,msg", [
    ({"hook": "x", "format": "gif"}, "format"),
    ({"hook": "x", "destination": "fax"}, "destination"),
    ({"hook": "x", "started": "ayer"}, "fecha"),
    ({"hook": "x", "started": "2027-01-01"}, "posterior"),
    ({"offer": "solo oferta"}, "hook"),
    ({"hook": "x", "variants": "muchos"}, "entero"),
])
def test_bad_ads_are_refused_with_the_reason(reg, bad, msg):
    cp.set_competitor(reg, "cd", "Rival")
    with pytest.raises(InputError, match=msg):
        cp.save_ads(reg, "cd", "Rival", "meta", [bad], "2026-12-18")


def test_unknown_competitor_or_platform(reg):
    with pytest.raises(InputError, match="no está en la lista"):
        cp.save_ads(reg, "cd", "Fantasma", "meta", [{"hook": "x"}], "2026-12-18")
    cp.set_competitor(reg, "cd", "Rival")
    with pytest.raises(InputError, match="platform"):
        cp.save_ads(reg, "cd", "Rival", "radio", [{"hook": "x"}], "2026-12-18")


def test_overview_without_readings_lists_who_to_review(reg):
    cp.set_competitor(reg, "cd", "Rival", web="rival.com")
    ov = cp.overview(reg, "cd", today=TODAY)
    assert ov["to_review"] == ["Rival"] and ov["competitors"][0]["seen"] == {}
    assert ov["file"].endswith("cd.competencia.csv")
