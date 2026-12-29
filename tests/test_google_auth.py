import json

import pytest

from vacho.config import ClientConfigs
from vacho.errors import ConfigError
from vacho.google_auth import authorize, upsert_env


def test_upsert_env_replaces_commented_and_appends(tmp_path):
    p = tmp_path / ".env"
    p.write_text("# comment\n# GOOGLE_ADS_CLIENT_ID=\nVACHO_TIMEZONE=America/Lima\n")
    upsert_env(p, {"GOOGLE_ADS_CLIENT_ID": "abc", "GOOGLE_ADS_REFRESH_TOKEN": "r"})
    assert p.read_text() == ("# comment\nGOOGLE_ADS_CLIENT_ID=abc\nVACHO_TIMEZONE=America/Lima\n"
                             "GOOGLE_ADS_REFRESH_TOKEN=r\n")


def test_authorize_writes_root_env_and_prints_no_secret(tmp_path):
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets/c.json").write_text(json.dumps(
        {"installed": {"client_id": "id.apps", "client_secret": "s3cr3t-value"}}))
    (tmp_path / ".env").write_text("VACHO_TIMEZONE=America/Lima\n")
    out = authorize(tmp_path, "secrets/c.json", "999-000-1111", flow_runner=lambda p: "rtok-value")
    assert "s3cr3t-value" not in json.dumps(out) and "rtok-value" not in json.dumps(out)
    env = (tmp_path / ".env").read_text()
    assert "GOOGLE_ADS_REFRESH_TOKEN=rtok-value" in env and "GOOGLE_ADS_LOGIN_CUSTOMER_ID=9990001111" in env


def test_authorize_rejects_web_clients(tmp_path):
    (tmp_path / "c.json").write_text(json.dumps({"web": {"client_id": "a", "client_secret": "b"}}))
    with pytest.raises(ConfigError):
        authorize(tmp_path, "c.json", flow_runner=lambda p: "x")


def test_client_profile_inherits_root_google_creds_and_needs_no_developer_token(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("GOOGLE_ADS_CLIENT_ID=i\nGOOGLE_ADS_CLIENT_SECRET=s\n"
                                   "GOOGLE_ADS_REFRESH_TOKEN=r\nGOOGLE_ADS_LOGIN_CUSTOMER_ID=9\n")
    (tmp_path / "clients/clinica.env").write_text(
        "GOOGLE_ADS_DEVELOPER_TOKEN=\nGOOGLE_ADS_CLIENT_ID=\nGOOGLE_ADS_CUSTOMER_ID=123-456-7890\n")
    s = ClientConfigs(tmp_path).settings("clinica")
    assert s.gads_client_id == "i" and s.gads_customer_id == "123-456-7890"
    s.require_google_ads()  # no developer token needed any more


def test_google_auth_asks_for_ads_ga4_sheets_drive_and_search_console_read():
    from vacho.google_auth import SCOPES
    assert SCOPES == ["https://www.googleapis.com/auth/adwords",
                      "https://www.googleapis.com/auth/analytics.readonly",
                      "https://www.googleapis.com/auth/spreadsheets",      # 0.22: Vacho's tracker columns
                      "https://www.googleapis.com/auth/drive.readonly",   # 0.22: pieces linked in the tracker
                      "https://www.googleapis.com/auth/webmasters.readonly"]  # 0.59: Search Console


def test_ga4_uses_google_login_when_no_service_account_file(tmp_path):
    from types import SimpleNamespace as NS
    import pytest
    from vacho.errors import ConfigError
    from vacho.sources.ga4 import build_ga4_client
    s = NS(ga4_credentials_file="secrets/ga4-service-account.json",  # template default, file absent
           gads_client_id="cid", gads_client_secret="sec", gads_refresh_token="rt")
    creds = build_ga4_client(s, tmp_path)._transport._credentials
    assert type(creds).__name__ == "Credentials" and creds.refresh_token == "rt"
    assert creds.scopes == ["https://www.googleapis.com/auth/analytics.readonly"]  # read-only, never Ads
    no_login = NS(ga4_credentials_file="secrets/missing.json", gads_client_id=None,
                  gads_client_secret=None, gads_refresh_token=None)
    with pytest.raises(ConfigError, match="does not exist"):
        build_ga4_client(no_login, tmp_path)


def test_authorize_warns_when_a_client_profile_hides_the_new_login(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / "c.json").write_text(json.dumps({"installed": {"client_id": "a", "client_secret": "b"}}))
    (tmp_path / "clients/cliente_demo.env").write_text("GOOGLE_ADS_REFRESH_TOKEN=old-secret\n")
    (tmp_path / "clients/otro.env").write_text("GOOGLE_ADS_REFRESH_TOKEN=\n")
    out = authorize(tmp_path, "c.json", flow_runner=lambda p: "new")
    assert "cliente_demo" in out["warning"] and "otro" not in out["warning"]
    assert "old-secret" not in json.dumps(out)


def test_only_asks_for_the_scopes_the_user_needs(tmp_path):
    from vacho.errors import ConfigError
    from vacho.google_auth import ANALYTICS_SCOPE, ADWORDS_SCOPE, SCOPES, scopes_for
    assert scopes_for(None)[0] == SCOPES
    assert scopes_for("ga4")[0] == [ANALYTICS_SCOPE]
    assert scopes_for(" GA4 , ads ")[0] == [ADWORDS_SCOPE, ANALYTICS_SCOPE]
    with pytest.raises(ConfigError):
        scopes_for("ga4,youtube")
    (tmp_path / "c.json").write_text(json.dumps({"installed": {"client_id": "a", "client_secret": "b"}}))
    out = authorize(tmp_path, "c.json", flow_runner=lambda p: "t", only="ga4")
    assert out["scopes"] == ["GA4 (read-only)"] and "only covers" in out["note"]
    assert "note" not in authorize(tmp_path, "c.json", flow_runner=lambda p: "t")


@pytest.fixture
def agency(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / "c.json").write_text(json.dumps({"installed": {"client_id": "id.apps", "client_secret": "s3cr3t-value"}}))
    (tmp_path / ".env").write_text("GOOGLE_ADS_CLIENT_ID=i\nGOOGLE_ADS_CLIENT_SECRET=s\nGOOGLE_ADS_REFRESH_TOKEN=agency\n"
                                   "GOOGLE_ADS_LOGIN_CUSTOMER_ID=9990001111\n")
    (tmp_path / "clients/tienda.env").write_text("META_AD_ACCOUNT_ID=1\n")
    (tmp_path / "clients/otro.env").write_text("GOOGLE_ADS_CUSTOMER_ID=5550001111\n")
    return tmp_path


def test_a_client_can_sign_in_with_its_own_google_user(agency):
    """0.60.2: nobody is added to the client's account and the login of the others stays as it was."""
    from vacho.google_auth import authorize_client
    before, seen = (agency / ".env").read_text(), []

    def check(s):
        seen.append((s.gads_refresh_token, s.gads_customer_id, s.gads_login_customer_id))
        return {"name": "Tienda Demo", "currency": "PEN"}
    out = authorize_client(agency, "tienda", "c.json", "123-456-7890", flow_runner=lambda p: "own-token", check=check)
    assert out["account"]["name"] == "Tienda Demo" and out["scopes"] == ["Google Ads"]
    assert "own-token" not in json.dumps(out) and "s3cr3t-value" not in json.dumps(out)
    assert seen == [("own-token", "1234567890", "1234567890")]  # not through the agency's manager account
    assert (agency / ".env").read_text() == before
    cfg = ClientConfigs(agency)
    own, other = cfg.settings("tienda"), cfg.settings("otro")
    assert (own.gads_refresh_token, own.gads_login_customer_id, own.meta_ad_account_id) == ("own-token", "1234567890", "1")
    assert (other.gads_refresh_token, other.gads_login_customer_id) == ("agency", "9990001111")


def test_the_wrong_google_user_saves_nothing(agency):
    from vacho.google_auth import authorize_client
    file = agency / "clients/tienda.env"
    before = file.read_text()

    def check(s):
        raise RuntimeError("USER_PERMISSION_DENIED")
    with pytest.raises(ConfigError, match="No guardé nada.*USER_PERMISSION_DENIED"):
        authorize_client(agency, "tienda", "c.json", "1234567890", flow_runner=lambda p: "own-token", check=check)
    for args in (("nadie", "c.json", "1234567890"), ("tienda", "c.json", None), ("tienda", "c.json", "12")):
        with pytest.raises(ConfigError):  # said before opening Google's page
            authorize_client(agency, *args, flow_runner=lambda p: pytest.fail("opened Google"), check=check)
    assert file.read_text() == before


def test_a_clients_own_login_asks_for_what_that_client_already_uses(agency):
    from vacho.google_auth import authorize_client
    file = agency / "clients/tienda.env"
    file.write_text("GA4_PROPERTY_ID=77\nCRM_SHEET_ID=abc\nGOOGLE_ADS_CUSTOMER_ID=123-456-7890\n")
    out = authorize_client(agency, "tienda", "c.json", flow_runner=lambda p: "t", check=lambda s: {})
    assert out["scopes"] == ["Google Ads", "GA4 (read-only)", "Sheets"]


def test_google_auth_command_for_one_client(agency, monkeypatch, capsys):
    from vacho import cli, google_auth
    monkeypatch.setenv("VACHO_HOME", str(agency))
    got = {}
    monkeypatch.setattr(google_auth, "authorize_client", lambda *a, **k: got.update(a=a, k=k) or {"ok": True})
    assert cli.run(["google-auth", "--client", "tienda", "--cuenta", "123-456-7890"]) == 0
    assert got["a"][1] == "tienda" and got["a"][3] == "123-456-7890"
    assert cli.run(["google-auth", "--cuenta", "123-456-7890"]) == 2 and "--client" in capsys.readouterr().err
