

def test_printing_settings_never_shows_a_credential():
    from vacho.config import Settings
    vals = {k: f"SECRET_{k}" for k in ("META_ACCESS_TOKEN", "META_APP_SECRET", "META_WRITE_ACCESS_TOKEN",
                                       "GOOGLE_ADS_DEVELOPER_TOKEN", "GOOGLE_ADS_CLIENT_SECRET",
                                       "GOOGLE_ADS_REFRESH_TOKEN", "RESPONDIO_API_TOKEN")}
    s = Settings.from_values({**vals, "META_AD_ACCOUNT_ID": "act_1"}, client="c")
    for text in (repr(s), str(s), f"{s}", str(Exception(s))):
        assert "SECRET_" not in text and "<set>" in text and "act_1" in text
    assert s.meta_access_token == "SECRET_META_ACCESS_TOKEN"  # the value itself is untouched
