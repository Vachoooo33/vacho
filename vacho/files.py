"""Small files that several processes share (0.61): the agenda, a launch's state, the changelog.

Claude Code, the daily task and a timer can run at the same moment, and on Windows a file open in Excel cannot be
written. So: a lock the system itself releases if the process dies, and files swapped in whole."""
from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .errors import ConfigError, VachoError


class Taken(VachoError):
    """Another Vacho process holds the lock."""


def _take(f) -> None:
    """OSError if another holder has it."""
    if os.name == "nt":
        import msvcrt
        f.seek(0)
        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl
        fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


def _free(f) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass  # closing the file frees it anyway


@contextmanager
def locked(path: Path, wait: float = 0.0, busy: str = "Another Vacho process is using it; try again in a minute."):
    """One holder at a time, between threads and between processes. Taken if it is still taken after `wait`."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    limit = time.monotonic() + wait
    with open(path, "a+b") as f:
        while True:
            try:
                _take(f)
                break
            except OSError as exc:
                if time.monotonic() >= limit:
                    raise Taken(busy) from exc
                time.sleep(0.1)
        try:
            yield
        finally:
            _free(f)


def read_json(path: Path, empty: Any) -> Any:
    """What was saved, or `empty` if nothing was. A damaged file is said, never taken as «nothing done yet»."""
    path = Path(path)
    if not path.exists():
        return empty
    for n in range(20):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except PermissionError:  # Windows: it is being swapped right now
            if n == 19:
                raise
            time.sleep(0.1)
        except ValueError as exc:
            raise ConfigError(f"El archivo {path} está dañado, y ahí está lo que Vacho ya hizo: recupéralo de tu respaldo "
                              "(vacho backup) antes de seguir, para no repetir nada.") from exc
    return empty


def write_json(path: Path, data: Any, indent: int | None = 1) -> Path:
    """Written whole and swapped in: a cut never leaves half a file. On Windows the swap waits for a reader to finish."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=indent), encoding="utf-8")
    for n in range(20):
        try:
            os.replace(tmp, path)
            return path
        except PermissionError:
            if n == 19:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.1)
    return path
