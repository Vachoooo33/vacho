import asyncio
import csv
from datetime import date, timedelta

import pytest

from vacho import level as lv
from vacho import parte as pt
from vacho.config import ClientConfigs
from vacho.errors import InputError
from vacho.registry import Registry
from vacho.writes.changelog import COLUMNS

TODAY = date(2026, 12, 15)
Y = TODAY - timedelta(days=1)


@pytest.fixture
def home(tmp_path):
    (tmp_path / "clients").mkdir()
    (tmp_path / ".env").write_text("PARTE=correo\n")
    (tmp_path / "clients/tienda.env").write_text("VACHO_CLIENT_NAME=Tienda\n")
    return tmp_path


def changelog(home, n, status="executed"):
    p = home / "changelog/vacho_changes.csv"
    p.parent.mkdir(exist_ok=True)
    with p.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=COLUMNS)
        w.writeheader()
        for i in range(n):
            w.writerow({"timestamp": "2026-12-01T10:00:00", "client": "tienda", "status": status})


def test_aliases_and_unknown_levels():
    assert lv.normalize("Beginner") == "principiante" and lv.normalize(" PRO ") == "avanzado"
    assert lv.normalize("intermedio") == "intermedio" and lv.normalize("experto?") is None
    assert lv.normalize(None) is None


def test_without_level_it_asks_once_and_talks_intermedio(home):
    out = lv.info(ClientConfigs(home))
    assert out["level"] is None and "Principiante" in out["ask"] and "suggest" not in out
    assert "intermedio" in lv.instructions(None).lower()
    # safety never depends on the level
    for level in lv.LEVELS:
        assert lv.ALWAYS in lv.style(level)


def test_save_is_a_dry_run_until_confirmed(home):
    reg = Registry(ClientConfigs(home))
    dry = lv.save(reg, "avanzado")
    assert dry["dry_run"] and "VACHO_NIVEL" not in (home / ".env").read_text()
    out = lv.save(reg, "advanced", confirm=True)
    assert out["saved"] and out["to"] == "avanzado"
    env = (home / ".env").read_text()
    assert "VACHO_NIVEL=avanzado" in env and "PARTE=correo" in env
    assert lv.current(reg.configs) == "avanzado" and lv.current(ClientConfigs(home)) == "avanzado"
    with pytest.raises(InputError):
        lv.save(reg, "maestro jedi")


def test_suggests_the_next_level_after_enough_executed_changes(home):
    (home / ".env").write_text("VACHO_NIVEL=principiante\n")
    changelog(home, lv.LEVEL_UP - 1)
    assert "suggest" not in lv.info(ClientConfigs(home))
    changelog(home, lv.LEVEL_UP)
    assert "intermedio" in lv.info(ClientConfigs(home))["suggest"]
    changelog(home, 40, status="failed")
    assert "suggest" not in lv.info(ClientConfigs(home))
    (home / ".env").write_text("VACHO_NIVEL=avanzado\n")
    changelog(home, 40)
    assert "suggest" not in lv.info(ClientConfigs(home))  # nothing above avanzado


def test_server_talks_in_the_saved_level_and_first_steps_carries_it(home):
    from fastmcp import Client

    from vacho.server import build_server

    (home / ".env").write_text("VACHO_NIVEL=avanzado\n")
    reg = Registry(ClientConfigs(home))
    server = build_server(reg)
    assert lv.STYLE["avanzado"] in server.instructions

    async def go():
        async with Client(server) as c:
            names = {t.name for t in await c.list_tools()}
            fs = await c.call_tool("vacho_first_steps", {})
            return names, fs.data
    names, fs = asyncio.run(go())
    assert "vacho_level" in names and fs["level"]["level"] == "avanzado" and "ask" not in fs["level"]


def _parte():
    from .test_parte import DAYS, rows
    return {"client": "c", "name": "Cliente", "currency": "PEN", "alerts": ["GA4: se cayó el evento"],
            "stale": False, "last_day": Y.isoformat(),
            "platforms": [pt.platform_block(rows(), "meta", Y, None, 620.0, DAYS)]}


def test_parte_by_level():
    p = _parte()
    mid = pt.render([p], TODAY)
    assert mid == pt.render([p], TODAY, "intermedio")
    assert "LO TÉCNICO" in mid["text"] and "CÓMO LEERLO" not in mid["text"]
    adv = pt.render([p], TODAY, "avanzado")
    assert "LO TÉCNICO" not in adv["text"] and "OJO HOY" in adv["text"] and adv["subject"] == mid["subject"]
    beg = pt.render([p], TODAY, "principiante")
    t = beg["text"]
    assert "LO TÉCNICO" in t and t.index("LO TÉCNICO") < t.index("CÓMO LEERLO") and "Cómo leerlo" in beg["html"]
    assert "Ritmo del mes:" in t  # only terms that appear in the parte
    assert "Presencia (Google)" not in t
    assert "paciente" not in t.lower() and "cita" not in t.lower()
