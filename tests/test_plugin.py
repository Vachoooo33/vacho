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
