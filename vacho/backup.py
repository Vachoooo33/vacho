"""Weekly backup of what cannot be rebuilt from the ad platforms.

    vacho backup [--to DIR] [--keep 8]

Zips plans/ (media plans), changelog/ (every change Vacho made), reports/ (Free Roam), notes/ (team notes) and, since
0.61, naming/, copy_rules/ (each client's rules) and launch/ (what each month created) into vacho-backup-YYYY-MM-DD.zip.
Not agenda/: an old copy would bring back changes that already ran. Never includes credentials (.env, clients/, secrets/) or the
local store (data/: `vacho sync` rebuilds it). Keeps the newest `keep` zips in the folder.

Destination: --to, else VACHO_BACKUP_DIR in the root .env, else backups/ inside the Vacho folder
(same disk: it does not survive a dead PC, so the result says so). Point it at a folder that
syncs elsewhere, e.g. Google Drive for desktop.
"""

from __future__ import annotations

import re
import zipfile
from datetime import date
from pathlib import Path

from .errors import InputError

FOLDERS = ("plans", "changelog", "reports", "notes", "naming", "copy_rules", "launch")
NEVER = re.compile(r"(^|[\\/])(\.env|clients|secrets|data)([\\/]|$)|\.env$|\.json\.key$", re.I)
NAME = re.compile(r"^vacho-backup-\d{4}-\d{2}-\d{2}\.zip$")


def make_backup(home: Path, dest: str | Path | None = None, keep: int = 8,
                today: date | None = None) -> dict:
    home = Path(home).resolve()
    if keep < 1:
        raise InputError("--keep must be at least 1.")
    out_dir = Path(dest).expanduser() if dest else home / "backups"
    if not out_dir.is_absolute():
        out_dir = home / out_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"vacho-backup-{(today or date.today()).isoformat()}.zip"
    files = []
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as z:
        for folder in FOLDERS:
            base = home / folder
            if not base.is_dir():
                continue
            for p in sorted(base.rglob("*")):
                rel = p.relative_to(home).as_posix()
                if folder == "launch" and p.suffix != ".json":  # the downloaded videos live there too
                    continue
                if p.is_file() and p.suffix != ".lock" and not NEVER.search(rel):
                    z.write(p, rel)
                    files.append(rel)
    old = sorted(p for p in out_dir.iterdir() if NAME.match(p.name))[:-keep]
    for p in old:
        p.unlink()
    inside = out_dir.resolve().is_relative_to(home)
    return {"ok": True, "backup": str(target), "files": len(files), "size_kb": round(target.stat().st_size / 1024, 1),
            "kept": keep, "deleted_old": [p.name for p in old],
            "warning": ("The backup is on the same disk as Vacho: set VACHO_BACKUP_DIR in .env to a folder "
                        "that syncs elsewhere (e.g. Google Drive).") if inside else None}
