"""`vacho update`: one command updates the Claude plugin, the terminal command and the daily task.

    vacho update [--canal estable|beta] [--version X.Y.Z] [--dry-run]

Channels (VACHO_CANAL in the root .env; without it, estable):
- estable: branch `estable`, what already ran on real accounts with no new errors. What users get.
- beta: branch `main`, where Vacho is developed live. Only for whoever develops it.

Going back (0.44.2): `--version 0.43.1` installs that exact version from its tag (`v0.43.1`, one per
version since 0.35.0; GitHub tags each new one when it reaches main). Only for this run: it does not change
the channel, and the next plain `vacho update` goes back to the channel's latest. Not below 0.38.0, the
first version with `vacho update` (an older one could not come back by itself).

Steps, in order (each one says ok, error or what to do by hand):
1. Plugin: `claude plugin marketplace update` + `claude plugin update`. If the marketplace follows
   another branch than the channel's, it is removed and added again with `#<branch>` and the plugin
   is reinstalled with the same Vacho folder (`vacho_home`), read before removing it. Then its
   libraries are installed right away, so Claude Code does not wait for them on its next start.
2. Terminal command: `uv tool install --force git+https://github.com/Vachoooo33/vacho@<branch>`.
3. Daily task: if one is installed, `vacho schedule install --at <its time>` again, so it points at
   the new copy and keeps its time.
On Windows a running vacho.exe cannot be replaced, so steps 2 and 3 run in a new PowerShell window
right after this command exits, with a log in data/logs/update.log.

Nothing here reads or prints credentials: only the plugin's folder setting and the task's time.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

from . import __version__
from .errors import InputError

REPO = "Vachoooo33/vacho"
CHANNELS = {"estable": "estable", "beta": "main"}
DEFAULT_CHANNEL = "estable"
MIN_VERSION = "0.38.0"  # first version with `vacho update`: going back further would leave no way back
RAW = "https://raw.githubusercontent.com/" + REPO + "/{branch}/{path}"
NOTE_RE = re.compile(r"^- \*\*(\d+\.\d+(?:\.\d+)?)[,:*]")


def vkey(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in str(v).split("."))


def channel(base: dict | None, arg: str | None = None) -> str:
    ch = (arg or (base or {}).get("VACHO_CANAL") or DEFAULT_CHANNEL).strip().lower()
    ch = {"stable": "estable"}.get(ch, ch)  # English spelling of the same channel
    if ch not in CHANNELS:
        raise InputError(f"Canal desconocido '{ch}'. Usa: {', '.join(CHANNELS)}.")
    return ch


def _get(get, url: str):
    if get is None:
        import requests
        get = requests.get
    try:
        r = get(url, timeout=3)
        return r if r.status_code == 200 else None
    except Exception:  # noqa: BLE001 — offline or blocked: unknown, never fail
        return None


def latest_version(branch: str, get=None) -> str | None:
    r = _get(get, RAW.format(branch=branch, path=".claude-plugin/plugin.json"))
    try:
        return r.json().get("version") if r is not None else None
    except Exception:  # noqa: BLE001
        return None


def release_notes(branch: str, since: str, upto: str | None, get=None, limit: int = 8) -> list[str]:
    """What changed between the installed version and the latest one, from the ROADMAP lines
    (`- **0.37.1:** …`), newest first, cut to one short line each."""
    if not upto or vkey(upto) <= vkey(since):
        return []
    r = _get(get, RAW.format(branch=branch, path="ROADMAP.md"))
    if r is None:
        return []
    try:
        text = r.text
    except Exception:  # noqa: BLE001
        return []
    found = []
    for line in str(text).splitlines():
        m = NOTE_RE.match(line)
        if m and vkey(since) < vkey(m.group(1)) <= vkey(upto):
            txt = re.sub(r"\*\*|`", "", line[2:]).strip()
            found.append((vkey(m.group(1)), txt if len(txt) <= 180 else txt[:177].rstrip() + "…"))
    found.sort(key=lambda x: x[0], reverse=True)
    return [t for _, t in found[:limit]]


def _run(cmd: list[str], cwd: Path | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, text=True, capture_output=True, cwd=cwd, encoding="utf-8", errors="replace")


def _json(run, cmd: list[str]):
    r = run(cmd)
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout)
    except ValueError:
        return None


def plugin_commands(run, claude: str, home: Path, branch: str) -> tuple[list[list[str]], str]:
    """The `claude plugin …` commands that leave the vacho plugin on `branch`, and why."""
    mks = _json(run, [claude, "plugin", "marketplace", "list", "--json"]) or []
    mk = next((m for m in mks if isinstance(m, dict) and m.get("name") == "vacho"), None)
    plugins = _json(run, [claude, "plugin", "list", "--json"]) or []
    installed = any(isinstance(p, dict) and p.get("id") == "vacho@vacho" for p in plugins)
    if installed:
        conf = _json(run, [claude, "plugin", "configure", "vacho@vacho", "--json"]) or {}
        home = Path((conf.get("inputs") or {}).get("vacho_home") or home)
    install = [claude, "plugin", "install", "vacho@vacho", "--config", f"vacho_home={home}"]
    add = [claude, "plugin", "marketplace", "add", f"{REPO}#{branch}"]
    if mk is None:
        return [add, install], "nuevo"
    if (mk.get("ref") or "main") != branch:
        return [[claude, "plugin", "marketplace", "remove", "vacho"], add, install], "cambio de canal"
    if not installed:
        return [[claude, "plugin", "marketplace", "update", "vacho"], install], "instalar"
    return [[claude, "plugin", "marketplace", "update", "vacho"],
            [claude, "plugin", "update", "vacho@vacho"]], "actualizar"


def prepare_command(uv: str, root: Path) -> list[str] | None:
    """The command that installs the libraries of the plugin copy in `root` and exits: the one Claude Code
    uses to start it, running nothing. None if that copy starts another way (uvx, up to 0.59.0)."""
    try:
        manifest = json.loads((root / ".claude-plugin" / "plugin.json").read_text(encoding="utf-8"))
        server = manifest["mcpServers"]["vacho"]
        args = [a.replace("${CLAUDE_PLUGIN_ROOT}", str(root)) for a in server["args"]]
        return [uv, *args[:args.index("python")], "python", "-c", "pass"] if server["command"] == "uv" else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def prepare_plugin(run, claude: str, uv: str) -> dict | None:
    """Install the updated plugin's libraries now, so Claude Code does not wait for them on its next start
    (it gives up after 30 s). None if there is nothing to do."""
    plugins = _json(run, [claude, "plugin", "list", "--json"]) or []
    path = next((p.get("installPath") for p in plugins if isinstance(p, dict) and p.get("id") == "vacho@vacho"), None)
    cmd = prepare_command(uv, Path(path)) if path else None
    if cmd is None:
        return None
    r = run(cmd)
    return {"step": "librerías", "ok": True} if r.returncode == 0 else {
        "step": "librerías", "ok": False, "error": _err(r),
        "why": "No es grave: se instalan al abrir Claude Code. Si Vacho no conecta, escribe /mcp, "
               "elige vacho y Reconnect."}


def _err(r: subprocess.CompletedProcess) -> str:
    return ((r.stderr or "") + (r.stdout or "")).strip()[-400:]


def _uv_tool_install(run, uv: str) -> bool:
    """True if this command runs from `uv tool install` (not a git clone or the plugin's copy)."""
    r = run([uv, "tool", "dir"])
    if r.returncode != 0 or not r.stdout.strip():
        return False
    try:
        Path(sys.prefix).resolve().relative_to(Path(r.stdout.strip()).resolve())
        return True
    except ValueError:
        return False


def windows_script(root: Path, uv: str, spec: str, vacho: str, at: str | None, wait_pid: int,
                   parent_pid: int, log: Path) -> str:
    """PowerShell run in its own window after vacho exits (ASCII messages: PowerShell 5.1)."""
    q = lambda s: "'" + str(s).replace("'", "''") + "'"  # noqa: E731
    lines = [
        "$ErrorActionPreference = 'Continue'",
        f"$log = {q(log)}",
        "function W($m) { Add-Content -LiteralPath $log -Value ((Get-Date -Format s) + ' ' + $m) -Encoding UTF8; Write-Host $m }",
        f"Wait-Process -Id {wait_pid} -Timeout 60 -ErrorAction SilentlyContinue",
        f"$p = Get-Process -Id {parent_pid} -ErrorAction SilentlyContinue",
        f"if ($p -and $p.ProcessName -eq 'vacho') {{ Wait-Process -Id {parent_pid} -Timeout 60 -ErrorAction SilentlyContinue }}",
        f"Set-Location -LiteralPath {q(root)}",
        "W 'Vacho: actualizando el comando de terminal...'",
        f"& {q(uv)} tool install --force {q(spec)} 2>&1 | ForEach-Object {{ W $_ }}",
        "if ($LASTEXITCODE -ne 0) { W 'ERROR: no se pudo instalar. Cierra las ventanas que esten usando vacho y vuelve a correr: vacho update'; Read-Host 'Enter para cerrar'; exit 1 }",
    ]
    if at:
        lines.append(f"& {q(vacho)} schedule install --at {q(at)} 2>&1 | ForEach-Object {{ W $_ }}")
    lines += [
        f"& {q(vacho)} --version 2>&1 | ForEach-Object {{ W $_ }}",
        "W 'Listo. Reinicia Claude Code (o /reload-plugins) para usar la version nueva.'",
        "Start-Sleep -Seconds 10",
    ]
    return "\r\n".join(lines) + "\r\n"


def update(root: Path, arg_channel: str | None = None, base: dict | None = None, dry_run: bool = False,
           run=_run, which=shutil.which, get=None, platform: str | None = None, popen=None,
           schedule_time=None, pid: int | None = None, ppid: int | None = None,
           version: str | None = None) -> dict:
    import os
    from .google_auth import upsert_env
    from . import schedule

    root = Path(root).resolve()
    platform = platform or sys.platform
    if not ((root / ".env").is_file() or (root / "clients").is_dir()):
        raise InputError("Corre `vacho update` desde tu carpeta de Vacho (la que tiene .env y clients/).",
                         hint=f"Ahora estás en {root}.")
    ch = channel(base, arg_channel)
    if version:
        v = str(version).strip().lstrip("vV")
        if not re.fullmatch(r"\d+\.\d+\.\d+", v):
            raise InputError(f"Versión '{version}' no válida: escríbela como 0.43.1.")
        if arg_channel:
            raise InputError("Usa --version o --canal, no los dos.")
        if vkey(v) < vkey(MIN_VERSION):
            raise InputError(f"Solo se puede volver hasta la {MIN_VERSION}: las anteriores no tienen `vacho update` "
                             "y no podrías regresar solo.")
        br = f"v{v}"
        latest = latest_version(br, get)
        if latest is None:
            raise InputError(f"No encontré la versión {v} en GitHub (o no hay internet).",
                             hint=f"Las versiones están en https://github.com/{REPO}/tags")
        out = {"channel": ch, "branch": br, "installed": __version__, "latest": latest, "pinned": v,
               "notes": [], "dry_run": dry_run, "steps": [],
               "back": "Es solo esta vez: para volver a lo último de tu canal, corre `vacho update`."}
    else:
        br = CHANNELS[ch]
        latest = latest_version(br, get)
        out = {"channel": ch, "branch": br, "installed": __version__, "latest": latest,
               "notes": release_notes(br, __version__, latest, get), "dry_run": dry_run, "steps": []}
    if arg_channel and not dry_run:
        upsert_env(root / ".env", {"VACHO_CANAL": ch})
        out["saved_channel"] = True

    # 1. Plugin of Claude Code
    claude, uv = which("claude"), which("uv")
    if not claude:
        out["steps"].append({"step": "plugin", "ok": None, "manual": [
            f"/plugin marketplace add {REPO}#{br}  (si ya lo tienes en otro canal: /plugin marketplace remove vacho primero)",
            "/plugin marketplace update vacho", "/plugin update vacho@vacho", "/reload-plugins"]})
    else:
        cmds, why = plugin_commands(run, claude, root, br)
        step = {"step": "plugin", "why": why, "commands": [" ".join(c[1:]) for c in cmds]}
        if not dry_run:
            for c in cmds:
                r = run(c)
                if r.returncode != 0:
                    step.update(ok=False, error=_err(r), failed=" ".join(c[1:]))
                    break
            else:
                step["ok"] = True
        out["steps"].append(step)
        if uv and step.get("ok") and (libs := prepare_plugin(run, claude, uv)):
            out["steps"].append(libs)

    # 2–3. Terminal command and daily task
    spec = f"git+https://github.com/{REPO}@{br}"
    at = (schedule_time or schedule.current_time)()
    if not uv:
        out["steps"].append({"step": "terminal", "ok": None,
                             "manual": f'Instala uv y corre: uv tool install --force "{spec}"'})
    elif not _uv_tool_install(run, uv):
        out["steps"].append({"step": "terminal", "ok": None, "skipped": True,
                             "why": "Este vacho no está instalado con uv tool (p. ej. un clon del repo): "
                                    "actualízalo con git pull, o instálalo con " f'uv tool install --force "{spec}"'})
    elif dry_run:
        out["steps"].append({"step": "terminal", "command": f'uv tool install --force "{spec}"',
                             "schedule_at": at})
    elif platform == "win32":
        log = root / "data" / "logs" / "update.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        ps1 = log.parent / "vacho-update.ps1"
        ps1.write_text(windows_script(root, uv, spec, which("vacho") or "vacho", at,
                                      pid or os.getpid(), ppid or os.getppid(), log), encoding="utf-8-sig")
        flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x10) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)
        (popen or subprocess.Popen)(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1)],
                                    creationflags=flags, close_fds=True, cwd=str(root))
        out["steps"].append({"step": "terminal", "ok": "pending", "schedule_at": at, "log": str(log),
                             "why": "Windows no deja reemplazar vacho.exe mientras corre: sigue en una "
                                    "ventana nueva en cuanto este comando termina."})
    else:
        r = run([uv, "tool", "install", "--force", spec])
        step = {"step": "terminal", "ok": r.returncode == 0}
        if r.returncode != 0:
            step["error"] = _err(r)
        out["steps"].append(step)
        if r.returncode == 0 and at:
            s = run([which("vacho") or "vacho", "schedule", "install", "--at", at], cwd=root)
            out["steps"].append({"step": "schedule", "ok": s.returncode == 0, "at": at,
                                 **({} if s.returncode == 0 else {"error": _err(s)})})
        if r.returncode == 0:
            v = run([which("vacho") or "vacho", "--version"])
            out["now"] = v.stdout.strip() or None

    out["next"] = ("Revisa los pasos y corre sin --dry-run." if dry_run else
                   "Reinicia Claude Code (o escribe /reload-plugins) para que Claude use la versión nueva.")
    return out
