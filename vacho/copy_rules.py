"""What this client's ad texts must always say, never say, and usually say (0.61).

- Rules, saved per client in `copy_rules/<client>.json` after the user approves them, and checked by themselves before
  anything is created: «si dice 40 % tiene que decir marcas seleccionadas», «nunca digas garantizado».
- One title per ad: for teams that recognise the ad by its title (a call center, a CRM). Exactly one title, and not
  repeated in the month or in the account's recent ads, not even for another audience.
- Usual lines: the parts last month's texts had almost always (place, check list, until when, call to action,
  conditions). A new text without one gets a warning, never a block.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

from .errors import InputError, VachoError
from .launch import _norm_text, _plain

MAX_RULES, RECENT_DAYS = 40, 45
USUAL_SHARE, USUAL_MIN = 0.6, 3  # a part is usual from 60% of at least 3 texts
PARTS = {
    "el lugar": re.compile(r"📍|🗺|\b(av|jr|calle|sede|local|distrito|ubicad[oa]s?|direcci[oó]n|visítanos en|address)\b", re.I),
    "la lista de puntos": re.compile(r"(?m)^\s*(✅|✔|☑|🔹|🔸|▪|•|👉|[-–]\s)"),
    "hasta cuándo vale": re.compile(r"\b(v[aá]lid[oa]s?|vigencia|vigente|hasta el|hasta agotar|solo (por|hasta)|valid until)\b",
                                    re.I),
    "el llamado a la acción": re.compile(r"\b(escr[ií]benos|cont[aá]ctanos|ag[eé]nd\w*|reserv\w*|cotiz\w*|whats\s?app|llámanos|"
                                         r"compra|pide|solicita|haz clic|message us|book|shop)\b", re.I),
    "las condiciones": re.compile(r"t[eé]rminos|condiciones|t\s?&\s?c|tyc\b|aplican|restricciones|sujeto a|terms", re.I),
}


def rules_path(root: Path, client: str) -> Path:
    return Path(root) / "copy_rules" / f"{client}.json"


def load(root: Path, client: str) -> dict:
    p = rules_path(root, client)
    if not p.exists():
        return {"rules": [], "one_title": False}
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
        return {"rules": list(d.get("rules") or []), "one_title": bool(d.get("one_title"))}
    except (ValueError, AttributeError) as exc:
        raise InputError(f"{p} is damaged: fix it or delete it and save the rules again.") from exc


def save(root: Path, client: str, rules: list[dict] | None, one_title: bool | None) -> dict:
    """rules replaces the whole list (None keeps it); one_title likewise."""
    cur = load(root, client)
    if rules is not None:
        if len(rules) > MAX_RULES:
            raise InputError(f"Up to {MAX_RULES} rules per client.")
        clean = []
        for r in rules:
            r = {k: str(r[k]).strip()[:200] for k in ("when", "needs", "never") if r.get(k) and str(r[k]).strip()}
            if set(r) not in ({"when", "needs"}, {"never"}):
                raise InputError("Each rule is {when, needs} («if it says X it must say Y») or {never} («never say Z»).")
            clean.append(r)
        cur["rules"] = clean
    if one_title is not None:
        cur["one_title"] = bool(one_title)
    p = rules_path(root, client)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({**cur, "approved_at": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False,
                            indent=2), encoding="utf-8")
    return {**cur, "saved_to": str(p)}


def _flat(s: str) -> str:
    return re.sub(r"\s+%", "%", _plain(s))


def _says(text: str, words: str) -> bool:
    """`words` may hold alternatives split by «|». Whole words only: «cura» is not in «segura», 40% not in 140%."""
    return any(re.search(rf"(?<!\w){re.escape(_flat(w))}(?!\w)", _flat(text)) for w in words.split("|") if w.strip())


def check_ad(conf: dict, texts: list[str], titles: list[str]) -> list[str]:
    """Problems that stop the ad. Each text goes out with each title, so they are read together."""
    out = []
    for r in conf.get("rules") or []:
        if r.get("never"):
            where = [f"texto {n}" for n, t in enumerate(texts, 1) if _says(t, r["never"])] + \
                [f"título {n}" for n, t in enumerate(titles, 1) if _says(t, r["never"])]
            if where:
                out.append(f"dice «{r['never']}» ({', '.join(where)}) y la regla del cliente lo prohíbe")
            continue
        in_title = any(_says(t, r["when"]) for t in titles)
        titles_say_it = bool(titles) and all(_says(t, r["needs"]) for t in titles)
        bad = [n for n, t in enumerate(texts, 1) if (in_title or _says(t, r["when"])) and not _says(t, r["needs"])
               and not titles_say_it]
        if bad:
            out.append(f"dice «{r['when']}» sin decir «{r['needs']}» (texto{'s' * (len(bad) > 1)} "
                       f"{', '.join(map(str, bad))}): es regla del cliente")
    if conf.get("one_title") and len(titles) != 1:
        out.append("este cliente usa un solo título por anuncio y " + (f"aquí hay {len(titles)}" if titles else
                                                                       "falta el título"))
    return out


def title_key(t: str) -> str:
    return _norm_text(t)


def recent_titles(meta, account: str, today: date | None = None) -> dict[str, str]:
    """{title key: ad name} of the ads created in the last weeks."""
    since = (today or date.today()) - timedelta(days=RECENT_DAYS)
    out: dict[str, str] = {}
    for a in meta.read.get_all(f"{account}/ads", {
            "fields": "name,created_time,creative{title,object_story_spec,asset_feed_spec}", "limit": 100}):
        if str(a.get("created_time") or "9")[:10] < since.isoformat():
            continue
        for t in creative_copy(a.get("creative") or {})[1]:
            out.setdefault(title_key(t), a.get("name") or "")
    return out


def check_titles(conf: dict, rows: list[dict], recent: dict[str, str] | None = None) -> dict[int, list[str]]:
    """{row number: problems} when the client wants titles that identify the ad. rows: {row, asset, titles}."""
    if not conf.get("one_title"):
        return {}
    seen = Counter(title_key(t) for r in rows for t in r["titles"])
    out: dict[int, list[str]] = {}
    for r in rows:
        for t in r["titles"]:
            k, why = title_key(t), None
            if seen[k] > 1:
                why = f"el título «{t}» está en {seen[k]} anuncios del mes"
            elif (recent or {}).get(k) not in (None, r.get("asset")):
                why = f"el título «{t}» ya lo tiene el anuncio «{recent[k]}»"
            if why:
                out.setdefault(r["row"], []).append(why + ": cada anuncio necesita el suyo (si es la misma pieza para otro "
                                                          "público, agrégale una marca, p. ej. «L»)")
    return out


def creative_copy(cr: dict) -> tuple[list[str], list[str]]:
    """→ (texts, titles) of a creative as Meta returns it."""
    feed, story = cr.get("asset_feed_spec") or {}, cr.get("object_story_spec") or {}
    data = story.get("video_data") or story.get("link_data") or {}
    texts = [b.get("text") for b in feed.get("bodies") or []] or [data.get("message")]
    titles = [b.get("text") for b in feed.get("titles") or []] or [data.get("title") or data.get("name") or
                                                                   cr.get("title")]
    return [t for t in texts if t], [t for t in titles if t]


def style(ads: list[dict]) -> dict:
    """What last month's texts had almost always, and the one that has it all as a model."""
    texts = list(dict.fromkeys(t for a in ads for t in creative_copy(a.get("creative") or {})[0]))
    titles = list(dict.fromkeys(t for a in ads for t in creative_copy(a.get("creative") or {})[1]))
    found = {part: [t for t in texts if rx.search(t)] for part, rx in PARTS.items()}
    usual = [p for p, ts in found.items() if len(texts) >= USUAL_MIN and len(ts) / len(texts) >= USUAL_SHARE]
    model = max(texts, key=lambda t: (sum(bool(PARTS[p].search(t)) for p in usual), len(t)), default=None)
    return {"texts": len(texts), "usual": usual, "seen_in": {p: len(ts) for p, ts in found.items() if ts},
            "model_text": model, "titles": titles[:20], "whatsapp": welcomes(ads)}


def welcomes(ads: list[dict]) -> list[dict]:
    """The WhatsApp greeting and ready-typed message the ads opened with, without repeats."""
    out = []
    for a in ads:
        story = (a.get("creative") or {}).get("object_story_spec") or {}
        raw = (story.get("video_data") or story.get("link_data") or {}).get("page_welcome_message")
        try:
            d = json.loads(raw) if isinstance(raw, str) else raw
            msg = ((d or {}).get("text_format") or {}).get("message") or {}
            one = {"greeting": msg.get("text"), "prefill": (msg.get("autofill_message") or {}).get("content")}
        except (ValueError, AttributeError):
            one = {"greeting": raw if isinstance(raw, str) else None, "prefill": None}  # old format: plain text
        if any(one.values()) and one not in out:
            out.append(one)
    return out[:5]


def read_style(meta, adset_id: str) -> dict:
    return style(meta.read.get_all(f"{adset_id}/ads", {
        "fields": "name,creative{title,object_story_spec,asset_feed_spec}", "limit": 100}))


def missing_parts(st: dict | None, texts: list[str]) -> list[str]:
    """Warnings for the new texts against last month's usual parts."""
    out = []
    for p in (st or {}).get("usual") or []:
        bad = [n for n, t in enumerate(texts, 1) if not PARTS[p].search(t)]
        if bad:
            out.append(f"falta {p} en {'los textos' if len(bad) > 1 else 'el texto'} {', '.join(map(str, bad))} (lo tenían "
                       f"{st['seen_in'][p]} de {st['texts']} del mes pasado)")
    return out


def tool(reg, client: str | None, rules: list[dict] | None = None, one_title: bool | None = None,
         adset_id: str | None = None, meta=None) -> dict:
    """Read the client's rules (and last month's style, given its ad set), or save new ones."""
    s = reg.settings(client)
    root = reg.configs.root
    if rules is not None or one_title is not None:
        return {"client": s.client, **save(root, s.client, rules, one_title)}
    out = {"client": s.client, **load(root, s.client)}
    if adset_id:
        from .launch import LaunchClient, _own_adset
        s.require_meta()
        meta = meta or LaunchClient(s.meta_access_token, s.meta_app_secret, s.meta_api_version, s.meta_account)
        try:
            out["style"] = {"from": _own_adset(meta, s, adset_id)["name"], **read_style(meta, adset_id)}
        except VachoError as exc:
            out["style_error"] = str(exc)[:200]
    return out
