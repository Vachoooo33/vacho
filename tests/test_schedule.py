from pathlib import Path, PurePosixPath

import pytest

from vacho import schedule
from vacho.errors import InputError


def test_time_validation():
    assert schedule.parse_time("7:05") == (7, 5)
    for bad in ("25:00", "7", "07:60", "now"):
        with pytest.raises(InputError):
            schedule.parse_time(bad)


def test_windows_script_quotes_paths_and_runs_when_missed():
    ps = schedule.windows_script(Path("C:/Users/O'Brien/vacho"), "C:/py/python.exe", "07:00")
    assert "-StartWhenAvailable" in ps and "'Vacho sync'" in ps
    home = str(Path("C:/Users/O'Brien/vacho"))  # C:\\Users\\… on Windows, C:/Users/… elsewhere
    assert "'" + home.replace("'", "''") + "'" in ps  # single quote escaped for PowerShell
    assert "'-m vacho sync --log data/logs/sync.log --freeroam'" in ps
    assert "-At '07:00'" in ps
    assert "'Vacho backup'" in ps and "-Weekly -DaysOfWeek Sunday -At '23:00'" in ps
    # 0.47.2: also 10 minutes after logon (missed days), wakes a sleeping PC; the backup does not wake it
    assert "-AtLogOn -User $env:USERNAME" in ps and "$l.Delay = 'PT10M'" in ps and "-Trigger @($t, $l)" in ps
    assert "-StartWhenAvailable -WakeToRun" in ps and "-Trigger $bt -Settings $bs" in ps


def test_cron_line_and_merge_replaces_previous():
    line = schedule.cron_line(PurePosixPath("/home/v/my vacho"), "/usr/bin/python3", "6:30")
    assert line.startswith("30 6 * * * cd '/home/v/my vacho' && '/usr/bin/python3' -m vacho sync")
    sync, backup = line.splitlines()
    assert sync.endswith("# vacho-sync") and backup.startswith("0 23 * * 0 ") and "-m vacho backup" in backup
    current = "0 1 * * * backup.sh\n15 7 * * * old vacho # vacho-sync\n0 23 * * 0 old # vacho-sync-backup\n"
    merged = schedule.merge_crontab(current, line)
    assert merged.splitlines() == ["0 1 * * * backup.sh", sync, backup]
    assert schedule.merge_crontab(merged, None) == "0 1 * * * backup.sh\n"


def test_cli_sync_writes_log_without_secrets(tmp_path, monkeypatch, capsys):
    from vacho import cli
    (tmp_path / "clients").mkdir()
    (tmp_path / "clients/demo.env").write_text("META_ACCESS_TOKEN=SECRET_TOKEN\n")  # no account id
    monkeypatch.setenv("VACHO_HOME", str(tmp_path))
    code = cli.run(["sync", "--log", str(tmp_path / "data/logs/sync.log")])
    assert code == 0  # meta not fully configured → skipped, not failed
    log = (tmp_path / "data/logs/sync.log").read_text()
    assert '"client": "demo"' in log and '"status": "skipped"' in log
    assert "SECRET_TOKEN" not in log


def test_backup_zips_history_never_secrets_and_keeps_last_n(tmp_path):
    import zipfile
    from datetime import date
    from vacho.backup import make_backup
    home = tmp_path / "vh"
    for rel, text in {"plans/cd.json": "{}", "changelog/vacho_changes.csv": "a,b",
                      "reports/freeroam/cd/2026-12-09_execute.md": "# r", ".env": "SECRET=1",
                      "clients/cd.env": "TOKEN=x", "secrets/key.json": "{}", "data/vacho.duckdb": "db",
                      "launch/cd/2026-12.json": "{}", "launch/cd/2026-12/files/video.mp4": "4 GB", "launch/cd/CANDADO": "",
                      "agenda/cd.lock": "", "reports/oops.env": "LEAK=1"}.items():
        (home / rel).parent.mkdir(parents=True, exist_ok=True)
        (home / rel).write_text(text)
    out_dir = tmp_path / "drive"
    for d in range(1, 11):
        r = make_backup(home, out_dir, keep=3, today=date(2026, 12, d))
    names = sorted(p.name for p in out_dir.iterdir())
    assert names == [f"vacho-backup-2026-12-{d:02d}.zip" for d in (8, 9, 10)]
    with zipfile.ZipFile(r["backup"]) as z:
        assert sorted(z.namelist()) == ["changelog/vacho_changes.csv", "launch/cd/2026-12.json", "plans/cd.json",
                                        "reports/freeroam/cd/2026-12-09_execute.md"]
    assert r["warning"] is None
    assert make_backup(home)["warning"]  # default backups/ is on the same disk


def test_cli_sync_accepts_from_to_like_atencion(tmp_path, monkeypatch):
    from vacho import cli, tools
    (tmp_path / "clients").mkdir()
    (tmp_path / "clients/demo.env").write_text("META_ACCESS_TOKEN=x\n")
    monkeypatch.setenv("VACHO_HOME", str(tmp_path))
    seen = []
    monkeypatch.setattr(tools, "sync_data", lambda reg, c, dr, p: seen.append(dr) or {"platforms": {}})
    assert cli.run(["sync", "--quiet", "--from", "2025-12-01", "--to", "2026-12-10"]) == 0
    assert seen == ["2025-12-01..2026-12-10"]
    assert cli.run(["sync", "--from", "2025-12-01", "--range", "last_7d"]) == 2
    assert cli.run(["sync", "--to", "2026-12-10"]) == 2
