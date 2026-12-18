"""0.58.5: parallel tool calls in one process (the MCP server) share the local store safely."""
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from vacho.errors import ConfigError
from vacho.store import db as dbmod
from vacho.store.db import Store


def _seed(store):
    with store.connect() as con:
        con.execute("SELECT 1")


def test_query_and_connect_in_parallel(tmp_path):
    store = Store(tmp_path)
    _seed(store)

    def reader(i):
        if i % 2:
            return store.query("SELECT count(*) AS n FROM fact_daily")["rows"][0]["n"]
        with store.connect() as con:
            return con.execute("SELECT count(*) FROM v_campaign_daily").fetchone()[0]

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(reader, range(40))) == [0] * 40


def test_schema_runs_once_and_again_if_file_removed(tmp_path):
    store = Store(tmp_path)
    _seed(store)
    assert str(store.path) in dbmod._SCHEMA_READY
    store.path.unlink()
    with store.connect() as con:  # recreated, schema applied again
        assert con.execute("SELECT count(*) FROM fact_daily").fetchone()[0] == 0


def test_query_says_busy_instead_of_failing(tmp_path, monkeypatch):
    store = Store(tmp_path)
    _seed(store)
    monkeypatch.setattr(dbmod, "QUERY_WAIT_SECONDS", 0.2)
    started, release = threading.Event(), threading.Event()

    def long_sync():
        with store.connect():
            started.set()
            release.wait(5)

    t = threading.Thread(target=long_sync)
    t.start()
    started.wait(5)
    try:
        with pytest.raises(ConfigError, match="busy"):
            store.query("SELECT 1 AS x")
    finally:
        release.set()
        t.join()
    assert store.query("SELECT 1 AS x")["rows"] == [{"x": 1}]
