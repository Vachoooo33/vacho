"""What is said in the ad videos (0.62), next to what each video's ad did (0.63): Whisper on this PC reads the speech so the creative analysis has the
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


SMALL = 5   # fewer results than this and a cost per result says nothing yet
CROSS_NOTE = ("El costo de cada video también depende del público, el presupuesto y los días al aire: esto dice "
              "qué mirar, no que la frase sea la causa. Para saberlo, prueba dos videos que cambien solo en eso.")


def results_by_name(reg, client: str, month: str) -> dict | None:
    """What each ad did in the month, by the ad's name as a key (0.63). None when nothing is synced: the speech
    is still useful without it, so a missing store never breaks the tool."""
    from calendar import monthrange

    from .launch import name_key
    store = reg.store
    if not store.exists:
        return None
    y, m = int(month[:4]), int(month[5:7])
    try:
        rows = store.query(
            "SELECT ad_name, count(DISTINCT ad_id) AS ads, min(date) AS first, max(date) AS last, "
            "sum(spend) AS spend, sum(impressions) AS impressions, sum(clicks) AS clicks, sum(results) AS results, "
            "any_value(result_type) AS unit, any_value(currency) AS currency FROM v_ad_daily "
            f"WHERE client = '{client}' AND date BETWEEN '{month}-01' AND '{month}-{monthrange(y, m)[1]:02d}' "
            "AND ad_name IS NOT NULL GROUP BY ad_name", 2000)["rows"]
    except Exception:  # noqa: BLE001 - the numbers are an extra: the transcript must still come back
        return None
    out: dict = {}
    for r in rows:
        k = name_key(r["ad_name"])
        if not k:
            continue
        t = out.setdefault(k, {"ads": 0, "from": str(r["first"])[:10], "to": str(r["last"])[:10], "spend": 0.0,
                               "impressions": 0, "clicks": 0, "results": 0.0, "unit": r["unit"],
                               "currency": r["currency"]})
        t["ads"] += int(r["ads"] or 0)
        t["from"], t["to"] = min(t["from"], str(r["first"])[:10]), max(t["to"], str(r["last"])[:10])
        for c in ("spend", "impressions", "clicks", "results"):
            t[c] += r[c] or 0
        if t["unit"] != r["unit"]:
            t["unit"] = "mixed"
    return out


def with_results(videos: list[dict], by_name: dict | None, month: str) -> dict:
    """Puts each video's numbers next to what it says, and says when there is too little to compare."""
    from .launch import name_key
    if by_name is None:
        return {"results_note": "Sin resultados al lado: aún no hay datos sincronizados en esta PC (corre el sync)."}
    rated = []
    for v in videos:
        r = by_name.get(name_key(v["video"]))
        if not r:
            v["results"] = None
            continue
        res, spend = r["results"], round(r["spend"], 2)
        v["results"] = {"ads": r["ads"], "from": r["from"], "to": r["to"], "currency": r["currency"], "spend": spend,
                        "impressions": int(r["impressions"]), "clicks": int(r["clicks"]),
                        "results": round(res, 2), "unit": r["unit"],
                        "cost_per_result": round(spend / res, 2) if res else None,
                        "ctr": round(r["clicks"] / r["impressions"], 4) if r["impressions"] else None}
        if r["unit"] == "mixed":
            v["results"]["reading"] = "Sus anuncios miden cosas distintas: no se saca un solo costo por resultado."
        elif res < SMALL:
            v["results"]["reading"] = f"Muestra chica: menos de {SMALL} resultados. Aún no se sabe si funciona."
        else:
            rated.append(v)
    out: dict = {"results_month": month}
    missing = [v["video"] for v in videos if v.get("results") is None and "error" not in v]
    if missing:
        out["results_note"] = (f"Sin anuncio con ese nombre en {month}: " + ", ".join(missing[:8])
                               + ". Vacho une el video con su anuncio por el nombre del archivo.")
    units = {v["results"]["unit"] for v in rated}
    if len(rated) >= 2 and len(units) == 1:
        avg = sum(v["results"]["spend"] for v in rated) / sum(v["results"]["results"] for v in rated)
        for v in rated:
            v["results"]["vs_average"] = round(v["results"]["cost_per_result"] / avg - 1, 2) if avg else None
        out["compare"] = {"videos": len(rated), "average_cost_per_result": round(avg, 2), "unit": units.pop(),
                          "how_to_read": "vs_average: -0.20 = 20% más barato que el promedio de estos videos.",
                          "note": CROSS_NOTE}
    elif rated or any(v.get("results") for v in videos):
        out["compare"] = None
        out["compare_note"] = ("Aún no se puede comparar: hacen falta al menos 2 videos con "
                               f"{SMALL} resultados o más, medidos en lo mismo.")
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
         wait_seconds: int = 40, results: bool = True, popen=subprocess.Popen, which=shutil.which, sleep=time.sleep,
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
    if results and res["videos"]:
        res.update(with_results(res["videos"], results_by_name(reg, s.client, month), month))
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
