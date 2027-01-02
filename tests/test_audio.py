"""Audio of the ad videos (0.62): the reader runs apart, each video is read once, and the tool never hangs."""
import json
import sys
import types
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from vacho import audio, audio_worker
from vacho.config import ClientConfigs
from vacho.errors import InputError
from vacho.registry import Registry


@pytest.fixture
def reg(tmp_path):
    (tmp_path / ".env").write_text("VACHO_TIMEZONE=America/Lima\n", encoding="utf-8")
    (tmp_path / "clients").mkdir()
    (tmp_path / "clients" / "demo.env").write_text("", encoding="utf-8")
    return Registry(ClientConfigs(tmp_path))


def pieces(reg, names=("a.mp4", "b.mov", "foto.jpg")):
    d = Path(reg.configs.root) / "creativos" / "demo" / "2027-01"
    d.mkdir(parents=True)
    for n in names:
        (d / n).write_bytes(b"x" * 10)
    return d


PARTS = [{"at": 0.4, "end": 2.8, "text": "¿Te duele la rodilla al subir escaleras?"},
         {"at": 9.0, "end": 12.0, "text": "Escríbenos hoy y agenda tu evaluación gratis."}]


def reader(done, fail=False):
    """Stands in for the worker: writes each video's result as soon as it is started."""
    calls = []

    def popen(cmd, **kw):
        calls.append(cmd)
        out = Path(cmd[cmd.index(next(c for c in cmd if c.endswith("audio_worker.py"))) + 1])
        if fail:
            (out / "failed.json").write_text(json.dumps({"error": "sin internet"}), encoding="utf-8")
            return
        for job in cmd[-done:] if done else []:
            key = job.partition("=")[0]
            (out / f"{key}.json").write_text(json.dumps(
                {"seconds": 12.0, "language": "es", "parts": PARTS, "hook": "¿Te duele la rodilla al subir"}),
                encoding="utf-8")
    return popen, calls


def run(reg, popen, **kw):
    t = iter(range(0, 10_000, 2))
    return audio.tool(reg, "demo", "2027-01", popen=popen, which=lambda n: "/bin/uv", sleep=lambda s: None,
                      clock=lambda: next(t), **kw)


def test_reads_the_months_videos_and_describes_what_is_said(reg):
    pieces(reg)
    popen, calls = reader(done=2)
    out = run(reg, popen)
    assert [v["video"] for v in out["videos"]] == ["a.mp4", "b.mov"] and "pending" not in out
    v = out["videos"][0]
    assert v["speaks"] and v["language"] == "es" and v["first_word_at"] == 0.4
    assert v["first_3_seconds"].startswith("¿Te duele") and "agenda tu evaluación" in v["last_words"]
    assert v["words"] == 14 and v["words_per_minute"] == round(14 / 5.4 * 60)
    assert "Solo lo hablado" in out["note"]
    # one reader for all the videos, run by uv with the engine on the side: Vacho's install is not touched
    assert len(calls) == 1 and calls[0][:3] == ["/bin/uv", "run", "--no-project"] and all(e in calls[0] for e in audio.ENGINE)
    assert calls[0][-3] == "small" and sum(c.endswith((".mp4", ".mov")) for c in calls[0]) == 2


def test_a_video_already_read_is_never_read_again(reg):
    pieces(reg)
    popen, calls = reader(done=2)
    run(reg, popen)
    out = run(reg, popen)
    assert len(calls) == 1 and len(out["videos"]) == 2


def test_it_answers_with_what_is_ready_and_says_what_is_still_being_read(reg):
    pieces(reg)
    popen, calls = reader(done=1)
    out = run(reg, popen, wait_seconds=6)
    assert [v["video"] for v in out["videos"]] == ["b.mov"] and out["pending"] == ["a.mp4"]
    assert "segundo plano" in out["working"]["next"]
    # while the reader is alive, asking again does not start a second one
    d = Path(reg.configs.root) / "data" / "audio" / "demo"
    (d / "worker.json").write_text(json.dumps({"now": "a.mp4"}), encoding="utf-8")
    out = run(reg, popen, wait_seconds=2)
    assert len(calls) == 1 and out["working"]["now"] == "a.mp4"


def test_a_reader_that_cannot_start_is_said_plainly_and_can_be_retried(reg):
    pieces(reg)
    popen, calls = reader(done=0, fail=True)
    out = run(reg, popen)
    assert "no pudo arrancar" in out["error"] and "sin internet" in out["error"] and out["videos"] == []
    ok, calls2 = reader(done=2)
    assert len(run(reg, ok)["videos"]) == 2 and len(calls2) == 1


def test_no_voice_late_voice_and_a_broken_file():
    assert "No se detecta voz" in audio.describe("m.mp4", {"seconds": 8, "parts": []}, {})["reading"]
    late = audio.describe("l.mp4", {"seconds": 12, "parts": [PARTS[1]], "hook": ""}, {})
    assert "primeros 3 segundos" in late["reading"] and "segundo 9" in late["reading"]
    bad = audio.describe("x.mp4", {"error": "InvalidDataError: moov atom not found"}, {})
    assert bad["error"].startswith("No se pudo leer") and "speaks" not in bad


def test_the_clients_text_rules_are_applied_to_the_speech():
    conf = {"rules": [{"never": "cura|garantizado"}, {"when": "gratis", "needs": "hasta el 31"}]}
    out = audio.spoken_rules(conf, "Resultado garantizado. Evaluación gratis.")
    assert len(out) == 2 and "lo prohíbe" in out[0] and "«hasta el 31»" in out[1]
    assert audio.spoken_rules(conf, "Una evaluación segura.") == []


def test_folder_one_video_wrong_model_and_nothing_to_read(reg, tmp_path):
    with pytest.raises(InputError, match="No hay videos"):
        run(reg, reader(2)[0])
    one = tmp_path / "suelto.mp4"
    one.write_bytes(b"1")
    popen, calls = reader(done=1)
    out = audio.tool(reg, "demo", None, folder=str(one), popen=popen, which=lambda n: "/bin/uv", sleep=lambda s: None)
    assert [v["video"] for v in out["videos"]] == ["suelto.mp4"]
    with pytest.raises(InputError, match="rapido, normal o preciso"):
        run(reg, popen, model="large")
    with pytest.raises(InputError, match="hace falta uv"):
        audio.command(Path("w.py"), which=lambda n: None, has_engine=False)
    assert audio.command(Path("w.py"), has_engine=True) == [sys.executable, "w.py"]


def test_a_changed_file_is_a_new_video(tmp_path):
    f = tmp_path / "a.mp4"
    f.write_bytes(b"1")
    k = audio.key_of(f, "small")
    f.write_bytes(b"12")
    assert audio.key_of(f, "small") != k and audio.key_of(f, "base") != audio.key_of(f, "small")


def test_the_worker_writes_one_result_per_video_and_survives_a_broken_one(tmp_path, monkeypatch):
    class Model:
        def __init__(self, size, **kw):
            assert size == "small" and kw == {"device": "cpu", "compute_type": "int8"}

        def transcribe(self, video, **kw):
            if "roto" in video:
                raise ValueError("no audio stream")
            assert kw["vad_filter"] and kw["word_timestamps"]
            words = [NS(start=0.2, word=" Hola"), NS(start=2.9, word=" mundo"), NS(start=3.4, word=" tarde")]
            return iter([NS(start=0.2, end=3.9, text=" Hola mundo tarde", words=words),
                         NS(start=5, end=6, text="  ", words=[])]), NS(duration=7.04, language="es")
    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=Model))
    out = tmp_path / "o"
    assert audio_worker.main([str(out), "small", "k1=/v/uno.mp4", "k2=/v/roto.mp4"]) == 0
    one = json.loads((out / "k1.json").read_text(encoding="utf-8"))
    assert one == {"seconds": 7.0, "language": "es", "hook": "Hola mundo", "model": "small",
                   "parts": [{"at": 0.2, "end": 3.9, "text": "Hola mundo tarde"}]}
    assert "no audio stream" in json.loads((out / "k2.json").read_text(encoding="utf-8"))["error"]
    assert not (out / "worker.json").exists() and not list(out.glob("*.part"))


def test_the_worker_says_why_when_the_engine_is_missing(tmp_path, monkeypatch):
    monkeypatch.setitem(sys.modules, "faster_whisper", None)
    assert audio_worker.main([str(tmp_path), "small", "k=/v/a.mp4"]) == 1
    assert "Error" in json.loads((tmp_path / "failed.json").read_text(encoding="utf-8"))["error"]


# ---- 0.63: what each video says, next to what its ad did --------------------------------------------------

def store(rows, exists=True):
    seen = []

    def query(sql, max_rows=200):
        seen.append(sql)
        return {"rows": rows}
    return NS(store=NS(exists=exists, query=query)), seen


def row(name, spend, results, unit="messages", ads=1, impressions=1000, clicks=30):
    return {"ad_name": name, "ads": ads, "first": "2027-01-03", "last": "2027-01-20", "spend": spend,
            "impressions": impressions, "clicks": clicks, "results": results, "unit": unit, "currency": "PEN"}


def test_results_join_by_file_name_ignoring_punctuation_and_extension():
    r, seen = store([row("¿Te duele la rodilla? - Dra. Ana", 120.0, 24), row("¿Te duele la rodilla? - Dra. Ana", 80.0, 16)])
    by = audio.results_by_name(r, "demo", "2027-01")
    assert "client = 'demo'" in seen[0] and "'2027-01-01' AND '2027-01-31'" in seen[0]
    vids = [{"video": "Te duele la rodilla - Dra Ana.mp4"}, {"video": "otro.mp4"}]
    out = audio.with_results(vids, by, "2027-01")
    assert vids[0]["results"]["spend"] == 200.0 and vids[0]["results"]["results"] == 40
    assert vids[0]["results"]["cost_per_result"] == 5.0 and vids[0]["results"]["ads"] == 2
    assert vids[1]["results"] is None and "otro.mp4" in out["results_note"]


def test_compares_only_videos_with_enough_results_in_the_same_unit():
    by = audio.results_by_name(store([row("a", 100.0, 20), row("b", 100.0, 10), row("c", 50.0, 2)])[0], "demo", "2027-01")
    vids = [{"video": "a.mp4"}, {"video": "b.mp4"}, {"video": "c.mp4"}]
    out = audio.with_results(vids, by, "2027-01")
    assert out["compare"]["videos"] == 2 and out["compare"]["average_cost_per_result"] == 6.67
    assert vids[0]["results"]["vs_average"] == -0.25 and vids[1]["results"]["vs_average"] == 0.5
    assert "Muestra chica" in vids[2]["results"]["reading"] and "vs_average" not in vids[2]["results"]
    assert "causa" in out["compare"]["note"]


def test_says_it_cannot_compare_yet_instead_of_forcing_a_winner():
    by = audio.results_by_name(store([row("a", 100.0, 20), row("b", 100.0, 10, unit="purchases")])[0], "demo", "2027-01")
    vids = [{"video": "a.mp4"}, {"video": "b.mp4"}]
    out = audio.with_results(vids, by, "2027-01")
    assert out["compare"] is None and "Aún no se puede comparar" in out["compare_note"]
    mixed = audio.results_by_name(store([row("a", 10.0, 9), row("a", 10.0, 9, unit="purchases")])[0], "demo", "2027-01")
    vids = [{"video": "a.mp4"}]
    audio.with_results(vids, mixed, "2027-01")
    assert vids[0]["results"]["cost_per_result"] == 1.11 and "distintas" in vids[0]["results"]["reading"]


def test_without_synced_data_the_transcript_still_comes_back(reg):
    assert audio.results_by_name(store([], exists=False)[0], "demo", "2027-01") is None
    pieces(reg)
    popen, _ = reader(2)
    out = run(reg, popen)
    assert len(out["videos"]) == 2 and "sync" in out["results_note"]
    assert "results" not in run(reg, popen, results=False)["videos"][0]
