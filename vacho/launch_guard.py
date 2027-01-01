"""One launch at a time, and a stop that always arrives (0.61).

On Windows, closing the window or cancelling the task that started a launch can leave its Python process alive: it kept
creating ads after the user thought it had stopped. So stopping does not depend on killing anything:
- `launch/PARAR` is the stop order. Every write of LaunchClient looks at it first, and a run that began before the order
  ends there, with what it did saved. Later runs ignore it, so nobody has to clean it up.
- `launch/<client>/CANDADO` lets one launch in per client; the system frees it if the process dies. EN_CURSO.json next
  to it says what is running and since when (a background thread refreshes it every few seconds).
"""
from __future__ import annotations

import json
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from .errors import GuardrailError
from .files import Taken, locked, write_json

BEAT, STALE = 10.0, 45.0  # seconds


class LaunchStopped(GuardrailError):
    """The user asked to stop: nothing else is created, what is done stays saved."""


def stop_path(root: Path | None = None) -> Path:
    return Path(root or os.getenv("VACHO_HOME") or Path.cwd()) / "launch" / "PARAR"


def check_stop(path: Path, started: float) -> None:
    try:
        ordered = path.stat().st_mtime
    except OSError:
        return
    if ordered >= started:
        raise LaunchStopped("Paré porque lo pediste. Lo creado queda en pausa y guardado: al correrlo otra vez, Vacho "
                            "sigue donde quedó, sin duplicar.", platform="Meta")


def _alive(path: Path, now: float | None = None) -> dict | None:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if (now or time.time()) - float(d["beat"]) < STALE else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def running(root: Path) -> list[dict]:
    return [d for p in sorted((Path(root) / "launch").glob("*/EN_CURSO.json")) if (d := _alive(p))]


def _write(path: Path, data: dict) -> None:
    try:
        write_json(path, data)
    except OSError:  # it only informs: the next beat writes it
        pass


@contextmanager
def only_one(root: Path, client: str, what: str):
    path = Path(root) / "launch" / client / "EN_CURSO.json"
    try:
        with locked(path.with_name("CANDADO"), wait=1):
            with _beating(path, client, what):
                yield
    except Taken as exc:
        other = _alive(path) or {}
        raise GuardrailError(f"Ya hay un trabajo en marcha para '{client}' ({other.get('what', 'lanzamiento')}, desde las "
                             f"{other.get('since', '?')}): espera a que termine, o páralo con launch_stop "
                             "(en la terminal: vacho lanzar --parar).", platform="Meta") from exc


@contextmanager
def _beating(path: Path, client: str, what: str):
    me = {"client": client, "what": what, "pid": os.getpid(), "since": datetime.now().strftime("%H:%M")}
    done = threading.Event()

    def beat():
        while True:
            _write(path, {**me, "beat": time.time()})
            if done.wait(BEAT):
                return
    _write(path, {**me, "beat": time.time()})
    t = threading.Thread(target=beat, daemon=True)
    t.start()
    try:
        yield
    finally:
        done.set()
        t.join(timeout=5)
        path.unlink(missing_ok=True)


def stop(root: Path, wait: float = 20.0, sleep=time.sleep) -> dict:
    """Leaves the order and waits a little to say whether everything ended."""
    alive = running(root)
    p = stop_path(root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(datetime.now().isoformat(timespec="seconds") + "\n", encoding="utf-8")
    if not alive:
        return {"stopped": True, "running": [], "note": "No había ningún lanzamiento en marcha."}
    left = alive
    for _ in range(int(wait)):
        left = running(root)
        if not left:
            break
        sleep(1)
    names = ", ".join(d["client"] for d in left)
    return {"stopped": not left, "running": left,
            "note": "Listo: ya no crea nada más. Lo hecho quedó en pausa y guardado." if not left else
                    f"La orden quedó dada ({names}): termina la llamada que tenía abierta (una subida puede tardar unos "
                    "minutos) y se detiene antes de la siguiente."}
