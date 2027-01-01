"""Terminal commands for the local store (handy for long backfills and scheduled syncs).

    vacho sync   [--client NAME] [--range last_90d|YYYY-MM-DD..YYYY-MM-DD | --from A [--to B]] [--platform meta ...]
    vacho status [--client NAME]
    vacho export [--client NAME] [--table campaign|adset|ad|account|ga4|raw] [--range ...]
                 [--format csv|parquet]
    vacho publish [--client NAME] [--days N] [--detail ad|adset|campaign|none] [--dry-run]
    vacho publish --client NAME --off | --on        keep a client on this PC, off the portal (or undo it)
    vacho schedule install [--at 07:00] | remove | show
    vacho backup [--to DIR] [--keep 8]             plans, changelog, reports (Sundays 23:00 via schedule)
    vacho freeroam [google-ads|meta] [--client NAME] [--execute]     ***** EXPERIMENTAL *****
    vacho health [--client NAME]                   alerts from the local store (also after every sync)
    vacho competencia [--client NAME]              competitors: links to their ads and what the team saw there
    vacho saldo [--client NAME]                    money left in the Meta / Google Ads accounts (live, read-only)
    vacho parte [--client NAME] [--enviar] [--forzar]
                                                   daily email: what to look at today (PARTE=correo sends it
                                                   after the scheduled sync)
    vacho atencion [--client NAME] --from YYYY-MM-DD [--to YYYY-MM-DD]
                                                   Respond.io response times per agent (read-only report)
    vacho lanzar [--client NAME] [--mes YYYY-MM] [--linea N] [--execute --reason TEXT]
                                                   Meta: launch the month from the tracker (always paused)
    vacho lanzar --estructura [--client NAME] [--linea N] [--pais PE] [--execute --reason TEXT]
                                                   Meta: campaign + ad set from the month's approved proposal
    vacho lanzar --ejemplo [--client NAME]          local tracker (CSV) to fill in; on a lab profile, a ready test
    vacho objetivos [--client NAME] [--meta TEXT] [--objetivo leads]
                                                   Meta objectives guide (with the objectives lab's answers)
    vacho objetivos --google [--meta TEXT]         Google Ads guide: campaign type x bidding strategy
    vacho objetivos --plan [--client NAME] [--meta TEXT] [--mes YYYY-MM]
                                                   the month's plan + goal: what to run on each platform
    vacho lab [--client NAME] [--objetivo leads] [--crear] [--archivar] [--matriz] [--execute --reason TEXT]
                                                   objectives lab on a TEST ad account (always paused)
    vacho lab --en-vivo [--combo ID] [--estado] [--execute --reason TEXT]
                                                   live test: a few real ads for 24 h under a Meta spending limit
    vacho lab --client LAB_GOOGLE [--tipo search] [--preparar] [--crear] [--archivar] [--matriz] [--execute ...]
                                                   Google lab: campaign type x bidding on a Google TEST account
    vacho update [--canal|--channel estable|beta] [--version X.Y.Z] [--dry-run]
                                                   plugin + terminal command + daily task, in one go
    vacho conectar [--client <name>] [--lang es|en] [--no-browser]   (keys go in a local page, not the chat)
    vacho google-auth [--oauth-file secrets/google-oauth-client.json] [--mcc 123-456-7890]
    vacho google-auth --client NAME --cuenta 123-456-7890      the client's own Google login, for it alone

Without --client, sync runs for every configured client.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

from .errors import VachoError
from .registry import Registry
from . import tools



def _not_lab(reg, clients: list[str]) -> list[str]:
    """Lab profiles (META_LAB_ENABLED or GOOGLE_ADS_LAB_ENABLED=true) are test ad accounts: the daily sync, publish and
    health skip them unless named with --client."""
    out = []
    for c in clients:
        try:
            if reg.settings(c).is_lab:
                continue
        except Exception:  # noqa: BLE001 - a broken profile is reported by the sync itself
            pass
        out.append(c)
    return out

def _print(obj) -> None:
    print(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


def _log(path: Path, out: dict) -> None:
    """One compact line per client and run; only statuses and counts, never credentials."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = {"at": datetime.now().isoformat(timespec="seconds"), "client": out.get("client"),
            "error": out.get("error"), "publish": out.get("publish"), "health": out.get("health"),
            "platforms": {k: {"status": v.get("status"), "rows": v.get("rows"),
                              "error": v.get("error")} for k, v in out["platforms"].items()}}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")


def _attention_weekly(reg: Registry, client: str | None) -> dict | None:
    """After a sync: the weekly attention board, only for a client with Respond.io and a valid
    SENSITIVE_DATA_AUTH. Never fails the sync; nothing to say when the weeks are already computed."""
    try:
        s = reg.settings(client)
        if not (s.respondio_api_token and s.sensitive_data_auth):
            return None
        from .attention import run_weekly
        out = run_weekly(reg, client)
    except VachoError as exc:
        return {"status": "error", "error": str(exc)}
    return {"status": "ok", "weeks": out["computed"]} if out["computed"] else None


def _health(reg: Registry, client: str | None) -> dict:
    """Short summary for the sync output and log; the full alerts go to reports/health/."""
    from .health import check
    try:
        h = check(reg, client)
    except Exception as exc:  # noqa: BLE001  health is advisory: never fail a sync for it
        return {"status": "error", "error": str(exc)[:200]}
    return {"alerts": len(h["alerts"]), "high": sum(1 for a in h["alerts"] if a["severity"] == "alta"),
            "messages": [a["message"] for a in h["alerts"]][:5], "report": h.get("saved_to")}


def _daily_clients(reg) -> list[str | None]:
    return _not_lab(reg, reg.configs.list_clients()) or [None]


def _parte_after_sync(reg, log: str | None) -> None:
    """Scheduled run (the daily task passes --freeroam): send the parte once a day if PARTE=correo.
    Never fails the sync; the outcome goes to the terminal and the log."""
    from .parte import mail_config, run as parte
    if mail_config(reg.configs.base)["mode"] != "correo":
        return
    try:
        out = parte(reg, _daily_clients(reg), send=True, scheduled=True)
        out.pop("text", None)
    except VachoError as exc:
        out = {"parte": "error", "error": str(exc)}
    _print(out)
    if log:
        Path(log).parent.mkdir(parents=True, exist_ok=True)
        with Path(log).open("a", encoding="utf-8") as f:
            f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), **out},
                               ensure_ascii=False, default=str) + "\n")


def _agenda(reg: Registry, client: str | None, log: str | None, waits: tuple = ()) -> bool:
    """0.61: changes the user left saved (stepped budgets, timed pauses). One client's problem never stops the rest."""
    from .agenda import run_due, waiting
    ok = True
    for c in [client] if client else waiting(reg.configs.root):  # never raises: what follows in the daily run needs it
        try:
            out = run_due(reg, c, waits=waits)
        except Exception as exc:  # noqa: BLE001 - whatever it is, the other clients and the rest of the run go on
            out = {"client": c, "changed": [], "errors": [{"error": str(exc)[:200]}]}
        if not (out["changed"] or out.get("errors")):
            continue
        ok = ok and not out.get("errors")
        _print({"agenda": out})
        if log:
            Path(log).parent.mkdir(parents=True, exist_ok=True)
            with Path(log).open("a", encoding="utf-8") as f:
                f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "agenda": out},
                                   ensure_ascii=False) + "\n")
    return ok


def _freeroam_line(x: dict) -> str:
    """One plain line per Free Roam change, for the terminal."""
    t, name = x.get("type"), x.get("campaign") or x.get("keyword") or x.get("text") or ""
    words = {"budget": lambda: f"{name}: presupuesto diario {x.get('before')} → {x.get('after')}",
             "pause_campaign": lambda: f"{name}: pausar campaña", "negative": lambda: f"negativa exacta: {name}",
             "negative_word": lambda: f"negativa de frase: {name}", "add_keyword": lambda: f"keyword nueva: {name}",
             "pause_keyword": lambda: f"pausar keyword: {name}", "enable_campaign": lambda: f"{name}: reactivar campaña"}
    line = words.get(t, lambda: f"{t}: {name}")()
    return line + ("" if x.get("ok") else f" (Google lo rechazó: {str(x.get('google_says') or '')[:80]})")


def _freeroam(reg: Registry, clients: list[str] | None, execute: bool, log: str | None,
              once_per_day: bool = False, platforms: list[str] | None = None) -> bool:
    from zoneinfo import ZoneInfo

    from .freeroam import enabled_clients, executed_dates, run as roam
    ok = True
    for c in clients or enabled_clients(reg):
        if once_per_day:  # the scheduled task also fires at logon: one real run per client per day is enough
            today = datetime.now(ZoneInfo(reg.settings(c).timezone)).date()
            if today in executed_dates(reg.configs.root, c):
                _print({"client": c, "free_roam": "ya corrió hoy"})
                continue
        try:
            r = roam(reg, c, execute, platforms=platforms)
            out = {"client": c, "free_roam": r["mode"], "what": r.get("title"), "report": r.get("saved_to"),
                   "detail": [_freeroam_line(x) for x in r["actions"] if x.get("note") != "sin cambio"],
                   "changes": sum(1 for x in r["actions"] if x.get("ok") and x.get("note") != "sin cambio"),
                   "rejected": sum(1 for x in r["actions"] if not x.get("ok")), "questions": r["questions"]}
        except VachoError as exc:
            out, ok = {"client": c, "free_roam": "error", "error": str(exc)}, False
        _print(out)
        if log:
            Path(log).parent.mkdir(parents=True, exist_ok=True)
            with Path(log).open("a", encoding="utf-8") as f:
                f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), **out},
                                   ensure_ascii=False, default=str) + "\n")
    return ok


def run(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="vacho")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sync", help="Pull data into the local store")
    s.add_argument("--client")
    s.add_argument("--range", dest="date_range")
    s.add_argument("--from", dest="start", help="YYYY-MM-DD; same as --range FROM..TO")
    s.add_argument("--to", dest="end", help="YYYY-MM-DD (default: yesterday); used with --from")
    s.add_argument("--platform", action="append", choices=["meta", "google_ads", "ga4", "gsc", "crm"])
    s.add_argument("--log", help="Append one JSON line per client to this file (scheduled runs)")
    s.add_argument("--quiet", action="store_true", help="No VACHO vs DATA game while it syncs")
    s.add_argument("--publish", action="store_true",
                   help="After each client syncs, publish its daily totals to the client portal")
    s.add_argument("--freeroam", action="store_true",
                   help="After syncing, run Free Roam (EXPERIMENTAL) for clients with FREE_ROAM_ENABLED=true")
    fr = sub.add_parser("freeroam", help="Free Roam ***** EXPERIMENTAL *****: manage budgets inside the media plan")
    fr.add_argument("plataforma", nargs="?", choices=["google-ads", "meta"],
                    help="Only this platform's lines of the plan (default: every platform)")
    fr.add_argument("--client")
    fr.add_argument("--execute", action="store_true", help="Apply the changes (default: preview only)")
    ga = sub.add_parser("agenda", help="Changes saved for later on Meta: stepped budget increases, timed on/off (0.61)")
    ga.add_argument("--client")
    ga.add_argument("--run", action="store_true", help="Do now what is due (the daily task and the timers call this)")
    ga.add_argument("--cancelar", metavar="ID", help="Cancel a pending change (needs --client if you have several)")
    au = sub.add_parser("audio", help="What is said in the month's ad videos, read on this PC with Whisper (0.62)")
    au.add_argument("--client")
    au.add_argument("--mes", help="YYYY-MM (default: this month)")
    au.add_argument("--carpeta", help="Folder with videos, or one video (default: the month's pieces folder)")
    au.add_argument("--modelo", choices=["rapido", "normal", "preciso"], default="normal")
    hc = sub.add_parser("health", help="Health alerts from the local store: tracking, spend, sync, GA4 vs Ads")
    hc.add_argument("--client")
    cp = sub.add_parser("competencia", help="Competitors: links to their active ads and the last readings")
    cp.add_argument("--client")
    sd = sub.add_parser("saldo", help="Money left in the Meta / Google Ads accounts before the ads stop (read-only)")
    sd.add_argument("--client")
    pt = sub.add_parser("parte", help="Daily brief by email: alerts, opportunities, pacing (no AI, 0 tokens)")
    pt.add_argument("--client")
    pt.add_argument("--enviar", action="store_true", help="Send it now (PARTE_PARA, PARTE_SMTP_* in .env)")
    pt.add_argument("--forzar", action="store_true", help="Send again even if today's was already sent")
    pt.add_argument("--clave", action="store_true",
                    help="Type the sending account's app password (hidden) and save it in .env")
    pb = sub.add_parser("publish", help="Send daily totals from the local store to the client portal")
    pb.add_argument("--client")
    pb.add_argument("--days", type=int, default=None, help="Days to send (default: VACHO_PUBLISH_DAYS, else 180)")
    pb.add_argument("--detail", default=None, choices=["ad", "adset", "campaign", "none"],
                    help="Deepest breakdown level sent to the portal (default: VACHO_PUBLISH_DETAIL, else ad)")
    pb.add_argument("--dry-run", action="store_true", help="Show what would be sent; send nothing")
    door = pb.add_mutually_exclusive_group()
    door.add_argument("--off", dest="portal", action="store_false", default=None,
                      help="Keep this client on this PC: it never goes to the portal, not even with the daily run")
    door.add_argument("--on", dest="portal", action="store_true", default=None,
                      help="Undo --off: this client goes to the portal again")
    inf = sub.add_parser("informe", help="Publish the month's business report (HTML) to the client portal")
    inf.add_argument("--client")
    inf.add_argument("--file", required=True, help="Path to the report's .html file")
    inf.add_argument("--month", default=None, help="YYYY-MM (default: last month)")
    inf.add_argument("--title", default=None, help="Default: Informe comercial")
    inf.add_argument("--yes", action="store_true", help="Send it (default: check only, send nothing)")
    dk = sub.add_parser("presentacion", help="Publish the team's analysis for the month's presentation slides")
    dk.add_argument("--client")
    dk.add_argument("--file", required=True, help='JSON file: {"numbers": "…", "crm": "…", "next": "…"}')
    dk.add_argument("--month", default=None, help="YYYY-MM (default: last month)")
    dk.add_argument("--yes", action="store_true", help="Send it (default: check only, send nothing)")
    st = sub.add_parser("status", help="Show what the local store holds")
    st.add_argument("--client")
    e = sub.add_parser("export", help="Export a table to data/exports/")
    e.add_argument("--client")
    e.add_argument("--table", default="campaign",
                   choices=["campaign", "adset", "ad", "account", "ga4", "gsc", "gsc_totals", "raw"])
    e.add_argument("--range", dest="date_range", default="last_90d")
    e.add_argument("--format", default="csv", choices=["csv", "parquet"])
    sc = sub.add_parser("schedule", help="Daily automatic sync on this machine")
    sc.add_argument("action", choices=["install", "remove", "show"])
    sc.add_argument("--at", default="07:00", help="HH:MM, local time")
    bk = sub.add_parser("backup", help="Zip plans, changelog and reports (no credentials, no data/)")
    bk.add_argument("--to", help="Folder for the zip (default: VACHO_BACKUP_DIR in .env, else backups/)")
    bk.add_argument("--keep", type=int, default=8, help="How many weekly zips to keep (default 8)")
    at = sub.add_parser("atencion", help="Respond.io: response times per agent, shift and weekday (read-only)")
    at.add_argument("--client")
    at.add_argument("--from", dest="start", help="YYYY-MM-DD, first creation day of the contacts")
    at.add_argument("--semanal", action="store_true",
                    help="Weekly team board for the portal (aggregates only): computes the weeks still missing")
    at.add_argument("--to", dest="end", help="YYYY-MM-DD, last creation day (default: yesterday)")
    cx = sub.add_parser("contexto", help="Client context file (who answers, rules, flows): show it or create the template")
    cx.add_argument("--client")
    cx.add_argument("--crear", action="store_true", help="Write the empty template if the file does not exist yet")
    nt = sub.add_parser("notes", help="Team notes for the portal: suggest them from the data, list, add")
    nt.add_argument("action", choices=["suggest", "list", "add"])
    nt.add_argument("--client")
    nt.add_argument("--days", type=int, default=60, help="suggest: days of stored data to scan (default 60)")
    nt.add_argument("--line", action="append", default=[],
                    help="add: one note line 'YYYY-MM-DD..YYYY-MM-DD | text' (repeat for several)")
    la = sub.add_parser("lanzar", help="Meta: launch the month's ads from the tracker, always paused")
    la.add_argument("--client")
    la.add_argument("--mes", help="YYYY-MM (default: this month)")
    la.add_argument("--execute", action="store_true", help="Create in Meta (default: check and plan only)")
    la.add_argument("--reason", default="", help="Required with --execute (goes to the changelog)")
    la.add_argument("--estructura", action="store_true",
                    help="0.54: build the campaign + ad set from the month's approved proposal (Meta validates first)")
    la.add_argument("--linea", type=int, help="Line of the month's proposal when it has several for Meta")
    la.add_argument("--pais", help="--estructura: country when there is no ad set to copy targeting from (e.g. PE)")
    la.add_argument("--permisos", action="store_true",
                    help="0.61: can it create ads? Switches, account, Page, Instagram and app, with the link to fix each")
    la.add_argument("--ensayo", action="store_true",
                    help="0.61: Meta checks the ad set and every creative without creating anything")
    la.add_argument("--parar", action="store_true", help="0.61: stop whatever launch is running, safely (resumes later)")
    la.add_argument("--comparar", action="store_true", help="0.61: this month's ad set against the one it came from")
    la.add_argument("--ejemplo", action="store_true",
                    help="0.54: create the local tracker (trackers/<client>.csv); on a lab profile with test rows and images")
    ob = sub.add_parser("objetivos", help="Meta objectives guide: objective, destination, optimization and KPI "
                                          "(with the objectives lab's answers)")
    ob.add_argument("--client")
    ob.add_argument("--meta", help="The business goal in plain words, to suggest objectives")
    ob.add_argument("--objetivo", help="Only this objective, e.g. OUTCOME_LEADS or leads")
    ob.add_argument("--google", action="store_true", help="Google Ads guide: campaign type x bidding strategy")
    ob.add_argument("--plan", action="store_true",
                    help="This month's plan + the client's goal: what to run on each platform (read-only)")
    ob.add_argument("--mes", help="With --plan: month YYYY-MM (default this month)")
    lb = sub.add_parser("lab", help="Objectives lab: try the guide's combos on a TEST ad account (paused, dry run first)")
    lb.add_argument("--client")
    lb.add_argument("--objetivo", action="append", default=[], help="Only this objective (repeat for several)")
    lb.add_argument("--crear", action="store_true", help="Create the ad sets PAUSED (default: Meta only validates them)")
    lb.add_argument("--archivar", action="store_true", help="Archive what the lab created")
    lb.add_argument("--matriz", action="store_true",
                    help="Print this PC's lab answers in the shape of Vacho's Meta matrix (no ids; nothing goes to Meta)")
    lb.add_argument("--en-vivo", dest="en_vivo", action="store_true",
                    help="Live test: real ads for 24 h on the lab account, under its Meta spending limit "
                         "(META_LAB_LIVE_CAP)")
    lb.add_argument("--tipo", action="append", default=[],
                    help="Google lab: only this campaign type: search, display, pmax, demand_gen, video, shopping (repeat)")
    lb.add_argument("--preparar", action="store_true",
                    help="Google lab: create a test conversion action once, so conversion bidding can be tried")
    lb.add_argument("--combo", action="append", default=[], help="With --en-vivo: only this combo (repeat)")
    lb.add_argument("--estado", action="store_true", help="With --en-vivo: review, delivery and results (read-only)")
    lb.add_argument("--execute", action="store_true", help="Run it (default: show the plan only)")
    lb.add_argument("--reason", default="", help="Required with --execute (goes to the changelog)")
    up = sub.add_parser("update", help="Update the plugin, the terminal command and the daily task in one go")
    up.add_argument("--canal", "--channel", dest="canal", choices=["estable", "stable", "beta"], default=None,
                    help="estable/stable (default) or beta (main); saved as VACHO_CANAL in the root .env")
    up.add_argument("--version", dest="to_version", metavar="X.Y.Z", default=None,
                    help="Go back to (or install) this exact version, e.g. 0.43.1; only this run (from 0.38.0)")
    up.add_argument("--dry-run", action="store_true", help="Show what would run, change nothing")
    cn = sub.add_parser("conectar",
                        help="Connect Meta, Google and Respond.io in a local browser page (keys never go to the chat)")
    cn.add_argument("--client", default=None, help="Client profile to fill (it can also be created on the page)")
    cn.add_argument("--lang", choices=["es", "en"], default="es")
    cn.add_argument("--port", type=int, default=0, help="Local port (default: any free one)")
    cn.add_argument("--no-browser", action="store_true", help="Only print the address, do not open the browser")
    ga = sub.add_parser("google-auth", help="Authorise Google (Ads, GA4, Sheets) once (saves to .env, prints no secret)")
    ga.add_argument("--oauth-file", default="secrets/google-oauth-client.json")
    ga.add_argument("--mcc", help="Your manager account id; saved as GOOGLE_ADS_LOGIN_CUSTOMER_ID")
    ga.add_argument("--only", default=None,
                    help="Ask Google only for these, comma-separated: ads, ga4, sheets, drive, gsc (default: all)")
    ga.add_argument("--client", default=None, help="Sign in with this client's own Google user, for this client alone")
    ga.add_argument("--ads-account", "--cuenta", default=None, help="With --client: its Google Ads account, 123-456-7890")
    a = ap.parse_args(argv)

    reg = Registry()
    try:
        if a.cmd == "conectar":
            from .connect import serve
            _print(serve(reg.configs.root, a.client, a.lang, a.port, open_browser=not a.no_browser))
            return 0
        if a.cmd == "google-auth":
            from .google_auth import authorize, authorize_client
            root = reg.configs.root.resolve()
            if a.ads_account and not a.client:
                print("Error: --cuenta va con --client / --ads-account goes with --client", file=sys.stderr)
                return 2
            _print(authorize_client(root, a.client, a.oauth_file, a.ads_account, a.mcc, only=a.only) if a.client
                   else authorize(root, a.oauth_file, a.mcc, only=a.only))
            return 0
        if a.cmd == "update":
            from .update import update
            out = update(reg.configs.root, a.canal, reg.configs.base, dry_run=a.dry_run, version=a.to_version)
            _print(out)
            return 0 if all(st.get("ok") is not False for st in out["steps"]) else 1
        if a.cmd == "schedule":
            from . import schedule
            home = reg.configs.root.resolve()
            from .publish import publish_configured
            pub = publish_configured(reg)
            out = (schedule.install(home, a.at, publish=pub) if a.action == "install" else
                   schedule.remove() if a.action == "remove" else schedule.show(home, a.at, publish=pub))
            from .agenda import waiting
            left = waiting(home) if a.action == "remove" else []
            if left:
                out["ojo"] = (f"Quedan cambios programados sin hacer ({', '.join(left)}): no van a correr solos hasta que "
                              "vuelvas a instalar la tarea. Míralos o cancélalos con `vacho agenda`.")
            _print({"vacho_home": str(home), **out})
            return 0 if out.get("ok", True) else 1
        if a.cmd == "sync":
            if a.start or a.end:
                from datetime import date, timedelta
                if a.date_range or not a.start:
                    print("Error: usa --range A..B, o --from A [--to B], no ambos", file=sys.stderr)
                    return 2
                try:
                    end = date.fromisoformat(a.end) if a.end else date.today() - timedelta(days=1)
                    a.date_range = f"{date.fromisoformat(a.start)}..{end}"
                except ValueError:
                    print("Error: --from/--to must be YYYY-MM-DD", file=sys.stderr)
                    return 2
            clients = [a.client] if a.client else (_not_lab(reg, reg.configs.list_clients()) or [None])
            ok = True
            for c in clients:
                try:
                    from .pong import Pong, progress
                    with Pong(enabled=False if (a.quiet or a.log) else None):
                        progress(f"{c or 'cliente'}: sincronizando…")
                        out = tools.sync_data(reg, c, a.date_range, a.platform)
                except VachoError as exc:  # one broken client profile must not stop the rest
                    out = {"client": c, "error": str(exc), "platforms": {}}
                    ok = False
                if not out.get("error"):
                    att = _attention_weekly(reg, c)
                    if att:
                        out["atencion_semanal"] = att
                if a.publish and not out.get("error"):
                    from .publish import NothingToPublish, publish
                    try:
                        p = publish(reg, c)
                        out["publish"] = {"status": "ok", "portal_id": p.get("portal_id")}
                    except NothingToPublish as exc:  # e.g. only Search Console: not a failure
                        out["publish"] = {"status": "skipped", "reason": str(exc)}
                    except VachoError as exc:  # a failed publish must not hide the sync result
                        out["publish"] = {"status": "error", "error": str(exc)}
                        ok = False
                if not out.get("error"):
                    out["health"] = _health(reg, c)
                _print(out)
                ok = ok and all(p.get("status") not in ("error", "partial") for p in out["platforms"].values())
                if a.log:
                    _log(Path(a.log), out)
            if a.freeroam:
                ok = _agenda(reg, a.client, a.log, waits=(30, 60)) and ok
                ok = _freeroam(reg, None if not a.client else [a.client], True, a.log, once_per_day=True) and ok
                _parte_after_sync(reg, a.log)
            return 0 if ok else 1
        if a.cmd == "backup":
            from .backup import make_backup
            _print(make_backup(reg.configs.root, a.to or reg.configs.base.get("VACHO_BACKUP_DIR"), a.keep))
            return 0
        if a.cmd == "atencion":
            from datetime import date, timedelta
            from .attention import run as atencion, run_weekly
            from .pong import Pong
            if a.semanal:
                with Pong(enabled=None):
                    out = run_weekly(reg, a.client)
                print(out.pop("autorizacion")["reminder"], file=sys.stderr)
                _print(out)
                return 0
            if not a.start:
                print("Error: --from is required (or use --semanal)", file=sys.stderr)
                return 2
            try:
                start = date.fromisoformat(a.start)
                end = date.fromisoformat(a.end) if a.end else date.today() - timedelta(days=1)
            except ValueError:
                print("Error: --from/--to must be YYYY-MM-DD", file=sys.stderr)
                return 2
            with Pong(enabled=None):
                out = atencion(reg, a.client, start, end)
            print(out["autorizacion"]["reminder"], file=sys.stderr)
            _print({k: out[k] for k in ("range", "contacts", "waits", "sin_respuesta", "todos", "report")})
            return 0
        if a.cmd == "health":
            from .health import check
            outs = [check(reg, c) for c in ([a.client] if a.client else (_not_lab(reg, reg.configs.list_clients()) or [None]))]
            _print(outs[0] if len(outs) == 1 else outs)
            return 0 if all(o["ok"] for o in outs) else 1
        if a.cmd == "competencia":
            from .competitors import overview
            _print(overview(reg, a.client))
            return 0
        if a.cmd == "saldo":
            from .funds import check as funds
            _print([funds(reg, c) for c in ([a.client] if a.client else (_not_lab(reg, reg.configs.list_clients())
                                                                           or [None]))])
            return 0
        if a.cmd == "parte" and a.clave:
            import getpass
            from .parte import save_password
            if not ((reg.configs.root / ".env").is_file() or (reg.configs.root / "clients").is_dir()):
                print("Error: corre esto desde tu carpeta de Vacho (la que tiene .env y clients/).", file=sys.stderr)
                return 2
            print("Pega la contraseña de aplicación y aprieta Enter (no se ve mientras la pegas).")
            _print(save_password(reg, getpass.getpass("Contraseña: ")))
            return 0
        if a.cmd == "parte":
            from .parte import run as parte
            out = parte(reg, [a.client] if a.client else _daily_clients(reg), send=a.enviar, force=a.forzar)
            print(out.pop("text", ""))
            _print(out)
            return 0
        if a.cmd == "audio":
            from .audio import tool as audio
            while True:
                out = audio(reg, a.client, a.mes, a.carpeta, a.modelo, wait_seconds=50)
                if "working" not in out:
                    break
                print(f"Leyendo: {out['working']['now']} (faltan {len(out['pending'])})", file=sys.stderr, flush=True)
            _print(out)
            return 1 if out.get("error") else 0
        if a.cmd == "agenda":
            from . import agenda
            if a.cancelar:
                _print(agenda.cancel(reg, a.client, a.cancelar))
                return 0
            if a.run:
                return 0 if _agenda(reg, a.client, str(reg.configs.root / "data" / "logs" / "agenda.log"),
                                    waits=(60, 180, 300)) else 1
            who = [a.client] if a.client else dict.fromkeys([*_daily_clients(reg), *agenda.waiting(reg.configs.root)])
            _print([agenda.listing(reg, c) for c in who])
            return 0
        if a.cmd == "freeroam":
            plats = [a.plataforma.replace("-", "_")] if a.plataforma else None
            return 0 if _freeroam(reg, [a.client] if a.client else None, a.execute, None, platforms=plats) else 1
        if a.cmd == "publish":
            from .publish import publish, set_portal
            _print(set_portal(reg, a.client, a.portal) if a.portal is not None else
                   publish(reg, a.client, a.days, a.dry_run, a.detail))
            return 0
        if a.cmd == "informe":
            from .report_doc import publish_doc
            out = publish_doc(reg, a.client, a.file, a.month, a.title, dry_run=not a.yes, confirm=a.yes)
            _print(out)
            return 0 if out["ok"] else 1
        if a.cmd == "presentacion":
            from .deck_notes import publish_deck_notes
            out = publish_deck_notes(reg, a.client, a.month, None, a.file, dry_run=not a.yes, confirm=a.yes)
            _print(out)
            return 0 if out["ok"] else 1
        if a.cmd == "contexto":
            from . import context
            _print(context.create_template(reg, a.client) if a.crear else context.read_context(reg, a.client))
            return 0
        if a.cmd == "notes":
            from . import notes
            if a.action == "suggest":
                _print(notes.suggest(reg, a.client, a.days))
            elif a.action == "list":
                _print(notes.list_notes(reg, a.client))
            else:
                _print(notes.add_notes(reg, a.client, a.line))
            return 0
        if a.cmd == "objetivos":
            if a.plan:
                from .match import match
                _print(match(reg, a.client, a.meta, a.mes))
            elif a.google:
                from .gads_lab import objectives_guide
                _print(objectives_guide(a.meta, (a.objetivo or "").strip().lower() or None))
            else:
                from . import objectives
                _print(objectives.guide(reg, a.meta, a.client, a.objetivo))
            return 0
        if a.cmd == "lab":
            from . import lab
            if reg.settings(a.client).gads_lab:
                from . import gads_lab
                if a.preparar:
                    _print(gads_lab.prepare(reg, a.client, a.execute, confirm=a.execute, reason=a.reason))
                elif a.matriz:
                    _print(gads_lab.matrix_export(reg, a.client))
                elif a.archivar:
                    _print(gads_lab.archive(reg, a.client, a.execute, confirm=a.execute, reason=a.reason))
                else:
                    _print(gads_lab.run(reg, a.client, a.tipo or None, "crear" if a.crear else "validar",
                                        execute=a.execute, confirm=a.execute, reason=a.reason))
                return 0
            if a.en_vivo:
                from . import lab_live
                _print(lab_live.status(reg, a.client) if a.estado else
                       lab_live.run(reg, a.client, a.combo or None, execute=a.execute, confirm=a.execute,
                                    reason=a.reason))
            elif a.matriz:
                _print(lab.matrix_export(reg))
            elif a.archivar:
                _print(lab.archive(reg, a.client, a.execute, confirm=a.execute, reason=a.reason))
            else:
                _print(lab.run(reg, a.client, a.objetivo or None, "crear" if a.crear else "validar",
                               execute=a.execute, confirm=a.execute, reason=a.reason))
            return 0
        if a.cmd == "lanzar":
            if a.parar:
                from .launch_guard import stop
                _print(stop(reg.configs.root))
            elif a.permisos:
                from .launch_access import check
                out = check(reg, a.client)
                _print(out)
                return 0 if out["ready"] else 1
            elif a.comparar:
                from .launch_compare import tool as compare
                _print(compare(reg, a.client, a.mes, line=a.linea))
            elif a.ejemplo:
                from .launch import sample_tracker
                _print(sample_tracker(reg, a.client, a.mes))
            elif a.estructura:
                from .launch_structure import build
                _print(build(reg, a.client, a.mes, a.linea, execute=a.execute, confirm=a.execute, reason=a.reason,
                             country=a.pais))
            else:
                from .launch import run as lanzar
                _print(lanzar(reg, a.client, a.mes, a.execute, confirm=a.execute, reason=a.reason, line=a.linea,
                              rehearse=a.ensayo and not a.execute))
            return 0
        if a.cmd == "status":
            _print(tools.data_status(reg, a.client))
            return 0
        _print(tools.export_data(reg, a.client, a.table, a.date_range, a.format))
        return 0
    except VachoError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
