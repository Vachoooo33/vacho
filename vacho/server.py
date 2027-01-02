"""Vacho MCP server (FastMCP).

Transport: stdio by default → runs locally on your machine, launched by
Claude Desktop / Claude Code. Your tokens, client profiles and changelog
never leave your PC except to call Meta/Google APIs directly.
"""

from __future__ import annotations

import functools
import logging
import sys
from typing import Annotated, Literal

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

from . import APP_NAME, TAGLINE, __version__, tools
from .errors import VachoError
from .registry import Registry

log = logging.getLogger("vacho")

READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                       open_world_hint=True)
# Writes only to the local store on this PC; never to an ad platform.
LOCAL = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True,
                        open_world_hint=True)
STORE = ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True,
                        open_world_hint=False)
# Sends aggregated daily totals to the user's own client portal (not to an ad platform).
PUBLISH = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True,
                          open_world_hint=True)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True,
                        open_world_hint=True)

INSTRUCTIONS = f"""{APP_NAME} — {TAGLINE}.
Analyse a client's Meta, GA4, Google Ads and Search Console performance. Call list_clients first if unsure
which client to use. New user, "what can you do" or "where do I start": vacho_first_steps (skill
/vacho:empezar). Answer in the user's language (Spanish or English).
date_range: last_7d, last_14d, last_28d, last_30d, last_90d, today,
yesterday, this_month, last_month or YYYY-MM-DD..YYYY-MM-DD. Platform metrics (CTR, platform
conversions) are not business outcomes; prefer GA4 key events / CRM data to judge impact.
Never print credentials: do not cat/type a .env file or print token values to check setup; say
only whether each variable is set. If one is shown by mistake, treat it as exposed and ask to rotate it.
Local store: sync_data pulls daily data (campaign, ad set and ad level) into a DuckDB file
on this PC; get_stored_performance, query_data and export_data read it without calling the
APIs. Check data_status for coverage before answering from the store; sync if it is stale.
get_crm_funnel joins ad spend with CRM leads, bookings and the final result the business counts
(business outcomes): prefer it over platform results when CRM data exists. get_real_cost: real cost
per final result per ad set for a month's leads, with a verdict; use it before each month's brief.
results_sheet_setup (0.60) points a client at the Google Sheet where the business writes down its results
(bookings, sales, enrolments…); offer it once if the client has none or its sheet stopped being filled in.
get_sales (0.60): a business sells by message (chat → a person closes) and/or directly (the ad → a purchase on
the site); it shows both apart, purchases with value and ROAS. Never mix a conversation with a purchase.
Any kind of business (clinic, shop, school…): call the steps by stage_names, never assume one.
audit_google_ads is a read-only account audit: ask the user its scope first (whole account,
campaign types or one campaign; campaign by campaign or not), the period and the goal.
publish_report sends daily totals to the client portal; it defaults to dry_run=True.
Objectives (0.45): to choose a Meta objective for a business goal, meta_objectives_guide (skill
/vacho:objetivos); combos marked 'por validar' are not confirmed by the objectives lab yet.
Client context (0.44): before recommending messages, conversations, flows or how the team answers,
call get_client_context and follow its `rule` (who answers first: person, bot or AI agent; its rules;
existing flows). Never assume there is no bot or automation; ask if the file does not say.
Team notes: suggest_notes finds breaks in the data and the account changes behind them; show
them, write the cause in plain words, and save with add_notes only the lines the user approves.
Tracker (0.22): read_tracker shows the month's rows of the client's trafficker sheet with checks;
review copy there, propose fixes and write approved ones with tracker_note (Vacho's column only).
launch_meta_month launches the month from the tracker: dry run first, always creates PAUSED.
launch_meta_boost (0.28) boosts the month's organic posts from the "Boost orgánico" tab (existing posts, PAUSED).
launch_brief / launch_brief_save (0.24): before launching, a prefilled brief (ad set to copy, budget vs
the Meta plan, identities, dates); the user answers only what changes; the launch follows it.
Names (0.26): naming_suggest/naming_save keep the client's naming convention; audit_names finds name
problems; rename_meta_objects renames in bulk (dry run first). meta_update_ad_texts changes titles/texts of
existing ads with a new paused version (default) or a creative swap. vacho_errors summarises local failures.
tracker_review_month (0.23) copies the month to a new tab ("Diciembre 2026 · Vacho") with corrected texts
and titles, every status "Inactivo"; the team's tab is only read. Launch from it with tab=….
Search ad texts (0.47): google_ads_ad_texts reads every responsive search ad with Google's rating of each text;
propose replacements with skill /vacho:titulos and change them with google_ads_update_ad_texts (dry run first).
API first: when a Vacho tool can read or change something, use it instead of controlling the browser or the
screen; tools exchange text, cost a fraction of the credits and keep the guards (dry run, reason, changelog,
undo). If no tool covers the task, say so, warn that browser control spends many credits (Free and Pro plans
run out fast), and ask before starting; never change a live ad account through the browser without the user
approving each change, and list afterwards what was changed so it can be checked in the platform's history.
Write tools (if present) default to dry_run=True. Always show the user the dry-run before/after
and get their explicit approval before calling again with dry_run=False and confirm=True."""

Client = Annotated[str | None, Field(description="Client profile name (see list_clients). "
                                                 "Optional if only one client exists.")]
DateRangeArg = Annotated[str, Field(description="last_7d | last_30d | ... | YYYY-MM-DD..YYYY-MM-DD")]
Reason = Annotated[str, Field(description="Why this change is made. Required to execute; "
                                          "saved in the changelog.")]
MaxRows = Annotated[int, Field(ge=1, le=2000, description="Max rows returned (totals use all rows).")]

TextItem = Annotated[str | dict, Field(description=(
    "A text, or {\"text\": ..., \"pin\": \"HEADLINE_1\"} to fix its position. A text that already exists "
    "keeps its pin unless you send pin=null."))]


_ERROR_ROOT: list = [None]  # Vacho home, set by build_server; errors go to <home>/logs/errors.jsonl


def _clear_errors(fn):
    """VachoError → ToolError with the actionable message; unexpected errors are labelled.
    Every failure is also written to the local error log (no secrets, no argument values)."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        from . import errlog
        try:
            return fn(*args, **kwargs)
        except VachoError as exc:
            errlog.record(_ERROR_ROOT[0], fn.__name__, exc, kwargs, __version__)
            raise ToolError(errlog.clean(str(exc))) from exc
        except Exception as exc:  # noqa: BLE001
            log.exception("Unexpected error in %s", fn.__name__)
            errlog.record(_ERROR_ROOT[0], fn.__name__, exc, kwargs, __version__)
            raise ToolError(errlog.clean(f"Unexpected {type(exc).__name__}: {exc}")) from exc
    return wrapper


def build_server(registry: Registry | None = None) -> FastMCP:
    reg = registry or Registry()
    _ERROR_ROOT[0] = reg.configs.root
    from .level import current as current_level, instructions as level_instructions
    mcp = FastMCP(APP_NAME, instructions=INSTRUCTIONS + "\n" + level_instructions(current_level(reg.configs)),
                  version=__version__)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def vacho_level(level: Annotated[Literal["principiante", "intermedio", "avanzado"] | None, Field(
                        default=None, description="Set this level; omit to read the current one")] = None,
                    confirm: bool = False) -> dict:
        """How much Vacho explains (0.57): principiante (goal and why of each step, metrics explained), intermedio
        (recommendation + one line of why) or avanzado (concise recommendations only). Without level: the current
        one, its `style` (follow it for the rest of the conversation), `ask` if not chosen yet, and `suggest` when
        it is time to move up. With level: dry run, then confirm=true after the user's yes (saved in .env). Use it
        when the user says «háblame más corto», «sin tanta explicación» or «explícame más». It never changes
        what is safe: dry runs, the user's yes and risk warnings stay at every level."""
        from .level import info, save
        return info(reg.configs) if level is None else save(reg, level, confirm)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def list_clients() -> dict:
        """List configured client profiles and whether write tools are enabled."""
        return tools.list_clients(reg)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def get_meta_performance(date_range: DateRangeArg = "last_7d",
                             level: Literal["campaign", "adset", "ad"] = "campaign",
                             client: Client = None, daily: bool = False,
                             max_rows: MaxRows = 200) -> dict:
        """Meta Ads insights: spend, impressions, reach, frequency, CPM, CTR, CPC, actions
        (messaging conversations started, leads) and cost per action, normalised.
        results = messaging conversations started + leads (configurable per client)."""
        return tools.meta_performance(reg, client, date_range, level, daily, max_rows)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def get_ga4_performance(date_range: DateRangeArg = "last_7d",
                            dimensions: Annotated[list[str] | None, Field(
                                description="Aliases: source, medium, campaign, source_medium, "
                                            "channel, date, landing_page, device, country, "
                                            "campaign_id (or raw GA4 API names). Default: "
                                            "source, medium, campaign.")] = None,
                            client: Client = None, max_rows: MaxRows = 200) -> dict:
        """GA4 sessions, users and key events (formerly conversions) by UTM dimensions."""
        return tools.ga4_performance(reg, client, date_range, dimensions, max_rows)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def get_google_ads_performance(date_range: DateRangeArg = "last_7d",
                                   level: Literal["campaign", "ad_group", "ad",
                                                  "asset_group"] = "campaign",
                                   client: Client = None, daily: bool = False,
                                   max_rows: MaxRows = 200) -> dict:
        """Google Ads (GAQL): cost, clicks, conversions, conversion value, CPA and ROAS, incl.
        Performance Max (use asset_group level) and Demand Gen."""
        return tools.google_ads_performance(reg, client, date_range, level, daily, max_rows)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def audit_google_ads(
            date_range: DateRangeArg = "last_30d", client: Client = None,
            campaign_types: Annotated[list[Literal["SEARCH", "PERFORMANCE_MAX", "DEMAND_GEN", "DISPLAY",
                                                   "VIDEO", "SHOPPING"]] | None, Field(description=(
                "Campaign types to audit; empty = all."))] = None,
            campaign_id: Annotated[str | None, Field(description="Numeric id of one campaign.")] = None,
            only_enabled: Annotated[bool, Field(description="Only campaigns enabled today.")] = False,
            by_campaign: Annotated[bool, Field(description=(
                "True: findings campaign by campaign. False: one account-level view."))] = False,
            min_spend: Annotated[float | None, Field(ge=0, description=(
                "Spend needed before a term, keyword or segment is flagged; default about one CPA."))] = None,
    ) -> dict:
        """Read-only Google Ads audit with evidence and a proposed action per finding: primary
        conversion actions that are not real leads, budget- vs rank-lost impression share,
        wasted search terms, converting terms not yet keywords, low Quality Score, ad and
        asset-group strength, policy issues, and costly device/hour/weekday segments. Changes
        nothing. Before calling, ask the user the scope (whole account, some campaign types or
        one campaign; only enabled; one view or campaign by campaign), the period and the
        business goal, unless they already said. About 6-10 API operations per call."""
        return tools.google_ads_audit(reg, client, date_range, campaign_types, campaign_id,
                                      only_enabled, by_campaign, min_spend)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def google_ads_ad_texts(
            client: Client = None,
            campaign_id: Annotated[str | None, Field(description="Numeric id of one Search campaign.")] = None,
            ad_group_id: Annotated[str | None, Field(description="Numeric id of one ad group.")] = None,
            only_enabled: Annotated[bool, Field(description="Only enabled ads in enabled campaigns.")] = True,
            limit: Annotated[int, Field(ge=1, le=100, description="Max ads returned (most impressions first).")] = 30,
    ) -> dict:
        """Read-only. Every Search responsive ad with its headlines and descriptions, Google's rating of each text
        (Mejor/Bueno/Bajo/Aprendiendo), pins, approval, ad strength, last-30-day numbers and advice (texts to
        replace first, duplicates, free slots, policy issues). Use it instead of opening Google Ads in the
        browser: it costs a fraction of the credits. Then propose replacements (skill /vacho:titulos) and change
        them with google_ads_update_ad_texts (dry run first). Follow `rule`: strength is guidance, not a result."""
        return tools.gads_rsa_review(reg, campaign_id, ad_group_id, client, only_enabled, limit)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def get_blended_summary(date_range: DateRangeArg = "last_7d", client: Client = None) -> dict:
        """One table per platform: spend, results, cost per result, plus GA4 paid key events
        as a deduplicated yardstick. Failing platforms appear with status=error."""
        return tools.blended(reg, client, date_range)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def check_utm_consistency(date_range: DateRangeArg = "last_30d", client: Client = None) -> dict:
        """Cross ad campaign names against GA4 utm_campaign and flag gaps (missing tracking,
        case mismatches, typos, orphan UTMs), sorted by spend at risk."""
        return tools.utm_consistency(reg, client, date_range)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def vacho_version() -> dict:
        """Vacho's installed version and the latest published one on GitHub (3-second check; if it
        fails, latest is null). Answer in one line: installed, latest, and whether to update."""
        return _version_info(base=reg.configs.base)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def vacho_first_steps() -> dict:
        """Where this Vacho install stands, for a new user or "what can Vacho do / where do I start":
        folder, clients, which platforms are connected per client (true/false only, never values),
        first sync, context file, this month's plan and approved proposal, daily sync, portal key and version. `next` is the one step to do now; `try` has
        example questions once everything is ready. Explain one step at a time, in the user's language.
        `level` (0.57): if it has `ask`, ask it first (one question) and save with vacho_level; then talk in its
        `style`. If it has `suggest`, offer it once."""
        from .schedule import current_time
        from .welcome import first_steps
        try:
            coverage = reg.store.status().get("coverage")
        except Exception:  # noqa: BLE001 — a locked or missing store just means "no data yet"
            coverage = None
        try:
            version = _version_info(base=reg.configs.base)
        except Exception:  # noqa: BLE001
            version = None
        out = first_steps(reg.configs, coverage, current_time(), version)
        from .level import info
        out["level"] = info(reg.configs)
        return out

    @mcp.tool(annotations=READ)
    @_clear_errors
    def parte_status() -> dict:
        """Daily brief by email (the «parte»): whether it is on, recipients, sending account, weekends,
        each client's cost-per-result ceiling, what is missing and the last day sent. Never the password
        (only whether it is set). Use it first in /vacho:parte."""
        from .parte import status
        return status(reg)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def parte_setup(to: Annotated[list[str] | None, Field(description="Recipients' emails")] = None,
                    sender: Annotated[str | None, Field(description="Account that sends (Gmail / Workspace)")] = None,
                    weekends: Annotated[bool | None, Field(description="Also Saturday and Sunday")] = None,
                    on: Annotated[bool | None, Field(description="True = PARTE=correo; False = off")] = None,
                    ceilings: Annotated[dict[str, str] | None, Field(description=(
                        "Per client: cost-per-result ceiling, '12' or 'meta=2.5,google_ads=20'; '' = 30-day "
                        "average"))] = None,
                    host: Annotated[str | None, Field(description="SMTP host; default smtp.gmail.com")] = None,
                    port: Annotated[int | None, Field(ge=1, le=65535, description="465 SSL or 587 STARTTLS")] = None,
                    confirm: Annotated[bool, Field(description="False = dry run (what would change)")] = False) -> dict:
        """Configure the parte in .env (root) and clients/<c>.env. Dry run first, show the changes, write
        only after the user's "sí" with confirm=true. NEVER takes the password: the user types it in
        their own terminal with `vacho parte --clave`. If a password or token shows up in the chat, tell
        them to revoke it and create a new one."""
        from .parte import configure
        return configure(reg, to, sender, weekends, on, ceilings, host, port, confirm)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def parte_preview(client: Client = None) -> dict:
        """Build today's parte from the local store without sending it: subject and text (alerts with
        why, opportunities, yesterday and pacing against the plan). No AI, no network."""
        from .parte import run
        clients = [client] if client else [c for c in reg.configs.list_clients()
                                           if not reg.settings(c).is_lab] or [None]
        out = run(reg, clients)
        return {"subject": out["subject"], "text": out["text"], "file": out["file"]}

    @mcp.tool(annotations=PUBLISH)
    @_clear_errors
    def parte_send(confirm: Annotated[bool, Field(description="True only after the user said yes")] = False,
                   force: Annotated[bool, Field(description="Send again even if today's was sent")] = False) -> dict:
        """Send today's parte now to PARTE_PARA (a test, or when the morning one did not go). Needs
        confirm=true after the user's yes; once a day unless force."""
        from .parte import run
        if not confirm:
            return {"dry_run": True, "note": "Pide el «sí» del usuario y vuelve a llamar con confirm=true."}
        clients = [c for c in reg.configs.list_clients() if not reg.settings(c).is_lab] or [None]
        out = run(reg, clients, send=True, force=force)
        out.pop("text", None)
        return out

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def account_funds(client: Client = None) -> dict:
        """What is left to spend in the client's ad accounts right now, before the ads stop: Meta prepaid
        balance or the account's spending limit; Google Ads active account budget (Google does not publish a
        prepaid balance by API: then kind 'no_disponible' and the Billing link). Also how many days it lasts at
        the last 7 days' spend. Reads the platforms and keeps the reading in the local store for the parte;
        never changes anything in the accounts. Not the month's media plan (that is the parte's pacing)."""
        from .funds import check
        return check(reg, client)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def get_search_console(date_range: DateRangeArg = "last_28d",
                           by: Literal["query", "page", "country", "device", "date"] = "query",
                           contains: Annotated[str | None, Field(description=(
                               "Only searches (or pages, with by=page) containing this text"))] = None,
                           client: Client = None, max_rows: MaxRows = 50) -> dict:
        """Google Search Console from the local store (no API call): organic clicks, impressions, CTR and average
        position, against the previous period of the same length; the breakdown by search, page, country, device
        or day; brand vs non-brand searches (GSC_MARCA); opportunities (non-brand searches in position 4-20 with
        real impressions) and pages seen a lot near the top with few clicks. Totals are complete; the breakdown
        leaves out searches Google anonymises (detail_covers says how much it explains). Free search traffic,
        not ads: never mix these clicks with paid results."""
        from .gsc import search_performance
        return search_performance(reg, client, date_range, by, contains, max_rows)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def gsc_sites(client: Client = None) -> dict:
        """Live: the Search Console properties the Google login of `vacho google-auth` can see, and which one the
        client uses (GSC_SITE_URL). Use it to pick the client's property."""
        from .gsc import sites
        return sites(reg, client)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def gsc_setup(site: Annotated[str | None, Field(description=(
                      "Property as Search Console writes it: sc-domain:example.com or https://www.example.com/"))] = None,
                  brand: Annotated[str | None, Field(description=(
                      "Comma list of the brand's words, to split brand / non-brand searches"))] = None,
                  confirm: Annotated[bool, Field(description="False = dry run")] = False,
                  client: Client = None) -> dict:
        """Save the client's Search Console property (GSC_SITE_URL) and brand words (GSC_MARCA) in
        clients/<client>.env. Dry run first; write only after the user's «sí» with confirm=true."""
        from .gsc import save_settings
        return save_settings(reg, client, site, brand, confirm)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def results_sheet_setup(link: Annotated[str, Field(description="Link of the Google Sheet (docs.google.com/spreadsheets/d/…)")],
                            entries_tabs: Annotated[list[str] | None, Field(description=(
                                "Tabs with one row per person who took the middle step (booked, asked for a quote, signed "
                                "up…). Default: Vacho finds them"))] = None,
                            results_tabs: Annotated[list[str] | None, Field(description=(
                                "Tabs with one row per final step (came, bought, enrolled…), when it is written apart"))] = None,
                            columns: Annotated[dict[str, str] | None, Field(description=(
                                "Header text of a column Vacho did not recognise: {'date': 'Día', 'phone': 'Contacto'}. Keys: "
                                "date, event_date, contact_id, phone, booked, won, location, reason, origin_note, "
                                "confirm_status, first_date, kind, amount"))] = None,
                            replace: Annotated[bool, Field(description=(
                                "True: only this sheet counts. False (default): it is added and the one before stays "
                                "for its history"))] = False,
                            confirm: Annotated[bool, Field(description="False = dry run")] = False,
                            client: Client = None) -> dict:
        """Point a client at its results sheet: the Google Sheet where the business writes down what each lead did
        afterwards (bookings, quotes, sales, enrolments, whatever it counts). Use it when the user gives a sheet
        link, says the team moved to another sheet, or get_crm_funnel says the sheet has gone quiet. Dry run first: it
        reads the tabs and answers which ones it would count, which header it takes for each thing, how many rows
        and until which day (never a cell). Tell the user in plain words, ask about the tabs marked unclear, and
        write only after their «sí» with confirm=true. Optional: a client with no sheet works the same."""
        from .results_sheet import setup
        return setup(reg, client, link, entries_tabs, results_tabs, columns, replace, confirm)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def competitors_overview(client: Client = None) -> dict:
        """The client's competitors (clients/<client>.competencia.csv on this PC) with the links to their active
        ads in the country (Meta Ad Library, Google Ads Transparency Center; TikTok's library is Europe-only, so
        only the organic profile) and, per platform, the summary of the last readings: active ads, longest
        running, new in 14 days, formats, destinations, offers, change against the reading before. The ad
        libraries have no API for these ads outside Europe: the user, or you reading ONE page the user asked for,
        looks at them, and competitor_ads_save keeps the record. Never scrape or loop over pages unasked."""
        from .competitors import overview
        return overview(reg, client)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def competitor_set(name: Annotated[str, Field(description="Competitor's business name")],
                       facebook: Annotated[str, Field(description=(
                           "Facebook Page ID (digits, exact link) or page name/URL"))] = "",
                       web: Annotated[str, Field(description="Website or domain, for Google's Transparency Center")] = "",
                       tiktok: Annotated[str, Field(description="TikTok handle, without @")] = "",
                       notes: str = "", remove: bool = False, client: Client = None) -> dict:
        """Add, update (same name) or remove a competitor in the client's list on this PC. Only with data the
        user gave or approved in this conversation. Returns the links to see their ads."""
        from .competitors import set_competitor
        return set_competitor(reg, client, name, facebook, web, tiktok, notes, remove)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def competitor_ads_save(competitor: Annotated[str, Field(description="Name as in the competitors list")],
                            platform: Literal["meta", "google", "tiktok"],
                            ads: Annotated[list[dict], Field(description=(
                                "One object per ad seen: hook (main text), started (YYYY-MM-DD, «En circulación "
                                "desde»), format (imagen|video|carrusel|texto|otro), offer, price, cta, destination "
                                "(whatsapp|mensaje|web|formulario|llamada|app|tienda|otro), variants (how many ads "
                                "use it), ad_id (library ID), notes. hook or ad_id required. Max 100."))],
                            seen_on: Annotated[str | None, Field(description="YYYY-MM-DD, default today")] = None,
                            client: Client = None) -> dict:
        """Keep what was seen on one competitor's ad library page (local store only; the same competitor,
        platform and day again replaces that reading). Only what was actually on the page: never invent a date,
        an offer or a price. Show the user the list before saving."""
        from .competitors import save_ads
        return save_ads(reg, client, competitor, platform, ads, seen_on)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def vacho_errors(days: Annotated[int, Field(ge=1, le=90)] = 14) -> dict:
        """Recent failures of Vacho's tools on this PC, grouped (tool, count, versions, message; no tokens,
        emails, phones or argument values). Show the 'markdown' block as is: the user pastes it in the chat
        where Vacho is developed or in a GitHub issue so the fix gets a test."""
        from .errlog import summary
        return summary(reg.configs.root, days)

    _register_store(mcp, reg)
    _register_notes(mcp, reg)
    _register_tracker(mcp, reg)
    _register_naming(mcp, reg)
    if reg.configs.enable_writes:
        _register_writes(mcp, reg)
        _register_launch(mcp, reg)
        _register_gads_writes(mcp, reg)
        _register_free_roam(mcp, reg)
        _register_lab(mcp, reg)
        log.warning("%s: WRITE TOOLS ENABLED (VACHO_ENABLE_WRITES=true)", APP_NAME)
    return mcp


def _register_store(mcp: FastMCP, reg: Registry) -> None:
    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def sync_data(client: Client = None,
                  date_range: Annotated[str | None, Field(
                      description="Optional. Omit for incremental sync (last stored day minus 7 "
                                  "days to yesterday; an empty store backfills 180 days).")] = None,
                  platforms: Annotated[list[Literal["meta", "google_ads", "ga4", "gsc", "crm"]] | None, Field(
                      description="Default: every configured platform. 'crm' = Respond.io "
                                  "contacts + the outcomes sheet (full refresh).")] = None) -> dict:
        """Pull daily Meta, Google Ads, GA4 and Search Console data (and CRM data, if configured) into the local store at campaign, ad set and
        ad level, keeping each API record raw plus a normalised copy. Reads from the platforms,
        writes only to the DuckDB file on this PC. Large backfills are faster from the terminal:
        `vacho sync --client <name>`."""
        return tools.sync_data(reg, client, date_range, platforms)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def health_check(client: Client = None) -> dict:
        """Health alerts from the local store (no API call), the same the daily sync leaves in
        reports/health/: broken tracking (clicks without conversions), a GA4 key event that stopped
        arriving, Google Ads vs GA4 conversions apart by > 30%, spend at 0 / too low / too high,
        CPC spikes, and syncs that failed or stopped running. Run sync_data first for fresh data."""
        return tools.health_check(reg, client)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def data_status(client: Client = None) -> dict:
        """What the local store holds: date coverage and row counts per client, platform and
        level, plus the last sync runs and their errors."""
        out = tools.data_status(reg, client)
        hint = _update_hint(reg.configs.base)
        if hint and isinstance(out, dict):
            out["vacho_update"] = hint
        return out

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def get_stored_performance(date_range: DateRangeArg = "last_30d",
                               level: Literal["campaign", "adset", "ad"] = "campaign",
                               platform: Literal["meta", "google_ads"] | None = None,
                               client: Client = None, max_rows: MaxRows = 200) -> dict:
        """Totals per campaign, ad set or ad from the local store (no API call): spend,
        impressions, clicks, results, cost per result, CTR, CPM, CPC. Meta campaigns that optimise for
        ThruPlays, video views, reach/impressions, link clicks or engagement carry `goal` (unit, count,
        cost_per; impressions as CPM) and stay out of the platform's cost_per_result (`by_goal` apart).
        Campaigns that sell directly (Meta or Google) carry `goal` purchases with value and ROAS."""
        return tools.stored_performance(reg, client, date_range, level, platform, max_rows)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def campaigns_quick_view(client: Client = None,
                             level: Literal["campaign", "adset", "ad"] = "campaign",
                             platform: Literal["meta", "google_ads"] | None = None) -> dict:
        """Quick view of how the campaigns are doing: last 7, 15 and 30 days side by side (spend, results,
        cost per result) per campaign, ad set or ad, totals per platform, and the trend of the cost per
        result (7 days vs 30). Each Meta campaign is measured by its goal (result_type thruplays, impressions…,
        never added across units). From the local store, no API call; data_until says how fresh it is."""
        return tools.quick_view(reg, client, level, platform)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def query_data(sql: Annotated[str, Field(description=(
            "One read-only DuckDB statement. Tables: fact_daily (client, platform, account_id, "
            "level, entity_kind, date, entity_id, entity_name, campaign_id, campaign_name, "
            "adset_id, adset_name, ad_id, ad_name, currency, spend, impressions, clicks, reach, "
            "results, result_type, conversions_value, extra JSON with purchases and purchase_value), raw_rows (payload JSON as the "
            "API returned it), ga4_daily (date, source, medium, campaign, sessions, users, "
            "key_events), sync_runs. Views: v_campaign_daily, v_adset_daily, v_ad_daily, "
            "v_account_daily. Always filter by client."))],
                   max_rows: MaxRows = 200) -> dict:
        """Run read-only SQL on the local store for questions the other tools don't cover
        (trends, creative fatigue, day-of-week, custom breakdowns). Cannot write, read other
        files or reach the network."""
        return tools.query_data(reg, sql, max_rows)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def export_data(table: Literal["campaign", "adset", "ad", "account", "ga4", "gsc", "gsc_totals", "raw"] = "campaign",
                    date_range: DateRangeArg = "last_90d", client: Client = None,
                    format: Literal["csv", "parquet"] = "csv") -> dict:
        """Export a slice of the local store to data/exports/ as CSV (Excel) or Parquet
        (Power BI). Returns the file path on this PC."""
        return tools.export_data(reg, client, table, date_range, format)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def get_crm_funnel(date_range: DateRangeArg = "last_30d", client: Client = None,
                       level: Annotated[Literal["campaign", "adset", "ad"], Field(
                           description="Origin level to group by.")] = "campaign") -> dict:
        """Business funnel per ad origin from the local store: Meta spend, leads (Respond.io
        contacts), booked and won (the sheet's middle and final step: a visit booked and kept, a quote and a sale…), with cost per
        lead, per booking and per final result, plus data-quality gaps (leads without
        origin, sheet entries not found in Respond.io, final step not filled). Run sync_data with
        platforms=['meta','crm'] first. Holds no names or phone numbers."""
        return tools.crm_funnel(reg, client, date_range, level)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def get_sales(date_range: DateRangeArg = "last_30d", client: Client = None,
                  level: Annotated[Literal["campaign", "adset", "ad"], Field(
                      description="Rows per campaign (default), ad set or ad.")] = "campaign") -> dict:
        """How this business sells with its ads, each way apart, from the local store. `direct`: campaigns
        that take people to a store or site where the purchase closes (Meta purchase/value campaigns, Google
        Shopping, Performance Max or Search that count purchases): purchases, cost per purchase, value, ROAS,
        average order and the steps view → cart → checkout → purchase. `message`: campaigns that open a chat
        and a person closes: conversations and, with the CRM or results sheet, sales closed, their cost and
        revenue. `lead`: forms and calls. `other`: brand and traffic. Use it for "how are my sales", "what is
        my ROAS", an online store, or to compare selling by WhatsApp with selling on the web. Show both ways
        side by side in the user's words and never add or compare a conversation with a purchase; say
        `warnings` first (purchases without value, no purchases, too few). Run sync_data first."""
        return tools.sales_by_route(reg, client, date_range, level)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def get_real_cost(month: Annotated[str | None, Field(description=(
                             "Month of the leads, YYYY-MM (default: last month)."))] = None,
                         client: Client = None,
                         level: Annotated[Literal["campaign", "adset", "ad"], Field(
                             description="Origin level (default: ad set).")] = "adset",
                         horizon_days: Annotated[int, Field(ge=7, le=180, description=(
                             "Days after a lead writes in during which its booking and visit count."))] = 60) -> dict:
        """Real cost per Meta ad set (or campaign/ad) for one month's leads: what those same people did
        within horizon_days, counted once per person: `booked` (the middle step) and `won` (the final
        result the business counts: came to the visit, bought, enrolled…; `stage_names` has the client's
        words), plus revenue and ROAS if the sheet has an amount column (outcomes come from the sheet and,
        with CRM_BOOKED_STAGES / CRM_WON_STAGES, from the contacts' current CRM stage: `outcome_source`);
        the previous month's cost per final result beside it; and a verdict per row against the account's own average (better,
        in_line, costlier, no_wins, small_sample). Use it every month before the brief, so pauses are
        decided by real results, not by conversations. Verdicts are readings: propose changes and act
        only after the user's yes. If `maturing` is set, say the month is not closed yet. Holds no
        names or phone numbers."""
        return tools.real_cost(reg, client, month, level, horizon_days)

    @mcp.tool(annotations=PUBLISH)
    @_clear_errors
    def publish_report(client: Client = None,
                       days: Annotated[int | None, Field(ge=1, le=400, description=(
                           "Days of history to send (default: the client's VACHO_PUBLISH_DAYS, else 180)."))] = None,
                       dry_run: Annotated[bool, Field(description=(
                           "True (default): show what would be sent and send nothing."))] = True,
                       detail: Annotated[Literal["ad", "adset", "campaign", "none"] | None, Field(description=(
                           "Deepest breakdown the portal can drill into (default: VACHO_PUBLISH_DETAIL, else ad)."))] = None) -> dict:
        """Publish this client's daily totals (spend, impressions, clicks, results per ad account
        and GA4 key events) from the local store to the CROWBAR client portal, where the people
        it is shared with see it behind Google login. With detail it also sends those numbers per
        campaign, ad set and ad (names and ids) so they can drill down; detail='none' sends totals
        only. Never tokens, raw API records or CRM data. Show the user the dry-run summary
        (including payload_kb and detail counts) and get their OK before dry_run=False."""
        return tools.publish_report(reg, client, days, dry_run, detail)

    @mcp.tool(annotations=PUBLISH)
    @_clear_errors
    def publish_monthly_report(file_path: Annotated[str, Field(description=(
                                   "Path to the report's .html file (absolute, or relative to the Vacho folder)."))],
                               month: Annotated[str | None, Field(description=(
                                   "Month the report covers, YYYY-MM (default: last month)."))] = None,
                               client: Client = None,
                               title: Annotated[str | None, Field(description=(
                                   "Title in the portal (default: Informe comercial)."))] = None,
                               dry_run: Annotated[bool, Field(description=(
                                   "True (default): check the file and send nothing."))] = True,
                               confirm: Annotated[bool, Field(description=(
                                   "Must be True, with dry_run=False, to send. Only after the user's OK."))] = False) -> dict:
        """Publish the month's business report ("Informe comercial") to the client's space in the
        CROWBAR portal, where it shows as a dropdown for that month for everyone the space is shared
        with. One per month: the same month again replaces it. The file must be a complete HTML
        document up to 3 MB with aggregates only: it is refused if it holds phone numbers or email
        addresses. Save the report as a .html file in the Vacho folder (e.g. informes/<client>_<YYYY-MM>.html),
        run this with dry_run=True, show the user the summary and send only after their OK."""
        from .report_doc import publish_doc
        return publish_doc(reg, client, file_path, month, title, dry_run, confirm)

    @mcp.tool(annotations=PUBLISH)
    @_clear_errors
    def publish_deck_notes(notes: Annotated[dict[str, str], Field(description=(
                               "Slide key -> 1-2 plain sentences (max 320 characters). Keys: numbers, daily, "
                               "platforms, plan, crm, real, attention, top, ads, next. Empty object deletes the month."))],
                           month: Annotated[str | None, Field(description=(
                               "Calendar month the analysis covers, YYYY-MM (default: last month)."))] = None,
                           client: Client = None,
                           dry_run: Annotated[bool, Field(description=(
                               "True (default): check the texts and send nothing."))] = True,
                           confirm: Annotated[bool, Field(description=(
                               "Must be True, with dry_run=False, to send. Only after the user's OK."))] = False) -> dict:
        """Publish the team's analysis for the slides of the client's monthly presentation in the
        CROWBAR portal. When the client opens the presentation for that full calendar month, each
        slide shows this text ("Análisis del equipo") instead of the portal's automatic sentence;
        `next` adds "Próximos pasos" on the closing slide. One set per month: sending again replaces it. Aggregates only:
        refused if a text holds a phone number or an email address. Write from the stored data
        (crm_funnel, data_status, the month's numbers), run with dry_run=True, show the user the
        texts and send only after their OK."""
        from .deck_notes import publish_deck_notes as send
        return send(reg, client, month, notes, None, dry_run, confirm)


def _register_notes(mcp: FastMCP, reg: Registry) -> None:
    from . import notes

    @mcp.tool(annotations=READ)
    @_clear_errors
    def suggest_notes(client: Client = None,
                      days: Annotated[int, Field(ge=14, le=400, description=(
                          "Stored days to scan, ending on the last stored day (default 60)."))] = 60) -> dict:
        """Find the days where a paid account's numbers broke (cost per result x2 or /2, daily
        spend x2 or /2 or stopped, a campaign that started or stopped with 15%+ of the spend) and,
        for each one, the changes made in the account around that day (Google Ads change history,
        last 30 days only, plus conversion actions that stopped or started counting; Meta account
        activity). Read-only; writes nothing. Each suggestion has the numbers, the evidence and a
        draft note line. Skips days an existing note already covers. Use it when the user asks for
        new team notes. Then explain each one, rewrite the draft with the cause in plain words for
        the client (never names of people or personal data), and ask which to save."""
        return notes.suggest(reg, client, days)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def list_notes(client: Client = None) -> dict:
        """The team notes in notes/<client>.txt, the ones the portal shows when they touch the range."""
        return notes.list_notes(reg, client)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def add_notes(lines: Annotated[list[str], Field(min_length=1, max_length=10, description=(
                      "Note lines exactly as the user approved them: 'YYYY-MM-DD..YYYY-MM-DD | text', "
                      "'YYYY-MM-DD.. | text', '..YYYY-MM-DD | text', 'YYYY-MM-DD | text' or '* | text'. "
                      "Max 600 characters of text."))],
                  client: Client = None) -> dict:
        """Save team notes to notes/<client>.txt on this PC (the client will read them in the
        portal after the next publish). Call it ONLY with lines the user approved in this
        conversation, word for word. If one line is bad, nothing is saved. Then offer to publish."""
        return notes.add_notes(reg, client, lines)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def meta_objectives_guide(goal: Annotated[str | None, Field(
                                  default=None, max_length=300,
                                  description="The business goal in plain words, e.g. 'more WhatsApp inquiries "
                                              "that turn into sales'")] = None,
                              objective: Annotated[str | None, Field(
                                  default=None, max_length=40,
                                  description="Only this objective, e.g. OUTCOME_LEADS or leads")] = None,
                              client: Client = None) -> dict:
        """Meta objectives guide (0.45): the 6 campaign objectives, what each is for, their destinations and
        optimizations (with what each needs: page, WhatsApp, pixel, link, app), the KPI that says it worked
        vs the diagnostic ones, and what the business must confirm. Each combo carries the objectives lab's
        latest answer from Meta ('arranca', 'rechazado' with the error code, 'requiere configuración' with the one-time fix, 'omitido') or 'por validar'.
        With goal (and the client's context file) recommend ONE objective + destination + optimization and
        its success KPI, and say if it is still 'por validar'. Follow `rule`."""
        from . import objectives
        return objectives.guide(reg, goal, client, objective)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def google_objectives_guide(goal: Annotated[str | None, Field(
                                    default=None, max_length=300,
                                    description="The business goal in plain words, e.g. 'calls and forms from "
                                                "people searching our service'")] = None,
                                only: Annotated[str | None, Field(
                                    default=None, pattern="^(awareness|brand_search|traffic|leads|sales)$",
                                    description="Only this goal")] = None) -> dict:
        """Google Ads objectives guide (0.52): per business goal (awareness, brand_search, traffic, leads,
        sales), the campaign type × bidding strategy to use in order of preference, what it needs (e.g. a
        conversion action), the KPI that says it worked and the business one. Each pick carries the Google
        lab's answer ('arranca', 'requiere configuración' with the fix, 'rechazado' with what to use instead,
        'por validar'). With goal, recommend ONE pick and its success KPI. Follow `rule`."""
        from .gads_lab import objectives_guide
        return objectives_guide(goal, only)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def objectives_plan_match(goal: Annotated[str | None, Field(
                                  default=None, max_length=300,
                                  description="The business goal in plain words; default the client's context "
                                              "file ('Qué cuenta como resultado')")] = None,
                              month: Annotated[str | None, Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$",
                                                                 description="YYYY-MM, default this month")] = None,
                              client: Client = None) -> dict:
        """Plan + objectives match (0.52), read-only: the month's media plan from the portal (budget per
        platform) and the client's goal turned into what to run on each connected platform: Meta objective ×
        destination × optimization and Google campaign type × strategy, each with the labs' answer, the success
        KPI vs the business KPI and the checks before launching. Present it per platform with its budget and
        share; give fixes before 'requiere configuración'; if `ask` is present, ask it first. Nothing is
        created: launching is a separate step after the user's yes."""
        from .match import match
        return match(reg, client, goal, month)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def age_breakdown(days: Annotated[int, Field(ge=1, le=35, description="Last N days to yesterday")] = 7,
                      platform: Annotated[Literal["meta", "google_ads"] | None, Field(default=None)] = None,
                      client: Client = None) -> dict:
        """Spend, results and cost per result by age (0.55), from the local store, against the client's target
        ages (EDADES_OBJETIVO in the client profile): how much went outside («fuera»), half inside («en parte»)
        or unknown, and the advice per platform (Meta: Advantage+ audience; Google: exclude ages). If `ask` is
        present, ask the business's age range and offer to save it. Platform results are not sales: if results
        outside are cheaper, say to check the CRM before cutting them."""
        from .ages import breakdown
        return breakdown(reg, client, days, platform)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def audience_breakdown(dimension: Annotated[Literal["age", "gender", "region"], Field(
                               description="age, gender or region (city/region where people were)")],
                           days: Annotated[int, Field(ge=1, le=35, description="Last N days to yesterday")] = 7,
                           platform: Annotated[Literal["meta", "google_ads"] | None, Field(default=None)] = None,
                           client: Client = None) -> dict:
        """Spend, results and cost per result by age, gender or region (0.56), from the local store, against the
        business's audience saved in the client profile (EDADES_OBJETIVO, GENERO_OBJETIVO, UBICACIONES_OBJETIVO):
        how much went outside and the advice per platform. If `ask` is present, ASK it first (who the business
        sells to) and offer to save the answer with save_audience_targets. Platform results are not sales: if
        results outside are cheaper, say to check the CRM before cutting them."""
        if dimension == "age":
            from .ages import breakdown as age_bd
            return age_bd(reg, client, days, platform)
        from .segments import breakdown
        return breakdown(reg, client, dimension, days, platform)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def save_audience_targets(ages: Annotated[str | None, Field(
                                  default=None, max_length=10, description="Age range, e.g. 25-45 or 25+; '' clears")] = None,
                              gender: Annotated[Literal["mujeres", "hombres", "todos"] | None, Field(default=None)] = None,
                              places: Annotated[list[str] | None, Field(
                                  default=None, description="Cities or regions where the business sells; [] clears")] = None,
                              confirm: bool = False, client: Client = None) -> dict:
        """Save who the business sells to (0.56) in the client profile: ages, gender and places. Dry run by
        default: show `in_words` and, after the user's yes, call again with confirm=true. Ask, never assume: these
        come from the user's words. Then the parte warns when spend goes outside, and a client starting from
        zero gets this audience proposed when building the month."""
        from .segments import save_targets
        return save_targets(reg, client, ages, gender, places, confirm)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def get_client_context(client: Client = None) -> dict:
        """The client's context file (clients/<client>.contexto.md on this PC): what it sells, how
        customers arrive, who answers first (a person, a bot or an AI agent), the conversation rules,
        the flows that already exist, what counts as a result and the restrictions. Call it BEFORE
        recommending anything about messages, conversations, follow-ups, flows or how the team
        answers, and follow `rule`: say what the file says about the current flow and what it does
        not; if `missing_conversation` is not empty, ask before proposing texts."""
        from . import context
        return context.read_context(reg, client)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def save_client_context(sections: Annotated[dict[str, str], Field(description=(
                                "Sections to write, by key: negocio, canales, atencion, reglas, flujos, "
                                "resultado, restricciones, notas. Short facts and rules, max 3000 characters "
                                "each. An empty string clears a section."))],
                            client: Client = None,
                            replace: Annotated[bool, Field(description=(
                                "True rewrites the file with only these sections; default False changes "
                                "only the sections given."))] = False) -> dict:
        """Save the client's context file on this PC (clients/<client>.contexto.md; the previous one
        stays as .bak). Call it ONLY with text the user approved in this conversation. Never put
        credentials or personal data of the business's customers (names, phones) in it: a text that
        looks like a credential is refused."""
        from . import context
        return context.save_context(reg, client, sections, replace)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def save_month_plan(platforms: Annotated[dict[str, float], Field(description=(
                            "Budget for the month per platform, e.g. {\"meta\": 1500, \"google_ads\": 1000}."))],
                        month: Annotated[str | None, Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$",
                                                           description="YYYY-MM, default this month")] = None,
                        total: Annotated[float | None, Field(default=None, ge=0, description=(
                            "Month total; default the sum of the platforms"))] = None,
                        currency: Annotated[str | None, Field(default=None, pattern=r"^[A-Za-z]{3}$",
                                                              description="PEN, USD, EUR...")] = None,
                        client: Client = None) -> dict:
        """Save the month's media plan on this PC (plans/<client>.mes.json), for users without the CROWBAR
        portal. Call it ONLY with amounts the user said or approved in this conversation. When the portal
        has the month, the portal wins. Changes nothing in any ad account."""
        from .month import save_plan
        return save_plan(reg, client, platforms, month, total, currency)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def save_month_proposal(lines: Annotated[list[dict], Field(description=(
                                "What to run, one item per line: {\"platform\": \"meta\" | \"google_ads\", \"combo\": "
                                "<suggestions[].id from objectives_plan_match>, \"budget\": number, \"note\": short "
                                "text}. Max 12."))],
                            month: Annotated[str | None, Field(default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$",
                                                               description="YYYY-MM, default this month")] = None,
                            goal: Annotated[str | None, Field(default=None, max_length=300,
                                                              description="The goal in the user's words")] = None,
                            client: Client = None) -> dict:
        """Save the month's proposal the user approved (plans/<client>.propuesta.json): the combinations
        from objectives_plan_match with their budget. Call it ONLY after the user's yes to that proposal in
        this conversation. Creates nothing in any ad account: launching is a separate step."""
        from .month import save_proposal
        return save_proposal(reg, client, lines, month, goal)


Month = Annotated[str | None, Field(description="YYYY-MM; default this month")]


Tab = Annotated[str | None, Field(default=None, max_length=90,
                                  description="Sheet tab name; default TRACKER_TAB (the team's tab)")]


class AudienceSpec(BaseModel):
    countries: list[str] | None = Field(default=None, description="2-letter country codes, e.g. [\"PE\"]")
    places: list[str] | None = Field(default=None, description="Cities or regions by name, e.g. [\"Lima\", \"Arequipa\"]")
    radius_km: float | None = Field(default=None, ge=1, le=80, description="Radius around each city")
    age_min: int | None = Field(default=None, ge=18, le=65)
    age_max: int | None = Field(default=None, ge=18, le=65, description="65 = 65 and over")
    gender: Literal["todos", "mujeres", "hombres"] | None = None
    interests: list[str] | None = Field(default=None, description="Interests in the user's words, e.g. [\"yoga\"]")
    advantage_audience: bool | None = Field(default=None, description=(
        "Advantage+ audience: true = Meta may go beyond ages/gender/interests; false = strict; default: the client's "
        "preference, else ask"))


class BriefAnswers(BaseModel):
    mode: Literal["copy", "target"] = Field(description="copy: copy an ad set; target: use an existing one")
    source_adset_id: str | None = Field(default=None, pattern=r"^\d{5,25}$")
    target_adset_id: str | None = Field(default=None, pattern=r"^\d{5,25}$")
    adset_name: str | None = Field(default=None, max_length=300, description="Name of the copy")
    daily_budget: float | None = Field(default=None, gt=0, description="Copy's daily budget, account currency")
    previous: Literal["pause", "keep"] = Field(default="keep",
                                               description="What happens to the source ad set when the new one starts")
    ig_user_id: str | None = Field(default=None, pattern=r"^\d{5,25}$", description="Default Instagram identity")
    row_identity: dict[str, str] = Field(default_factory=dict,
                                         description="{row in the launch tab: Instagram id} for pieces with another identity")
    end: str | None = Field(default=None, description="YYYY-MM-DD, default month end")
    whatsapp_number: str | None = Field(default=None, max_length=20,
                                        description="WhatsApp number the new ad set sends to, e.g. +51900500500")
    over_plan_reason: str | None = Field(default=None, max_length=300,
                                         description="Only if the user accepts passing the Meta plan")
    notes: str | None = Field(default=None, max_length=500)


class ReviewEdit(BaseModel):
    row: int = Field(ge=1, description="Row number in the team's tab (from read_tracker)")
    texts: list[str] | None = Field(default=None, max_length=5, description="Corrected primary texts")
    titles: list[str] | None = Field(default=None, max_length=5, description="Titles (headlines)")
    why: str = Field(default="", max_length=500, description="Short reason, e.g. 'typo; 3rd person'")


def _register_tracker(mcp: FastMCP, reg: Registry) -> None:
    @mcp.tool(annotations=READ)
    @_clear_errors
    def read_tracker(month: Month = None, client: Client = None, tab: Tab = None) -> dict:
        """The month's rows of the client's trafficker sheet (TRACKER_SHEET_ID): asset name as it will
        show in Meta, texts, titles, status, Vacho's checks (empty or repeated copy, missing piece, copy
        sensitive for health ads). Use it to review copy (typos, policy) before launching. Fixes go to a
        review tab (tracker_review_month) or to 'Notas Vacho' (tracker_note); never edit the team's
        columns. tab: read another tab, e.g. Vacho's review tab."""
        from .launch import read_tracker as rt
        return rt(reg, client, month, tab=tab)


Level = Literal["campaign", "adset", "ad"]


class CopyRule(BaseModel):
    when: str | None = Field(default=None, max_length=200, description="If a text or title says this (e.g. 40%)")
    needs: str | None = Field(default=None, max_length=200, description="It must also say this; alternatives with |")
    never: str | None = Field(default=None, max_length=200, description="Words this client never uses")


class AdTextItem(BaseModel):
    ad_id: str = Field(pattern=r"^\d{5,25}$")
    texts: list[str] | None = Field(default=None, max_length=5, description="New primary texts (all of them)")
    titles: list[str] | None = Field(default=None, max_length=5, description="New titles (all of them)")


class RenameItem(BaseModel):
    id: str = Field(pattern=r"^\d{5,25}$")
    new_name: str = Field(min_length=1, max_length=400)


def _register_naming(mcp: FastMCP, reg: Registry) -> None:
    @mcp.tool(annotations=READ)
    @_clear_errors
    def naming_suggest(level: Level = "adset", client: Client = None) -> dict:
        """Infer the client's Meta naming convention from the newest names, e.g.
        'Social {MES} AON | Wave{n} | {texto} | Q{T}{AAAA} {MES3}', with how many names follow it and which
        do not. Show it to the user; if they approve (or edit it), save it with naming_save."""
        from .naming import suggest
        return suggest(reg, client, level)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def naming_save(template: Annotated[str, Field(min_length=1, max_length=300)], level: Level = "adset",
                    client: Client = None) -> dict:
        """Save the approved naming convention for the client on this PC. Placeholders: {MES} {Mes} {mes}
        {MES3} {n} {T} {AAAA} {texto}. Used by name audits, the launch preflight and copy names."""
        from .naming import save
        return save(reg.configs.root, reg.settings(client).client, level, template)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def audit_names(level: Level = "adset", only_active: bool = True, client: Client = None) -> dict:
        """Name problems in the Meta account: repeated names, two different months in one name, '- Copia'
        leftovers, double spaces, names outside the saved convention; each with a proposed fix. Show a
        short table; with the user's yes, apply the fixes with rename_meta_objects (dry run first)."""
        from .naming import audit
        return audit(reg, client, level, only_active)


def _register_launch(mcp: FastMCP, reg: Registry) -> None:
    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def tracker_note(row: Annotated[int, Field(ge=1, description="Sheet row number (from read_tracker)")],
                     note: Annotated[str, Field(min_length=1, max_length=500)],
                     month: Month = None, client: Client = None, tab: Tab = None) -> dict:
        """Write a proposal or comment in the tracker's 'Notas Vacho' column for one row of the month
        (needs TRACKER_WRITE=true). Only Vacho's column changes; say what you wrote."""
        from datetime import datetime
        from zoneinfo import ZoneInfo
        from .launch import write_note
        s = reg.settings(client)
        m = month or datetime.now(ZoneInfo(s.timezone)).strftime("%Y-%m")
        return write_note(reg, client, m, row, note, tab=tab)

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def tracker_review_month(month: Annotated[str, Field(description="YYYY-MM")],
                             edits: Annotated[list[ReviewEdit], Field(
                                 max_length=60, description="One entry per row you changed. Rows not listed "
                                                            "are copied with the team's texts.")],
                             tab_name: Tab = None, replace: bool = False, client: Client = None) -> dict:
        """Copy the month's rows of the tracker to a NEW tab (default "<Mes> <AAAA> · Vacho") with your
        corrected texts and titles. Every status in the new tab is 'Inactivo'; the original texts and the
        reason for each change stay in their own columns. The team's tab is only read, never changed.
        Base each text on the team's (keep its idea, tone and emojis): fix typos, remove repeats, rewrite
        health copy that implies you know the person's condition in third person, no promises. Titles:
        up to 5, short (about 40 characters). replace=true rewrites an existing review tab (only that tab).
        Show the user what changed before launching; launch with launch_meta_month(tab=<new tab>)."""
        from .launch import review_tab
        return review_tab(reg, client, month, [e.model_dump() for e in edits], tab_name, replace)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def launch_brief(month: Annotated[str, Field(description="YYYY-MM")], client: Client = None,
                     tab: Tab = None, source_adset_id: Annotated[str | None, Field(
                         default=None, pattern=r"^\d{5,25}$",
                         description="Prefill from this ad set instead of guessing")] = None) -> dict:
        """Implementation brief, prefilled: the ad set Vacho would copy (ABO/CBO, objective, optimization,
        budget, status), the Meta plan from the portal vs spend so far and the daily budget that fits,
        identities connected to the ad account, conversion numbers in the tracker, dates, ads ready, plus
        the few questions left and warnings. Show it as a short brief and ask ONLY the questions; never a
        long form. Then save the answers with launch_brief_save. Read only."""
        from .brief import draft
        return draft(reg, client, month, tab=tab, source_adset_id=source_adset_id)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def launch_brief_save(month: Annotated[str, Field(description="YYYY-MM")], answers: BriefAnswers,
                          client: Client = None) -> dict:
        """Save the month's implementation brief on this PC after the user answered. Checks the ad set is
        the client's, the budget (copy only, ABO, at most 3x the source) and contrasts with the Meta plan:
        if the month would pass the plan by >5% it refuses unless the user gives over_plan_reason.
        launch_meta_month then uses it (ad set, name, daily budget of the copy, end date, identities).
        Writes nothing to Meta."""
        from .brief import save
        return save(reg, client, month, answers.model_dump())

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def launch_meta_month(month: Month = None, reason: Reason = "", client: Client = None,
                          dry_run: bool = True, confirm: bool = False, tab: Tab = None,
                          source_adset_id: Annotated[str | None, Field(
                              default=None, pattern=r"^\d{5,25}$",
                              description="Copy this ad set (instead of last month's found by name)")] = None,
                          adset_name: Annotated[str | None, Field(
                              default=None, max_length=300, description="Name for the copied ad set")] = None,
                          target_adset_id: Annotated[str | None, Field(
                              default=None, pattern=r"^\d{5,25}$",
                              description="Put the ads in this existing ad set (no copy)")] = None,
                          new_adset: Annotated[bool, Field(
                              description="Create a new ad set when this month's one sends to another WhatsApp "
                                          "number than the brief's (Meta locks the number once created)")] = False,
                          line: Annotated[int | None, Field(
                              default=None, ge=1, le=12,
                              description="Line of the month's proposal when it has several for Meta; rows go by the "
                                          "tracker's «Línea» column (empty = 1)")] = None,
                          rehearse: Annotated[bool, Field(
                              description="Dry run only: Meta checks the ad set and every creative (validate_only) "
                                          "through the same code that creates them; creates nothing")] = False
                          ) -> dict:
        """Launch the month's Meta ads from the tracker. dry_run=True (default): checks every row and
        shows the plan (ad set to copy and its new name, ads to create), writes nothing. Executing
        (dry_run=False, confirm=True, reason) copies last month's ad set (paused, renamed to this month),
        downloads each piece from Drive, uploads it and creates every ad PAUSED, then fills Vacho's columns
        in the tracker (status, preview link, platform name, notes). It never activates anything: a person
        reviews the previews and turns the ads on in Ads Manager. Running it again resumes, no duplicates.
        tab: launch from another tab (e.g. Vacho's review tab), with its texts and titles.
        Ad set: by default Vacho copies last month's (found by the month in its name). If it is not found,
        the report lists adset_candidates: ask the user which one, then pass source_adset_id (+ adset_name,
        following the account's naming) to copy it, or target_adset_id to use an existing ad set. Both must
        be in the client's ad account.
        WhatsApp number: Meta locks it once the ad set exists, so Vacho sets the brief's number when it creates
        the ad set (creating instead of copying when the source sends elsewhere). If this month's ad set already
        sends to another number, the preflight blocks; new_adset=True creates a new one (the old stays paused
        for the user to delete in Ads Manager).
        0.61: `access` (permissions, checked before any upload), `rehearsal` (rehearse=True: run it before asking
        for the yes), `last_month_style` and the client's text rules (launch_rules) come in the dry run;
        `comparison` with last month at the end. It waits by itself when Meta limits the account, and launch_stop
        ends it safely. Review the ads here or by their preview links: opening one in Meta's editor creates a draft
        over it."""
        from .launch import run
        return run(reg, client, month, execute=not dry_run, confirm=confirm, reason=reason, tab=tab,
                   source_adset_id=source_adset_id, adset_name=adset_name, target_adset_id=target_adset_id,
                   new_adset=new_adset, line=line, rehearse=rehearse and dry_run)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def launch_access(client: Client = None) -> dict:
        """Can Vacho create this client's ads? (0.61) Checks, before any upload: switches and ids in the .env, the ad
        account's state, that the write user may advertise with the Page, Instagram, and a test ad that Meta only
        reviews (catches an app still in development mode). Creates nothing. For each `error`, give the user its
        `link` and `steps` in order; a Page in another portfolio is shared, never moved. Run it first in a launch,
        and the first time with each client."""
        from .launch_access import check
        return check(reg, client)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def launch_stop() -> dict:
        """Stop the launch or bulk text change that is running (0.61), also one left alive after closing its window.
        It ends before the next write; what was created stays paused and saved, and running it again resumes without
        duplicates. Use it as soon as the user says stop."""
        from .launch_guard import stop
        return stop(reg.configs.root)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def launch_rules(rules: Annotated[list[CopyRule] | None, Field(
                         default=None, max_length=40, description="Replaces the client's whole list; empty = only read")] = None,
                     one_title: Annotated[bool | None, Field(
                         default=None, description="One title per ad, never repeated in the month or in recent ads (teams "
                                                   "that recognise the ad by its title)")] = None,
                     adset_id: Annotated[str | None, Field(
                         default=None, pattern=r"^\d{5,25}$",
                         description="Last month's ad set: also returns how its texts were written")] = None,
                     client: Client = None) -> dict:
        """The client's rules for ad texts (0.61): «if it says X it must say Y», «never say Z», one title per ad. They
        are checked by themselves in launch_meta_month and meta_update_ad_texts and stop any ad that breaks them. With
        adset_id it also reads last month's style: usual parts (place, check list, until when, call to action,
        conditions), a model text, the titles used and the WhatsApp greeting. Write new texts following it. Save a
        rule only after the user approves it in words. Saved on this PC only."""
        from .copy_rules import tool
        return tool(reg, client, None if rules is None else [r.model_dump(exclude_none=True) for r in rules], one_title,
                    adset_id)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def launch_compare(month: Month = None, client: Client = None,
                       new_adset_id: Annotated[str | None, Field(default=None, pattern=r"^\d{5,25}$")] = None,
                       old_adset_id: Annotated[str | None, Field(default=None, pattern=r"^\d{5,25}$")] = None) -> dict:
        """The month's new Meta ad set against the one it came from (0.61): audience, optimisation, destination, bid,
        attribution, Page, Instagram, button, WhatsApp greeting and automatic enhancements. `different` is all there is
        to review; also counts ads, paused ones and repeated titles. Read only. Without ids it uses the last launch."""
        from .launch_compare import tool
        return tool(reg, client, month, new_adset_id, old_adset_id)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def creative_audio(month: Month = None, client: Client = None,
                       folder: Annotated[str | None, Field(
                           default=None, max_length=400,
                           description="Folder with videos, or one video, on this PC; default: the month's pieces folder")] = None,
                       model: Annotated[Literal["rapido", "normal", "preciso"], Field(
                           description="normal suits most ads; preciso is slower, for noisy audio or heavy accents")] = "normal",
                       wait_seconds: Annotated[int, Field(ge=0, le=50)] = 40) -> dict:
        """What is SAID in the client's ad videos (0.62): Whisper runs on this PC and returns, per video, the text,
        its timeline, what is said in the first 3 seconds, the last words, pace and language, plus the client's
        text rules (launch_rules) applied to the speech. Each video also carries `results` (0.63): what the ads with
        that file name did in the month (spend, results in their unit, cost per result) and, when at least 2 videos
        have 5+ results in the same unit, `vs_average`. Never name a winner when `compare` is null or a video says
        «muestra chica», and always pass on the note: cost also depends on audience, budget and days live. Use it for the creative analysis:
        does the hook name the problem, is the offer or the call to action spoken, does the speech say the same as
        the ad text. Speech only: not music or tone, and names or brands may be misheard, so say «según la
        transcripción». It reads in the background: if `pending` comes back, tell the user it is still reading
        and call again in a minute (nothing is read twice). The first time it downloads the speech model; the
        videos never leave the PC."""
        from .audio import tool
        return tool(reg, client, month, folder, model, wait_seconds)

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def launch_meta_structure(month: Month = None, reason: Reason = "", client: Client = None,
                              dry_run: bool = True, confirm: bool = False,
                              line: Annotated[int | None, Field(
                                  default=None, ge=1, le=12,
                                  description="Which Meta line of the month's proposal (1, 2…); asked if several")] = None,
                              source_adset_id: Annotated[str | None, Field(
                                  default=None, pattern=r"^\d{5,25}$",
                                  description="Last month's ad set to compare with and copy targeting from "
                                              "(default: the brief's, or the one found by the month's name)")] = None,
                              campaign_name: Annotated[str | None, Field(default=None, max_length=300)] = None,
                              adset_name: Annotated[str | None, Field(default=None, max_length=300)] = None,
                              whatsapp_number: Annotated[str | None, Field(
                                  default=None, pattern=r"^\+?\d{8,15}$",
                                  description="WhatsApp Business number linked to the page, for WhatsApp destinations "
                                              "(default: last month's ad set's)")] = None,
                              pixel_id: Annotated[str | None, Field(
                                  default=None, pattern=r"^\d{5,25}$",
                                  description="Pixel (dataset) for website conversions (default: last month's)")] = None,
                              country: Annotated[str | None, Field(
                                  default=None, pattern=r"^[A-Za-z]{2}$",
                                  description="Country when there is no ad set to copy targeting from")] = None,
                              audience: Annotated[AudienceSpec | None, Field(
                                  default=None, description="A new audience from the user's words (client from zero, or "
                                                            "on purpose); default: last month's ad set's")] = None,
                              advantage_audience: Annotated[bool | None, Field(
                                  default=None, description="Advantage+ audience on (true) or off (false: ages, gender "
                                                            "and interests are strict); default: the client's "
                                                            "META_ADVANTAGE_AUDIENCE, else as copied")] = None
                              ) -> dict:
        """The month's Meta structure from the approved proposal (0.54), before launch_meta_month. Compares the
        proposal's Meta line (objective × destination × optimization) with last month's ad set: if they match,
        nothing new is needed (`match`: copy as always). If not, plans a NEW campaign + ad set with the approved
        combination (targeting copied from last month's ad set, the line's budget over the days left, ABO).
        dry_run=True (default): Meta validates the campaign and the ad set (validate_only) and nothing is
        created; show `plan`, `meta_check` (with `fix` when Meta asks for a setup) and the lab's word.
        Audience: with history, show `audience_found` (en_palabras) and ask «¿esta audiencia u otra?»; from zero,
        ask who to reach (meta_audience_preview). If `advantage_ask` is present, ask on/off with its risks and pass
        the answer as advantage_audience. Say `warnings` (e.g. ages are only suggestions with Advantage+ on).
        Executing (dry_run=False, confirm=True, reason, after the user's yes): creates both PAUSED and makes it
        this month's ad set, so launch_meta_month puts the tracker's ads there. Never activates anything.
        If `ask` is present, ask it; if `missing` is present, get those values first."""
        from .launch_structure import build
        return build(reg, client, month, line, execute=not dry_run, confirm=confirm, reason=reason,
                     source_adset_id=source_adset_id, campaign_name=campaign_name, adset_name=adset_name,
                     whatsapp_number=whatsapp_number, pixel_id=pixel_id, country=country,
                     audience=audience.model_dump(exclude_none=True) if audience else None,
                     advantage_audience=advantage_audience)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def meta_audience_preview(audience: Annotated[AudienceSpec, Field(description="The audience in the user's words")],
                              client: Client = None) -> dict:
        """Audience from the user's words (0.54), read-only: places and interests looked up with Meta's targeting
        search (best match used, alternatives shown), ages and gender, plus Meta's size estimate. Creates nothing.
        Use it when the user describes who to reach («mujeres de 25 a 45 en Lima que les interesa el yoga») or a
        client starts from zero; show it in plain words with `alternatives` and `not_found`, then pass the same
        audience to launch_meta_structure once the user agrees."""
        from .audience import preview
        return preview(reg, client, audience.model_dump(exclude_none=True))


    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def launch_meta_boost(month: Month = None, reason: Reason = "", client: Client = None,
                          dry_run: bool = True, confirm: bool = False,
                          tab: Annotated[str, Field(max_length=100, description="Tracker tab with the posts")] =
                          "Boost orgánico",
                          source_adset_id: Annotated[str | None, Field(
                              default=None, pattern=r"^\d{5,25}$", description="Boost ad set to copy")] = None,
                          target_adset_id: Annotated[str | None, Field(
                              default=None, pattern=r"^\d{5,25}$", description="Existing ad set to use")] = None,
                          adset_name: Annotated[str | None, Field(default=None, max_length=300)] = None,
                          daily_budget: Annotated[float | None, Field(default=None, gt=0, le=100000)] = None,
                          per_post: Annotated[bool, Field(
                              description="One ad set per row (copies of source_adset_id); daily_budget is "
                                          "then the total, split evenly")] = False,
                          adset_template: Annotated[str | None, Field(
                              default=None, max_length=200,
                              description="Name of each ad set with per_post: {MES} {Mes} {MES3} {T} {AAAA} "
                                          "{asset}. Default 'Boost {MES} | ThruPlay | {asset} | Q{T}{AAAA} "
                                          "{MES3}'")] = None
                          ) -> dict:
        """Boost the month's organic posts from the tracker's "Boost orgánico" tab (Mes, Objetivo, Nombre de
        Asset, Fecha de Finalización, Red social, Link post): each row becomes an ad that uses the post
        already published on the Page or Instagram (its likes and comments stay), in the month's boost ad set
        (video views/engagement), always PAUSED. dry_run=True (default) resolves every link to its post and
        shows the ad set plan; executing (dry_run=False, confirm=True, reason) copies last month's boost ad
        set (or uses target_adset_id), optionally sets daily_budget, and creates the ads. Re-running resumes
        without duplicates. Nothing is activated and the team's tab is never written.
        report["diagnostics"] lists Meta's own errors when a post cannot be found (permissions, wrong page).
        per_post=True: one ad set per row, each a copy of source_adset_id (e.g. a ThruPlay ad set of last
        month's boost campaign) named with adset_template, daily_budget split evenly."""
        from .boost import run
        return run(reg, client, month, execute=not dry_run, confirm=confirm, reason=reason, tab=tab,
                   source_adset_id=source_adset_id, target_adset_id=target_adset_id, adset_name=adset_name,
                   daily_budget=daily_budget, per_post=per_post, adset_template=adset_template)

def _register_writes(mcp: FastMCP, reg: Registry) -> None:
    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def rename_meta_objects(level: Level, items: Annotated[list[RenameItem], Field(min_length=1, max_length=200)],
                            reason: Reason = "", client: Client = None, dry_run: bool = True,
                            confirm: bool = False) -> dict:
        """Rename Meta campaigns, ad sets or ads in bulk. Only the name changes (Meta does not restart
        learning for a rename). dry_run=True (default) shows before → after, repeated names and whether
        each follows the saved convention. Executing needs dry_run=False, confirm=True and a reason; every
        rename goes to the changelog; ids must be in the client's ad account."""
        from .naming import rename
        return rename(reg, client, level, [i.model_dump() for i in items], execute=not dry_run,
                      confirm=confirm, reason=reason)

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def meta_update_ad_texts(items: Annotated[list[AdTextItem], Field(min_length=1, max_length=100)],
                             mode: Literal["version", "swap"] = "version", reason: Reason = "",
                             client: Client = None, dry_run: bool = True, confirm: bool = False) -> dict:
        """Change titles and/or texts of ads that already exist. Meta cannot edit a creative, so Vacho
        makes a new one with the same video/image, page, identity, button and opt-outs. mode='version'
        (default, recommended): new ad '<name> v2' in the same ad set, PAUSED; the old ad keeps its history.
        mode='swap': the same ad gets the new creative; it goes back to review and may restart learning
        (say so before asking). dry_run=True shows before → after and health-copy warnings.
        0.61: up to 100 ads; the ones that already say it are skipped, and the same list run again after a cut only
        does what is missing. `blocked`: breaks the client's text rules (launch_rules), nothing runs until fixed."""
        from .adversion import run
        return run(reg, client, [i.model_dump() for i in items], mode, execute=not dry_run, confirm=confirm,
                   reason=reason)

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def meta_set_status(entity_type: Literal["campaign", "adset", "ad"], entity_id: str,
                        status: Literal["ACTIVE", "PAUSED"], reason: Reason = "",
                        client: Client = None, dry_run: bool = True, confirm: bool = False) -> dict:
        """Pause or activate a Meta campaign, ad set or ad. dry_run=True (default) shows
        before/after without changing anything. Executing needs dry_run=False AND confirm=True
        AND a reason. Deleting/archiving is impossible by design. `ended_warning`: it is past its end date and will
        not spend even if ACTIVE; offer meta_set_schedule."""
        return tools.meta_set_status(reg, entity_type, entity_id, status, client, dry_run,
                                     confirm, reason)

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def meta_set_daily_budget(entity_type: Literal["campaign", "adset"], entity_id: str,
                              new_daily_budget: Annotated[float, Field(
                                  gt=0, description="New daily budget in account currency, "
                                                    "e.g. 150.50")],
                              reason: Reason = "", client: Client = None, dry_run: bool = True,
                              confirm: bool = False,
                              override_limit: Annotated[bool, Field(
                                  description="Pass the daily limit for THIS change only, after the user said yes to "
                                              "this exact amount. Never on your own initiative")] = False,
                              confirm_high_risk: Annotated[bool, Field(
                                  description="The user's second yes, asked again after showing them the risk (over "
                                              "+50%, or no plan saved for the month)")] = False) -> dict:
        """Change a Meta daily budget. Increases are capped at +20% a day vs the start-of-day budget; cuts apply at
        once. dry_run=True by default; executing needs dry_run=False, confirm=True and a reason.
        More than +20% in one go (0.61): first offer meta_ramp_budget (a step a day, no learning restart). If the
        user still wants it today, dry run with override_limit=True and show them `risk`, `month_in_words` and the
        before → after; execute only with their yes to that amount (risk.second_confirmation: ask twice). It is
        refused if the month would go over its approved plan. Show `warnings` (e.g. the ad set already ended)."""
        return tools.meta_set_daily_budget(reg, entity_type, entity_id, new_daily_budget, client,
                                           dry_run, confirm, reason, override_limit, confirm_high_risk)

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def meta_set_schedule(adset_id: Annotated[str, Field(pattern=r"^\d{5,25}$")],
                          end: Annotated[str | None, Field(
                              description="New end, YYYY-MM-DD (until 23:59) or YYYY-MM-DD HH:MM, ad account time")] = None,
                          start: Annotated[str | None, Field(
                              description="New start, same format; only if it has not started yet")] = None,
                          reason: Reason = "", client: Client = None, dry_run: bool = True, confirm: bool = False,
                          over_plan_ok: Annotated[bool, Field(
                              description="The user said yes to going over the month's plan with these dates")] = False
                          ) -> dict:
        """Dates of an existing Meta ad set (0.61): move its end, or its start if it has not begun. Use it when an ad
        set is ACTIVE but past its end date (it spends nothing), to extend it, or to leave a stop date: Meta applies
        the date by itself, so it works with the PC off. dry_run=True (default) shows before → after, the month's
        projection against the plan and warnings; an ACTIVE ad set that had ended starts spending again at once, so
        say it before asking. Executing needs dry_run=False, confirm=True and a reason."""
        return tools.meta_set_schedule(reg, adset_id, end, start, client, dry_run, confirm, reason, over_plan_ok)

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def meta_ramp_budget(entity_type: Literal["campaign", "adset"], entity_id: str,
                         target_daily_budget: Annotated[float, Field(
                             gt=0, description="Daily budget to reach, account currency, e.g. 100")],
                         reason: Reason = "", client: Client = None, dry_run: bool = True,
                         confirm: bool = False) -> dict:
        """Take a Meta daily budget up to a target in daily steps of the limit (55 → 66 → 79 → 95 → 100), without a
        chat open (0.61): the first step now, one more each morning with Vacho's daily task. It stops by itself if
        someone else changes that budget, if a step would break the month's plan, or after 3 days off.
        dry_run=True (default) shows every step and the month's projection. Executing needs confirm and a reason."""
        from .agenda import ramp
        return ramp(reg, client, entity_type, entity_id, target_daily_budget, dry_run=dry_run, confirm=confirm,
                    reason=reason)

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def meta_schedule_status(entity_type: Literal["campaign", "adset", "ad"],
                             entity_ids: Annotated[list[str], Field(min_length=1, max_length=20)],
                             status: Literal["ACTIVE", "PAUSED"],
                             at: Annotated[str, Field(description="YYYY-MM-DD HH:MM, ad account time")],
                             back_at: Annotated[str | None, Field(
                                 description="When to do the opposite (e.g. back on after a holiday)")] = None,
                             reason: Reason = "", client: Client = None, dry_run: bool = True,
                             confirm: bool = False) -> dict:
        """Turn on or pause Meta objects at a date and time, and optionally back (a holiday), without a chat open
        (0.61). It runs from the user's PC, which must be on around that time; say so. For a plain stop date prefer
        meta_set_schedule: Meta applies it even with the PC off. dry_run=True (default) shows what it would save;
        saving needs dry_run=False, confirm=True and a reason."""
        from .agenda import at_time
        return at_time(reg, client, entity_type, entity_ids, status, at, back_at=back_at, dry_run=dry_run,
                       confirm=confirm, reason=reason)

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def meta_agenda(cancel_id: Annotated[str | None, Field(
            description="Id of a pending change to cancel; empty = only list")] = None, client: Client = None) -> dict:
        """Meta changes saved for later (0.61): stepped budget increases and timed on/off. Lists the pending ones and
        the last ones done, stopped or missed with the reason; cancel_id cancels one (the budget or status stays as it
        is now)."""
        from . import agenda
        return agenda.cancel(reg, client, cancel_id) if cancel_id else agenda.listing(reg, client)


KW = Annotated[list[str], Field(min_length=1, max_length=20, description="1-20 keyword texts, no brackets.")]


LabObjectives = Annotated[list[str] | None, Field(
    default=None, max_length=6, description="Objectives to try, e.g. ['OUTCOME_LEADS'] or ['leads']; default all")]


def _register_lab(mcp: FastMCP, reg: Registry) -> None:
    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def meta_lab_run(objectives: LabObjectives = None,
                     mode: Annotated[str, Field(pattern="^(validar|crear)$", description=(
                         "validar (default): Meta checks each ad set and creates none; crear: creates them PAUSED "
                         "and reads back what Meta stored"))] = "validar",
                     reason: Reason = "", client: Client = None, dry_run: bool = True, confirm: bool = False) -> dict:
        """Objectives lab (0.45): try each objective × destination × optimization of the guide on a TEST ad
        account and record what Meta answers. Only for a client with META_LAB_ENABLED=true whose ad account
        never spent and has no payment method, or whose Meta spending limit leaves at most META_LAB_LIVE_CAP
        (checked every time). dry_run=True (default) shows the plan and
        which combos are skipped for a missing prerequisite. Executing (dry_run=False, confirm=True, reason)
        creates one PAUSED campaign per objective and validates (or creates PAUSED) the ad sets; nothing is
        ever activated and there are no ads. Show the plan and get a yes before executing."""
        from . import lab
        return lab.run(reg, client, objectives, mode, execute=not dry_run, confirm=confirm, reason=reason)

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def meta_lab_archive(reason: Reason = "", client: Client = None, dry_run: bool = True,
                         confirm: bool = False) -> dict:
        """Archive the campaigns and ad sets the objectives lab created (only those, listed in its file; ad sets
        first). Same lab-client and account checks. dry_run=True (default) lists them; archive with
        dry_run=False, confirm=True and a reason after the user says yes."""
        from . import lab
        return lab.archive(reg, client, execute=not dry_run, confirm=confirm, reason=reason)


    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def google_lab_run(types: Annotated[list[str] | None, Field(default=None, max_length=4, description=(
                           "Campaign types to try: search, display, pmax, demand_gen, video, shopping; default all"))] = None,
                       mode: Annotated[str, Field(pattern="^(validar|crear)$", description=(
                           "validar (default): Google checks budget + campaign and creates nothing; crear: "
                           "creates them PAUSED and reads back what Google stored"))] = "validar",
                       reason: Reason = "", client: Client = None, dry_run: bool = True,
                       confirm: bool = False) -> dict:
        """Google Ads lab (0.51): try each campaign type × bidding strategy on a Google Ads TEST account and
        record what Google answers. Only for a client with GOOGLE_ADS_LAB_ENABLED=true whose account Google
        reports as test_account (checked every time; test accounts never serve nor spend). dry_run=True
        (default) shows the plan; executing (dry_run=False, confirm=True, reason) validates (or creates PAUSED)
        one budget + campaign per combo, with no ad groups or ads. Show the plan and get a yes first."""
        from . import gads_lab
        return gads_lab.run(reg, client, types, mode, execute=not dry_run, confirm=confirm, reason=reason)

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def google_lab_prepare(reason: Reason = "", client: Client = None, dry_run: bool = True,
                           confirm: bool = False) -> dict:
        """One-time setup of the Google lab's TEST account: create a test conversion action, so conversion and
        value bidding can be tried (Google refuses them without one). Does nothing if one is already enabled.
        Same lab-client and test-account checks; dry_run=True shows it; create after the user's yes."""
        from . import gads_lab
        return gads_lab.prepare(reg, client, execute=not dry_run, confirm=confirm, reason=reason)

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def google_lab_archive(reason: Reason = "", client: Client = None, dry_run: bool = True,
                           confirm: bool = False) -> dict:
        """Remove the campaigns the Google lab created in mode crear (only those, listed in its file). Same
        lab-client and test-account checks. dry_run=True lists them; remove after the user's yes."""
        from . import gads_lab
        return gads_lab.archive(reg, client, execute=not dry_run, confirm=confirm, reason=reason)

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def meta_lab_live(combos: Annotated[list[str] | None, Field(default=None, max_length=4, description=(
                          "Combo ids from the live test list; default all of them"))] = None,
                      reason: Reason = "", client: Client = None, dry_run: bool = True,
                      confirm: bool = False) -> dict:
        """Live test of the objectives lab (0.50): real ads for 24 h on the lab ad account (one campaign, ad set
        and ad per combo: reach, website traffic, Messenger conversations, website leads), to confirm review,
        delivery and results. Needs META_LAB_LIVE_CAP in the lab profile and the account's Meta spending limit
        leaving at most that much; lifetime budgets that fit in it; one live test at a time. This SPENDS MONEY:
        show the plan (dry_run=True, default), say the maximum total, and run with dry_run=False, confirm=True
        and a reason only after the user says yes."""
        from . import lab_live
        return lab_live.run(reg, client, combos, execute=not dry_run, confirm=confirm, reason=reason)

    @mcp.tool(annotations=READ)
    @_clear_errors
    def meta_lab_live_status(client: Client = None) -> dict:
        """Read-only: the last live test of the lab: Meta's review, delivery (impressions, reach, clicks, spend)
        and results per combo, with a verdict (entregó, rechazado en revisión, en revisión, sin entrega)."""
        from . import lab_live
        return lab_live.status(reg, client)


def _register_free_roam(mcp: FastMCP, reg: Registry) -> None:
    """Free Roam ***** EXPERIMENTAL *****: budget + keywords inside the monthly media plan."""

    @mcp.tool(annotations=LOCAL)
    @_clear_errors
    def set_media_plan(month: Annotated[str, Field(description="YYYY-MM")],
                       lines: Annotated[list[dict], Field(description=(
                           "One per platform/campaign type: {name, platform: google_ads|meta, channel: "
                           "SEARCH|PERFORMANCE_MAX|DEMAND_GEN|DISPLAY|VIDEO|SHOPPING (Google), campaign_ids?: "
                           "[ids], budget: monthly max in account currency, target_cpl: number or "
                           "'since_launch', mode: 'deliver' (spend the whole plan, default) or 'efficiency' "
                           "(best CPL; may not spend it all)}"))],
                       currency: Annotated[str, Field(description="ISO code of the plan, e.g. PEN")],
                       client: Client = None, notes: str = "",
                       context: Annotated[dict | None, Field(description=(
                           "Business context: {about: what the client sells / who the customer is, "
                           "protect: [terms never to negate or pause, e.g. services they offer], "
                           "block: [terms never to add as keywords, e.g. services they don't offer], "
                           "negative_words: [words negated by intent as PHRASE campaign negatives whatever "
                           "they spent, e.g. empleo, gratis, curso; only with a search term containing them in "
                           "30 days, never if those terms converted or brought GA4 contacts; the user approves "
                           "this list, take candidates from the report's suggested negatives], "
                           "contact_events: {GA4 key event: weight 0-1} for contacts Google Ads does not "
                           "count, e.g. {\"whatsapp_click\": 0.3}; never the event Ads already imports. "
                           "They only protect terms/keywords from being negated or paused and show cost "
                           "per contact; they never raise budgets}"))] = None
                       ) -> dict:
        """Save the client's media plan for a month on this PC (plans/<client>.json). Free Roam
        never spends past it. Read the user's plan back to them and confirm before saving; ask
        about anything missing (monthly cap, target CPL) and about the business context (services
        offered and not offered) instead of guessing."""
        return tools.set_media_plan(reg, month, lines, currency, client, notes, context)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def get_media_plan(month: Annotated[str | None, Field(description="YYYY-MM; default this month")] = None,
                       client: Client = None) -> dict:
        """The media plan for a client and month: Free Roam's lines (`plan`, null if none) and the plan per
        platform from the portal (`portal_plan`: edited there by the admin or an analyst, read-only here;
        it is a ceiling — the lower of the two wins)."""
        return tools.get_media_plan(reg, month, client)

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def free_roam_run(client: Client = None, execute: bool = False,
                      platform: Annotated[str | None, Field(description=(
                          "google_ads or meta: only that platform's lines of the plan. None = all."))] = None) -> dict:
        """Free Roam ***** EXPERIMENTAL, it can make mistakes *****. Manages the client's Google Ads
        budgets and keywords inside this month's media plan (pacing cap, target CPL, ±20%/day,
        pauses when the plan is used up). execute=False (default) only previews: every change is
        validated by Google with validate_only and nothing changes. execute=True applies it — only
        when the user explicitly asks. Needs FREE_ROAM_ENABLED=true in the client profile. Always
        show the user the banner, the changes table and the questions."""
        return tools.free_roam_run(reg, client, execute, platform)

    @mcp.tool(annotations=STORE)
    @_clear_errors
    def free_roam_report(client: Client = None) -> dict:
        """The latest Free Roam report (what it changed, why, and its questions for the user)."""
        return tools.free_roam_report(reg, client)


def _register_gads_writes(mcp: FastMCP, reg: Registry) -> None:
    """Keywords only. Each call also needs GOOGLE_ADS_ENABLE_WRITES=true in that client's profile."""
    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def google_ads_add_keywords(ad_group_id: str, keywords: KW,
                                match_type: Literal["EXACT", "PHRASE", "BROAD"] = "EXACT",
                                negative: Annotated[bool, Field(description=(
                                    "True: add them as negative keywords of the ad group."))] = False,
                                reason: Reason = "", client: Client = None, dry_run: bool = True,
                                confirm: bool = False) -> dict:
        """Add keywords (or ad-group negatives) to a Google Ads Search ad group. dry_run=True
        (default) sends the request with validate_only: Google checks it and nothing changes.
        Executing needs dry_run=False AND confirm=True AND a reason. Skips duplicates. Cannot
        touch budgets, bids, ads or remove anything."""
        return tools.gads_add_keywords(reg, ad_group_id, keywords, match_type, negative, client,
                                       dry_run, confirm, reason)

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def google_ads_add_campaign_negatives(campaign_id: str, keywords: KW,
                                          match_type: Literal["EXACT", "PHRASE", "BROAD"] = "PHRASE",
                                          reason: Reason = "", client: Client = None, dry_run: bool = True,
                                          confirm: bool = False) -> dict:
        """Add negative keywords at campaign level (Search only). Same dry-run (validate_only),
        confirm and reason rules as google_ads_add_keywords."""
        return tools.gads_add_campaign_negatives(reg, campaign_id, keywords, match_type, client,
                                                 dry_run, confirm, reason)

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def google_ads_set_keyword_status(ad_group_id: str, criterion_id: str,
                                      status: Literal["ENABLED", "PAUSED"], reason: Reason = "",
                                      client: Client = None, dry_run: bool = True,
                                      confirm: bool = False) -> dict:
        """Pause or re-enable one keyword (ids come from audit_google_ads). Removing is impossible.
        Same dry-run, confirm and reason rules."""
        return tools.gads_set_keyword_status(reg, ad_group_id, criterion_id, status, client,
                                             dry_run, confirm, reason)

    @mcp.tool(annotations=WRITE)
    @_clear_errors
    def google_ads_update_ad_texts(
            ad_group_id: str, ad_id: str,
            headlines: Annotated[list[TextItem] | None, Field(description=(
                "The FULL list of headlines the ad will have (3-15, max 30 characters each). None = unchanged."))] = None,
            descriptions: Annotated[list[TextItem] | None, Field(description=(
                "The FULL list of descriptions (2-4, max 90 characters each). None = unchanged."))] = None,
            replace_good: Annotated[bool, Field(description=(
                "Allow removing texts Google rates BEST or GOOD (explain why in the reason)."))] = False,
            reason: Reason = "", client: Client = None, dry_run: bool = True, confirm: bool = False) -> dict:
        """Change the headlines and/or descriptions of ONE existing Search responsive ad, in place (ids from
        google_ads_ad_texts). dry_run=True (default) sends it to Google with validate_only: Google checks lengths
        and ad policies and nothing changes. Show the before/after table, then execute with dry_run=False,
        confirm=True and a reason. Max 5 headlines and 2 descriptions change per call; BEST/GOOD texts are kept
        unless replace_good=True. Returns `undo` with the previous texts. Google reviews the ad again afterwards."""
        return tools.gads_update_rsa_texts(reg, ad_group_id, ad_id, headlines, descriptions, replace_good, client,
                                           dry_run, confirm, reason)


def _version_info(get=None, base: dict | None = None) -> dict:
    """Installed version vs the latest on this PC's channel (VACHO_CANAL: estable by default)."""
    from .update import CHANNELS, channel, latest_version, release_notes, vkey
    try:
        ch = channel(base if base is not None else _root_env())
    except Exception:  # noqa: BLE001 — a typo in VACHO_CANAL must not break the version check
        ch = "estable"
    latest = latest_version(CHANNELS[ch], get)
    out = {"installed": __version__, "latest": latest, "channel": ch,
           "up_to_date": None if not latest else vkey(__version__) >= vkey(latest)}
    if out["up_to_date"] is False:
        out["update"] = "vacho update (en la terminal, desde tu carpeta de Vacho)"
        out["notes"] = release_notes(CHANNELS[ch], __version__, latest, get, limit=5)
    return out


_HINT: dict = {}


def _update_hint(base: dict | None, get=None, now=None) -> str | None:
    """One line when a newer Vacho is out on this PC's channel; checked at most every 12 h."""
    import time
    t = now if now is not None else time.time()
    if "at" not in _HINT or t - _HINT["at"] > 12 * 3600:
        v = _version_info(get, base or {})
        _HINT.update(at=t, text=(f"Hay Vacho {v['latest']} (tienes {v['installed']}): corre `vacho update` "
                                 "en la terminal, desde tu carpeta de Vacho.") if v["up_to_date"] is False else None)
    return _HINT["text"]


def _root_env() -> dict:
    try:
        from .config import ClientConfigs
        return ClientConfigs().base
    except Exception:  # noqa: BLE001
        return {}


CLI_COMMANDS = ("update", "conectar", "lanzar", "sync", "atencion", "status", "export", "publish", "schedule", "google-auth", "agenda", "audio", "freeroam", "backup",
                "health", "saldo", "competencia", "parte", "notes", "informe", "presentacion", "contexto", "objetivos", "lab")


def main(argv: list[str] | None = None) -> None:
    """`vacho` runs the MCP server; `vacho sync|status|export|schedule ...` are terminal commands."""
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in ("--version", "-V", "version"):
        v = _version_info()
        tail = "" if not v["latest"] else (" (al día)" if v["up_to_date"] else f" (hay {v['latest']})")
        print(f"vacho {__version__}{tail}")
        raise SystemExit(0)
    if argv and argv[0].startswith("-") and argv[0] not in ("--help", "-h"):
        print(f"vacho: opción desconocida {argv[0]}. Comandos: {', '.join(CLI_COMMANDS)}, --version",
              file=sys.stderr)
        raise SystemExit(2)
    if argv and argv[0] in ("--help", "-h"):
        print("vacho            → servidor MCP (lo usa Claude)\n"
              f"vacho <comando>  → {', '.join(CLI_COMMANDS)}\nvacho --version")
        raise SystemExit(0)
    if argv and argv[0] in CLI_COMMANDS:
        from .cli import run
        raise SystemExit(run(argv))
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)  # stdout is the MCP channel
    build_server().run(show_banner=False)  # stdio transport: local-first


if __name__ == "__main__":
    main()
