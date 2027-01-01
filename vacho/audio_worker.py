"""Transcribes videos with Whisper on this PC (0.62). Runs on its own, outside the Vacho process:

    python audio_worker.py <out_dir> <model> <key>=<video path> [<key>=<video path> …]

It imports nothing from Vacho, so `uv run --with faster-whisper` can run it in a throwaway environment and
Vacho's own install never changes. One JSON per video in <out_dir>, written whole or not at all; `worker.json`
is touched every few seconds while it works, which is how Vacho knows it is alive. Nothing is sent anywhere:
the only download is the speech model, once.
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from pathlib import Path

HOOK_SECONDS = 3.0


def write(path: Path, data: dict) -> None:
    tmp = path.with_suffix(".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def read_video(model, video: str) -> dict:
    segments, info = model.transcribe(video, vad_filter=True, word_timestamps=True, beam_size=5)
    parts, hook = [], []
    for s in segments:
        text = (s.text or "").strip()
        if not text:
            continue
        parts.append({"at": round(float(s.start), 1), "end": round(float(s.end), 1), "text": text})
        for w in getattr(s, "words", None) or []:
            if float(w.start) < HOOK_SECONDS:
                hook.append(w.word.strip())
    return {"seconds": round(float(getattr(info, "duration", 0) or 0), 1),
            "language": getattr(info, "language", None) if parts else None,
            "parts": parts, "hook": " ".join(hook)}


def main(argv: list[str]) -> int:
    out, size, jobs = Path(argv[0]), argv[1], [a.partition("=")[::2] for a in argv[2:]]
    out.mkdir(parents=True, exist_ok=True)
    beat, stop, state = out / "worker.json", threading.Event(), {"now": "", "left": len(jobs)}

    def pulse():
        while not stop.is_set():
            try:
                write(beat, {"pid": os.getpid(), **state})
            except OSError:
                pass
            stop.wait(3)

    t = threading.Thread(target=pulse, daemon=True)
    state["now"] = "preparando el modelo de voz (la primera vez se descarga)"
    t.start()
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")  # plain download: fails clearly behind a strict network instead of hanging
    try:
        from faster_whisper import WhisperModel
        model = WhisperModel(size, device="cpu", compute_type="int8")
        for key, video in jobs:
            state["now"] = Path(video).name
            try:
                data = read_video(model, video)
            except Exception as exc:  # one broken file must not stop the rest
                data = {"error": f"{type(exc).__name__}: {exc}"[:300]}
            write(out / f"{key}.json", {**data, "model": size})
            state["left"] -= 1
    except Exception as exc:
        write(out / "failed.json", {"error": f"{type(exc).__name__}: {exc}"[:600], "at": time.time()})
        return 1
    finally:
        stop.set()
        t.join(timeout=5)
        try:
            beat.unlink()
        except OSError:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
