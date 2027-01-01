"""Append-only CSV changelog of every write attempt (executed or failed).

Decision: CSV (not SQLite) because you'll open it in Excel/Sheets and share
it with the client. It's also the source of truth for the daily budget
guardrail: the "start of day" budget is the first `before` logged today.

0.61: with the file open in Excel, Windows does not let anyone write to it. The change already happened by then, so the
line goes to `<name>.pendiente.csv` next to it (or -2, -3… if that one is open too), counts like any other, and moves
to its place on the next write. A waiting file that cannot be deleted yet is not copied twice.
"""

from __future__ import annotations

import csv
import threading
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ..files import Taken, locked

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
            try:
                with locked(self.path.with_suffix(".lock"), wait=10):
                    self._append(row)
            except Taken:
                self._aside(row)
        return row

    @property
    def late(self) -> list[Path]:
        """Where lines wait while the real file is taken, the first one to try first."""
        return [self.path.with_name(f"{self.path.stem}.pendiente{n}{self.path.suffix}")
                for n in ("", *(f"-{k}" for k in range(2, 10)))]

    def _aside(self, row: dict) -> None:
        for n, p in enumerate(self.late, 1):
            try:
                return self._write(p, [row])
            except PermissionError:
                if n == len(self.late):
                    raise

    def _append(self, row: dict) -> None:
        waiting = self._waiting()
        for n in range(3):
            try:
                self._write(self.path, [*waiting, row])
                break
            except PermissionError:
                if n == 2:
                    return self._aside(row)
                time.sleep(0.2)
        for p in self.late:
            try:
                p.unlink(missing_ok=True)
            except PermissionError:
                pass  # open in Excel: its lines are already in place and are recognised next time

    def _waiting(self) -> list[dict]:
        found = [r for p in self.late for r in self._read(p)]
        if not found:
            return []
        there = self._read(self.path)
        return [r for r in found if r not in there]

    @staticmethod
    def _write(path: Path, rows: list[dict]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        new = not path.exists()
        with path.open("a", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore")
            if new:
                w.writeheader()
            w.writerows({c: r.get(c, "") for c in COLUMNS} for r in rows)

    @staticmethod
    def _read(path: Path) -> list[dict]:
        if not path.exists():
            return []
        with path.open(newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))

    def rows(self) -> list[dict]:
        return self._read(self.path) + self._waiting()

    def last_change(self, client: str, entity_id: str, field: str, since: str) -> str | None:
        """Date (YYYY-MM-DD) of the newest executed change on/after `since`, else None."""
        last = None
        for r in self.rows():
            if (r["client"] == client and r["entity_id"] == entity_id and r["field"] == field
                    and r["status"] == "executed" and r["timestamp"][:10] >= since):
                last = r["timestamp"][:10]
        return last

    def start_of_day_value(self, client: str, entity_id: str, field: str) -> str | None:
        """`before` of the first change today for this entity+field: done, or asked without knowing if it was done."""
        today = self.now().date().isoformat()
        for r in self.rows():
            if (r["timestamp"][:10] == today and r["client"] == client and r["entity_id"] == entity_id
                    and r["field"] == field and r["status"] in ("executed", "unknown")):
                return r["before"]
        return None
