"""Daily automatic sync on the user's own machine (local-first: nothing runs in the cloud).

    vacho schedule install [--at 07:00]   create/replace the daily task
    vacho schedule remove                 delete it
    vacho schedule show                   print what would be installed

Windows: a Task Scheduler task created with PowerShell, with StartWhenAvailable (runs as
soon as the PC is on if 07:00 was missed), WakeToRun (wakes a sleeping PC; it cannot start one that is off) and,
since 0.47.2, a second trigger 10 minutes after the user logs on, because StartWhenAvailable alone skipped days.
Free Roam runs at most once per client per day from the task (its daily +/- limit is measured from the budget
at the start of the day, so a second run would not add more anyway). Mac/Linux: one crontab line tagged
`# vacho-sync`. The task runs `python -m vacho sync --log data/logs/sync.log` from the
Vacho folder, so it syncs every client and leaves a log line per run. If VACHO_PUBLISH_KEY
is set in .env, the task adds `--publish`: after each client syncs, its daily totals go to
the client portal. A second task, "Vacho backup", runs `vacho backup` on Sundays at 23:00.

0.61: a change saved for an hour (agenda.py: turn on or pause something on a date) also gets its own one-time task,
"Vacho agenda <id>", that runs `vacho agenda --run` at that minute and removes itself a day later. If the PC was off,
the daily task catches up.

The task points at the Python that runs this command. After updating Vacho (or the
plugin), run `vacho schedule install` again so it points at the new copy.
"""

from __future__ import annotations

import re
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from .errors import InputError

TASK = "Vacho sync"
BACKUP_TASK = "Vacho backup"
ONCE_TASK, ONCE_TAG = "Vacho agenda", "# vacho-once"  # 0.61: one-time runs of the agenda
TAG = "# vacho-sync"          # also matches "# vacho-sync-backup", so install/remove handle both lines
BACKUP_AT = ("Sunday", 23, 0)  # weekly backup: Sunday 23:00 local time
TIME_RE = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_time(at: str) -> tuple[int, int]:
    m = TIME_RE.match((at or "").strip())
    if not m:
        raise InputError(f"Invalid time '{at}'. Use HH:MM, e.g. 07:00.")
    return int(m.group(1)), int(m.group(2))


def _ps_quote(s: str) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def _args(publish: bool) -> str:
    # --freeroam only acts for clients with FREE_ROAM_ENABLED=true in their own profile.
    return "-m vacho sync --log data/logs/sync.log" + (" --publish" if publish else "") + " --freeroam"


def windows_script(home: Path, python: str, at: str, publish: bool = False) -> str:
    h, m = parse_time(at)
    args = _args(publish)
    return "; ".join([
        f"$a = New-ScheduledTaskAction -Execute {_ps_quote(python)} -Argument {_ps_quote(args)} "
        f"-WorkingDirectory {_ps_quote(home)}",
        f"$t = New-ScheduledTaskTrigger -Daily -At {_ps_quote(f'{h:02d}:{m:02d}')}",
        "$l = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME",
        "$l.Delay = 'PT10M'",
        "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -DontStopIfGoingOnBatteries "
        "-AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2)",
        f"Register-ScheduledTask -TaskName {_ps_quote(TASK)} -Action $a -Trigger @($t, $l) -Settings $s "
        f"-Description 'Vacho: daily sync of ad data into the local store' -Force | Out-Null",
        "$bs = New-ScheduledTaskSettingsSet -StartWhenAvailable -DontStopIfGoingOnBatteries "
        "-AllowStartIfOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 2)",
        f"$b = New-ScheduledTaskAction -Execute {_ps_quote(python)} -Argument '-m vacho backup' "
        f"-WorkingDirectory {_ps_quote(home)}",
        f"$bt = New-ScheduledTaskTrigger -Weekly -DaysOfWeek {BACKUP_AT[0]} -At "
        f"'{BACKUP_AT[1]:02d}:{BACKUP_AT[2]:02d}'",
        f"Register-ScheduledTask -TaskName {_ps_quote(BACKUP_TASK)} -Action $b -Trigger $bt -Settings $bs "
        f"-Description 'Vacho: weekly backup of plans, changelog and reports' -Force | Out-Null",
    ])


def cron_line(home: Path, python: str, at: str, publish: bool = False) -> str:
    h, m = parse_time(at)
    q = lambda s: "'" + str(s).replace("'", "'\\''") + "'"  # noqa: E731
    return (f"{m} {h} * * * cd {q(home)} && {q(python)} {_args(publish)} "
            f">/dev/null 2>&1 {TAG}\n"
            f"{BACKUP_AT[2]} {BACKUP_AT[1]} * * 0 cd {q(home)} && {q(python)} -m vacho backup "
            f">/dev/null 2>&1 {TAG}-backup")


def merge_crontab(current: str, line: str | None) -> str:
    """Drop any previous Vacho line; add the new one (None = remove only)."""
    kept = [ln for ln in current.splitlines() if TAG not in ln and ln.strip()]
    if line:
        kept.append(line)
    return "\n".join(kept) + ("\n" if kept else "")


def _run(cmd: list[str], stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, input=stdin, text=True, capture_output=True)


def install(home: Path, at: str = "07:00", python: str | None = None,
            publish: bool = False) -> dict:
    python = python or sys.executable
    (home / "data" / "logs").mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        r = _run(["powershell", "-NoProfile", "-Command", windows_script(home, python, at, publish)])
        ok = r.returncode == 0
        return {"ok": ok, "system": "Windows Task Scheduler", "task": TASK, "at": at, "publish": publish,
                "error": None if ok else (r.stderr or r.stdout).strip()[:500]}
    current = _run(["crontab", "-l"])
    base = current.stdout if current.returncode == 0 else ""
    r = _run(["crontab", "-"], stdin=merge_crontab(base, cron_line(home, python, at, publish)))
    ok = r.returncode == 0
    return {"ok": ok, "system": "cron", "at": at, "publish": publish,
            "error": None if ok else (r.stderr or r.stdout).strip()[:500]}


def once_windows(home: Path, python: str, at: datetime, name: str) -> str:
    """`at` in this PC's own time. The end boundary lets Windows delete the task by itself a day later."""
    fmt = "%Y-%m-%dT%H:%M:%S"
    return "; ".join([
        f"$a = New-ScheduledTaskAction -Execute {_ps_quote(python)} -Argument '-m vacho agenda --run' "
        f"-WorkingDirectory {_ps_quote(home)}",
        f"$t = New-ScheduledTaskTrigger -Once -At ([datetime]{_ps_quote(at.strftime(fmt))})",
        f"$t.EndBoundary = {_ps_quote((at + timedelta(days=1)).strftime(fmt))}",
        "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -WakeToRun -DontStopIfGoingOnBatteries "
        "-AllowStartIfOnBatteries -DeleteExpiredTaskAfter (New-TimeSpan -Hours 1) -ExecutionTimeLimit "
        "(New-TimeSpan -Minutes 30)",
        f"Register-ScheduledTask -TaskName {_ps_quote(f'{ONCE_TASK} {name}')} -Action $a -Trigger $t -Settings $s "
        "-Description 'Vacho: one change saved for this hour' -Force | Out-Null",
    ])


def once_crontab(current: str, home: Path, python: str, at: datetime, name: str) -> str:
    """Adds the one-time line; drops the ones whose day passed (cron would run them again next year)."""
    q = lambda s: "'" + str(s).replace("'", "'\\''") + "'"  # noqa: E731
    today = datetime.now().strftime("%Y%m%d")
    kept = [ln for ln in current.splitlines() if ln.strip()
            and not ((m := re.search(re.escape(ONCE_TAG) + r"-(\d{8})-", ln)) and m.group(1) < today)]
    kept.append(f"{at.minute} {at.hour} {at.day} {at.month} * cd {q(home)} && {q(python)} -m vacho agenda --run "
                f">/dev/null 2>&1 {ONCE_TAG}-{at:%Y%m%d}-{name}")
    return "\n".join(kept) + "\n"


def install_once(home: Path, at: datetime, name: str, python: str | None = None) -> dict:
    """A one-time run of the agenda at `at` (any time zone: it is turned into this PC's). Never raises: without it
    the daily task still does the change."""
    python, local = python or sys.executable, at.astimezone().replace(tzinfo=None)
    try:
        if sys.platform == "win32":
            r = _run(["powershell", "-NoProfile", "-Command", once_windows(home, python, local, name)])
        else:
            current = _run(["crontab", "-l"])
            r = _run(["crontab", "-"], stdin=once_crontab(current.stdout if current.returncode == 0 else "", home,
                                                          python, local, name))
    except OSError as exc:
        return {"ok": False, "error": str(exc)[:200]}
    return {"ok": r.returncode == 0, "error": None if r.returncode == 0 else (r.stderr or r.stdout).strip()[:200]}


def remove() -> dict:
    """The daily task, the backup and the one-time timers of the agenda (0.61): after this nothing runs by itself."""
    if sys.platform == "win32":
        r = _run(["powershell", "-NoProfile", "-Command",
                  f"Get-ScheduledTask -TaskName {_ps_quote(ONCE_TASK + ' *')} -ErrorAction SilentlyContinue | "
                  "Unregister-ScheduledTask -Confirm:$false; "
                  f"Unregister-ScheduledTask -TaskName {_ps_quote(TASK)} -Confirm:$false; "
                  f"Unregister-ScheduledTask -TaskName {_ps_quote(BACKUP_TASK)} -Confirm:$false "
                  "-ErrorAction SilentlyContinue"])
        return {"ok": r.returncode == 0, "system": "Windows Task Scheduler"}
    current = _run(["crontab", "-l"])
    base = current.stdout if current.returncode == 0 else ""
    base = "".join(ln + "\n" for ln in base.splitlines() if ONCE_TAG not in ln)
    r = _run(["crontab", "-"], stdin=merge_crontab(base, None))
    return {"ok": r.returncode == 0, "system": "cron"}


def show(home: Path, at: str = "07:00", python: str | None = None,
         publish: bool = False) -> dict:
    python = python or sys.executable
    if sys.platform == "win32":
        return {"system": "Windows Task Scheduler", "publish": publish,
                "powershell": windows_script(home, python, at, publish)}
    return {"system": "cron", "publish": publish, "line": cron_line(home, python, at, publish)}


def time_from_cron(text: str) -> str | None:
    """HH:MM of the daily `# vacho-sync` line (not the backup one), or None."""
    for ln in text.splitlines():
        if ln.rstrip().endswith(TAG):
            parts = ln.split()
            if len(parts) > 2 and parts[0].isdigit() and parts[1].isdigit():
                return f"{int(parts[1]):02d}:{int(parts[0]):02d}"
    return None


def current_time() -> str | None:
    """HH:MM of the installed daily task, or None if there is none (used by `vacho update`)."""
    try:
        return _current_time()
    except OSError:  # no crontab / PowerShell on this machine: there is no task to keep
        return None


def _current_time() -> str | None:
    if sys.platform == "win32":
        r = _run(["powershell", "-NoProfile", "-Command",
                  f"$t = Get-ScheduledTask -TaskName {_ps_quote(TASK)} -ErrorAction SilentlyContinue; "
                  "if ($t) { ([datetime]$t.Triggers[0].StartBoundary).ToString('HH:mm') }"])
        at = (r.stdout or "").strip()
        return at if r.returncode == 0 and TIME_RE.match(at) else None
    r = _run(["crontab", "-l"])
    return time_from_cron(r.stdout) if r.returncode == 0 else None
