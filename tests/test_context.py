"""Client context file: Claude reads who answers and with what rules before recommending messages."""

import asyncio
import json

import pytest

from vacho import context
from vacho.config import ClientConfigs
from vacho.errors import InputError
from vacho.server import build_server
from vacho.welcome import first_steps

from .test_store import FakeRegistry, home  # noqa: F401


@pytest.fixture
def reg(home):  # noqa: F811
    return FakeRegistry(home)


def test_missing_file_asks_for_the_conversation_sections_first(reg):
    out = context.read_context(reg, "cliente_demo")
    assert not out["exists"] and out["missing"] == context.KEYS
    assert out["missing_conversation"] == ["atencion", "reglas", "flujos"]
    assert "Never assume there is no bot" in out["rule"] and "/vacho:contexto" in out["next"]


def test_save_merges_sections_and_keeps_a_backup(reg, home):  # noqa: F811
    context.save_context(reg, "cliente_demo", {"atencion": "Agente de IA «Ana» en el CRM; pasa a una asesora al agendar."})
    out = context.save_context(reg, "cliente_demo", {"reglas": "Trata de usted. Una pregunta por mensaje."})
    assert out["changed"] == ["reglas"] and out["backup"]
    assert out["missing_conversation"] == ["flujos"]
    path = home / "clients/cliente_demo.contexto.md"
    assert (home / "clients/cliente_demo.contexto.md.bak").exists()
    text = path.read_text(encoding="utf-8")
    assert "## Quién responde primero" in text and "Agente de IA «Ana»" in text
    read = context.read_context(reg, "cliente_demo")
    assert read["sections"] == {"atencion": "Agente de IA «Ana» en el CRM; pasa a una asesora al agendar.",
                                "reglas": "Trata de usted. Una pregunta por mensaje."}  # hints never count


def test_hand_edits_and_extra_sections_survive(reg, home):  # noqa: F811
    path = home / "clients/cliente_demo.contexto.md"
    context.create_template(reg, "cliente_demo")
    text = path.read_text(encoding="utf-8").replace(
        "## Flujos que ya existen\n> ", "## Flujos que ya existen\nRecontacto a las 3 h, en borrador.\n> ")
    path.write_text(text + "\n## Precios\nConsulta S/ 100.\n", encoding="utf-8")
    assert context.create_template(reg, "cliente_demo")["created"] is False
    context.save_context(reg, "cliente_demo", {"notas": "Revisar cada mes."})
    read = context.read_context(reg, "cliente_demo")
    assert read["sections"]["flujos"] == "Recontacto a las 3 h, en borrador."
    assert read["other_sections"] == {"Precios": "Consulta S/ 100."}
    replaced = context.save_context(reg, "cliente_demo", {"negocio": "Tienda online."}, replace=True)
    assert set(context.read_context(reg, "cliente_demo")["sections"]) == {"negocio"}
    assert replaced["backup"]


def test_refuses_credentials_unknown_keys_and_changes_nothing(reg, home):  # noqa: F811
    with pytest.raises(InputError, match="credential"):
        context.save_context(reg, "cliente_demo", {"notas": "RESPONDIO_API_TOKEN=abc123"})
    with pytest.raises(InputError, match="credential"):
        context.save_context(reg, "cliente_demo", {"notas": "token EAAB" + "x" * 30})
    with pytest.raises(InputError, match="unknown"):
        context.save_context(reg, "cliente_demo", {"sede": "Lima"})
    with pytest.raises(InputError):
        context.save_context(reg, "cliente_demo", {})
    assert not (home / "clients/cliente_demo.contexto.md").exists()
    assert context.save_context(reg, "cliente_demo", {"negocio": "x"})["changed"] == ["negocio"]
    assert context.save_context(reg, "cliente_demo", {"negocio": "x"})["changed"] == []


def test_context_file_is_not_a_client_profile(home):  # noqa: F811
    (home / "clients/cliente_demo.contexto.md").write_text("# Contexto\n", encoding="utf-8")
    assert ClientConfigs(home).list_clients() == ["cliente_demo"]


def test_first_steps_offers_the_context_file_as_optional(home):  # noqa: F811
    s = {x["key"]: x for x in first_steps(ClientConfigs(home), [], None)["steps"]}
    assert s["contexto"]["optional"] and not s["contexto"]["done"]
    assert s["contexto"]["detail"] == {"sin_ficha": ["cliente_demo"]}
    (home / "clients/cliente_demo.contexto.md").write_text("# Contexto\n", encoding="utf-8")
    assert {x["key"]: x for x in first_steps(ClientConfigs(home), [], None)["steps"]}["contexto"]["done"]


def test_tools_through_mcp(home):  # noqa: F811
    from fastmcp import Client

    async def run():
        async with Client(build_server(FakeRegistry(home))) as c:
            names = {t.name for t in await c.list_tools()}
            saved = await c.call_tool("save_client_context",
                                      {"client": "cliente_demo", "sections": {"atencion": "Bot en WhatsApp."}})
            got = await c.call_tool("get_client_context", {"client": "cliente_demo"})
            return names, saved, got
    names, saved, got = asyncio.run(run())
    assert {"get_client_context", "save_client_context"} <= names
    data = got.structured_content or json.loads(got.content[0].text)
    assert data["sections"]["atencion"] == "Bot en WhatsApp."
