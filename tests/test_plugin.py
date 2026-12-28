"""The plugin's manifests are consistent and every SQL template in the skills runs on DuckDB."""

import json
import re
from pathlib import Path

import pytest

from .test_store import FakeRegistry, syncer

ROOT = Path(__file__).resolve().parents[1]
SUBS = {"CLIENTE": "cliente_demo", "NIVEL": "ad", "DESDE": "2026-11-01",
        "INI_ANT": "2026-11-21", "FIN_ANT": "2026-11-27", "INI": "2026-11-28", "FIN": "2026-12-07",
        "A_INI": "2026-12-01", "A_FIN": "2026-12-07", "B_INI": "2026-11-28", "B_FIN": "2026-11-30"}


def test_manifests_agree():
    plugin = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())
    market = json.loads((ROOT / ".claude-plugin/marketplace.json").read_text())
    entry = market["plugins"][0]
    assert entry["name"] == plugin["name"] == "vacho" and entry["source"] == "."
    server = plugin["mcpServers"]["vacho"]
    assert server["env"]["VACHO_HOME"] == "${user_config.vacho_home}"
    assert plugin["userConfig"]["vacho_home"]["type"] == "directory"
    import vacho
    assert plugin["version"] == vacho.__version__


def test_plugin_starts_with_pinned_libraries():
    """With uvx, a new version of any library reinstalled them all and passed Claude Code's 30 s limit."""
    server = json.loads((ROOT / ".claude-plugin/plugin.json").read_text())["mcpServers"]["vacho"]
    args = server["args"]
    assert server["command"] == "uv" and args[0] == "run" and "--no-project" in args
    assert args[args.index("--with-requirements") + 1] == "${CLAUDE_PLUGIN_ROOT}/requirements.txt"
    assert args[args.index("--python") + 1] == ">=3.11"  # or it would use the open project's .python-version
    assert args[-2:] == ["python", "${CLAUDE_PLUGIN_ROOT}/servidor.py"] and (ROOT / "servidor.py").is_file()
    assert "requirements.txt" in (ROOT / "bin/vacho").read_text()


def test_requirements_match_the_lock():
    """requirements.txt comes from uv.lock (the exact command is checked in GitHub: .github/arranque.py)."""
    import tomllib
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))["package"]
    versions = {(p["name"], p.get("version")) for p in lock}
    pins = [re.match(r"([a-z0-9._-]+)==([^ ;]+)", ln).groups()
            for ln in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines() if ln[:1].isalnum()]
    assert set(pins) <= versions
    direct = {d["name"] for d in next(p for p in lock if p["name"] == "vacho")["dependencies"]}
    assert direct <= {name for name, _ in pins}
    import vacho
    assert ("vacho", vacho.__version__) in versions, "corre `uv lock`"


def test_skills_have_frontmatter():
    skills = sorted((ROOT / "skills").glob("*/SKILL.md"))
    assert {p.parent.name for p in skills} >= {"setup", "reporte-semanal", "auditoria-utm",
                                               "fatiga-creativa", "comparar-periodos"}
    for p in skills:
        head = p.read_text().split("---")[1]
        assert re.search(rf"^name: {p.parent.name}$", head, re.M), p
        assert re.search(r"^description: .{40,}", head, re.M), p
        desc = re.search(r"^description: (.*)$", head, re.M).group(1)
        assert "EN:" in desc or "Welcome" in desc, p  # bilingual, so English requests find the skill
        assert len(desc) <= 1024, p
        assert "idioma del usuario" in p.read_text(), p


def sql_blocks():
    for p in sorted((ROOT / "skills").glob("*/SKILL.md")):
        for i, block in enumerate(re.findall(r"```sql\n(.*?)```", p.read_text(), re.S)):
            yield pytest.param(block, id=f"{p.parent.name}-{i}")


@pytest.mark.parametrize("sql", list(sql_blocks()))
def test_skill_sql_runs(sql, tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("VACHO_BACKFILL_DAYS=40\n")
    (tmp_path / "clients/cliente_demo.env").write_text("META_ACCESS_TOKEN=t\nMETA_AD_ACCOUNT_ID=2\n")
    reg = FakeRegistry(tmp_path)
    syncer(reg).sync("cliente_demo")
    for k in sorted(SUBS, key=len, reverse=True):
        sql = sql.replace(k, SUBS[k])
    out = reg.store.query(sql)
    assert out["row_count"] >= 1
