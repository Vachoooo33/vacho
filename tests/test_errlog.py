"""0.25: local error log."""
import json

from vacho import errlog
from vacho.errors import APIError


def test_record_redacts_and_keeps_only_safe_args(tmp_path):
    exc = APIError("Meta said access_token=EAAB1234567890abcdef is bad; WhatsApp +51 900 500 500, "
                   "mail a@b.com, number 900500500", platform="Meta")
    errlog.record(tmp_path, "launch_meta_month", exc,
                  {"client": "cd", "month": "2026-12", "reason": "Implementación diciembre", "dry_run": False,
                   "answers": {"x": 1}}, "0.25.0")
    row = json.loads(errlog.path(tmp_path).read_text(encoding="utf-8").splitlines()[0])
    m = row["message"]
    assert "EAAB" not in m and "900" not in m and "a@b.com" not in m
    assert row["args"] == {"client": "cd", "month": "2026-12", "dry_run": False}
    assert row["version"] == "0.25.0" and row["platform"] == "Meta"


def test_summary_groups_repeats(tmp_path):
    for i in range(3):
        errlog.record(tmp_path, "launch_meta_month", APIError(f"copy rejected for adset 12024{i}23456789"),
                      {"month": "2026-12"}, "0.24.3")
    errlog.record(tmp_path, "read_tracker", APIError("Drive 403"), {}, "0.24.3")
    s = errlog.summary(tmp_path, 14)
    assert s["total"] == 4 and len(s["groups"]) == 2
    assert {g["count"] for g in s["groups"]} == {3, 1}
    assert "launch_meta_month" in s["markdown"]


def test_record_never_raises(tmp_path):
    errlog.record(None, "x", ValueError("y"))
    f = tmp_path / "file"
    f.write_text("not a dir")
    errlog.record(f, "x", ValueError("y"))  # logs dir cannot be created: silently ignored


def test_known_fix_only_for_older_versions(tmp_path):
    errlog.record(tmp_path, "launch_meta_month", APIError("HTTP 413 Request Entity Too Large"), {}, "0.25.0")
    errlog.record(tmp_path, "read_tracker", APIError("HTTP 413 again"), {}, "0.25.1")
    s = errlog.summary(tmp_path)
    by = {g["tool"]: g for g in s["groups"]}
    assert by["launch_meta_month"]["known_fix"]["fixed_in"] == "0.25.1"
    assert by["read_tracker"]["known_fix"] is None
    assert "ya arreglado en 0.25.1" in s["markdown"]
