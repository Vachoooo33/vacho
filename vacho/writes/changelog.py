"""Append-only CSV changelog of every write attempt (executed or failed).

Decision: CSV (not SQLite) because you'll open it in Excel/Sheets and share
it with the client. It's also the source of truth for the daily budget
guardrail: the "start of day" budget is the first `before` logged today.
"""

from __future__ import annotations

import csv
import threading
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

COLUMNS = ["timestamp", "client", "platform", "entity_type", "entity_id", "entity_name",
           "action", "field", "before", "after", "reason", "status", "error"]
_lock = threading.Lock()


class Changelog:
    def __init__(self, path: str | Path, tz: str = "America/Lima"):
        self.path, self.tz = Path(path), tz

    def now(self) -> datetime:
        return datetime.now(ZoneInfo(self.tz))

    def append(self, **row) -> dict:
        row = {"timestamp": self.now().isoformat(timespec="seconds"), **row}
        with _lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            new = not self.path.exists()
            with self.path.open("a", newline="", encoding="utf-8") as f:
                w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
                if new:
                    w.writeheader()
                w.writerow({c: row.get(c, "") for c in COLUMNS})
        return row

    def rows(self) -> list[dict]:
        if not self.path.exists():
            return []
        with self.path.open(newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def last_change(self, client: str, entity_id: str, field: str, since: str) -> str | None:
        """Date (YYYY-MM-DD) of the newest executed change on/after `since`, else None."""
        last = None
        for r in self.rows():
            if (r["client"] == client and r["entity_id"] == entity_id and r["field"] == field
                    and r["status"] == "executed" and r["timestamp"][:10] >= since):
                last = r["timestamp"][:10]
        return last

    def start_of_day_value(self, client: str, entity_id: str, field: str) -> str | None:
        """`before` of the first successful change today for this entity+field."""
        today = self.now().date().isoformat()
        for r in self.rows():
            if (r["timestamp"][:10] == today and r["client"] == client and r["entity_id"] == entity_id
                    and r["field"] == field and r["status"] == "executed"):
                return r["before"]
        return None
