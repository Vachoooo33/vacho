"""0.31.1: a stored sync error must never show the Meta token (an old network error carried the full URL)."""
from vacho.errlog import clean
from vacho.store.db import Store

LEAK = ("HTTPSConnectionPool(host='graph.facebook.com'): Max retries exceeded with url: "
        "/v21.0/act_1/insights?fields=spend&access_token=EAAGabcdefghijklmnop1234567890XYZ&appsecret_proof=ab12")


def test_clean_masks_meta_token_in_url():
    out = clean(LEAK)
    assert "EAAGabcdefghijklmnop" not in out
    assert "graph.facebook.com" in out


def test_log_run_and_old_rows_are_scrubbed(tmp_path):
    st = Store(tmp_path)
    with st.connect() as con:
        con.execute("INSERT INTO sync_runs VALUES ('c', 'meta', NULL, NULL, 0, 'error', ?, now(), now())", [LEAK])
        st.log_run(con, "c", "meta", None, None, 0, "error", LEAK, None)
        errs = [e for (e,) in con.execute("SELECT error FROM sync_runs").fetchall()]
    assert len(errs) == 2 and all("EAAG" not in e for e in errs)
