"""What is said in the ad videos (0.62): Whisper on this PC reads the speech so the creative analysis has the
words and not only the picture. Hears speech, not music or tone. Nothing is uploaded.

The work happens in `audio_worker.py`, a separate program that keeps going after the tool answers, so a long
video never hangs a chat: the tool waits a little, returns what is ready and says what is still being read.
Each video is read once; the result is kept by name, size and date of the file.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import copy_rules
from .errors import InputError
from .launch import VIDEO_EXT, fill_month

MODELS = {"rapido": "base", "normal": "small", "preciso": "medium"}
# av 17+ dropped an argument faster-whisper 1.x still passes when it opens a video: seen on a real run (0.62)
ENGINE = ("faster-whisper>=1.1,<2", "av>=11,<17")
MAX_VIDEOS = 40
ALIVE_SECONDS = 25
NOTE = ("Solo lo hablado: música, efectos y tono de voz no salen aquí. El texto puede traer errores en nombres "
        "propios y marcas: compáralo con el video antes de citarlo a un cliente.")


def folder_for(reg, s, month: str, folder: str | None) -> Path:
    if folder:
        p = Path(folder).expanduser()
    elif s.meta_launch_local_dir:
        p = Path(fill_month(s.meta_launch_local_dir, month, s.client))
    else:
        p = Path(reg.configs.root) / "creativos" / s.client / month
    return p if p.is_absolute() else Path(reg.configs.root) / p


def videos_in(folder: Path) -> list[Path]:
    if folder.is_file():
        return [folder] if folder.suffix.lower() in VIDEO_EXT else []
    if not folder.is_dir():
        return []
    return sorted(f for f in folder.iterdir() if f.is_file() and f.suffix.lower() in VIDEO_EXT)


def key_of(f: Path, model: str) -> str:
    st = f.stat()
    return hashlib.sha1(f"{f.name}|{st.st_size}|{st.st_mtime_ns}|{model}".encode()).hexdigest()[:20]


def _read(p: Path) -> dict | None:
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def working(out: Path, now: float | None = None) -> dict | None:
    beat = out / "worker.json"
    try:
        fresh = ((now or time.time()) - beat.stat().st_mtime) < ALIVE_SECONDS
    except OSError:
        return None
    return (_read(beat) or {}) if fresh else None


def command(worker: Path, which=shutil.which, has_engine: bool | None = None) -> list[str]:
    """This Python if the engine is already here; if not, uv runs it in a throwaway environment (no install step)."""
    if has_engine if has_engine is not None else importlib.util.find_spec("faster_whisper") is not None:
        return [sys.executable, str(worker)]
    uv = which("uv")
    if not uv:
        raise InputError("Para leer el audio hace falta uv (viene con el instalador de Vacho). Instálalo desde "
                         "https://docs.astral.sh/uv/ y vuelve a pedirlo.")
    return [uv, "run", "--no-project", "--quiet", *(x for e in ENGINE for x in ("--with", e)), "python", str(worker)]


def start(out: Path, model: str, jobs: list[tuple[str, Path]], popen=subprocess.Popen, which=shutil.which) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "failed.json").unlink(missing_ok=True)
    cmd = command(Path(__file__).with_name("audio_worker.py"), which) + [str(out), model] + \
        [f"{k}={p}" for k, p in jobs]
    log = open(out / "worker.log", "ab")  # noqa: SIM115 (the child keeps it)
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    popen(cmd, stdout=log, stderr=log, stdin=subprocess.DEVNULL, close_fds=True, creationflags=flags,
          **({} if sys.platform == "win32" else {"start_new_session": True}))


def spoken_rules(conf: dict, text: str) -> list[str]:
    """The client's text rules, applied to what is said."""
    out = []
    for r in conf.get("rules") or []:
        if r.get("never"):
            if copy_rules._says(text, r["never"]):
                out.append(f"en el audio se dice «{r['never']}» y la regla del cliente lo prohíbe")
        elif copy_rules._says(text, r["when"]) and not copy_rules._says(text, r["needs"]):
            out.append(f"en el audio se dice «{r['when']}» sin decir «{r['needs']}»: en el texto es regla del "
                       "cliente; revisa si el texto del anuncio lo cubre")
    return out


def describe(name: str, d: dict, conf: dict) -> dict:
    if d.get("error"):
        return {"video": name, "error": "No se pudo leer el audio de este archivo.", "detail": d["error"]}
    parts = d.get("parts") or []
    text = " ".join(p["text"] for p in parts)
    words, secs = len(text.split()), float(d.get("seconds") or 0)
    out = {"video": name, "seconds": secs, "speaks": bool(parts)}
    if not parts:
        out["reading"] = "No se detecta voz: o es solo música y efectos, o el video no tiene sonido."
        return out
    talk = sum(p["end"] - p["at"] for p in parts)
    out.update({
        "language": d.get("language"), "words": words,
        "words_per_minute": round(words / talk * 60) if talk > 0 else None,
        "first_word_at": parts[0]["at"],
        "first_3_seconds": d.get("hook") or "",
        "last_words": " ".join(p["text"] for p in parts if p["end"] >= secs - 5) or parts[-1]["text"],
        "text": text, "timeline": [{"at": p["at"], "text": p["text"]} for p in parts],
    })
    if not out["first_3_seconds"]:
        out["reading"] = f"Nadie habla en los primeros 3 segundos (la voz empieza en el segundo {parts[0]['at']:g})."
    if problems := spoken_rules(conf, text):
        out["rules"] = problems
    return out


def tool(reg, client: str | None, month: str | None = None, folder: str | None = None, model: str = "normal",
         wait_seconds: int = 40, popen=subprocess.Popen, which=shutil.which, sleep=time.sleep,
         clock=time.monotonic) -> dict:
    from .month import _month
    if model not in MODELS:
        raise InputError(f"Modelo «{model}»: usa rapido, normal o preciso.")
    s = reg.settings(client)
    month = _month(month, s.timezone)
    src = folder_for(reg, s, month, folder)
    vids = videos_in(src)
    if not vids:
        raise InputError(f"No hay videos en {src}. Pasa la carpeta (o un video) en `folder`, o guarda las piezas "
                         "del mes ahí.")
    skipped = max(0, len(vids) - MAX_VIDEOS)
    vids, size = vids[:MAX_VIDEOS], MODELS[model]
    out = Path(reg.configs.root) / "data" / "audio" / s.client
    keyed = [(key_of(f, size), f) for f in vids]
    todo = [(k, f) for k, f in keyed if not (out / f"{k}.json").exists()]
    if todo and working(out) is None:
        start(out, size, todo, popen, which)
    end = clock() + max(0, wait_seconds)
    while todo and clock() < end:
        sleep(1.5)
        todo = [(k, f) for k, f in todo if not (out / f"{k}.json").exists()]
        if todo and (out / "failed.json").exists():
            break
    conf = copy_rules.load(reg.configs.root, s.client)
    res = {"client": s.client, "folder": str(src), "model": model,
           "videos": [describe(f.name, d, conf) for k, f in keyed if (d := _read(out / f"{k}.json"))],
           "note": NOTE}
    if todo:
        failed, beat = _read(out / "failed.json"), working(out)
        res["pending"] = [f.name for _, f in todo]
        if failed and beat is None:
            res["error"] = ("El lector de audio no pudo arrancar. La primera vez descarga el motor y el modelo de "
                            "voz: revisa tu conexión y vuelve a pedirlo. Detalle: " + str(failed.get("error")))
        else:
            res["working"] = {"now": (beat or {}).get("now") or "arrancando",
                              "next": "Sigue leyendo en segundo plano aunque cierres el chat. Vuelve a llamar a "
                                      "esta herramienta en un minuto: lo ya leído no se repite."}
    if skipped:
        res["left_out"] = f"{skipped} videos más: se leen {MAX_VIDEOS} por carpeta; pásalos en otra carpeta."
    return res
