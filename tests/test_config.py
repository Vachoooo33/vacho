

def test_printing_settings_never_shows_a_credential():
    from vacho.config import Settings
    vals = {k: f"SECRET_{k}" for k in ("META_ACCESS_TOKEN", "META_APP_SECRET", "META_WRITE_ACCESS_TOKEN",
                                       "GOOGLE_ADS_DEVELOPER_TOKEN", "GOOGLE_ADS_CLIENT_SECRET",
                                       "GOOGLE_ADS_REFRESH_TOKEN", "RESPONDIO_API_TOKEN")}
    s = Settings.from_values({**vals, "META_AD_ACCOUNT_ID": "act_1"}, client="c")
    for text in (repr(s), str(s), f"{s}", str(Exception(s))):
        assert "SECRET_" not in text and "<set>" in text and "act_1" in text
    assert s.meta_access_token == "SECRET_META_ACCESS_TOKEN"  # the value itself is untouched


def test_env_files_in_any_windows_encoding(tmp_path):
    """A profile saved by PowerShell 5.1 (UTF-16), old Notepad (BOM) or ANSI still reads, accents included."""
    from vacho.config import ClientConfigs, env_values
    (tmp_path / "clients").mkdir()
    line = "META_AD_ACCOUNT_ID=act_1\nCRM_STAGE_NAMES=Agendó|Asistió\n"
    cases = {"u16": line.encode("utf-16"), "bom": line.encode("utf-8-sig"), "ansi": line.encode("cp1252"),
             "utf8": line.encode("utf-8")}
    for name, raw in cases.items():
        (tmp_path / "clients" / f"{name}.env").write_bytes(raw)
        vals = env_values(tmp_path / "clients" / f"{name}.env")
        assert vals["META_AD_ACCOUNT_ID"] == "act_1", name  # no BOM glued to the first key
        assert vals["CRM_STAGE_NAMES"] == "Agendó|Asistió", name
    assert env_values(tmp_path / "nope.env") == {}
    reg = ClientConfigs(tmp_path)
    assert reg.settings("u16").meta_ad_account_id == "act_1"
