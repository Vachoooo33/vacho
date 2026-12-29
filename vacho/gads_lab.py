"""Google Ads lab (0.51): tries each campaign type × bidding strategy on a Google Ads TEST account and records
what Google answers, the same idea as the Meta objectives lab (vacho/lab.py).

Guardrails, on top of the usual write ones (VACHO_ENABLE_WRITES, dry run first, confirm + reason, changelog):
- only a client marked GOOGLE_ADS_LAB_ENABLED=true in its own clients/<name>.env (never the root .env);
- Google itself must say the account is a test account (customer.test_account = true) and not a manager:
  test accounts never serve ads nor spend, so nothing here can cost money. Otherwise nothing runs;
- by default each combo is only validated (validate_only: Google checks budget + campaign and creates nothing);
  mode "crear" creates them PAUSED and reads back what Google stored;
- campaigns are always PAUSED; there are no ad groups, ads or keywords;
- removing (`--archivar`) touches only campaigns this lab created (listed in data/lab/google/<client>.json).
"""
from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .errors import APIError, GuardrailError, InputError
from .objectives import lab_dir

PREFIX = "VACHO LAB"
MODES = ("validar", "crear")
TYPES = {"search": "SEARCH", "display": "DISPLAY", "pmax": "PERFORMANCE_MAX", "demand_gen": "DEMAND_GEN",
         "video": "VIDEO", "shopping": "SHOPPING"}
TYPE_WORDS = {"SEARCH": "Búsqueda", "DISPLAY": "Display", "PERFORMANCE_MAX": "Máximo rendimiento",
              "DEMAND_GEN": "Generación de demanda", "VIDEO": "Video (YouTube)", "SHOPPING": "Shopping"}
# strategy → (Campaign field, its parameters); amounts in account currency units, turned into micros below
STRATEGIES = {
    "manual_cpc": ("manual_cpc", {}),
    "manual_cpm": ("manual_cpm", {}),
    "maximize_clicks": ("target_spend", {}),
    "maximize_conversions": ("maximize_conversions", {}),
    "target_cpa": ("maximize_conversions", {"target_cpa_micros": 10}),
    "maximize_conversion_value": ("maximize_conversion_value", {}),
    "target_roas": ("maximize_conversion_value", {"target_roas": 4.0}),
    # the same targets as their own Campaign field (the older "standard" form): some types take only this one
    "target_cpa_std": ("target_cpa", {"target_cpa_micros": 10}),
    "target_roas_std": ("target_roas", {"target_roas": 4.0}),
    "target_cpm": ("target_cpm", {}),
    "target_cpv": ("target_cpv", {}),
    "manual_cpv": ("manual_cpv", {}),
    "target_impression_share": ("target_impression_share", {"location": "TOP_OF_PAGE",
                                                             "location_fraction_micros": 500_000,
                                                             "cpc_bid_ceiling_micros": 2}),
}
STRATEGY_WORDS = {"manual_cpc": "CPC manual", "manual_cpm": "CPM manual", "maximize_clicks": "Maximizar clics",
                  "maximize_conversions": "Maximizar conversiones", "target_cpa": "CPA objetivo",
                  "maximize_conversion_value": "Maximizar valor de conversión", "target_roas": "ROAS objetivo",
                  "target_cpa_std": "CPA objetivo (como estrategia propia)",
                  "target_roas_std": "ROAS objetivo (como estrategia propia)",
                  "target_cpm": "CPM objetivo", "target_cpv": "CPV objetivo", "manual_cpv": "CPV manual",
                  "target_impression_share": "Cuota de impresiones objetivo"}
BY_TYPE = {
    "SEARCH": ("manual_cpc", "maximize_clicks", "maximize_conversions", "target_cpa", "maximize_conversion_value",
               "target_roas", "target_impression_share"),
    "DISPLAY": ("manual_cpc", "manual_cpm", "maximize_clicks", "maximize_conversions", "target_cpa",
                "maximize_conversion_value", "target_roas", "target_cpa_std", "target_roas_std"),
    "PERFORMANCE_MAX": ("maximize_conversions", "target_cpa", "maximize_conversion_value", "target_roas"),
    "DEMAND_GEN": ("maximize_clicks", "maximize_conversions", "target_cpa", "maximize_conversion_value",
                   "target_roas", "target_cpa_std", "target_roas_std"),
    "VIDEO": ("target_cpm", "target_cpv", "manual_cpv", "maximize_conversions", "target_cpa_std"),
    "SHOPPING": ("manual_cpc", "maximize_clicks", "target_roas", "target_roas_std"),
}
SHORT = {v: k for k, v in TYPES.items()}
COMBOS = [{"id": f"{SHORT[t]}.{st}", "type": t, "strategy": st} for t, sts in BY_TYPE.items() for st in sts]
# 0.60: Performance Max with the store's products (a Merchant Center feed), the usual one for an online store
COMBOS += [{"id": f"pmax_catalog.{st}", "type": "PERFORMANCE_MAX", "strategy": st, "catalog": True}
           for st in ("maximize_conversion_value", "target_roas")]
COMBO_IDS = {c["id"] for c in COMBOS}
MERCHANT = "GOOGLE_ADS_LAB_MERCHANT_ID"


def needs_merchant(combo: dict) -> bool:
    return combo["type"] == "SHOPPING" or bool(combo.get("catalog"))


BUDGET = 20  # per day, account currency; a test account never spends it
MICROS = ("target_cpa_micros", "cpc_bid_ceiling_micros")
# Errors that stop the whole run (credentials, access, quota, Google's side): they say nothing about a combo
STOP = {"authentication_error", "authorization_error", "quota_error", "internal_error"}
# subcode → the one-time fix, once the lab has seen one (filled from real runs, like Meta's SETUP_SUBCODES)
SETUP_ERRORS: dict[str, str] = {
    "CONVERSION_TRACKING_NOT_ENABLED": (
        "La cuenta no tiene ninguna acción de conversión: Google no deja pujar por conversiones ni por valor sin una. "
        "Crea una en Objetivos → Conversiones (en el laboratorio: `vacho lab --client <lab> --preparar`) y vuelve a "
        "correr."),
    "NOT_ENOUGH_CONVERSIONS": (
        "Google pide historial de conversiones en la cuenta antes de habilitar esta estrategia (pujar por valor o "
        "ROAS en Display y Generación de demanda). En una cuenta real se habilita al juntar conversiones con valor; "
        "una cuenta de prueba nunca las junta."),
}
PREP_NAME = f"{PREFIX} · conversión de prueba"


class Rejected(Exception):
    """Google refused this combo (bad field, strategy not allowed for the type...). Recorded, the run goes on."""

    def __init__(self, code, subcode, message, field=None):
        super().__init__(message)
        self.code, self.subcode, self.message, self.field = code, subcode, message, field


def rejection(exc) -> Rejected | APIError:
    """GoogleAdsException → Rejected (about this combo) or APIError (stop the run)."""
    try:
        errs = list(exc.failure.errors)
    except AttributeError:
        return APIError(f"Google Ads API error: {str(exc)[:300]}", platform="Google Ads")
    if not errs:
        return APIError(f"Google Ads API error without details (request_id {getattr(exc, 'request_id', None)})",
                        platform="Google Ads")
    e = errs[0]
    code = subcode = None
    try:
        pb = type(e.error_code).pb(e.error_code)
        code = pb.WhichOneof("error_code")
        subcode = getattr(getattr(e.error_code, code), "name", None) if code else None
    except Exception:  # noqa: BLE001 - keep the message even if the shape is unexpected
        pass
    try:
        field = ".".join(x.field_name for x in e.location.field_path_elements) or None
    except AttributeError:
        field = None
    msg = "; ".join(str(x.message) for x in errs)[:400]
    if code in STOP:
        return APIError(f"Google Ads stopped the lab ({code}: {subcode}): {msg} "
                        f"(request_id {getattr(exc, 'request_id', None)})", platform="Google Ads",
                        hint="Revisa `vacho google-auth`, que el usuario autorizado tenga acceso al administrador de prueba y "
                             "GOOGLE_ADS_LOGIN_CUSTOMER_ID en el perfil del laboratorio.")
    return Rejected(code, subcode, msg, field)


class GadsLabClient:
    """Reads, plus three writes: create (or validate) a budget + PAUSED campaign in one atomic request, and remove
    a campaign or budget this lab created. No ad groups, ads, keywords or ENABLED."""

    def __init__(self, client, customer_id: str):
        from .sources.google_ads import GoogleAdsSource
        self.client = client
        self.cid = str(customer_id).replace("-", "").strip()
        self.source = GoogleAdsSource(client, self.cid)

    def records(self, query: str) -> list[dict]:
        return self.source.records(query)

    def mutate(self, ops: list[dict], validate: bool) -> list[str]:
        import logging
        from google.protobuf import json_format
        # the client logs every refused request as a WARNING ("Request made: … IsFault"): the lab reports them itself
        logging.getLogger("google.ads.googleads.client").setLevel(logging.ERROR)
        service = self.client.get_service("GoogleAdsService")
        req_type = type(self.client.get_type("MutateGoogleAdsRequest"))
        pb = json_format.ParseDict({"customer_id": self.cid, "mutate_operations": ops,
                                    "validate_only": bool(validate)}, req_type.pb()())
        try:
            resp = service.mutate(request=req_type(pb))
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ != "GoogleAdsException":
                raise APIError(f"Network or client error during a lab write (run again): {exc}",
                               platform="Google Ads") from exc
            raise rejection(exc) from exc
        out = []
        for r in resp.mutate_operation_responses:
            kind = type(r).pb(r).WhichOneof("response")
            out.append(getattr(getattr(r, kind), "resource_name", "") if kind else "")
        return out


# --- account guard ------------------------------------------------------------------------------------------
def check_account(gl) -> dict:
    try:
        rows = gl.records("SELECT customer.id, customer.descriptive_name, customer.currency_code, "
                          "customer.test_account, customer.manager FROM customer LIMIT 1")
    except Exception as exc:  # noqa: BLE001 - unreadable: refuse, with Google's reason
        return {"ok": False, "problems": [f"No se pudo leer la cuenta en Google: {str(exc)[:240]}"]}
    c = rows[0] if rows else {}
    acct = {"id": c.get("customer.id"), "name": c.get("customer.descriptive_name"),
            "currency": c.get("customer.currency_code"), "test_account": c.get("customer.test_account"),
            "manager": c.get("customer.manager")}
    problems = []
    if acct["test_account"] is not True:
        problems.append("Google no dice que sea una cuenta de prueba (test_account): el laboratorio solo corre en "
                        "cuentas de prueba, que nunca publican ni gastan.")
    if acct["manager"]:
        problems.append("Es una cuenta de administrador: pon en GOOGLE_ADS_CUSTOMER_ID la subcuenta de prueba y el "
                        "administrador en GOOGLE_ADS_LOGIN_CUSTOMER_ID.")
    return {**acct, "ok": not problems, "problems": problems}


def _guard(acct: dict) -> None:
    if not acct["ok"]:
        raise GuardrailError("Google lab refused: " + " ".join(acct["problems"]),
                             hint="Use a Google Ads test account (created from a test manager account) and mark "
                                  "only that client with GOOGLE_ADS_LAB_ENABLED=true.")


# --- plan ---------------------------------------------------------------------------------------------------
def _pick(types) -> list[dict]:
    if not types:
        return list(COMBOS)
    want = set()
    for t in types:
        k = str(t).strip().lower().replace("-", "_").replace(" ", "_")
        k = {"performance_max": "pmax", "busqueda": "search", "demandgen": "demand_gen", "youtube": "video"}.get(k, k)
        if k not in TYPES and k.upper() not in BY_TYPE:
            raise InputError(f"Unknown campaign type '{t}'. Use one of: {', '.join(TYPES)}.")
        want.add(TYPES.get(k, k.upper()))
    return [c for c in COMBOS if c["type"] in want]


def operations(cid: str, combo: dict, n: int, stamp: str, merchant: str | None = None) -> list[dict]:
    """Budget + PAUSED campaign for one combo, linked by a temporary id (one atomic request)."""
    budget_rn = f"customers/{cid}/campaignBudgets/-{n}"
    field, params = STRATEGIES[combo["strategy"]]
    params = {k: (int(v * 1_000_000) if k in MICROS else v) for k, v in params.items()}
    camp = {"name": f"{PREFIX} · {combo['id']} · {stamp}", "advertising_channel_type": combo["type"],
            "status": "PAUSED", "campaign_budget": budget_rn, field: params,
            "contains_eu_political_advertising": "DOES_NOT_CONTAIN_EU_POLITICAL_ADVERTISING"}
    if combo["type"] == "SEARCH":
        camp["network_settings"] = {"target_google_search": True, "target_search_network": True,
                                    "target_content_network": False, "target_partner_search_network": False}
    if combo["type"] == "PERFORMANCE_MAX":
        camp["brand_guidelines_enabled"] = False
    if needs_merchant(combo):
        camp["shopping_setting"] = {"merchant_id": int(merchant or 0),
                                    **({"campaign_priority": 0} if combo["type"] == "SHOPPING" else {})}
    budget = {"resource_name": budget_rn, "name": f"{PREFIX} · {combo['id']} · {stamp}",
              "amount_micros": BUDGET * 1_000_000, "delivery_method": "STANDARD", "explicitly_shared": False}
    return [{"campaign_budget_operation": {"create": budget}}, {"campaign_operation": {"create": camp}}]


# --- results file -------------------------------------------------------------------------------------------
def results_path(configs, client: str) -> Path:
    return lab_dir(configs) / "google" / f"{client}.json"


def load(configs, client: str) -> dict:
    p = results_path(configs, client)
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except (OSError, ValueError):
        return {}


def save(configs, client: str, data: dict) -> None:
    p = results_path(configs, client)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(p)


def _client(s, gads):
    if gads:
        return gads
    from .sources.google_ads import build_google_ads_client
    return GadsLabClient(build_google_ads_client(s), s.gads_customer_id)


def _changelog(reg, s):
    from .writes.changelog import Changelog
    return Changelog(reg.configs.root / s.changelog_path, s.timezone)


# --- run ----------------------------------------------------------------------------------------------------
def run(reg, client: str | None = None, types: list[str] | None = None, mode: str = "validar",
        execute: bool = False, confirm: bool = False, reason: str = "", gads=None,
        today: date | None = None) -> dict:
    s = reg.settings(client)
    s.require_gads_lab()
    if mode not in MODES:
        raise InputError(f"mode must be one of {', '.join(MODES)}.")
    combos = _pick(types)
    gl = _client(s, gads)
    acct = check_account(gl)
    now = datetime.now(ZoneInfo(s.timezone))
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    cid = gl.cid
    merchant = s.gads_lab_merchant_id
    skipped = [c for c in combos if needs_merchant(c) and not merchant]
    plan = [{"id": c["id"], "type": c["type"], "strategy": c["strategy"],
             **({"action": "omitir", "missing": [MERCHANT]} if c in skipped else {"action": mode})} for c in combos]
    combos = [c for c in combos if c not in skipped]
    report = {"client": s.client, "platform": "Google Ads",
              "account": {k: acct.get(k) for k in ("name", "currency", "test_account", "ok", "problems")},
              "mode": mode, "plan": plan, "summary": {"to_test": len(combos), "skipped": len(skipped)},
              "what_happens": ("validar: Google revisa cada presupuesto + campaña PAUSADA (validate_only) y no crea "
                               "nada." if mode == "validar" else
                               "crear: un presupuesto y una campaña PAUSADA por combinación, sin grupos ni anuncios. "
                               "Vacho lee lo que Google guardó. `vacho lab --archivar` las elimina."),
              "sample_operations": operations(cid, combos[0], 1, stamp, merchant) if combos else []}
    if skipped:
        report["to_add"] = (f"{len(skipped)} pruebas de tienda (Shopping y Máximo rendimiento con productos) se omiten: "
                            f"vincula un Merchant Center a la cuenta de prueba y pon su número en {MERCHANT}.")
    if not execute:
        report["dry_run"] = True
        if not acct["ok"]:
            report["blocked"] = "La cuenta no pasa la guarda: no se puede ejecutar."
        report["next"] = "Si el plan está bien, ejecuta con confirm=True y un motivo (CLI: --execute --reason \"…\")."
        return report
    _guard(acct)
    if not confirm or not (reason or "").strip():
        raise GuardrailError("Executing needs confirm=True and a reason (it goes to the changelog).")
    data = load(reg.configs, s.client)
    data.setdefault("results", {})
    data.setdefault("created", [])
    data.update({"client": s.client, "platform": "google_ads", "customer_id": cid})
    log = _changelog(reg, s)
    at = now.isoformat(timespec="seconds")
    for n, c in enumerate(combos, start=1):
        ops = operations(cid, c, n, stamp, merchant)
        try:
            names = gl.mutate(ops, validate=(mode == "validar"))
        except Rejected as e:
            fix = SETUP_ERRORS.get(str(e.subcode))
            data["results"][c["id"]] = {"at": at, "mode": mode, "status": "setup" if fix else "rejected",
                                        "code": e.code, "subcode": e.subcode, "message": e.message,
                                        **({"field": e.field} if e.field else {}), **({"fix": fix} if fix else {})}
            save(reg.configs, s.client, data)
            continue
        r = {"at": at, "mode": mode, "status": "ok"}
        if mode == "crear" and len(names) == 2 and names[1]:
            budget_rn, camp_rn = names
            data["created"].append({"campaign": camp_rn, "budget": budget_rn, "combo": c["id"], "at": at})
            log.append(client=s.client, platform="Google Ads", entity_type="campaign", entity_id=camp_rn.split("/")[-1],
                       entity_name=ops[1]["campaign_operation"]["create"]["name"], action="lab_create",
                       field="status", before="", after="PAUSED", reason=reason, status="ok")
            got = gl.records("SELECT campaign.status, campaign.bidding_strategy_type, "
                             f"campaign.advertising_channel_type FROM campaign WHERE campaign.resource_name = '{camp_rn}'")
            stored = got[0] if got else {}
            r["campaign"] = camp_rn
            r["stored"] = {k.split(".")[-1]: v for k, v in stored.items() if v not in (None, "")}
        data["results"][c["id"]] = r
        save(reg.configs, s.client, data)
    tally = {k: sum(1 for c in combos if data["results"].get(c["id"], {}).get("at") == at
                    and data["results"][c["id"]]["status"] == k) for k in ("ok", "rejected", "setup")}
    runs = data.setdefault("runs", [])
    runs.append({"at": at, "mode": mode, "types": sorted({c["type"] for c in combos}), **tally})
    data["runs"] = runs[-20:]
    data["updated"] = at
    save(reg.configs, s.client, data)
    report.pop("dry_run", None)
    report.pop("sample_operations", None)
    report["executed"] = True
    report["result"] = tally
    report["results"] = [{"id": c["id"], **{k: v for k, v in data["results"][c["id"]].items()
                                            if k in ("status", "code", "subcode", "message", "field", "fix", "stored")}}
                         for c in combos]
    report["file"] = str(results_path(reg.configs, s.client))
    report["next"] = "Pega el resultado en el chat para actualizar la matriz de Google de Vacho."
    return report


def archive(reg, client: str | None = None, execute: bool = False, confirm: bool = False, reason: str = "",
            gads=None) -> dict:
    """Remove the campaigns (then their budgets) this lab created in mode crear. Only those in the lab file."""
    s = reg.settings(client)
    s.require_gads_lab()
    data = load(reg.configs, s.client)
    todo = [x for x in data.get("created", []) if not x.get("removed")]
    out = {"client": s.client, "to_remove": [x["campaign"] for x in todo]}
    if not todo:
        out["note"] = "Nada que eliminar: el laboratorio de Google no tiene campañas creadas por él."
        return out
    if not execute:
        out["dry_run"] = True
        out["next"] = "Para eliminarlas: confirm=True y un motivo (CLI: --archivar --execute --reason \"…\")."
        return out
    if not confirm or not (reason or "").strip():
        raise GuardrailError("Executing needs confirm=True and a reason (it goes to the changelog).")
    gl = _client(s, gads)
    _guard(check_account(gl))
    log = _changelog(reg, s)
    done, failed = [], []
    for x in todo:
        try:
            gl.mutate([{"campaign_operation": {"remove": x["campaign"]}}], validate=False)
            try:
                gl.mutate([{"campaign_budget_operation": {"remove": x["budget"]}}], validate=False)
            except Rejected:
                pass  # a budget left behind costs nothing; the campaign is what matters
        except Rejected as e:
            failed.append({"campaign": x["campaign"], "code": e.code, "subcode": e.subcode, "message": e.message})
            continue
        x["removed"] = datetime.now(ZoneInfo(s.timezone)).isoformat(timespec="seconds")
        done.append(x["campaign"])
        log.append(client=s.client, platform="Google Ads", entity_type="campaign",
                   entity_id=x["campaign"].split("/")[-1], entity_name="", action="lab_remove", field="status",
                   before="PAUSED", after="REMOVED", reason=reason, status="ok")
    save(reg.configs, s.client, data)
    out.update({"removed": done, "failed": failed})
    return out


def prepare(reg, client: str | None = None, execute: bool = False, confirm: bool = False, reason: str = "",
            gads=None) -> dict:
    """One-time setup of the TEST account: a conversion action, so conversion and value bidding can be tried
    (Google refuses them with CONVERSION_TRACKING_NOT_ENABLED otherwise). Does nothing if one is enabled."""
    s = reg.settings(client)
    s.require_gads_lab()
    gl = _client(s, gads)
    acct = check_account(gl)
    out = {"client": s.client, "account": {k: acct.get(k) for k in ("name", "test_account", "ok", "problems")}}
    have = [] if not acct["ok"] else gl.records(
        "SELECT conversion_action.id, conversion_action.name FROM conversion_action "
        "WHERE conversion_action.status = 'ENABLED'")
    if have:
        out["note"] = "La cuenta ya tiene una acción de conversión activa: nada que preparar."
        out["conversion_actions"] = [r.get("conversion_action.name") for r in have][:5]
        return out
    op = {"conversion_action_operation": {"create": {
        "name": PREP_NAME, "type": "WEBPAGE", "category": "DEFAULT", "status": "ENABLED",
        "value_settings": {"default_value": 1.0, "always_use_default_value": True}}}}
    out["plan"] = op
    if not execute:
        out["dry_run"] = True
        if not acct["ok"]:
            out["blocked"] = "La cuenta no pasa la guarda: no se puede ejecutar."
        out["next"] = "Para crearla: confirm=True y un motivo (CLI: --preparar --execute --reason \"…\")."
        return out
    _guard(acct)
    if not confirm or not (reason or "").strip():
        raise GuardrailError("Executing needs confirm=True and a reason (it goes to the changelog).")
    (rn,) = gl.mutate([op], validate=False)
    _changelog(reg, s).append(client=s.client, platform="Google Ads", entity_type="conversion_action",
                              entity_id=rn.split("/")[-1], entity_name=PREP_NAME, action="lab_prepare",
                              field="status", before="", after="ENABLED", reason=reason, status="ok")
    data = load(reg.configs, s.client)
    data.setdefault("prepared", []).append({"conversion_action": rn, "at": datetime.now(ZoneInfo(s.timezone))
                                            .isoformat(timespec="seconds")})
    save(reg.configs, s.client, data)
    out.pop("plan", None)
    out.update({"created": rn, "next": "Vuelve a correr el laboratorio: las estrategias por conversiones y por valor "
                                       "ya tienen con qué medirse."})
    return out


def _setup(r: dict) -> dict:
    """A refusal whose subcode has a known one-time fix reads as "requiere configuración" (also in old files)."""
    fix = SETUP_ERRORS.get(str(r.get("subcode")))
    if fix and r.get("status") in ("rejected", "setup"):
        return {**r, "status": "setup", "fix": fix}
    return r


def matrix_export(reg, client: str | None = None) -> dict:
    """This PC's Google lab answers (no ids), in the shape of vacho/gads_matrix.py. Read-only."""
    from .gads_matrix import RESULTS, UPDATED
    s = reg.settings(client)
    got = load(reg.configs, s.client).get("results") or {}
    rows = {}
    for c in COMBOS:
        r = got.get(c["id"])
        if not r:
            continue
        r = _setup(r)
        row = {k: r[k] for k in ("status", "code", "subcode", "mode") if r.get(k) not in (None, "")}
        row["at"] = str(r.get("at") or "")[:10]
        if r.get("status") != "ok" and r.get("message"):
            import re
            row["message"] = re.sub(r"\d{5,}", "#", r["message"])[:300]
        rows[c["id"]] = row
    changed = [{"id": k, "before": (RESULTS.get(k) or {}).get("status", "por validar"), "now": v["status"]}
               for k, v in rows.items() if (RESULTS.get(k) or {}).get("status") != v["status"]]
    return {"platform": "Google Ads", "shipped_matrix": UPDATED, "results": rows, "changed": changed,
            "next": ("Nada cambió respecto a la matriz de esta versión." if not changed else
                     "Pega esto en el chat para actualizar vacho/gads_matrix.py.")}


# --- Google objectives guide (0.52) ---------------------------------------------------------------------------
# Business goal → campaign type × strategy, in order of preference. For any business: nothing assumes a clinic.
GOALS = {
    "awareness": {
        "es": "Reconocimiento", "en": "Awareness",
        "for_es": "Que la gente correcta vea la marca y la recuerde; no espera una respuesta inmediata.",
        "picks": ["video.target_cpm", "demand_gen.maximize_clicks", "display.manual_cpm"],
        "success": ["Alcance", "Frecuencia", "CPM", "Vistas del video (VTR)"],
        "business": "Más búsquedas de la marca y tráfico directo. Lo mide el negocio, no Google.",
        "keywords": "marca conocer conozcan recuerdo alcance awareness brand reach lanzamiento video youtube",
    },
    "brand_search": {
        "es": "Aparecer primero en búsquedas", "en": "Own the search results",
        "for_es": "Estar arriba cuando buscan la marca o el servicio exacto (defender la marca).",
        "picks": ["search.target_impression_share", "search.manual_cpc", "search.maximize_clicks"],
        "success": ["Cuota de impresiones (arriba)", "CTR", "CPC"],
        "business": "Que quien ya busca al negocio lo encuentre a él y no a la competencia.",
        "keywords": "buscan busqueda google arriba primero competencia defender nombre impresiones search",
    },
    "traffic": {
        "es": "Tráfico", "en": "Traffic",
        "for_es": "Llevar gente a la web. Google busca clics, no resultados.",
        "picks": ["search.maximize_clicks", "demand_gen.maximize_clicks", "display.maximize_clicks"],
        "success": ["Clics", "CPC", "Visitas en GA4"],
        "business": "Leads o ventas que esas visitas generan en GA4 o el CRM. Mucho tráfico barato puede no vender.",
        "keywords": "visitas web trafico traffic pagina sitio clics",
    },
    "leads": {
        "es": "Clientes potenciales", "en": "Leads",
        "for_es": "Formularios, llamadas o mensajes desde quien ya busca lo que ofreces.",
        "picks": ["search.maximize_conversions", "search.target_cpa", "pmax.maximize_conversions",
                  "demand_gen.maximize_conversions"],
        "needs": "Una acción de conversión que cuente el resultado (formulario, llamada o WhatsApp). Sin ella Google "
                 "no deja pujar por conversiones.",
        "success": ["Conversiones", "Costo por conversión"],
        "business": "Cuántas de esas conversiones llegan al paso intermedio y al resultado final en el CRM.",
        "keywords": "leads datos formulario registros citas reservas cotizaciones contactos llamadas whatsapp "
                    "mensajes form signups appointments calls",
    },
    "sales": {
        "es": "Ventas", "en": "Sales",
        "for_es": "Compras con valor: optimizar por ingresos, no solo por cantidad.",
        "picks": ["pmax.maximize_conversion_value", "pmax.target_roas", "search.target_roas",
                  "search.maximize_conversion_value", "pmax_catalog.maximize_conversion_value",
                  "pmax_catalog.target_roas", "shopping.target_roas_std"],
        "needs": "Conversiones de compra con valor. Para mostrar productos (Shopping o Máximo rendimiento con "
                 "productos), un Merchant Center vinculado. ROAS y valor en Display y Generación de demanda piden además "
                 "historial de conversiones.",
        "success": ["Valor de conversión", "ROAS"],
        "business": "Ventas e ingresos reales (y margen), no el valor que reporta la plataforma.",
        "keywords": "ventas compras ecommerce tienda carrito sales purchases shop roas ingresos",
    },
}
RULE = ("Separate the platform metric from the business metric. 'por validar' combos are not confirmed by the "
        "Google lab; 'requiere configuración' needs a one-time setup (give the fix); 'rechazado' says which form "
        "to use instead.")


def suggest(goal: str | None) -> list[str]:
    from .objectives import _norm
    words = set(_norm(goal).split())
    if not words:
        return []
    scored = [(len(words & set(g["keywords"].split())), k) for k, g in GOALS.items()]
    return [k for n, k in sorted(scored, key=lambda x: -x[0]) if n]


def objectives_guide(goal: str | None = None, only: str | None = None) -> dict:
    """Google objectives guide: per business goal, the campaign type × strategy to use, with the lab's answer."""
    rows = {r["id"]: r for r in guide()}
    goals = []
    for key, g in GOALS.items():
        if only and key != only:
            continue
        goals.append({"goal": key, "es": g["es"], "en": g["en"], "for": g["for_es"], "success": g["success"],
                      "business": g["business"], **({"needs": g["needs"]} if g.get("needs") else {}),
                      "picks": [rows[i] for i in g["picks"]]})
    counts: dict[str, int] = {}
    for r in rows.values():
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    return {"platform": "Google Ads", "goals": goals, "counts": counts, "suggested": suggest(goal), "rule": RULE,
            "source": "Vacho's Google matrix (vacho/gads_matrix.py), tried on Vacho's own Google Ads test account."}


def guide() -> list[dict]:
    """The Google matrix as rows a person can read: type, strategy and what the lab saw."""
    from .gads_matrix import RESULTS
    words = {"ok": "arranca", "rejected": "rechazado", "setup": "requiere configuración", None: "por validar"}
    out = []
    for c in COMBOS:
        r = _setup(RESULTS.get(c["id"]) or {})
        kind = TYPE_WORDS[c["type"]] + (" con productos" if c.get("catalog") else "")
        out.append({"id": c["id"], "tipo": kind, "estrategia": STRATEGY_WORDS[c["strategy"]],
                    "status": words[r.get("status")], **({"arreglo": r["fix"]} if r.get("fix") else {}),
                    **({"en_su_lugar": STRATEGY_WORDS[r["use"].split(".", 1)[1]]} if r.get("use") else {})})
    return out
