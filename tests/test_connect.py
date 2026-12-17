import json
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
    assert a.handle("GET", "/wrong-key/", H, b"", PORT)[0] == 404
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
