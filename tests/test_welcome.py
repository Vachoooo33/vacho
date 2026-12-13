"""vacho_first_steps: the install checklist and the one next step, without reading secret values."""

import json

from vacho.config import ClientConfigs
from vacho.welcome import connections, first_steps


def _steps(out):
    return {s["key"]: s for s in out["steps"]}


def test_empty_folder_starts_at_setup(tmp_path):
    out = first_steps(ClientConfigs(tmp_path), None, None)
    assert out["progress"] == "0/6" and not out["ready"]
    assert out["next"]["key"] == "carpeta" and "/vacho:setup" in out["next"]["how"]


def test_client_without_credentials_asks_to_connect(tmp_path):
    (tmp_path / ".env").write_text("VACHO_TIMEZONE=America/Lima\n")
    (tmp_path / "clients").mkdir()
    (tmp_path / "clients/clinica.env").write_text("META_AD_ACCOUNT_ID=123\n")
    out = first_steps(ClientConfigs(tmp_path), [], None)
    s = _steps(out)
    assert s["carpeta"]["done"] and s["cliente"]["done"] and not s["cuentas"]["done"]
    assert out["next"]["key"] == "cuentas"
    assert s["cuentas"]["detail"] == {"clinica": {"meta": False, "google_ads": False, "ga4": False, "crm": False}}


def test_never_returns_secret_values(tmp_path):
    secret = "EAAB-super-secreto-123"
    (tmp_path / ".env").write_text(f"VACHO_PUBLISH_KEY=vch_otro_secreto\nGOOGLE_ADS_CLIENT_SECRET={secret}\n")
    (tmp_path / "clients").mkdir()
    (tmp_path / "clients/clinica.env").write_text(f"META_ACCESS_TOKEN={secret}\nMETA_AD_ACCOUNT_ID=123\n")
    out = first_steps(ClientConfigs(tmp_path), [], None)
    text = json.dumps(out)
    assert secret not in text and "vch_otro_secreto" not in text
    assert _steps(out)["portal"]["done"] is True


def test_sync_pending_until_every_connected_platform_has_data(tmp_path):
    (tmp_path / ".env").write_text("")
    (tmp_path / "clients").mkdir()
    (tmp_path / "clients/clinica.env").write_text("META_ACCESS_TOKEN=t\nMETA_AD_ACCOUNT_ID=1\nGA4_PROPERTY_ID=9\n")
    cov = [{"client": "clinica", "platform": "meta"}]
    out = first_steps(ClientConfigs(tmp_path), cov, None)
    s = _steps(out)
    assert s["cuentas"]["done"] and not s["datos"]["done"]
    assert s["datos"]["detail"] == {"pendiente": {"clinica": ["ga4"]}}
    cov.append({"client": "clinica", "platform": "ga4"})
    out = first_steps(ClientConfigs(tmp_path), cov, None)
    assert out["next"]["key"] == "sync_diario"
    out = first_steps(ClientConfigs(tmp_path), cov, "07:00",
                      {"installed": "0.39.0", "latest": "0.40.0", "channel": "estable", "up_to_date": False})
    assert not out["ready"] and out["next"]["key"] == "contexto" and "docs/CONTEXTO.md" in out["next"]["how"]
    (tmp_path / "clients/clinica.contexto.md").write_text("# Contexto\n")
    out = first_steps(ClientConfigs(tmp_path), cov, "07:00",
                      {"installed": "0.39.0", "latest": "0.40.0", "channel": "estable", "up_to_date": False})
    assert out["ready"] and out["progress"] == "6/6" and out["next"] is None
    assert any("clinica" in q for q in out["try"])
    assert _steps(out)["version"]["done"] is False and _steps(out)["version"]["optional"]


def test_single_client_mode_counts_root_credentials(tmp_path):
    (tmp_path / ".env").write_text("GA4_PROPERTY_ID=9\n")
    out = first_steps(ClientConfigs(tmp_path), [{"client": "default", "platform": "ga4"}], "07:00")
    assert out["next"]["key"] == "contexto" and out["next"]["detail"] == {"sin_ficha": ["default"]}
    (tmp_path / "clients").mkdir()
    (tmp_path / "clients/default.contexto.md").write_text("# Contexto\n")
    out = first_steps(ClientConfigs(tmp_path), [{"client": "default", "platform": "ga4"}], "07:00")
    assert out["ready"]


def test_connections_crm_by_token_or_sheet(tmp_path):
    (tmp_path / ".env").write_text("CRM_SHEET_ID=abc\n")
    assert connections(ClientConfigs(tmp_path).settings())["crm"] is True
