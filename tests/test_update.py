import json
import subprocess
from pathlib import Path

import pytest

from vacho import __version__, schedule, update as up
from vacho.errors import InputError

ROADMAP = """# Roadmap
- **99.1.0:** algo nuevo y útil.
- **99.0.1:** un arreglo `chico`.
- **0.1.0:** algo viejo.
"""


class R:
    def __init__(self, status=200, version=None, text=""):
        self.status_code, self.version, self.text = status, version, text

    def json(self):
        return {"version": self.version}


def fake_get(latest="99.1.0"):
    def get(url, timeout):
        assert "Vachoooo33/vacho/" in url
        return R(version=latest) if url.endswith("plugin.json") else R(text=ROADMAP)
    return get


class Runner:
    """Answers `claude plugin … --json` reads; records every command."""
    def __init__(self, marketplaces, plugins, home="/x/vacho", fail=None, tool_dir="/tools"):
        self.calls, self.mk, self.pl, self.home, self.fail, self.tool_dir = [], marketplaces, plugins, home, fail, tool_dir

    def __call__(self, cmd, cwd=None):
        self.calls.append(cmd)
        out, code = "", 0
        tail = cmd[1:]
        if tail[:4] == ["plugin", "marketplace", "list", "--json"]:
            out = json.dumps(self.mk)
        elif tail[:3] == ["plugin", "list", "--json"]:
            out = json.dumps(self.pl)
        elif tail[:2] == ["plugin", "configure"]:
            out = json.dumps({"inputs": {"vacho_home": self.home}})
        elif tail == ["tool", "dir"]:
            out = self.tool_dir
        elif tail and tail[0] == "--version":
            out = "vacho 99.1.0 (al día)"
        if self.fail and self.fail in " ".join(cmd):
            code, out = 1, "boom"
        return subprocess.CompletedProcess(cmd, code, out, "")


def which(name):
    return {"claude": "/bin/claude", "uv": "/bin/uv", "vacho": "/bin/vacho"}.get(name)


@pytest.fixture
def root(tmp_path):
    (tmp_path / ".env").write_text("VACHO_PUBLISH_KEY=secreto\n")
    return tmp_path


@pytest.fixture(autouse=True)
def in_tool(monkeypatch):
    monkeypatch.setattr(up.sys, "prefix", "/tools/vacho")


def test_channel_and_notes():
    assert up.channel({}) == "estable" and up.channel({"VACHO_CANAL": "Beta "}) == "beta"
    assert up.channel({"VACHO_CANAL": "beta"}, "estable") == "estable"
    with pytest.raises(InputError):
        up.channel({}, "nightly")
    notes = up.release_notes("estable", "99.0.0", "99.1.0", fake_get())
    assert notes == ["99.1.0: algo nuevo y útil.", "99.0.1: un arreglo chico."]
    assert up.release_notes("estable", "99.1.0", "99.1.0", fake_get()) == []
    assert up.latest_version("main", lambda u, timeout: R(404)) is None


def test_existing_user_on_main_moves_to_estable_keeping_folder(root):
    run = Runner([{"name": "vacho", "repo": "Vachoooo33/vacho"}], [{"id": "vacho@vacho"}], home="C:/Users/f/vacho")
    out = up.update(root, None, {}, run=run, which=which, get=fake_get(), platform="linux",
                    schedule_time=lambda: "06:30")
    assert out["channel"] == "estable" and out["latest"] == "99.1.0" and out["notes"]
    cmds = [" ".join(c[1:]) for c in run.calls]
    assert "plugin marketplace remove vacho" in cmds
    assert "plugin marketplace add Vachoooo33/vacho#estable" in cmds
    assert f"plugin install vacho@vacho --config vacho_home={Path('C:/Users/f/vacho')}" in cmds
    assert "tool install --force git+https://github.com/Vachoooo33/vacho@estable" in cmds
    assert "schedule install --at 06:30" in cmds  # keeps the task's time
    assert all(s["ok"] is True for s in out["steps"]) and out["now"].startswith("vacho 99.1.0")
    assert "VACHO_CANAL" not in (root / ".env").read_text()  # no --canal: nothing saved


def test_beta_on_main_only_updates_and_saves_channel(root):
    run = Runner([{"name": "vacho", "ref": "main"}], [{"id": "vacho@vacho"}])
    out = up.update(root, "beta", {}, run=run, which=which, get=fake_get(), platform="linux",
                    schedule_time=lambda: None)
    cmds = [" ".join(c[1:]) for c in run.calls]
    assert out["steps"][0]["why"] == "actualizar"
    assert "plugin marketplace update vacho" in cmds and "plugin update vacho@vacho" in cmds
    assert not any("remove" in c for c in cmds) and not any("schedule" in c for c in cmds)
    assert "tool install --force git+https://github.com/Vachoooo33/vacho@main" in cmds
    env = (root / ".env").read_text()
    assert "VACHO_CANAL=beta" in env and "VACHO_PUBLISH_KEY=secreto" in env
    assert "secreto" not in json.dumps(out)


def plugin_copy(base, command="uv"):
    """The plugin's folder as Claude Code leaves it; command="uvx" is a version up to 0.59.0."""
    args = {"uv": ["run", "--with-requirements", "${CLAUDE_PLUGIN_ROOT}/requirements.txt", "python",
                   "${CLAUDE_PLUGIN_ROOT}/servidor.py"], "uvx": ["--from", "${CLAUDE_PLUGIN_ROOT}", "vacho"]}
    (base / ".claude-plugin").mkdir(parents=True)
    (base / ".claude-plugin/plugin.json").write_text(
        json.dumps({"mcpServers": {"vacho": {"command": command, "args": args[command]}}}))
    return [{"id": "vacho@vacho", "installPath": str(base)}]


def beta_update(root, run):
    return up.update(root, "beta", {}, run=run, which=which, get=fake_get(), platform="linux",
                     schedule_time=lambda: None)


def test_update_installs_the_plugin_libraries_ahead(root, tmp_path):
    run = Runner([{"name": "vacho", "ref": "main"}], plugin_copy(tmp_path / "p"))
    out = beta_update(root, run)
    assert [s["step"] for s in out["steps"]] == ["plugin", "librerías", "terminal"]
    cmd = ["/bin/uv", "run", "--with-requirements", f"{tmp_path / 'p'}/requirements.txt", "python", "-c", "pass"]
    assert run.calls.index(["/bin/claude", "plugin", "update", "vacho@vacho"]) < run.calls.index(cmd)


def test_library_failure_says_what_to_do_and_goes_on(root, tmp_path):
    out = beta_update(root, Runner([{"name": "vacho", "ref": "main"}], plugin_copy(tmp_path / "p"), fail="-c pass"))
    st = out["steps"][1]
    assert st["ok"] is False and "boom" in st["error"] and "/mcp" in st["why"]
    assert out["steps"][2]["ok"] is True


def test_a_version_started_with_uvx_has_no_libraries_step(root, tmp_path):
    out = beta_update(root, Runner([{"name": "vacho", "ref": "main"}], plugin_copy(tmp_path / "p", "uvx")))
    assert [s["step"] for s in out["steps"]] == ["plugin", "terminal"]


def test_dry_run_changes_nothing(root):
    run = Runner([], [])
    out = up.update(root, "beta", {}, dry_run=True, run=run, which=which, get=fake_get(), platform="linux",
                    schedule_time=lambda: "07:00")
    assert out["steps"][0]["why"] == "nuevo" and "ok" not in out["steps"][0]
    assert not any(c[1:3] in (["plugin", "install"], ["plugin", "marketplace"]) and c[3:4] != ["list"]
                   for c in run.calls if len(c) > 3 and c[1] == "plugin" and "--json" not in c)
    assert not any(c[1:3] == ["tool", "install"] for c in run.calls)
    assert "VACHO_CANAL" not in (root / ".env").read_text()


def test_plugin_failure_is_reported_and_stops_plugin_steps(root):
    run = Runner([{"name": "vacho", "ref": "main"}], [{"id": "vacho@vacho"}], fail="marketplace update")
    out = up.update(root, "beta", {}, run=run, which=which, get=fake_get(), platform="linux",
                    schedule_time=lambda: None)
    st = out["steps"][0]
    assert st["ok"] is False and st["failed"] == "plugin marketplace update vacho" and "boom" in st["error"]
    assert not any(c[1:3] == ["plugin", "update"] for c in run.calls)


def test_without_claude_or_uv_gives_manual_steps(root):
    out = up.update(root, None, {}, run=Runner([], []), which=lambda n: None, get=fake_get(),
                    platform="linux", schedule_time=lambda: None)
    assert "#estable" in out["steps"][0]["manual"][0]
    assert "uv tool install --force" in out["steps"][1]["manual"]


def test_clone_install_is_not_replaced(root, monkeypatch):
    monkeypatch.setattr(up.sys, "prefix", "/home/me/vacho/.venv")
    run = Runner([{"name": "vacho", "ref": "estable"}], [{"id": "vacho@vacho"}])
    out = up.update(root, None, {}, run=run, which=which, get=fake_get(), platform="linux",
                    schedule_time=lambda: None)
    assert out["steps"][1]["skipped"] and not any(c[1:3] == ["tool", "install"] for c in run.calls)


def test_windows_finishes_in_a_new_window(root):
    started = []
    run = Runner([{"name": "vacho", "ref": "estable"}], [{"id": "vacho@vacho"}])
    out = up.update(root, None, {}, run=run, which=which, get=fake_get(), platform="win32",
                    popen=lambda cmd, **kw: started.append((cmd, kw)), schedule_time=lambda: "07:15",
                    pid=111, ppid=222)
    st = out["steps"][1]
    assert st["ok"] == "pending" and st["schedule_at"] == "07:15"
    ps1 = Path(started[0][0][-1])
    text = ps1.read_text(encoding="utf-8-sig")
    assert text.isascii()  # PowerShell 5.1
    assert "Wait-Process -Id 111" in text and "-Id 222" in text
    assert "tool install --force 'git+https://github.com/Vachoooo33/vacho@estable'" in text
    assert "schedule install --at '07:15'" in text
    assert ps1.read_bytes().startswith(b"\xef\xbb\xbf")
    assert not any(c[1:3] == ["tool", "install"] for c in run.calls)  # not inline on Windows


def test_must_run_from_the_vacho_folder(tmp_path):
    with pytest.raises(InputError):
        up.update(tmp_path, None, {}, run=Runner([], []), which=which, get=fake_get(),
                  schedule_time=lambda: None)


def test_schedule_time_from_cron():
    text = ("0 5 * * * other job\n"
            "30 6 * * * cd '/v' && '/py' -m vacho sync --log x # vacho-sync\n"
            "0 23 * * 0 cd '/v' && '/py' -m vacho backup >/dev/null 2>&1 # vacho-sync-backup\n")
    assert schedule.time_from_cron(text) == "06:30"
    assert schedule.time_from_cron("0 5 * * * other\n") is None


def test_update_hint_is_cached(monkeypatch):
    from vacho import server
    server._HINT.clear()
    calls = []

    def get(url, timeout):
        calls.append(url)
        return R(version="99.0.0") if url.endswith("plugin.json") else R(text="")
    assert "vacho update" in server._update_hint({}, get, now=1000)
    n = len(calls)
    assert server._update_hint({}, get, now=2000) and len(calls) == n
    server._HINT.clear()
    assert server._update_hint({}, lambda u, timeout: R(version=__version__), now=1) is None
    server._HINT.clear()


def test_no_crontab_means_no_task(monkeypatch):
    def missing(*a, **k):
        raise FileNotFoundError("crontab")
    monkeypatch.setattr(schedule, "_run", missing)
    monkeypatch.setattr(schedule.sys, "platform", "linux")
    assert schedule.current_time() is None


def test_notes_from_the_real_roadmap():
    text = (Path(__file__).parent.parent / "ROADMAP.md").read_text(encoding="utf-8")

    def get(url, timeout):
        return R(text=text)
    notes = up.release_notes("estable", "0.36.1", "0.38.0", get)
    assert [n.split(":")[0] for n in notes] == ["0.38.0", "0.37.1", "0.37.0"]
    assert all(len(n) <= 180 and "**" not in n for n in notes)


def test_channel_accepts_english_spelling():
    assert up.channel({}, "stable") == "estable"
    assert up.channel({"VACHO_CANAL": "Stable"}) == "estable"


# ---- 0.44.2: volver a una versión -------------------------------------------------------------------
def test_version_goes_back_to_that_tag_without_changing_the_channel(root):
    seen = []

    def get(url, timeout):
        seen.append(url)
        return R(version="0.43.0") if url.endswith("plugin.json") else R(text=ROADMAP)
    run = Runner([{"name": "vacho", "ref": "estable"}], [{"id": "vacho@vacho"}])
    out = up.update(root, None, {"VACHO_CANAL": "beta"}, run=run, which=which, get=get, platform="linux",
                    schedule_time=lambda: "07:00", version="v0.43.0")
    cmds = [" ".join(c[1:]) for c in run.calls]
    assert any("/v0.43.0/.claude-plugin/plugin.json" in u for u in seen)
    assert out["pinned"] == "0.43.0" and out["branch"] == "v0.43.0" and out["channel"] == "beta"
    assert "plugin marketplace add Vachoooo33/vacho#v0.43.0" in cmds
    assert "tool install --force git+https://github.com/Vachoooo33/vacho@v0.43.0" in cmds
    assert "schedule install --at 07:00" in cmds and "vacho update" in out["back"]
    assert "VACHO_CANAL" not in (root / ".env").read_text()  # only this run


@pytest.mark.parametrize("version, msg", [("0.43", "no válida"), ("latest", "no válida"),
                                          ("0.37.1", "0.38.0"), ("0.99.9", "No encontré")])
def test_version_refuses_bad_old_or_missing_versions(root, version, msg):
    def get(url, timeout):
        return R(status=404) if "/v0.99.9/" in url else R(version="0.43.0")
    run = Runner([], [])
    with pytest.raises(InputError, match=msg):
        up.update(root, None, {}, run=run, which=which, get=get, platform="linux", version=version)
    assert run.calls == []


def test_version_and_channel_together_are_refused(root):
    with pytest.raises(InputError, match="no los dos"):
        up.update(root, "beta", {}, run=Runner([], []), which=which, get=fake_get(), platform="linux",
                  version="0.43.0")


def test_cli_accepts_update_version(monkeypatch, tmp_path):
    from vacho import cli
    got = {}
    monkeypatch.setattr(up, "update", lambda *a, **k: got.update(k) or {"steps": []})
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("VACHO_HOME", str(tmp_path))
    (tmp_path / ".env").write_text("")
    cli.run(["update", "--version", "0.43.1", "--dry-run"])
    assert got.get("version") == "0.43.1" and got.get("dry_run") is True
