import json
import os
import threading
import urllib.request

import pytest

from vacho import connect as cn
from vacho.config import env_values

PORT = 5555
H = {"host": f"127.0.0.1:{PORT}", "content-type": "application/json", "origin": f"http://127.0.0.1:{PORT}"}
GOOGLE_JSON = json.dumps({"installed": {"client_id": "abc.apps.googleusercontent.com", "client_secret": "s3cret-xyz"}})
TOKEN = "EAAB" + "x" * 60


@pytest.fixture
def home(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("VACHO_TIMEZONE=America/Lima\n")
    (tmp_path / "clients/tienda.env").write_text("VACHO_CLIENT_NAME=Tienda\n")
    return tmp_path


def app(home, **kw):
    kw.setdefault("meta_check", lambda t, a, s=None, v=None: {"name": "Cuenta Tienda", "currency": "PEN", "can_write": False})
    kw.setdefault("respondio_check", lambda t: {"users": 4})
    return cn.ConnectApp(home, key="k" * 32, **kw)


def call(a, action, body=None, method="POST", headers=None):
    code, ctype, data = a.handle(method, f"/{a.key}/{action}", headers or H,
                                 json.dumps(body or {}).encode(), PORT)
    return code, (json.loads(data) if "json" in ctype else data)


def test_rejects_other_hosts_keys_and_origins(home):
    a = app(home)
    assert a.handle("GET", f"/{a.key}/", {"host": "evil.com"}, b"", PORT)[0] == 403
    code, ctype, html = a.handle("GET", "/wrong-key/", H, b"", PORT)
    assert code == 404 and b"vacho conectar" in html and a.key.encode() not in html
    assert a.handle("GET", "/", H, b"", PORT)[0] == 404
    assert a.handle("POST", "/wrong-key/meta", H, b"{}", PORT)[:2] == (404, "text/plain")
    assert call(a, "meta", {}, headers={**H, "origin": "https://evil.com"})[0] == 403
    assert call(a, "meta", {}, headers={**H, "content-type": "text/plain"})[0] == 415
    code, ctype, html = a.handle("GET", f"/{a.key}/", H, b"", PORT)
    assert code == 200 and b"Conectar cuentas" in html


def test_meta_saves_after_check_and_never_returns_the_token(home):
    a = app(home)
    code, out = call(a, "meta", {"client": "tienda", "token": TOKEN, "account": "act_123"})
    assert code == 200 and "Cuenta Tienda" in out["message"] and TOKEN not in json.dumps(out)
    v = env_values(home / "clients/tienda.env")
    assert v["META_ACCESS_TOKEN"] == TOKEN and v["META_AD_ACCOUNT_ID"] == "123"
    assert v["VACHO_CLIENT_NAME"] == "Tienda"  # the rest of the profile stays
    state = json.dumps(call(a, "state", method="GET")[1])
    assert TOKEN not in state and '"meta": true' in state


def test_meta_refuses_write_tokens_bad_input_and_platform_errors(home):
    a = app(home, meta_check=lambda *x: {"name": "X", "can_write": True})
    code, out = call(a, "meta", {"client": "tienda", "token": TOKEN, "account": "123"})
    assert code == 400 and "ads_management" in out["message"]
    assert "META_ACCESS_TOKEN" not in env_values(home / "clients/tienda.env")
    assert call(a, "meta", {"client": "tienda", "token": "corto", "account": "123"})[0] == 400
    assert call(a, "meta", {"client": "tienda", "token": TOKEN, "account": "abc"})[0] == 400

    def boom(*x):
        raise RuntimeError("Invalid OAuth access token " + TOKEN)
    code, out = call(app(home, meta_check=boom), "meta", {"client": "tienda", "token": TOKEN, "account": "1"})
    assert code == 400 and TOKEN not in out["message"] and "Meta" in out["message"]


def test_client_must_exist_and_can_be_created(home):
    a = app(home)
    assert call(a, "respondio", {"client": "otro", "token": TOKEN})[0] == 400
    assert call(a, "client", {"name": "Mal Nombre"})[0] == 400
    assert call(a, "client", {"name": "otro"})[0] == 200
    code, out = call(a, "respondio", {"client": "otro", "token": TOKEN})
    assert code == 200 and "4" in out["message"]
    assert env_values(home / "clients/otro.env")["RESPONDIO_API_TOKEN"] == TOKEN


def test_google_file_ids_and_login(home):
    calls = []
    done = threading.Event()

    def login(only):
        calls.append(only)
        done.set()
    a = app(home, google_login=login)
    assert call(a, "google", {"ads": True})[0] == 400  # no app file yet
    assert call(a, "google-file", {"json": "{}"})[0] == 400
    assert not (home / cn.OAUTH_FILE).exists()
    assert call(a, "google-file", {"json": GOOGLE_JSON})[0] == 200
    assert (home / cn.OAUTH_FILE).is_file()
    assert call(a, "google", {"ads": True, "ga4": True, "sheets": False})[0] == 200
    assert done.wait(2) and calls == ["ads,ga4"]
    code, out = call(a, "google-ids", {"client": "tienda", "ga4": "123456", "ads": "822-336-7517"})
    assert code == 200
    v = env_values(home / "clients/tienda.env")
    assert v["GA4_PROPERTY_ID"] == "123456" and v["GOOGLE_ADS_CUSTOMER_ID"] == "8223367517"
    assert call(a, "google-ids", {"client": "tienda", "ga4": "G-ABC"})[0] == 400
    assert "s3cret" not in json.dumps(call(a, "state", method="GET")[1])


def test_english_and_done(home):
    a = cn.ConnectApp(home, lang="en", key="k" * 32)
    assert b"Connect accounts" in a.handle("GET", f"/{a.key}/", H, b"", PORT)[2]
    assert call(a, "done")[0] == 200 and a.done.is_set()


def test_server_runs_on_localhost_and_stops_on_done(home):
    urls = []
    t = threading.Thread(target=lambda: cn.serve(home, "tienda", open_browser=False, out=urls.append), daemon=True)
    t.start()
    for _ in range(50):
        if urls:
            break
        threading.Event().wait(0.05)
    url = urls[0].split("\n")[-1]
    assert url.startswith("http://127.0.0.1:")
    with urllib.request.urlopen(url + "state") as r:
        assert json.load(r)["client"] == "tienda"
    req = urllib.request.Request(url + "done", data=b"{}", method="POST",
                                 headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req) as r:
        assert json.load(r)["ok"]
    t.join(5)
    assert not t.is_alive()


def test_test_saved_reports_each_platform_without_keys(home):
    (home / ".env").write_text("GOOGLE_ADS_CLIENT_ID=cid\nGOOGLE_ADS_CLIENT_SECRET=s3cret-xyz\n"
                               "GOOGLE_ADS_REFRESH_TOKEN=refresh-abc\n")
    (home / "clients/tienda.env").write_text(f"META_ACCESS_TOKEN={TOKEN}\nMETA_AD_ACCOUNT_ID=act_868\n"
                                            f"RESPONDIO_API_TOKEN={TOKEN}\nGA4_PROPERTY_ID=123\n"
                                            "GOOGLE_ADS_CUSTOMER_ID=8223367517\n")
    seen = {}

    def gcheck(cid, secret, refresh):
        seen["google"] = (cid, refresh)
        return {"ok": True}
    a = app(home, google_check=gcheck)
    code, out = call(a, "test", {"client": "tienda"})
    r = out["results"]
    assert code == 200 and r["meta"]["ok"] and "Cuenta Tienda" in r["meta"]["message"]
    assert r["google"]["ok"] and seen["google"] == ("cid", "refresh-abc")
    assert r["respondio"]["ok"] and "4" in r["respondio"]["message"]
    blob = json.dumps(out)
    assert TOKEN not in blob and "s3cret" not in blob and "refresh-abc" not in blob
    ids = call(a, "state", method="GET")[1]["ids"]
    assert ids == {"meta": "act_868", "ga4": "123", "ads": "822-336-7517", "gsc": None}


def test_test_saved_flags_write_tokens_and_failures(home):
    (home / "clients/tienda.env").write_text(f"META_ACCESS_TOKEN={TOKEN}\nMETA_AD_ACCOUNT_ID=1\n"
                                            f"RESPONDIO_API_TOKEN={TOKEN}\n")

    def bad(t):
        raise RuntimeError("401 " + TOKEN)
    a = app(home, meta_check=lambda *x: {"name": "X", "can_write": True}, respondio_check=bad)
    r = call(a, "test", {"client": "tienda"})[1]["results"]
    assert r["meta"]["warn"] and not r["meta"]["ok"] and "ads_read" in r["meta"]["message"]
    assert not r["respondio"]["ok"] and TOKEN not in r["respondio"]["message"]
    assert "google" not in r
    (home / "clients/tienda.env").write_text("")
    out = call(app(home), "test", {"client": "tienda"})[1]
    assert out["results"] == {} and out["message"]


def test_state_lists_google_scopes_any_client_uses(home):
    # one Google login serves every client, so the page ticks what any of them already uses
    (home / "clients/otra.env").write_text("CRM_SHEET_ID=1abc\nGA4_PROPERTY_ID=99\n")
    (home / "clients/tienda.env").write_text("GOOGLE_ADS_CUSTOMER_ID=8223367517\nGA4_PROPERTY_ID=12\n")
    use = call(app(home), "state", method="GET")[1]["in_use"]
    assert use == {"ads": ["tienda"], "ga4": ["otra", "tienda"], "sheets": ["otra"], "gsc": [], "drive": []}
    assert "1abc" not in json.dumps(use)


def test_a_client_with_its_own_google_login_is_apart(home):
    """0.60.2: it does not count among those the shared login serves, and a new account ID keeps entering straight."""
    file = home / "clients/tienda.env"
    file.write_text("GOOGLE_ADS_REFRESH_TOKEN=own-secret\nGOOGLE_ADS_CUSTOMER_ID=1234567890\nGOOGLE_ADS_LOGIN_CUSTOMER_ID=1234567890\n")
    st = call(app(home), "state", method="GET")[1]
    assert st["google_own"] is True and st["in_use"]["ads"] == [] and "own-secret" not in json.dumps(st)
    assert call(app(home), "google-ids", {"client": "tienda", "ads": "222-333-4444"})[0] == 200
    assert "GOOGLE_ADS_LOGIN_CUSTOMER_ID=2223334444" in file.read_text()


def test_link_reaches_a_pipe_right_away(home):
    # Claude runs vacho conectar in the background: the link must not sit in a pipe buffer
    import subprocess
    import sys
    code = ("from pathlib import Path; from vacho import connect as cn; import sys; "
            "cn.serve(Path(sys.argv[1]), 'tienda', open_browser=False, idle=60)")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
    p = subprocess.Popen([sys.executable, "-c", code, str(home)], stdout=subprocess.PIPE, text=True, env=env)
    lines = []
    reader = threading.Thread(target=lambda: lines.extend([p.stdout.readline(), p.stdout.readline()]), daemon=True)
    reader.start()
    try:
        reader.join(10)
        assert len(lines) == 2 and lines[1].startswith("http://127.0.0.1:")
    finally:
        p.kill()
        p.wait(5)


def test_google_login_keeps_drive_when_a_client_launches_from_a_tracker(home):
    """0.60.1: one login for all; connecting Google for a new client must not take Drive away from the others."""
    calls, done = [], threading.Event()
    a = app(home, google_login=lambda only: (calls.append(only), done.set()))
    call(a, "google-file", {"json": GOOGLE_JSON})
    (home / "clients/otro.env").write_text("TRACKER_SHEET_ID=abc123\n")
    use = call(a, "state", method="GET")[1]["in_use"]
    assert use["drive"] == ["otro"] and use["sheets"] == ["otro"]
    call(a, "client", {"name": "nuevo"})
    assert call(a, "google", {"ads": True, "sheets": True})[0] == 200
    assert done.wait(2) and calls == ["ads,sheets,drive"]


WRITE = "EAAC" + "y" * 60


def test_the_change_key_is_separate_and_must_be_able_to_change(home):
    """0.60.1: reading and changing use two keys; the page takes both and never shows them back."""
    can = {TOKEN: False, WRITE: True}
    a = app(home, meta_check=lambda tok, *x: {"name": "Cuenta Tienda", "currency": "PEN", "can_write": can[tok]})
    env = home / "clients/tienda.env"
    assert call(a, "write", {"client": "tienda", "token": WRITE})[0] == 400  # the read key goes first
    assert call(a, "meta", {"client": "tienda", "token": TOKEN, "account": "123"})[0] == 200
    code, out = call(a, "write", {"client": "tienda", "token": TOKEN})
    assert code == 400 and "mismo token" in out["message"]
    assert call(a, "write", {"client": "tienda", "token": "corto"})[0] == 400
    code, out = call(a, "write", {"client": "tienda", "token": WRITE})
    assert code == 200 and "VACHO_ENABLE_WRITES" in out["message"] and WRITE not in json.dumps(out)
    v = env_values(env)
    assert v["META_WRITE_ACCESS_TOKEN"] == WRITE and v["META_ACCESS_TOKEN"] == TOKEN
    state = json.dumps(call(a, "state", method="GET")[1])
    assert '"write": true' in state and WRITE not in state
    (home / ".env").write_text("VACHO_ENABLE_WRITES=true\n")
    assert "VACHO_ENABLE_WRITES" not in call(a, "write", {"client": "tienda", "token": WRITE})[1]["message"]
    r = call(a, "test", {"client": "tienda"})[1]["results"]
    assert r["meta"]["ok"] and r["write"]["ok"]
    can[WRITE] = False
    assert call(a, "write", {"client": "tienda", "token": WRITE})[0] == 400
    assert not call(a, "test", {"client": "tienda"})[1]["results"]["write"]["ok"]


def test_each_client_can_have_its_own_meta_app(home):
    """0.60.1: the app secret in the root .env may be another client's app; Meta refuses the token with it."""
    mine, other = "a1" * 16, "b2" * 16
    (home / ".env").write_text(f"META_APP_SECRET={other}\n")
    seen = []

    def check(tok, acc, secret=None, version=None):
        seen.append(secret)
        if secret != mine:
            raise RuntimeError("Invalid appsecret_proof provided in the API argument (HTTP 400, code 100)")
        return {"name": "Cuenta Tienda", "currency": "PEN", "can_write": tok == WRITE}
    a = app(home, meta_check=check)
    body = {"client": "tienda", "token": TOKEN, "account": "123"}
    code, out = call(a, "meta", body)
    assert code == 400 and "otra app" in out["message"] and seen == [other]
    assert call(a, "meta", {**body, "secret": "no-es-clave"})[0] == 400 and len(seen) == 1
    code, out = call(a, "meta", {**body, "secret": mine})
    assert code == 200 and mine not in json.dumps(out)
    assert env_values(home / "clients/tienda.env")["META_APP_SECRET"] == mine
    assert env_values(home / ".env")["META_APP_SECRET"] == other  # the other client keeps its own
    assert call(a, "write", {"client": "tienda", "token": WRITE})[0] == 200 and seen[-1] == mine


def test_every_text_of_the_page_exists_in_both_languages():
    assert set(cn.T["es"]) == set(cn.T["en"])
