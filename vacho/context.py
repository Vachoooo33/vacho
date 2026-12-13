"""Client context file: what Claude must know about a business before recommending anything
that happens after the click.

Ad and CRM data say what happened, not how the business answers. Without this file Claude fills the
gap with generic advice ("send a friendly first message") even when a bot or an AI agent already
answers with its own rules. The file lives next to the client's profile, on this PC only:
clients/<client>.contexto.md. It is plain Markdown the team can also edit by hand.

Business-agnostic: the sections ask who answers, with what rules and which flows exist, for any
kind of business. Never store credentials here, nor personal data of the business's customers.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from .errors import InputError

MAX_CHARS = 12000
SECTION_CHARS = 3000

# (key, title, hint). The hint is a "> " line in the file; it never counts as content.
SECTIONS = [
    ("negocio", "Qué vende y a quién",
     "Productos o servicios principales, precio aproximado y quién compra."),
    ("canales", "Cómo llega el cliente",
     "WhatsApp, formulario, llamada, tienda o web, y cuál pesa más."),
    ("atencion", "Quién responde primero",
     "Una persona, un bot o un agente de IA (nombre y herramienta), en qué horario y cuándo pasa a una persona."),
    ("reglas", "Reglas de la conversación",
     "Tono (tú o usted), qué se pregunta primero, cuántas preguntas por mensaje y qué no se dice."),
    ("flujos", "Flujos que ya existen",
     "Recontactos, asignaciones, etiquetas y mensajes automáticos; cuáles están publicados y cuáles en borrador."),
    ("resultado", "Qué cuenta como resultado",
     "Cita, venta, visita o matrícula, y dónde se registra (CRM, hoja)."),
    ("restricciones", "Restricciones",
     "Legales, de marca o de plataforma (por ejemplo, datos de salud o finanzas)."),
    ("notas", "Notas", "Lo que el equipo quiere que Claude recuerde de este cliente."),
]
KEYS = [k for k, _, _ in SECTIONS]
# Sections a recommendation about messages, flows or the team's answers depends on.
CONVERSATION_KEYS = ("atencion", "reglas", "flujos")

RULE = ("Before recommending anything about messages, conversations, flows, follow-ups or how the "
        "team answers: say in one line what this file says about the current flow (who answers, "
        "its rules, the flows that exist) and what it does not. If atencion, reglas or flujos are "
        "empty, ask the user before proposing texts. Never assume there is no bot, AI agent or "
        "automation just because the data does not show one.")

# Things that look like credentials: the file must never hold one.
SECRET = re.compile(r"(EAA[A-Za-z0-9]{20,}|vch_[A-Za-z0-9_-]{10,}|sk-[A-Za-z0-9_-]{20,}|ya29\.[A-Za-z0-9_-]+"
                    r"|AIza[0-9A-Za-z_-]{30,}|GOCSPX-[A-Za-z0-9_-]+|-----BEGIN [A-Z ]*PRIVATE KEY-----"
                    r"|\b[A-Z0-9_]*(TOKEN|SECRET|PASSWORD|API_KEY)\s*=\s*\S+)")


def context_path(configs, client: str) -> Path:
    return Path(configs.clients_dir) / f"{client}.contexto.md"


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", s).strip()


TITLE_TO_KEY = {_norm(t): k for k, t, _ in SECTIONS}


def template(client: str) -> str:
    return render(client, {})


def render(client: str, sections: dict[str, str], extra: dict[str, str] | None = None) -> str:
    out = [f"# Contexto de {client}", "",
           "> Ficha local de Vacho: Claude la lee antes de recomendar mensajes, flujos o atención.",
           "> Sin credenciales ni datos personales de clientes finales.", ""]
    for key, title, hint in SECTIONS:
        out += [f"## {title}", f"> {hint}"]
        body = (sections.get(key) or "").strip()
        out += [body, ""] if body else [""]
    for title, body in (extra or {}).items():
        out += [f"## {title}", body.strip(), ""]
    return "\n".join(out).rstrip() + "\n"


def parse(text: str) -> tuple[dict[str, str], dict[str, str]]:
    """Known sections by key and unknown '## ' sections by title. Hint lines ('> ') are dropped."""
    known: dict[str, str] = {}
    extra: dict[str, str] = {}
    current: tuple[str, str] | None = None
    lines: list[str] = []

    def close():
        if current is None:
            return
        body = "\n".join(lines).strip()
        kind, name = current
        if kind == "key":
            known[name] = (known.get(name, "") + "\n\n" + body).strip() if body else known.get(name, "")
        elif body:
            extra[name] = body

    for line in text.splitlines():
        if line.startswith("## "):
            close()
            title = line[3:].strip()
            key = TITLE_TO_KEY.get(_norm(title))
            current, lines = (("key", key) if key else ("extra", title)), []
        elif current is not None and not line.lstrip().startswith(">"):
            lines.append(line)
    close()
    return known, extra


def _check(text: str) -> None:
    if SECRET.search(text):
        raise InputError("Nothing saved: the text looks like it holds a credential (token, key or password).",
                         hint="Take it out. Credentials go only in the .env files, never in the context file. "
                              "If it was shown in a chat, revoke it and create a new one.")
    if len(text) > MAX_CHARS:
        raise InputError(f"Nothing saved: {len(text)} characters, max {MAX_CHARS}.",
                         hint="Keep it short: who answers, its rules and the flows that exist.")


def read_context(reg, client: str | None = None) -> dict:
    s = reg.settings(client)
    path = context_path(reg.configs, s.client)
    if not path.exists():
        return {"client": s.client, "path": str(path), "exists": False, "sections": {},
                "missing": KEYS, "missing_conversation": list(CONVERSATION_KEYS),
                "titles": {k: t for k, t, _ in SECTIONS}, "rule": RULE,
                "next": "No context file yet. Offer /vacho:contexto to fill it (a few questions, then save "
                        "with save_client_context), or `vacho contexto --crear` to edit it by hand."}
    known, extra = parse(path.read_text(encoding="utf-8-sig"))
    filled = {k: v for k, v in known.items() if v}
    missing = [k for k in KEYS if k not in filled]
    out = {"client": s.client, "path": str(path), "exists": True, "sections": filled,
           "missing": missing, "missing_conversation": [k for k in CONVERSATION_KEYS if k in missing],
           "titles": {k: t for k, t, _ in SECTIONS}, "rule": RULE}
    if extra:
        out["other_sections"] = extra
    return out


def save_context(reg, client: str | None = None, sections: dict[str, str] | None = None,
                 replace: bool = False) -> dict:
    """Write the sections the user approved. By default only the sections given change and the
    rest stay; replace=True rewrites the file with exactly these sections. An empty string clears
    a section. The previous file is kept as clients/<client>.contexto.md.bak."""
    s = reg.settings(client)
    sections = sections or {}
    if not sections:
        raise InputError("No sections to save.", hint=f"Keys: {', '.join(KEYS)}.")
    bad = [k for k in sections if k not in KEYS]
    if bad:
        raise InputError(f"Nothing saved: unknown section(s) {', '.join(bad)}.", hint=f"Keys: {', '.join(KEYS)}.")
    long = [k for k, v in sections.items() if len(v or "") > SECTION_CHARS]
    if long:
        raise InputError(f"Nothing saved: {', '.join(long)} over {SECTION_CHARS} characters.",
                         hint="Summarise it: rules and facts, not whole prompts or conversations.")
    path = context_path(reg.configs, s.client)
    old = path.read_text(encoding="utf-8-sig") if path.exists() else ""
    known, extra = parse(old) if old and not replace else ({}, {})
    changed = [k for k in KEYS if k in sections and (sections[k] or "").strip() != (known.get(k) or "").strip()]
    known.update({k: (v or "").strip() for k, v in sections.items()})
    text = render(s.client, known, extra)
    _check(text)
    if old == text:
        return {"client": s.client, "path": str(path), "changed": [], "note": "Nothing changed."}
    path.parent.mkdir(parents=True, exist_ok=True)
    if old:
        path.with_name(path.name + ".bak").write_text(old, encoding="utf-8")
    path.write_text(text, encoding="utf-8")
    now = read_context(reg, s.client)
    return {"client": s.client, "path": str(path), "changed": changed, "backup": bool(old),
            "missing": now["missing"], "missing_conversation": now["missing_conversation"]}


def create_template(reg, client: str | None = None) -> dict:
    """Write the empty template if the file does not exist yet (for editing it by hand)."""
    s = reg.settings(client)
    path = context_path(reg.configs, s.client)
    if path.exists():
        return {"client": s.client, "path": str(path), "created": False, "note": "The file already exists."}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(template(s.client), encoding="utf-8")
    return {"client": s.client, "path": str(path), "created": True}
