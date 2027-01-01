"""Can this client's launch really create ads? Checked before touching a single piece (0.61).

A month of 58 pieces can be uploaded and only then fail because the write user has no access to the Page, or because
the Meta app is not published. Each of those is one question to Meta, so they go first: switches and ids in the .env,
ad account, Page, Instagram and a test ad Meta checks without creating it (execution_options=validate_only). Whatever
fails comes with the exact place to fix it.
"""
from __future__ import annotations

from .errors import AuthError, RateLimitError, VachoError
from .launch import DEV_MODE_RX, PAGE_ACCESS_RX, LaunchClient, all_off

USERS = "https://business.facebook.com/settings/system-users"
PAGES = "https://business.facebook.com/settings/pages"
APPS = "https://developers.facebook.com/apps/"
ACCOUNT_STATE = {2: "está deshabilitada", 3: "tiene un pago pendiente", 7: "está en revisión de Meta",
                 8: "tiene un pago pendiente", 9: "está en periodo de gracia por un pago", 100: "se está cerrando",
                 101: "está cerrada"}
ACCOUNT_WARN = {3, 7, 8, 9}


def page_steps(page_id: str, shared: bool) -> list[str]:
    """What to click when the write user cannot use the Page. shared: the ad account already sees it, so it is in
    this portfolio (or shared with it) and only the user's access is missing."""
    give = ["Entra a System users (link) y elige el usuario con el que Vacho hace cambios.",
            f"Assign assets → Pages → la página {page_id} → activa «Ads» (crear anuncios) → Save changes."]
    if shared:
        return give
    return ["La página no aparece en el portafolio de tu usuario: suele estar en otro portafolio.",
            "En el portafolio dueño de la página: Settings → Pages → la página → Assign partners → Business portfolio ID, "
            "pega el número de tu portafolio y activa «Ads». Compartirla no le quita nada a su dueño; no hace falta "
            "moverla.", *give]


APP_STEPS = ["Abre la app de Vacho (link).",
             "App settings → Basic: carga Privacy policy URL y una categoría → Save changes.",
             "Publish (o el interruptor de arriba): pásala de Development a Live.",
             "Vuelve a correr la revisión: lo que se creó con la app en desarrollo, Vacho lo rehace solo."]


def explain(exc: Exception, page_id: str | None) -> dict | None:
    """A Meta refusal that no other piece would escape → what it means and how to fix it. None if it is another one."""
    said = str(exc)
    if DEV_MODE_RX.search(said):
        return {"check": "app publicada", "status": "error", "link": APPS, "steps": APP_STEPS,
                "msg": "la app de Meta está en modo desarrollo (1885183): deja preparar creativos, pero no anuncios"}
    if PAGE_ACCESS_RX.search(said):
        return {"check": "página", "status": "error", "link": USERS, "steps": page_steps(page_id or "", False),
                "msg": f"el usuario con el que Vacho crea no puede anunciar con la página {page_id} (1487202)"}
    return None


def _pages(meta) -> list[dict] | None:
    """Pages the write user was given, with what it may do in each. None if Meta shows neither list."""
    for path in ("me/assigned_pages", "me/accounts"):
        try:
            rows = meta.read.get_all(path, {"fields": "id,name,tasks", "limit": 100})
        except RateLimitError:
            raise
        except VachoError:
            continue
        if rows:
            return rows
    return None


def _may_advertise(page: dict) -> bool:
    tasks = [str(t).upper() for t in page.get("tasks") or []]
    return not tasks or any("ADVERTISE" in t or "MANAGE" in t or "FULL_CONTROL" in t for t in tasks)


def _test_adset(meta, s) -> dict | None:
    """An ad set of the account whose ads carry this client's button, to check a whole ad against."""
    rows = meta.read.get_all(f"{s.meta_account}/adsets", {"fields": "id,name,destination_type,created_time", "limit": 50})
    rows.sort(key=lambda a: a.get("created_time", ""), reverse=True)
    if s.meta_launch_cta == "WHATSAPP_MESSAGE":
        return next((a for a in rows if "WHATSAPP" in str(a.get("destination_type") or "").upper()), None)
    return rows[0] if rows else None


def test_creative(s) -> dict:
    """The simplest ad of this client: Page, Instagram and button, no piece."""
    link = "https://api.whatsapp.com/send" if s.meta_launch_cta == "WHATSAPP_MESSAGE" else \
        s.meta_launch_link or "https://www.facebook.com/" + str(s.meta_page_id)
    value = {"link": link, **({"app_destination": "WHATSAPP"} if s.meta_launch_cta == "WHATSAPP_MESSAGE" else {})}
    story = {"page_id": s.meta_page_id, "link_data": {"message": "Prueba de permisos de Vacho: no se crea nada.",
                                                      "link": link, "call_to_action": {"type": s.meta_launch_cta,
                                                                                       "value": value}}}
    if s.meta_ig_user_id:
        story["instagram_user_id"] = s.meta_ig_user_id
    return {"name": "Vacho: prueba", "object_story_spec": story, "degrees_of_freedom_spec": all_off(None)}


def check(reg, client: str | None = None, meta=None) -> dict:
    s = reg.settings(client)
    rows: list[dict] = []

    def add(name, status, msg, link=None, steps=None):
        rows.append({"check": name, "status": status, "msg": msg, **({"link": link} if link else {}),
                     **({"steps": steps} if steps else {})})

    def done() -> dict:
        bad, doubts = [r for r in rows if r["status"] == "error"], [r for r in rows if r["status"] == "warn"]
        return {"client": s.client, "ready": not bad, "checks": rows,
                "in_words": ("Falta arreglar: " + "; ".join(r["msg"] for r in bad) + ".") if bad else
                "Todo listo para crear anuncios." + (f" Queda {len(doubts)} aviso{'s' * (len(doubts) > 1)}." if doubts
                                                     else "")}
    env = f"clients/{s.client}.env"
    missing = [line for ok, line in (
        (s.enable_writes, "VACHO_ENABLE_WRITES=true en el .env principal"),
        (s.meta_write_access_token, f"META_WRITE_ACCESS_TOKEN en {env} (la clave del usuario de cambios; nunca la "
                                    "pegues en el chat)"),
        (s.meta_launch, f"META_LAUNCH_ENABLED=true en {env}"), (s.meta_page_id, f"META_PAGE_ID en {env}"),
        (s.meta_ad_account_id, f"META_AD_ACCOUNT_ID en {env}")) if not ok]
    if missing:
        add("interruptores", "error", "falta " + "; ".join(missing), steps=[
            *(["La clave de cambios se pega en `vacho conectar` → «Cambios desde Vacho»."]
              if not s.meta_write_access_token else []),
            f"Lo demás son líneas del archivo {env}, en tu carpeta de Vacho: ábrelo con el Bloc de notas, agrégalas y "
            "guarda. Un número de página o de Instagram mal puesto no rompe nada: esta revisión lo dice."])
    else:
        add("interruptores", "ok", "cambios y lanzamiento prendidos, con página y cuenta")
    if meta is None and not (s.meta_write_access_token and s.meta_ad_account_id):
        return done()
    meta = meta or LaunchClient(s.meta_write_access_token, s.meta_app_secret, s.meta_api_version, s.meta_account)

    try:
        acc = meta.get(s.meta_account, {"fields": "name,account_status"}) or {}
        state = acc.get("account_status")
        if state in ACCOUNT_STATE:
            add("cuenta", "warn" if state in ACCOUNT_WARN else "error", f"la cuenta publicitaria {ACCOUNT_STATE[state]}",
                "https://business.facebook.com/billing_hub/accounts/details/?asset_id=" +
                s.meta_account.removeprefix("act_"))
        else:
            add("cuenta", "ok", f"«{acc.get('name') or s.meta_account}» activa")
    except RateLimitError:
        raise
    except AuthError as exc:
        add("cuenta", "error", f"el usuario de cambios no puede entrar a la cuenta publicitaria ({str(exc)[:140]})", USERS,
            ["Elige el usuario → Assign assets → Ad accounts → la cuenta → Manage campaigns → Save changes."])
        return done()
    except VachoError as exc:
        add("cuenta", "warn", f"no pude leer la cuenta ({str(exc)[:140]})")
    pages = _pages(meta)
    if not s.meta_page_id:
        able = [p for p in pages or [] if _may_advertise(p)]
        if able:
            rows[0].setdefault("steps", []).append("Páginas que ese usuario puede usar: " + "; ".join(
                f"«{p.get('name')}» → META_PAGE_ID={p.get('id')}" for p in able[:10]))
        return done()
    mine = next((p for p in pages or [] if str(p.get("id")) == str(s.meta_page_id)), None)
    try:
        shared = any(str(p.get("id")) == str(s.meta_page_id) for p in
                     meta.read.get_all(f"{s.meta_account}/promote_pages", {"fields": "id", "limit": 100}))
    except RateLimitError:
        raise
    except VachoError:
        shared = False
    if mine and _may_advertise(mine):
        add("página", "ok", f"«{mine.get('name') or s.meta_page_id}» asignada, con permiso para anunciar")
    elif mine:
        add("página", "error", f"«{mine.get('name')}» está asignada, pero sin permiso para anunciar", USERS,
            page_steps(s.meta_page_id, True))
    elif pages is not None:
        add("página", "error", f"la página {s.meta_page_id} no está asignada al usuario de cambios", USERS,
            page_steps(s.meta_page_id, shared))
    else:
        add("página", "warn", "Meta no me muestra las páginas asignadas: lo confirma el anuncio de prueba", USERS)

    try:
        igs = {str(r.get("id")): r.get("username") for r in meta.read.get_all(f"{s.meta_account}/instagram_accounts",
                                                                              {"fields": "id,username", "limit": 50})}
        if s.meta_ig_user_id in igs:
            add("instagram", "ok", "conectado a la cuenta publicitaria")
        elif not s.meta_ig_user_id:
            add("instagram", "warn", f"no hay META_IG_USER_ID en {env}: en Instagram los anuncios saldrían con el nombre "
                                     "de la página", steps=[f"@{u} → META_IG_USER_ID={i}" for i, u in igs.items()][:10])
        else:
            add("instagram", "warn", f"el Instagram {s.meta_ig_user_id} no aparece entre los de la cuenta publicitaria: lo "
                                     "confirma el anuncio de prueba", "https://business.facebook.com/settings/",
                ["Accounts → Instagram accounts → el Instagram → conéctalo a la cuenta publicitaria."])
    except RateLimitError:
        raise
    except VachoError as exc:
        add("instagram", "warn", f"no pude leer los Instagram de la cuenta ({str(exc)[:120]})")

    creative = test_creative(s)
    try:
        meta.create_creative(creative, validate=True)
        home = _test_adset(meta, s)
        if home:
            meta.validate_ad(home["id"], creative)
            for r in rows:  # Meta took a whole ad with this Page: its lists may not show how the access was given
                if r["check"] in ("página", "instagram") and r["status"] != "ok" and (r["check"] == "página" or
                                                                                      s.meta_ig_user_id):
                    r.update(status="ok", msg="no sale en la lista de Meta, pero Meta aceptó un anuncio de prueba con ella"
                             if r["check"] == "página" else "Meta aceptó un anuncio de prueba con él")
                    r.pop("steps", None), r.pop("link", None)
            add("app publicada", "ok", "Meta aceptó un anuncio de prueba completo (solo lo revisó, no creó nada)")
        else:
            for r in rows:
                if r["check"] == "página" and r["status"] == "error":
                    r.update(status="warn", msg=r["msg"] + "; lo confirma el primer anuncio (si no puede, paro ahí)")
            add("app publicada", "warn", "Meta aceptó el creativo de prueba, pero no hay un conjunto parecido en la cuenta "
                                         "para probar el anuncio completo: si la app estuviera en desarrollo, saldría al "
                                         "crear el primero", APPS)
    except RateLimitError:
        raise
    except VachoError as exc:
        known = explain(exc, s.meta_page_id)
        if known:
            rows[:] = [r for r in rows if r["check"] != known["check"]] + [known]
        else:
            add("anuncio de prueba", "warn", f"Meta no aceptó el anuncio de prueba por otra razón ({str(exc)[:200]}). Con "
                                             "las piezas reales lo confirma el ensayo")
    return done()
