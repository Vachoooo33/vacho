"""Local store: one DuckDB file per Vacho install (default data/vacho.duckdb).

Three layers, like a small warehouse:
- raw_rows    every API record exactly as the platform returned it (JSON), per day.
- fact_daily  the same rows normalised to one shape across platforms, with the full
              hierarchy (campaign → ad set/ad group → ad) on every row.
- ga4_daily   GA4 sessions, users and key events by day × source × medium × campaign.
Views on top (v_campaign_daily, v_adset_daily, v_ad_daily, v_account_daily) are what
Claude, exports and the client portal read.

Decisions:
- Each level is stored as the platform reports it, not summed from the level below:
  Performance Max has no ads (its spend only shows at campaign/asset-group level) and
  reach is not additive. So campaign totals are always exact.
- Re-syncing a window first deletes that window: re-runs are idempotent and late
  attribution (Meta's 7-day click window) overwrites stale numbers.
- Connections are short-lived (open, work, close): DuckDB allows one writer process,
  so a `vacho sync` from the terminal must not collide with the running MCP server.
- query() opens the file read-only with external access disabled: SQL from Claude can
  read the store, never write it, read other files or reach the network.
"""

from __future__ import annotations

import json
import re
import threading
import time
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from ..errors import ConfigError, InputError

SCHEMA = """
CREATE TABLE IF NOT EXISTS raw_rows (
  client VARCHAR NOT NULL, platform VARCHAR NOT NULL, account_id VARCHAR NOT NULL,
  entity_kind VARCHAR NOT NULL, date DATE NOT NULL, entity_id VARCHAR NOT NULL,
  payload JSON NOT NULL, synced_at TIMESTAMP NOT NULL,
  PRIMARY KEY (client, platform, account_id, entity_kind, date, entity_id)
);
CREATE TABLE IF NOT EXISTS fact_daily (
  client VARCHAR NOT NULL, platform VARCHAR NOT NULL, account_id VARCHAR NOT NULL,
  level VARCHAR NOT NULL,        -- campaign | adset | ad (Google ad groups and asset groups = adset)
  entity_kind VARCHAR NOT NULL,  -- campaign | adset | ad_group | asset_group | ad
  date DATE NOT NULL, entity_id VARCHAR NOT NULL, entity_name VARCHAR,
  campaign_id VARCHAR, campaign_name VARCHAR, adset_id VARCHAR, adset_name VARCHAR,
  ad_id VARCHAR, ad_name VARCHAR, currency VARCHAR,
  spend DOUBLE, impressions BIGINT, clicks BIGINT, reach BIGINT,
  results DOUBLE, result_type VARCHAR, conversions_value DOUBLE,
  extra JSON, synced_at TIMESTAMP NOT NULL,
  PRIMARY KEY (client, platform, account_id, entity_kind, date, entity_id)
);
CREATE TABLE IF NOT EXISTS ga4_daily (
  client VARCHAR NOT NULL, property_id VARCHAR NOT NULL, date DATE NOT NULL,
  source VARCHAR NOT NULL, medium VARCHAR NOT NULL, campaign VARCHAR NOT NULL,
  campaign_id VARCHAR NOT NULL, sessions BIGINT, users BIGINT, key_events DOUBLE,
  extra JSON, synced_at TIMESTAMP NOT NULL,
  PRIMARY KEY (client, property_id, date, source, medium, campaign, campaign_id)
);
CREATE TABLE IF NOT EXISTS crm_contacts (
  client VARCHAR NOT NULL, contact_id VARCHAR NOT NULL, contact_key VARCHAR,
  created_date DATE, lifecycle VARCHAR, campaign_name VARCHAR, adset_name VARCHAR,
  ad_name VARCHAR, synced_at TIMESTAMP NOT NULL,
  PRIMARY KEY (client, contact_id)
);
CREATE TABLE IF NOT EXISTS crm_outcomes (
  client VARCHAR NOT NULL, row_num INTEGER NOT NULL, date DATE NOT NULL, contact_key VARCHAR,
  location VARCHAR, reason VARCHAR, origin_note VARCHAR, confirm_status VARCHAR,
  booked BOOLEAN, won BOOLEAN, first_date DATE, synced_at TIMESTAMP NOT NULL,
  PRIMARY KEY (client, row_num)
);
CREATE TABLE IF NOT EXISTS attention_weekly (
  client VARCHAR NOT NULL, week_end DATE NOT NULL, final BOOLEAN, contacts INTEGER,
  first_reply_pct INTEGER, handoffs INTEGER, handoff_median DOUBLE, handoff_over1h_pct INTEGER,
  silences INTEGER, followed_pct INTEGER, unanswered INTEGER, computed_at TIMESTAMP NOT NULL,
  PRIMARY KEY (client, week_end)
);
ALTER TABLE attention_weekly ADD COLUMN IF NOT EXISTS recontacted INTEGER;
ALTER TABLE attention_weekly ADD COLUMN IF NOT EXISTS reactivated_pct INTEGER;
ALTER TABLE crm_outcomes ADD COLUMN IF NOT EXISTS kind VARCHAR;
ALTER TABLE crm_outcomes ADD COLUMN IF NOT EXISTS amount DOUBLE;
ALTER TABLE crm_outcomes ADD COLUMN IF NOT EXISTS event_date DATE;
CREATE TABLE IF NOT EXISTS fact_age (
  client VARCHAR NOT NULL, platform VARCHAR NOT NULL, account_id VARCHAR NOT NULL, date DATE NOT NULL,
  campaign_id VARCHAR NOT NULL, campaign_name VARCHAR, age VARCHAR NOT NULL,
  spend DOUBLE, impressions BIGINT, clicks BIGINT, results DOUBLE, synced_at TIMESTAMP NOT NULL,
  PRIMARY KEY (client, platform, account_id, date, campaign_id, age)
);
CREATE TABLE IF NOT EXISTS fact_segment (
  client VARCHAR NOT NULL, platform VARCHAR NOT NULL, account_id VARCHAR NOT NULL, date DATE NOT NULL,
  campaign_id VARCHAR NOT NULL, campaign_name VARCHAR, dim VARCHAR NOT NULL, value VARCHAR NOT NULL,
  spend DOUBLE, impressions BIGINT, clicks BIGINT, results DOUBLE, synced_at TIMESTAMP NOT NULL,
  PRIMARY KEY (client, platform, account_id, date, campaign_id, dim, value)
);
CREATE TABLE IF NOT EXISTS account_funds (
  client VARCHAR NOT NULL, platform VARCHAR NOT NULL, account_id VARCHAR NOT NULL, kind VARCHAR,
  currency VARCHAR, remaining DOUBLE, spend_limit DOUBLE, spent DOUBLE, detail VARCHAR,
  checked_at TIMESTAMP NOT NULL, PRIMARY KEY (client, platform, account_id)
);
CREATE TABLE IF NOT EXISTS adset_dates (
  client VARCHAR NOT NULL, account_id VARCHAR NOT NULL, adset_id VARCHAR NOT NULL, name VARCHAR,
  end_time TIMESTAMPTZ NOT NULL, daily_budget DOUBLE, checked_at TIMESTAMP NOT NULL,
  PRIMARY KEY (client, account_id, adset_id)
);
CREATE TABLE IF NOT EXISTS competitor_ads (
  client VARCHAR NOT NULL, competitor VARCHAR NOT NULL, platform VARCHAR NOT NULL, seen_on DATE NOT NULL,
  ad_key VARCHAR NOT NULL, ad_id VARCHAR, started DATE, format VARCHAR, hook VARCHAR, offer VARCHAR, price VARCHAR,
  cta VARCHAR, destination VARCHAR, variants INTEGER, notes VARCHAR, saved_at TIMESTAMP NOT NULL,
  PRIMARY KEY (client, competitor, platform, seen_on, ad_key)
);
CREATE TABLE IF NOT EXISTS gsc_totals (
  client VARCHAR NOT NULL, site VARCHAR NOT NULL, date DATE NOT NULL, clicks DOUBLE, impressions DOUBLE,
  position DOUBLE, synced_at TIMESTAMP NOT NULL, PRIMARY KEY (client, site, date)
);
CREATE TABLE IF NOT EXISTS gsc_daily (
  client VARCHAR NOT NULL, site VARCHAR NOT NULL, date DATE NOT NULL, query VARCHAR NOT NULL, page VARCHAR NOT NULL,
  country VARCHAR NOT NULL, device VARCHAR NOT NULL, clicks DOUBLE, impressions DOUBLE, position DOUBLE,
  synced_at TIMESTAMP NOT NULL, PRIMARY KEY (client, site, date, query, page, country, device)
);
CREATE TABLE IF NOT EXISTS sync_runs (
  client VARCHAR, platform VARCHAR, start_date DATE, end_date DATE, rows BIGINT,
  status VARCHAR, error VARCHAR, started_at TIMESTAMP, finished_at TIMESTAMP
);
CREATE OR REPLACE VIEW v_campaign_daily AS SELECT * FROM fact_daily WHERE level = 'campaign';
CREATE OR REPLACE VIEW v_adset_daily AS SELECT * FROM fact_daily WHERE level = 'adset';
CREATE OR REPLACE VIEW v_ad_daily AS SELECT * FROM fact_daily WHERE level = 'ad';
CREATE OR REPLACE VIEW v_account_daily AS
  SELECT client, platform, account_id, date, any_value(currency) AS currency,
         sum(spend) AS spend, sum(impressions) AS impressions, sum(clicks) AS clicks,
         sum(results) AS results, any_value(result_type) AS result_type
  FROM fact_daily WHERE level = 'campaign'
  GROUP BY ALL;
"""

def _migrate(con) -> None:
    """0.41: the CRM sheet table used clinic words (crm_appointments, attended, branch, first_visit).
    Renamed once, in place, to words any business can use; the data stays."""
    have = {r[0] for r in con.execute(
        "SELECT table_name FROM information_schema.tables WHERE table_schema = 'main'").fetchall()}
    if "crm_appointments" not in have or "crm_outcomes" in have:
        return
    con.execute("ALTER TABLE crm_appointments RENAME TO crm_outcomes")
    cols = {r[0] for r in con.execute("SELECT column_name FROM information_schema.columns "
                                      "WHERE table_name = 'crm_outcomes'").fetchall()}
    for old, new in (("attended", "won"), ("branch", "location"), ("first_visit", "first_date")):
        if old in cols:
            con.execute(f"ALTER TABLE crm_outcomes RENAME COLUMN {old} TO {new}")


FACT_COLS = ["client", "platform", "account_id", "level", "entity_kind", "date", "entity_id",
             "entity_name", "campaign_id", "campaign_name", "adset_id", "adset_name", "ad_id",
             "ad_name", "currency", "spend", "impressions", "clicks", "reach", "results",
             "result_type", "conversions_value", "extra", "synced_at"]
CRM_COLS = {
    "crm_contacts": ["client", "contact_id", "contact_key", "created_date", "lifecycle",
                     "campaign_name", "adset_name", "ad_name", "synced_at"],
    "crm_outcomes": ["client", "row_num", "date", "contact_key", "location", "reason",
                         "origin_note", "confirm_status", "booked", "won", "first_date",
                         "synced_at", "kind", "amount", "event_date"],
}
GA4_COLS = ["client", "property_id", "date", "source", "medium", "campaign", "campaign_id",
            "sessions", "users", "key_events", "extra", "synced_at"]
READ_SQL = re.compile(r"^\s*(select|with|describe|show|summarize|from)\b", re.I)
LEVELS = ("campaign", "adset", "ad")


def now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _jsonable(v):
    if isinstance(v, (date, datetime)):
        return v.isoformat()
    return v


COPY_SUFFIX = re.compile(r"\s+(copia|copy)(\s+\d+)?$")


def name_aliases(history, norm) -> tuple[dict, dict]:
    """Meta renames: map every name an entity ever had to the name it has now.

    `history` = [(entity_id, name, last_date)]. Returns ({normalized old name: normalized current
    name}, {normalized current name: current name}). A name shared by two entities is ambiguous and
    is left alone. A CRM name that only differs by a trailing "copia"/"copy" (Meta's duplicate
    suffix) is matched by the caller through `alias` too, when that name never existed in Meta."""
    by_id: dict[str, list] = {}
    for eid, name, last in history:
        by_id.setdefault(str(eid), []).append((last, name))
    ids_of: dict[str, set] = {}
    for eid, names in by_id.items():
        for _, n in names:
            ids_of.setdefault(norm(n), set()).add(eid)
    alias, current = {}, {}
    for eid, names in by_id.items():
        now_name = max(names, key=lambda x: (x[0], x[1]))[1]
        cur = norm(now_name)
        current[cur] = now_name
        for _, n in names:
            k = norm(n)
            if k != cur and ids_of.get(k) == {eid}:
                alias[k] = cur
    return alias, current


class _Gate:
    """0.58.5: one process (the MCP server) can run tool calls at the same time. DuckDB shares one
    database per file inside a process, so a read-only query_data connection (other settings) can't
    open while a normal one is open, and two connections creating the schema at once collide
    (write-write conflict on the views). Normal connections share the gate; query_data takes it
    alone and waits a little, then says the store is busy instead of failing."""

    def __init__(self):
        self._cond = threading.Condition()
        self._shared = 0
        self._alone = False

    @contextmanager
    def shared(self):
        with self._cond:
            while self._alone:
                self._cond.wait()
            self._shared += 1
        try:
            yield
        finally:
            with self._cond:
                self._shared -= 1
                self._cond.notify_all()

    @contextmanager
    def alone(self, timeout: float):
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._alone or self._shared:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise ConfigError("The local store is busy (another Vacho task is using it, "
                                      "for example a sync).", hint="Try again in a minute.")
                self._cond.wait(left)
            self._alone = True
        try:
            yield
        finally:
            with self._cond:
                self._alone = False
                self._cond.notify_all()


QUERY_WAIT_SECONDS = 30
_GATES: dict[str, _Gate] = {}
_SCHEMA_READY: set[str] = set()
_GATES_LOCK = threading.Lock()


def _gate(path: str) -> _Gate:
    with _GATES_LOCK:
        return _GATES.setdefault(path, _Gate())


class Store:
    def __init__(self, data_dir: str | Path):
        self.dir = Path(data_dir)
        self.path = self.dir / "vacho.duckdb"

    def _duckdb(self):
        try:
            import duckdb
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise ConfigError("duckdb is not installed.", hint="pip install -e . again.") from exc
        return duckdb

    @contextmanager
    def connect(self):
        """Read-write connection that creates the schema. Closed on exit."""
        self.dir.mkdir(parents=True, exist_ok=True)
        path = str(self.path)
        with _gate(path).shared():
            existed = self.path.is_file()
            con = self._open(path)
            try:
                with _GATES_LOCK:  # schema once per process, never two at the same time
                    if path not in _SCHEMA_READY or not existed:
                        _migrate(con)
                        con.execute(SCHEMA)
                        _SCHEMA_READY.add(path)
                yield con
            finally:
                con.close()

    def _open(self, path: str, **kw):
        duckdb = self._duckdb()
        try:
            return duckdb.connect(path, **kw)
        except duckdb.IOException as exc:
            if "lock" in str(exc).lower():
                raise ConfigError("The local store is busy (another Vacho process is syncing).",
                                  hint="Wait for `vacho sync` to finish and try again.") from exc
            raise

    @property
    def exists(self) -> bool:
        return self.path.is_file()

    # ---- writes (only sync calls these) ------------------------------------------
    def replace_window(self, con, platform: str, client: str, account_id: str, kinds: list[str],
                       start: date, end: date, raw: list[tuple], facts: list[dict]) -> None:
        """Delete the window for these entity kinds, then insert. Caller holds a transaction."""
        for table in ("raw_rows", "fact_daily"):
            con.execute(f"DELETE FROM {table} WHERE client=? AND platform=? AND account_id=? "
                        f"AND entity_kind IN (SELECT unnest(?)) AND date BETWEEN ? AND ?",
                        [client, platform, account_id, kinds, start, end])
        if raw:
            con.executemany("INSERT INTO raw_rows VALUES (?, ?, ?, ?, ?, ?, ?, ?)", raw)
        if facts:
            con.executemany(f"INSERT INTO fact_daily ({', '.join(FACT_COLS)}) VALUES "
                            f"({', '.join('?' * len(FACT_COLS))})",
                            [[f.get(c) for c in FACT_COLS] for f in facts])

    def replace_age(self, con, platform: str, client: str, account_id: str, start: date, end: date,
                    rows: list[dict]) -> None:
        """0.55: spend and results by age per campaign and day. Caller holds a transaction."""
        con.execute("DELETE FROM fact_age WHERE client=? AND platform=? AND account_id=? AND date BETWEEN ? AND ?",
                    [client, platform, account_id, start, end])
        cols = ("client", "platform", "account_id", "date", "campaign_id", "campaign_name", "age", "spend",
                "impressions", "clicks", "results", "synced_at")
        if rows:
            con.executemany(f"INSERT INTO fact_age ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                            [[r.get(c) for c in cols] for r in rows])

    def replace_segment(self, con, platform: str, client: str, account_id: str, dim: str, start: date, end: date,
                        rows: list[dict]) -> None:
        """0.56: spend and results by gender or region per campaign and day. Caller holds a transaction."""
        con.execute("DELETE FROM fact_segment WHERE client=? AND platform=? AND account_id=? AND dim=? AND date "
                    "BETWEEN ? AND ?", [client, platform, account_id, dim, start, end])
        cols = ("client", "platform", "account_id", "date", "campaign_id", "campaign_name", "dim", "value", "spend",
                "impressions", "clicks", "results", "synced_at")
        if rows:
            con.executemany(f"INSERT INTO fact_segment ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                            [[r.get(c) for c in cols] for r in rows])

    def save_funds(self, con, client: str, platform: str, account_id: str, f: dict, checked_at) -> None:
        """0.58.6: the last reading of what is left to spend in one ad account (one row per account)."""
        con.execute("DELETE FROM account_funds WHERE client=? AND platform=? AND account_id=?",
                    [client, platform, account_id])
        con.execute("INSERT INTO account_funds (client, platform, account_id, kind, currency, remaining, spend_limit, "
                    "spent, detail, checked_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [client, platform, account_id, f.get("kind"), f.get("currency"), f.get("remaining"),
                     f.get("limit"), f.get("spent"), f.get("detail"), checked_at])

    def save_adset_dates(self, con, client: str, account_id: str, rows: list[dict], checked_at) -> None:
        """0.61: Meta ad sets that are ACTIVE and have an end date, as of the last sync."""
        con.execute("DELETE FROM adset_dates WHERE client=? AND account_id=?", [client, account_id])
        for r in rows:
            con.execute("INSERT OR REPLACE INTO adset_dates VALUES (?, ?, ?, ?, ?, ?, ?)",
                        [client, account_id, r["id"], r.get("name"), r["end"], r.get("daily_budget"), checked_at])

    def adset_dates(self, con, client: str) -> list[dict]:
        """`end` as text in UTC, so reading it needs no time zone package."""
        return [{"id": i, "name": n, "end": datetime.fromtimestamp(e, timezone.utc), "daily_budget": b}
                for i, n, e, b in con.execute(
                    "SELECT adset_id, name, epoch(end_time), daily_budget FROM adset_dates WHERE client = ? "
                    "ORDER BY end_time, name", [client]).fetchall()]

    def funds(self, con, client: str) -> list[dict]:
        cols = ("platform", "account_id", "kind", "currency", "remaining", "spend_limit", "spent", "detail",
                "checked_at")
        return [dict(zip(cols, r)) for r in con.execute(
            f"SELECT {', '.join(cols)} FROM account_funds WHERE client = ? ORDER BY platform", [client]).fetchall()]

    def replace_gsc(self, con, client: str, site: str, start: date, end: date, totals: list[dict],
                    rows: list[dict], synced) -> None:
        """0.59: Search Console totals per day and the detail per day, query, page, country and device.
        Caller holds a transaction."""
        for table in ("gsc_totals", "gsc_daily"):
            con.execute(f"DELETE FROM {table} WHERE client=? AND site=? AND date BETWEEN ? AND ?",
                        [client, site, start, end])
        if totals:
            con.executemany("INSERT INTO gsc_totals VALUES (?, ?, ?, ?, ?, ?, ?)",
                            [[client, site, r["date"], r["clicks"], r["impressions"], r["position"], synced]
                             for r in totals])
        if rows:
            con.executemany("INSERT INTO gsc_daily VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                            [[client, site, r["date"], r.get("query") or "", r.get("page") or "",
                              r.get("country") or "", r.get("device") or "", r["clicks"], r["impressions"],
                              r["position"], synced] for r in rows])

    def replace_ga4(self, con, client: str, property_id: str, start: date, end: date,
                    rows: list[dict]) -> None:
        con.execute("DELETE FROM ga4_daily WHERE client=? AND property_id=? AND date BETWEEN ? AND ?",
                    [client, property_id, start, end])
        if rows:
            con.executemany(f"INSERT INTO ga4_daily ({', '.join(GA4_COLS)}) VALUES "
                            f"({', '.join('?' * len(GA4_COLS))})",
                            [[r.get(c) for c in GA4_COLS] for r in rows])

    def replace_crm(self, con, table: str, client: str, rows: list[dict]) -> None:
        """Full refresh of one client's CRM table (caller holds a transaction)."""
        cols = CRM_COLS[table]
        con.execute(f"DELETE FROM {table} WHERE client = ?", [client])
        if rows:
            con.executemany(f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) VALUES "
                            f"({', '.join('?' * len(cols))})", [[r.get(c) for c in cols] for r in rows])

    def upsert_crm(self, con, table: str, client: str, rows: list[dict], key: str = "contact_id") -> None:
        """Replace only the given rows (incremental CRM sync; caller holds a transaction)."""
        cols = CRM_COLS[table]
        if rows:
            con.executemany(f"INSERT OR REPLACE INTO {table} ({', '.join(cols)}) VALUES "
                            f"({', '.join('?' * len(cols))})", [[r.get(c) for c in cols] for r in rows])

    def crm_secret(self) -> bytes:
        """Local key for hashing phone numbers. Created once; never leaves this PC.
        If it is deleted, the next sync re-hashes everything with a new key (still consistent)."""
        import secrets
        path = self.dir / ".crm_key"
        if not path.is_file():
            self.dir.mkdir(parents=True, exist_ok=True)
            path.write_text(secrets.token_hex(32))
        return bytes.fromhex(path.read_text().strip())

    ATT_COLS = ["week_end", "final", "contacts", "first_reply_pct", "handoffs", "handoff_median",
                "handoff_over1h_pct", "silences", "followed_pct", "unanswered", "recontacted",
                "reactivated_pct"]

    def save_attention(self, con, client: str, rows: list[dict]) -> None:
        """Weekly attention aggregates (team level, no contact ids): upsert by week."""
        cols = self.ATT_COLS
        for r in rows:
            con.execute("DELETE FROM attention_weekly WHERE client = ? AND week_end = ?", [client, r["week_end"]])
            con.execute(f"INSERT INTO attention_weekly (client, {', '.join(cols)}, computed_at) "
                        f"VALUES (?, {', '.join('?' * len(cols))}, ?)", [client] + [r.get(c) for c in cols] + [now()])

    def attention_stored(self, con, client: str) -> dict:
        rows = con.execute("SELECT week_end, final, computed_at, recontacted FROM attention_weekly "
                           "WHERE client = ?", [client]).fetchall()
        # weeks computed before 0.35 have no re-contacts: computed "long ago", so they are recomputed once
        return {r[0]: {"final": bool(r[1]), "computed": r[2].date() if r[3] is not None else date.min}
                for r in rows}

    def booked_contact_ids(self, con, client: str) -> set[str]:
        """Respond.io contact ids whose phone appears in the outcomes sheet as booked."""
        rows = con.execute("""
            SELECT DISTINCT c.contact_id FROM crm_contacts c JOIN crm_outcomes a
              ON a.client = c.client AND a.contact_key = c.contact_key
            WHERE c.client = ? AND c.contact_key IS NOT NULL AND a.booked IS NOT FALSE""", [client]).fetchall()
        return {str(r[0]) for r in rows}

    def attention_weeks(self, client: str, limit: int = 8) -> list[dict]:
        """Newest first. Empty when the store or the table has nothing for this client."""
        if not self.exists:
            return []
        with self.connect() as con:
            rows = con.execute(f"SELECT {', '.join(self.ATT_COLS)} FROM attention_weekly WHERE client = ? "
                               "ORDER BY week_end DESC LIMIT ?", [client, limit]).fetchall()
        return [dict(zip(self.ATT_COLS, r)) for r in rows]

    def log_run(self, con, client, platform, start, end, rows, status, error, started) -> None:
        from ..errlog import clean
        con.execute("INSERT INTO sync_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [client, platform, start, end, rows, status, clean(error) if error else error, started, now()])
        self.scrub_run_errors(con)

    def log_missing(self, con, client, platform, start, end, missed: dict, started, rows: int = 0) -> None:
        """0.60.2: a sync that saved everything but some days. Kept as data: `missing: 2026-09-28 ad,campaign; …`."""
        days: dict[str, list] = {}
        for level, ds in missed.items():
            for d in ds:
                days.setdefault(d.isoformat(), []).append(level)
        text = "missing: " + "; ".join(f"{d} {','.join(sorted(lv))}" for d, lv in sorted(days.items()))
        con.execute("INSERT INTO sync_runs VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [client, platform, start, end, rows, "partial", text, started, now()])

    @staticmethod
    def missing_days(con, client: str) -> dict[str, dict[str, list[str]]]:
        """{platform: {day: [levels]}} a platform would not hand over and no later sync has brought yet."""
        out: dict[str, dict[str, list[str]]] = {}
        for platform, start, end, status, error in con.execute(
                "SELECT platform, start_date, end_date, status, error FROM sync_runs WHERE client = ? AND "
                "status IN ('ok', 'partial') ORDER BY finished_at", [client]).fetchall():
            gaps = out.setdefault(platform, {})
            for d in [d for d in gaps if start and end and start.isoformat() <= d <= end.isoformat()]:
                del gaps[d]
            if status == "partial" and (error or "").startswith("missing: "):
                for part in error.removeprefix("missing: ").split("; "):
                    d, _, levels = part.partition(" ")
                    gaps[d] = levels.split(",")
        return {p: dict(sorted(g.items())) for p, g in out.items() if g}

    @staticmethod
    def scrub_run_errors(con) -> int:
        """Masks tokens, keys, emails and phones in errors logged before 0.31.1 (an old network error could
        carry the full Meta URL with its access_token). Returns how many distinct messages changed."""
        from ..errlog import clean
        changed = 0
        for (err,) in con.execute("SELECT DISTINCT error FROM sync_runs WHERE error IS NOT NULL").fetchall():
            safe = clean(err)
            if safe != err:
                con.execute("UPDATE sync_runs SET error = ? WHERE error = ?", [safe, err])
                changed += 1
        return changed

    # ---- reads -------------------------------------------------------------------
    def _rows(self, con, sql: str, params: list | None = None, limit: int | None = None) -> dict:
        cur = con.execute(sql, params or [])
        cols = [d[0] for d in cur.description]
        data = cur.fetchmany(limit + 1) if limit else cur.fetchall()
        if limit and hasattr(cur, "abort"):  # DuckDB 2: drop the unread rest before reusing con
            cur.abort()
        truncated = bool(limit) and len(data) > limit
        rows = [{c: _jsonable(v) for c, v in zip(cols, r)} for r in data[:limit or None]]
        return {"columns": cols, "rows": rows, "row_count": len(rows), "truncated": truncated}

    def query(self, sql: str, max_rows: int = 200) -> dict:
        """Read-only SQL for Claude. One statement; SELECT/WITH/DESCRIBE/SHOW/SUMMARIZE."""
        sql = (sql or "").strip().rstrip(";").strip()
        if not READ_SQL.match(sql) or ";" in sql:
            raise InputError("Only one read statement is allowed (SELECT, WITH, DESCRIBE, SHOW, "
                             "SUMMARIZE).", hint="Tables: raw_rows, fact_daily, ga4_daily, "
                             "crm_contacts, crm_outcomes, sync_runs; views: v_campaign_daily, v_adset_daily, v_ad_daily, "
                             "v_account_daily.")
        if not self.exists:
            raise ConfigError("The local store is empty.", hint="Run sync_data first.")
        duckdb = self._duckdb()
        with _gate(str(self.path)).alone(QUERY_WAIT_SECONDS):
            con = self._open(str(self.path), read_only=True,
                             config={"enable_external_access": False})
            try:
                con.execute("SET lock_configuration = true")
                return self._rows(con, sql, limit=max_rows)
            except duckdb.Error as exc:
                raise InputError(f"SQL error: {exc}") from exc
            finally:
                con.close()

    def status(self, client: str | None = None) -> dict:
        if not self.exists:
            return {"store": str(self.path), "exists": False, "coverage": [], "last_runs": []}
        where, params = ("WHERE client = ?", [client]) if client else ("", [])
        with self.connect() as con:
            cov = self._rows(con, f"""
                SELECT client, platform, level, entity_kind, min(date) AS first_date,
                       max(date) AS last_date, count(*) AS rows, max(synced_at) AS last_synced
                FROM fact_daily {where} GROUP BY ALL
                UNION ALL
                SELECT client, 'ga4', 'session', 'source_medium_campaign', min(date), max(date),
                       count(*), max(synced_at)
                FROM ga4_daily {where} GROUP BY ALL
                UNION ALL
                SELECT client, 'gsc', 'search', 'day', min(date), max(date), count(*), max(synced_at)
                FROM gsc_totals {where} GROUP BY ALL
                UNION ALL
                SELECT client, 'crm', 'contact', 'respondio', min(created_date),
                       max(created_date), count(*), max(synced_at)
                FROM crm_contacts {where} GROUP BY ALL
                UNION ALL
                SELECT client, 'crm', 'outcome', 'sheet', min(date), max(date), count(*),
                       max(synced_at)
                FROM crm_outcomes {where} GROUP BY ALL
                ORDER BY 1, 2, 3""", params * 5)
            runs = self._rows(con, f"SELECT * FROM sync_runs {where} ORDER BY finished_at DESC "
                                   f"LIMIT 20", params)
            from ..errlog import clean
            for r in runs["rows"]:
                if r.get("error"):
                    r["error"] = clean(r["error"])
        return {"store": str(self.path), "exists": True, "coverage": cov["rows"],
                "last_runs": runs["rows"]}

    def performance(self, client: str, start: date, end: date, level: str = "campaign",
                    platform: str | None = None, max_rows: int = 200) -> dict:
        """Totals per entity over the range from the store (no API call)."""
        if level not in LEVELS:
            raise InputError(f"level must be one of {list(LEVELS)}, got '{level}'.")
        if not self.exists:
            raise ConfigError("The local store is empty.", hint="Run sync_data first.")
        cond = "client = ? AND level = ? AND date BETWEEN ? AND ?"
        params: list = [client, level, start, end]
        if platform:
            cond += " AND platform = ?"
            params.append(platform)
        with self.connect() as con:
            rows = self._rows(con, f"""
                SELECT platform, account_id, entity_kind, entity_id,
                       arg_max(entity_name, date) AS name,
                       arg_max(campaign_name, date) AS campaign_name,
                       arg_max(adset_name, date) AS adset_name,
                       any_value(currency) AS currency, count(DISTINCT date) AS days,
                       round(sum(spend), 2) AS spend, sum(impressions) AS impressions,
                       sum(clicks) AS clicks, round(sum(results), 2) AS results,
                       any_value(result_type) AS result_type,
                       round(sum(spend) / nullif(sum(results), 0), 2) AS cost_per_result,
                       round(100.0 * sum(clicks) / nullif(sum(impressions), 0), 2) AS ctr_pct,
                       round(1000.0 * sum(spend) / nullif(sum(impressions), 0), 2) AS cpm,
                       round(sum(spend) / nullif(sum(clicks), 0), 2) AS cpc
                FROM fact_daily WHERE {cond}
                GROUP BY platform, account_id, entity_kind, entity_id
                ORDER BY spend DESC NULLS LAST""", params, limit=max_rows)
            tot = self._rows(con, f"""
                SELECT platform, round(sum(spend), 2) AS spend, sum(impressions) AS impressions,
                       sum(clicks) AS clicks, round(sum(results), 2) AS results,
                       round(sum(spend) / nullif(sum(results), 0), 2) AS cost_per_result,
                       min(date) AS first_date, max(date) AS last_date
                FROM fact_daily WHERE {cond} GROUP BY platform ORDER BY platform""", params)
            goals = self._goals(con, client, start, end, level, platform)
            gaps = {p: [d for d, lv in g.items() if level in lv and start.isoformat() <= d <= end.isoformat()]
                    for p, g in self.missing_days(con, client).items() if platform in (None, p)}
        _apply_goals(rows["rows"], tot["rows"], goals)
        out = {"client": client, "level": level, "totals_by_platform": tot["rows"],
               "row_count": rows["row_count"], "truncated": rows["truncated"],
               "rows": rows["rows"]}
        gaps = {p: ds for p, ds in gaps.items() if ds}
        if gaps:
            out["missing_days"] = gaps
            out["missing_note"] = ("The platform would not hand over these days: these totals are short. Say so, and "
                                   "re-sync them (vacho sync --platform meta --from DAY --to DAY).")
        if goals:
            out["goal_note"] = ("Campaigns that sell directly (purchases) and Meta campaigns that optimise for "
                                "ThruPlays, video views, reach/impressions, link clicks, landing page views or "
                                "engagement are measured in that unit (`goal`), not in conversations; their spend is "
                                "left out of Meta's cost_per_result. Never add different units together. "
                                "get_sales shows direct sales and sales by message side by side.")
            if any(g.get("needs_resync") for g in goals.values()):
                out["resync_hint"] = ("Some ThruPlay days were synced before Vacho 0.37 and have no ThruPlays: "
                                      "re-sync Meta for those dates (vacho sync --platform meta --from YYYY-MM-DD).")
        return out

    def _goals(self, con, client: str, start: date, end: date, level: str, platform: str | None = None) -> dict:
        """(platform, account_id, entity_kind, entity_id) -> the entity's result in its campaign's goal
        unit (purchases on Meta and Google; thruplays, video_views, impressions, link_clicks,
        landing_page_views, engagement on Meta): {unit, count, spend, results, needs_resync, value}.
        Campaigns optimising for conversations or leads are not in it: they keep the platform's result."""
        from ..sales import KNOWN_SQL, PURCHASES_SQL, VALUE_SQL, units as goal_units
        units = {k: u for k, u in goal_units(con, client, start, end).items() if platform in (None, k[0])}
        if not units:
            return {}
        rows = con.execute(f"""
            SELECT platform, account_id, entity_kind, entity_id,
                   CAST(any_value(CASE WHEN level = 'campaign' THEN entity_id ELSE campaign_id END) AS VARCHAR),
                   sum(coalesce(spend, 0)), sum(coalesce(results, 0)), sum(coalesce(impressions, 0)),
                   sum(TRY_CAST(json_extract_string(extra, '$.thruplays') AS DOUBLE)),
                   count(*) FILTER (WHERE json_extract_string(extra, '$.thruplays') IS NULL
                                    AND coalesce(impressions, 0) > 0),
                   sum(TRY_CAST(json_extract_string(extra, '$.actions.video_view') AS DOUBLE)),
                   sum(TRY_CAST(json_extract_string(extra, '$.actions.landing_page_view') AS DOUBLE)),
                   sum(TRY_CAST(json_extract_string(extra, '$.actions.post_engagement') AS DOUBLE)),
                   sum(TRY_CAST(json_extract_string(extra, '$.link_clicks') AS DOUBLE)),
                   bool_or({KNOWN_SQL}), sum({PURCHASES_SQL}), sum({VALUE_SQL}),
                   count(*) FILTER (WHERE {PURCHASES_SQL} > 0 AND {VALUE_SQL} IS NULL), any_value(result_type)
            FROM fact_daily WHERE client = ? AND level = ? AND date BETWEEN ? AND ?
            GROUP BY 1, 2, 3, 4""", [client, level, start, end]).fetchall()
        out = {}
        for (plat, acc, kind, eid, cid, sp, res, imp, thru, thru_missing, vv, lpv, eng, link, has_actions,
             bought, value, no_value, rtype) in rows:
            unit = units.get((plat, acc, str(cid)))
            if not unit:
                continue
            count = {"impressions": imp, "thruplays": thru, "video_views": vv, "landing_page_views": lpv,
                     "engagement": eng, "link_clicks": link, "purchases": bought}[unit]
            if unit != "impressions" and not has_actions:
                count = None  # synced before Vacho kept actions: unknown, not zero
            elif unit == "purchases":
                count = count or 0
            out[(plat, acc, kind, str(eid))] = {
                "unit": unit, "count": None if count is None else round(float(count), 2),
                "spend": float(sp or 0), "results": float(res or 0),
                "needs_resync": unit == "thruplays" and bool(thru_missing),
                # already inside the platform's result: Google's conversions, or META_RESULT_ACTIONS=purchase
                "counted": unit == "purchases" and (plat != "meta" or "purchase" in (rtype or "")),
                **({"value": None if no_value or value is None else round(float(value), 2)}
                   if unit == "purchases" else {})}
        return out

    def crm_origin_level(self, client: str) -> str | None:
        """The deepest level the CRM origin carries for this client (ad set, else campaign)."""
        with self.connect() as con:
            n = con.execute("""SELECT count(adset_name), count(campaign_name) FROM crm_contacts
                               WHERE client = ?""", [client]).fetchall()[0]
        return "adset" if n[0] else "campaign" if n[1] else None

    def _outcome_rows(self, con, client: str, stages) -> tuple[str, list, int]:
        """SQL (and its parameters) for the client's outcomes: the sheet rows and, with
        stages=(booked, won), one row per contact whose current CRM stage is one of them and that has
        no sheet row (the sheet wins). Stage names are matched without case or accents. Also returns
        how many contacts count by stage."""
        from ..sources.crm import norm_text
        sheet = ("SELECT date, contact_key, booked, won, amount, event_date FROM crm_outcomes "
                 "WHERE client = ?")
        booked, won = stages or ([], [])
        want_won = {norm_text(x) for x in won} - {""}
        want_all = want_won | ({norm_text(x) for x in booked} - {""})
        if not want_all:
            return sheet, [client], 0
        have = [r[0] for r in con.execute(
            "SELECT DISTINCT lifecycle FROM crm_contacts WHERE client = ? AND lifecycle IS NOT NULL",
            [client]).fetchall()]
        all_vals = [v for v in have if norm_text(v) in want_all]
        won_vals = [v for v in have if norm_text(v) in want_won] or [""]
        if not all_vals:
            return sheet, [client], 0
        by_stage = """
            SELECT min(created_date) AS date, contact_key, TRUE AS booked,
                   bool_or(list_contains(?::VARCHAR[], lifecycle)) AS won, NULL::DOUBLE AS amount,
                   NULL::DATE AS event_date
            FROM crm_contacts
            WHERE client = ? AND contact_key IS NOT NULL AND list_contains(?::VARCHAR[], lifecycle)
              AND contact_key NOT IN (SELECT contact_key FROM crm_outcomes
                                      WHERE client = ? AND contact_key IS NOT NULL)
            GROUP BY contact_key"""
        params = [won_vals, client, all_vals, client]
        n = con.execute(f"SELECT count(*) FROM ({by_stage})", params).fetchall()[0][0]
        return f"{sheet} UNION ALL {by_stage}", [client] + params, n

    def crm_funnel(self, client: str, start: date, end: date, level: str = "campaign",
                   cohort: bool = False, horizon: int = 60,
                   stages: tuple[list[str], list[str]] | None = None, today: date | None = None) -> dict:
        """Leads (Respond.io), sheet entries, booked and won (won = the last step of the funnel: a
        sale closed, a visit kept, a student enrolled…) and Meta spend per origin name. Joins by name because
        the CRM stores names, not ids.
        cohort=True: the leads created in the range and what those same people did within `horizon`
        days of becoming a lead (booked, won, revenue), counted once per person; spend is the
        range's. That is the real cost per final result of each ad set, comparable month to month.
        stages=(booked, won): CRM lifecycle stage names (CRM_BOOKED_STAGES / CRM_WON_STAGES) that also
        count as an outcome for contacts with no sheet row, so the funnel works without the sheet. The
        CRM keeps only the current stage, so such a contact counts once, on its lead date."""
        from ..sales import PURCHASES_SQL, units as goal_units
        from ..sources.crm import norm_text, quiet_days

        today = today or date.today()
        if level not in LEVELS:
            raise InputError(f"level must be one of {list(LEVELS)}, got '{level}'.")
        if not self.exists:
            raise ConfigError("The local store is empty.", hint="Run sync_data first.")
        col = f"{level}_name"
        with self.connect() as con:
            o_sql, o_params, by_stage = self._outcome_rows(con, client, stages)
            leads = con.execute(f"""
                SELECT {col}, count(*) FROM crm_contacts
                WHERE client = ? AND created_date BETWEEN ? AND ? GROUP BY 1""",
                [client, start, end]).fetchall()
            if cohort:  # what this range's leads did afterwards, once per person
                appts = con.execute(f"""
                    WITH o AS ({o_sql}),
                    c AS (SELECT contact_key, min(created_date) AS created,
                                      arg_max({col}, created_date) AS origin
                               FROM crm_contacts WHERE client = ? AND contact_key IS NOT NULL
                                 AND created_date BETWEEN ? AND ? GROUP BY 1)
                    SELECT c.origin, count(*),
                           count(DISTINCT a.contact_key) FILTER (WHERE a.booked IS NOT FALSE),
                           count(DISTINCT a.contact_key) FILTER (WHERE a.won),
                           count(*) FILTER (WHERE a.won IS NULL AND NOT coming),
                           sum(a.amount) FILTER (WHERE a.won IS NOT FALSE AND NOT coming), count(a.amount),
                           count(*) FILTER (WHERE coming)
                    FROM (SELECT *, won IS NULL AND coalesce(event_date >= ?, FALSE) AS coming FROM o) a
                    JOIN c USING (contact_key)
                    WHERE a.date BETWEEN c.created AND c.created + CAST(? AS INTEGER)
                    GROUP BY 1""", o_params + [client, start, end, today, horizon]).fetchall()
            else:
                appts = con.execute(f"""
                    WITH o AS ({o_sql}),
                    c AS (SELECT contact_key, arg_max({col}, created_date) AS origin
                               FROM crm_contacts WHERE client = ? AND contact_key IS NOT NULL
                               GROUP BY 1)
                    SELECT CASE WHEN c.contact_key IS NULL THEN '__unmatched' ELSE c.origin END,
                           count(*), count(*) FILTER (WHERE a.booked IS NOT FALSE),
                           count(*) FILTER (WHERE a.won),
                           count(*) FILTER (WHERE a.won IS NULL AND NOT coming),
                           sum(a.amount) FILTER (WHERE a.won IS NOT FALSE AND NOT coming), count(a.amount),
                           count(*) FILTER (WHERE coming)
                    FROM (SELECT *, won IS NULL AND coalesce(event_date >= ?, FALSE) AS coming FROM o) a
                    LEFT JOIN c USING (contact_key)
                    WHERE a.date BETWEEN ? AND ? GROUP BY 1""",
                    o_params + [client, today, start, end]).fetchall()
            entries_until = con.execute(f"WITH o AS ({o_sql}) SELECT max(date) FROM o",
                                        o_params).fetchall()[0][0]
            sheet_days = [r[0] for r in con.execute("SELECT DISTINCT date FROM crm_outcomes WHERE client = ?",
                                                    [client]).fetchall()]
            spend = con.execute(f"""
                SELECT {col}, account_id, CAST(campaign_id AS VARCHAR), sum(spend), any_value(currency),
                       sum({PURCHASES_SQL}) FROM fact_daily
                WHERE client = ? AND platform = 'meta' AND level = ? AND date BETWEEN ? AND ?
                GROUP BY 1, 2, 3""", [client, level, start, end]).fetchall()
            goal = goal_units(con, client, start, end)
            history = con.execute(f"""
                SELECT {level}_id, {col}, max(date) FROM fact_daily
                WHERE client = ? AND platform = 'meta' AND level = ? AND {col} IS NOT NULL
                GROUP BY 1, 2""", [client, level]).fetchall()
            up = None if level == "campaign" else f"{LEVELS[LEVELS.index(level) - 1]}_name"
            parent_rows = meta_parents = []
            if up:
                parent_rows = con.execute(f"""
                    SELECT {col}, arg_max({up}, created_date) FROM crm_contacts
                    WHERE client = ? AND {col} IS NOT NULL AND {up} IS NOT NULL GROUP BY 1""",
                    [client]).fetchall()
                meta_parents = con.execute(f"""
                    SELECT arg_max({col}, date), arg_max({up}, date) FROM fact_daily
                    WHERE client = ? AND platform = 'meta' AND level = ? AND {col} IS NOT NULL
                    GROUP BY {level}_id""", [client, level]).fetchall()
            counts = con.execute("""
                SELECT (SELECT count(*) FROM crm_contacts WHERE client = ?),
                       (SELECT count(*) FROM crm_outcomes WHERE client = ?)""",
                [client, client]).fetchall()[0]
        if not any(counts):
            raise ConfigError("No CRM data for this client.",
                              hint="Configure RESPONDIO_API_TOKEN and/or CRM_SHEET_ID in the "
                                   "client profile and run sync_data with platforms=['crm'].")
        alias, current = name_aliases(history, norm_text)
        rows: dict[str, dict] = {}

        def keyof(name):
            key = "__unmatched" if name == "__unmatched" else (norm_text(name) or "__no_origin")
            key = alias.get(key, key)
            if key not in current and (bare := COPY_SUFFIX.sub("", key)) != key and bare in current:
                key = bare  # the CRM kept "… - Copia" and the ad set no longer has that name
            return key

        # The level above (campaign of an ad set, ad set of an ad): the CRM origin first, Meta wins
        parents: dict[str, str] = {}
        for name, parent in parent_rows:
            if parent:
                parents.setdefault(keyof(name), parent)
        for name, parent in meta_parents:
            if name and parent:
                parents[keyof(name)] = parent

        def row(name, meta_name=False):
            key = keyof(name)
            if key in current:  # always show the name it has today in Meta Ads Manager
                name, meta_name = current[key], True
            label = {"__unmatched": "(fila sin contacto en Respond.io)",
                     "__no_origin": "(sin origen de anuncio)"}.get(key, name)
            r = rows.setdefault(key, {"origin": label.strip(), "spend": 0.0, "leads": 0,
                                      "entries": 0, "booked": 0, "won": 0,
                                      "won_unknown": 0, "revenue": 0.0, "with_amount": 0})
            if up and "parent" not in r:
                r["parent"] = parents.get(key)
            if meta_name:  # show the name as it is in Meta Ads Manager
                r["origin"] = label
            return r
        currency, coming = None, 0
        for name, n in leads:
            row(name)["leads"] += n
        for name, n, booked, att, unk, rev, n_amount, later in appts:
            r = row(name)
            coming += later
            r["entries"] += n
            r["booked"] += booked
            r["won"] += att
            r["won_unknown"] += unk
            r["revenue"] += rev or 0
            r["with_amount"] += n_amount
        direct_spend = 0.0
        for name, acc, cid, sp, cur, bought in spend:
            currency = currency or cur
            # 0.60: a campaign that sells on the website closes there, not with the team: here it would read as money
            # with no sale. It stays only if the CRM knows more people from it than purchases it had.
            if goal.get(("meta", acc, cid)) == "purchases" and (bought or 0) >= rows.get(keyof(name), {}).get("leads", 0):
                direct_spend += sp or 0
                continue
            row(name, meta_name=True)["spend"] += sp or 0
        div = lambda a, b: round(a / b, 2) if b else None  # noqa: E731
        has_revenue = any(r["with_amount"] for r in rows.values())
        out = []
        for r in rows.values():
            r["spend"] = round(r["spend"], 2)
            r["cost_per_lead"] = div(r["spend"], r["leads"])
            r["cost_per_booked"] = div(r["spend"], r["booked"])
            r["cost_per_won"] = div(r["spend"], r["won"])
            if has_revenue:
                r["revenue"] = round(r["revenue"], 2)
                r["roas"] = div(r["revenue"], r["spend"])
            else:
                r.pop("revenue")
                r.pop("with_amount")
            out.append(r)
        out.sort(key=lambda r: (-r["spend"], -r["booked"]))
        tot = {k: sum(r[k] for r in out) for k in ("leads", "entries", "booked", "won",
                                                    "won_unknown")}
        if has_revenue:
            tot["revenue"] = round(sum(r["revenue"] for r in out), 2)
            tot["roas"] = div(tot["revenue"], sum(r["spend"] for r in out))
        tot["spend"] = round(sum(r["spend"] for r in out), 2)
        tot.update(cost_per_lead=div(tot["spend"], tot["leads"]),
                   cost_per_booked=div(tot["spend"], tot["booked"]),
                   cost_per_won=div(tot["spend"], tot["won"]))
        no_origin = rows.get("__no_origin", {})
        unmatched = rows.get("__unmatched", {})
        spend_only = [r["origin"] for r in out if r["spend"] and not (r["leads"] or r["booked"])]
        extra: dict = {}
        if cohort:
            extra = outcome_verdicts(out, tot, end, horizon, entries_until)
        reach = min(today, end + timedelta(days=horizon) if cohort else end)  # the day this answer looks up to
        quiet = quiet_days(sheet_days, today)
        last_entry = max((d for d in sheet_days if d <= today), default=None)
        gap_note = [f"The results sheet has no rows after {last_entry} ({quiet} days, long for this business): what "
                    "came later is missing here, so booked and won are undercounted. Ask whether the team moved to "
                    "another sheet; results_sheet_setup connects it and keeps this one for its history."
                    ] if quiet and last_entry < reach else []
        source = "sheet+stages" if counts[1] and by_stage else "stages" if by_stage else "sheet"
        return {
            "client": client, "level": level, "currency": currency, "totals": tot, "rows": out, **extra,
            "outcome_source": source,
            "data_quality": {
                "leads_without_origin_pct": div(100 * no_origin.get("leads", 0), tot["leads"]),
                "entries_not_found_in_crm_pct":
                    div(100 * unmatched.get("entries", 0), tot["entries"]),
                "won_not_filled_pct": div(100 * tot["won_unknown"], tot["entries"]),
                "entries_still_to_come": coming,  # event date today or later: not a gap
                "sheet_last_entry": last_entry.isoformat() if last_entry else None,
                "names_with_spend_but_no_crm_match": spend_only[:20],
                **({"direct_sales_spend_left_out": round(direct_spend, 2)} if direct_spend else {}),
            },
            "notes": gap_note + (["The spend of campaigns that sell on the website is left out "
                                  "(direct_sales_spend_left_out): those sales close in the store; see get_sales."]
                                 if direct_spend else []) + ["Spend is Meta only and is matched to the CRM by name (case and accents "
                      "ignored); renamed ads break the match, see names_with_spend_but_no_crm_match."] + ([] if cohort else [
                      "Leads are counted by contact creation date and sheet entries by the sheet "
                      "date, both inside the range: a lead from late last month that booked this "
                      "month counts here as a booking, not as a lead.",
                      "booked = sheet rows not marked 'no' in the booked column; won = rows "
                      "marked yes."]) + ([] if source == "sheet" else [
                      "Contacts with no sheet row count by their current CRM stage (CRM_BOOKED_STAGES / "
                      "CRM_WON_STAGES), once, on their lead date: the CRM does not say when the stage "
                      "changed, so the horizon does not apply to them."]),
        }

    def export(self, client: str, table: str, start: date, end: date, fmt: str = "csv") -> dict:
        """Write one table/view slice to data/exports/. Values are validated, not user SQL."""
        allowed = {"campaign": "v_campaign_daily", "adset": "v_adset_daily", "ad": "v_ad_daily",
                   "account": "v_account_daily", "ga4": "ga4_daily", "raw": "raw_rows",
                   "gsc": "gsc_daily", "gsc_totals": "gsc_totals"}
        if table not in allowed:
            raise InputError(f"table must be one of {sorted(allowed)}.")
        if fmt not in ("csv", "parquet"):
            raise InputError("format must be csv or parquet.")
        if not self.exists:
            raise ConfigError("The local store is empty.", hint="Run sync_data first.")
        out_dir = self.dir / "exports"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / f"{client}_{table}_{start.isoformat()}_{end.isoformat()}.{fmt}"
        with self.connect() as con:
            rel = con.sql(f"SELECT * FROM {allowed[table]} WHERE client = $client AND "
                          f"date BETWEEN $start AND $end ORDER BY date",
                          params={"client": client, "start": start, "end": end})
            n = con.execute(f"SELECT count(*) FROM {allowed[table]} WHERE client = ? AND "
                            f"date BETWEEN ? AND ?", [client, start, end]).fetchall()[0][0]
            (rel.write_csv if fmt == "csv" else rel.write_parquet)(str(out))
        return {"client": client, "table": allowed[table], "rows": n, "path": str(out)}


def to_json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=_jsonable)


def goal_cost(unit: str, spend: float, count) -> float | None:
    """Cost per unit of the goal; impressions are read as CPM (cost per 1,000)."""
    if not count:
        return None
    return round(spend * (1000.0 if unit == "impressions" else 1.0) / count, 2)


def _roas(value, spend) -> float | None:
    return round(value / spend, 2) if value and spend else None


def _apply_goals(rows: list[dict], totals: list[dict], goals: dict) -> None:
    """Put each entity's goal result on its row and keep Meta goal campaigns' spend out of the
    platform's cost per result (a ThruPlay boost has no conversations: it would inflate it). Purchases
    that the platform's result already counts stay in it."""
    if not goals:
        return
    for r in rows:
        g = goals.get((r["platform"], r["account_id"], r["entity_kind"], str(r["entity_id"])))
        if g:
            r["goal"] = {"unit": g["unit"], "count": g["count"],
                         "cost_per": goal_cost(g["unit"], g["spend"], g["count"]),
                         **({"per": 1000} if g["unit"] == "impressions" else {}),
                         **({"value": g["value"], "roas": _roas(g["value"], g["spend"])} if "value" in g else {}),
                         **({"needs_resync": True} if g["needs_resync"] else {})}
    by_plat: dict[str, dict[str, dict]] = {}
    for (plat, *_), g in goals.items():
        u = by_plat.setdefault(plat, {}).setdefault(g["unit"], {"spend": 0.0, "count": 0.0, "results": 0.0,
                                                               "unknown": False, "counted": g["counted"], "value": 0.0})
        u["spend"] += g["spend"]
        u["results"] += g["results"]
        u["value"] = None if u["value"] is None or g.get("value") is None else u["value"] + g["value"]
        if g["count"] is None:
            u["unknown"] = True
        else:
            u["count"] += g["count"]
    for t in totals:
        by_unit = by_plat.get(t["platform"])
        if not by_unit:
            continue
        apart = [u for u in by_unit.values() if not u["counted"]]
        if apart:
            rs = (t["spend"] or 0) - sum(u["spend"] for u in apart)
            rr = (t["results"] or 0) - sum(u["results"] for u in apart)
            t["results_spend"] = round(rs, 2)
            t["results"] = round(rr, 2)
            t["cost_per_result"] = round(rs / rr, 2) if rr > 0 else None
        t["by_goal"] = {k: {"spend": round(u["spend"], 2), "count": None if u["unknown"] and not u["count"]
                            else round(u["count"], 2),
                            "cost_per": goal_cost(k, u["spend"], u["count"]),
                            **({"per": 1000} if k == "impressions" else {}),
                            **({"value": None if u["value"] is None else round(u["value"], 2),
                                "roas": _roas(u["value"], u["spend"])} if k == "purchases" else {}),
                            **({"already_in_results": True} if u["counted"] else {}),
                            **({"incomplete": True} if u["unknown"] else {})}
                        for k, u in by_unit.items()}


MIN_WINS = 3  # fewer final results than this: too few to compare an ad set
# Business-agnostic on purpose: the final step is whatever the business counts (came to the visit,
# bought, enrolled, signed). CRM_STAGE_NAMES gives it the client's own words.
VERDICTS = {
    "better": "cuesta 20% o menos que el promedio por resultado final",
    "in_line": "dentro de ±25% del promedio por resultado final",
    "costlier": "cuesta 25% o más que el promedio por resultado final",
    "no_wins": "gastó lo de 2 resultados finales promedio o más y no trajo ninguno",
    "small_sample": f"menos de {MIN_WINS} resultados finales: muy pocos para comparar",
}


def outcome_verdicts(rows: list[dict], tot: dict, end: date, horizon: int, entries_until) -> dict:
    """One verdict per ad set (or campaign/ad) of a cohort funnel against the account's own cost per
    final result (`won`). A verdict is a reading, never an action: pausing is the user's call."""
    paid = [r for r in rows if r["spend"] > 0 and not r["origin"].startswith("(")]
    sp, att = sum(r["spend"] for r in paid), sum(r["won"] for r in paid)
    avg = round(sp / att, 2) if att else None
    for r in paid:
        cpa = r["cost_per_won"]
        if avg is None:
            r["verdict"] = "small_sample"
        elif r["won"] == 0:
            r["verdict"] = "no_wins" if r["spend"] >= 2 * avg else "small_sample"
        elif r["won"] < MIN_WINS:
            r["verdict"] = "small_sample"
        else:
            ratio = cpa / avg
            r["verdict"] = "better" if ratio <= 0.8 else "costlier" if ratio >= 1.25 else "in_line"
        if avg and cpa:
            r["vs_average_pct"] = round(100 * (cpa - avg) / avg, 1)
    matured_on = end + timedelta(days=horizon)
    maturing = None
    if entries_until is None or entries_until < matured_on:
        maturing = {"complete_on": str(matured_on), "entries_until": str(entries_until) if entries_until else None,
                    "note": f"Lo que hacen estos leads se cuenta hasta {horizon} días después de que escribieron; "
                            "algunos todavía no llegan, así que los resultados finales e ingresos van a subir."}
    unknown = tot.get("won_unknown", 0)
    return {"mode": "cohort", "horizon_days": horizon, "average_cost_per_won": avg,
            "maturing": maturing, "verdict_legend": VERDICTS,
            "cohort_notes": [
                f"Cohort: leads created in the range and what those same people did within {horizon} days "
                "(booked and won counted once per person; revenue = MONTO of rows not marked as a no-show); "
                "spend is the range's Meta spend.",
                "Verdicts compare each ad set's cost per final result with the account's own average; "
                "they are a reading, not an action: propose, and pause only with the user's yes.",
            ] + ([f"{unknown} rows have the final-step column empty: won may be undercounted."] if unknown else [])}
