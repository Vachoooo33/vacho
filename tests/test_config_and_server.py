import asyncio
import json

import pytest
from fastmcp import Client
from fastmcp.exceptions import ToolError

from vacho.config import ClientConfigs
from vacho.errors import ConfigError
from vacho.registry import Registry
from vacho.server import build_server
from vacho.sources.meta import MetaSource


def write(p, text):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.delenv("VACHO_ENABLE_WRITES", raising=False)
    monkeypatch.setenv("META_ACCESS_TOKEN", "SHELL_TOKEN_MUST_NOT_LEAK")
    write(tmp_path / ".env", "VACHO_TIMEZONE=America/Lima\n")
    write(tmp_path / "clients/tienda_demo.env", "META_ACCESS_TOKEN=tok_tienda\nMETA_AD_ACCOUNT_ID=111\n"
                                             "VACHO_ENABLE_WRITES=true\n")
    write(tmp_path / "clients/cliente_demo.env", "META_ACCESS_TOKEN=tok_clinica\nMETA_AD_ACCOUNT_ID=222\n")
    return tmp_path


def test_clients_are_isolated(home):
    cfg = ClientConfigs(home)
    assert cfg.list_clients() == ["cliente_demo", "tienda_demo"]
    a, b = cfg.settings("tienda_demo"), cfg.settings("cliente_demo")
    assert (a.meta_access_token, a.meta_account) == ("tok_tienda", "act_111")
    assert (b.meta_access_token, b.meta_account) == ("tok_clinica", "act_222")


def test_client_file_cannot_enable_writes(home):
    assert ClientConfigs(home).settings("tienda_demo").enable_writes is False


@pytest.mark.parametrize("bad", ["../etc/passwd", "nope"])
def test_bad_or_unknown_client(home, bad):
    with pytest.raises(ConfigError):
        ClientConfigs(home).settings(bad)


def test_ambiguous_client_requires_name(home):
    with pytest.raises(ConfigError, match="pass `client`"):
        ClientConfigs(home).settings(None)


def test_missing_creds_message(home):
    s = ClientConfigs(home).settings("cliente_demo")
    with pytest.raises(ConfigError, match="GA4_PROPERTY_ID"):
        s.require_ga4()


def test_write_token_must_differ(home):
    write(home / ".env", "VACHO_ENABLE_WRITES=true\n")
    write(home / "clients/cliente_demo.env", "META_ACCESS_TOKEN=same\nMETA_WRITE_ACCESS_TOKEN=same\n"
                                       "META_AD_ACCOUNT_ID=2\n")
    with pytest.raises(ConfigError, match="must be different"):
        ClientConfigs(home).settings("cliente_demo").require_meta_writes()


# ---- MCP server end-to-end (in-memory) ----------------------------------------
class FakeMeta(MetaSource):
    def __init__(self):
        pass

    def performance(self, dr, level="campaign", daily=False):
        from vacho.schema import PerfRow
        return [PerfRow("meta", "TiendaDemo_WA", dr.interval, 200.0, 5000, 50, 40.0, currency="PEN")]


class FakeRegistry(Registry):
    def meta(self, s):
        return FakeMeta()


async def _call(server, name, args):
    async with Client(server) as c:
        return await c.call_tool(name, args)


async def _names(server):
    async with Client(server) as c:
        return {t.name for t in await c.list_tools()}


def test_write_tools_hidden_unless_flag(home):
    assert not {"meta_set_status", "meta_set_daily_budget"} & asyncio.run(
        _names(build_server(Registry(ClientConfigs(home)))))
    write(home / ".env", "VACHO_ENABLE_WRITES=true\n")
    assert {"meta_set_status", "meta_set_daily_budget"} <= asyncio.run(
        _names(build_server(Registry(ClientConfigs(home)))))


def test_ad_texts_read_always_write_only_with_flag(home):
    names = asyncio.run(_names(build_server(Registry(ClientConfigs(home)))))
    assert "google_ads_ad_texts" in names and "google_ads_update_ad_texts" not in names
    write(home / ".env", "VACHO_ENABLE_WRITES=true\n")
    assert "google_ads_update_ad_texts" in asyncio.run(_names(build_server(Registry(ClientConfigs(home)))))


def test_tool_call_end_to_end(home):
    server = build_server(FakeRegistry(ClientConfigs(home)))
    res = asyncio.run(_call(server, "get_meta_performance",
                            {"client": "tienda_demo", "date_range": "2026-11-01..2026-11-30"}))
    data = res.structured_content or json.loads(res.content[0].text)
    assert data["totals"]["cost_per_result"] == 5.0 and data["client"] == "tienda_demo"


def test_blended_partial_failure_is_reported_not_raised(home):
    server = build_server(FakeRegistry(ClientConfigs(home)))
    res = asyncio.run(_call(server, "get_blended_summary", {"client": "cliente_demo"}))
    data = res.structured_content or json.loads(res.content[0].text)
    status = {r["platform"]: r["status"] for r in data["table"]}
    assert status["meta"] == "ok" and status["google_ads"] == "error"


def test_clear_error_message_through_mcp(home):
    server = build_server(Registry(ClientConfigs(home)))
    with pytest.raises(ToolError, match=r"\[GA4\] Missing GA4_PROPERTY_ID"):
        asyncio.run(_call(server, "get_ga4_performance", {"client": "cliente_demo"}))
    with pytest.raises(ToolError, match="Unsupported date_range"):
        asyncio.run(_call(server, "get_meta_performance", {"client": "cliente_demo", "date_range": "ayer"}))


def test_every_cli_subcommand_is_dispatched():
    """`vacho <cmd>` must reach the CLI for every subcommand the parser knows, not start the server."""
    import re
    from pathlib import Path
    from vacho.server import CLI_COMMANDS
    src = Path(__file__).resolve().parents[1].joinpath("vacho/cli.py").read_text()
    assert set(re.findall(r'sub\.add_parser\("([\w-]+)"', src)) == set(CLI_COMMANDS)


def test_version_flag_does_not_start_server(capsys):
    import pytest
    from vacho import __version__
    from vacho.server import main
    with pytest.raises(SystemExit) as e:
        main(["--version"])
    assert e.value.code == 0 and __version__ in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        main(["--bogus"])
    assert e.value.code == 2


def test_first_steps_through_mcp(home, monkeypatch):
    import vacho.server as srv
    from vacho import schedule
    monkeypatch.setattr(srv, "_version_info", lambda **k: {"installed": "1", "latest": "1", "channel": "estable",
                                                          "up_to_date": True})
    monkeypatch.setattr(schedule, "current_time", lambda: None)
    res = asyncio.run(_call(build_server(Registry(ClientConfigs(home))), "vacho_first_steps", {}))
    data = res.structured_content or json.loads(res.content[0].text)
    assert data["next"]["key"] in ("datos", "sync_diario") and "progress" in data
