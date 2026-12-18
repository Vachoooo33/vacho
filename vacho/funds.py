"""Saldo de cuenta (0.58.6): what is left to spend in each ad account before the ads stop.

Two different things, never mixed with the month's media plan (that one is «ritmo» in the parte):

- Meta: a prepaid account's available balance (funding_source_details, shown as text by the API, e.g.
  «Saldo disponible (S/1.234,56 PEN)») and the account's own spending limit (spend_cap − amount_spent, in
  minor units). When both exist, the smaller one is what stops the ads.
- Google Ads: the active account budget (budget order): approved or adjusted spending limit − amount served.
  Google does not publish a prepaid (manual payments) balance through the API: then the answer is «no
  disponible» with the link to Billing.

The sync keeps the last reading per account in the local store (`account_funds`); the parte reads it from there
(0 network calls) and divides by the last 7 days' spend to say how many days it lasts.
"""
from __future__ import annotations

import re
from datetime import datetime

from .lab import OFFSET_1

META_FIELDS = "currency,spend_cap,amount_spent,is_prepay_account,funding_source_details"
GADS_QUERY = (
    "SELECT account_budget.id, account_budget.status, account_budget.approved_start_date_time, "
    "account_budget.approved_end_date_time, account_budget.approved_end_time_type, "
    "account_budget.approved_spending_limit_micros, account_budget.approved_spending_limit_type, "
    "account_budget.adjusted_spending_limit_micros, account_budget.adjusted_spending_limit_type, "
    "account_budget.amount_served_micros FROM account_budget WHERE account_budget.status = 'APPROVED'")
GADS_CURRENCY = "SELECT customer.currency_code FROM customer"
KINDS = {
    "prepago": "saldo prepago",
    "limite": "límite de gasto de la cuenta",
    "presupuesto_cuenta": "presupuesto de la cuenta",
    "sin_limite": "sin límite (se cobra a la tarjeta o por factura)",
    "no_disponible": "la plataforma no publica el saldo por API",
}
BILLING = {
    "meta": "https://business.facebook.com/billing_hub/accounts/details/?asset_id={id}",
    "google_ads": "https://ads.google.com/aw/billing/summary",  # opens the account last used in the browser
}
LOW_DAYS = 3  # the parte warns when the money left lasts this many days or fewer at the last 7 days' pace
NUM = re.compile(r"\d[\d.,\s\u00a0]*\d|\d")


def _major(minor, currency: str | None) -> float | None:
    try:
        return int(str(minor).strip()) / (1 if currency in OFFSET_1 else 100)
    except (TypeError, ValueError):
        return None


def parse_amount(text: str | None) -> float | None:
    """The amount inside the parentheses of Meta's display string: «Saldo disponible (S/1.234,56 PEN)» → 1234.56,
    «Available balance ($1,234.56 USD)» → 1234.56. A trailing separator with exactly 2 digits is the decimal one.
    No parentheses (a card, «Visa *1234») → None: card digits are never read as money."""
    if not text:
        return None
    inside = re.findall(r"\(([^()]*)\)", text)
    nums = [n for part in inside for n in NUM.findall(part)]
    if not nums:
        return None
    raw = re.sub(r"[\s\u00a0]", "", nums[-1])
    m = re.search(r"[.,](\d{2})$", raw)
    whole, dec = (raw[:m.start()], m.group(1)) if m else (raw, "")
    whole = re.sub(r"[.,]", "", whole)
    try:
        return float(f"{whole}.{dec}" if dec else whole)
    except ValueError:
        return None


def from_meta(got: dict) -> dict:
    """Meta's account fields (META_FIELDS) → {kind, currency, remaining, limit, spent, detail}."""
    cur = got.get("currency")
    fsd = got.get("funding_source_details") or {}
    detail = fsd.get("display_string") if isinstance(fsd, dict) else None
    prepay = bool(got.get("is_prepay_account"))
    cap, spent = _major(got.get("spend_cap"), cur), _major(got.get("amount_spent"), cur)
    options = []
    if prepay:
        bal = parse_amount(detail)
        options.append(("prepago", bal, None))
    if cap:  # spend_cap "0" = no limit
        options.append(("limite", max(cap - (spent or 0.0), 0.0), cap))
    known = [o for o in options if o[1] is not None]
    if known:
        kind, remaining, limit = min(known, key=lambda o: o[1])
    elif options:  # prepaid, but the balance text could not be read
        kind, remaining, limit = "prepago", None, None
    else:
        kind, remaining, limit = "sin_limite", None, None
    return {"kind": kind, "currency": cur, "remaining": remaining, "limit": limit,
            "spent": spent if kind == "limite" else None,
            # the text only matters for a prepaid account; a card's digits stay out of the store
            "detail": detail if prepay else None}


def _micros(v) -> float | None:
    try:
        return int(v) / 1_000_000
    except (TypeError, ValueError):
        return None


def from_gads(records: list[dict], currency: str | None, now: datetime) -> dict:
    """account_budget records (GADS_QUERY) → the one running now (started, not ended). Google's date-times are
    «yyyy-MM-dd HH:mm:ss» in the account's time zone: `now` must be in that zone too."""
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    live = []
    for r in records:
        start = r.get("account_budget.approved_start_date_time") or ""
        end = r.get("account_budget.approved_end_date_time") or ""
        forever = r.get("account_budget.approved_end_time_type") == "FOREVER"
        if start <= stamp and (forever or not end or end > stamp):
            live.append(r)
    if not live:
        return {"kind": "no_disponible", "currency": currency, "remaining": None, "limit": None, "spent": None,
                "detail": "Sin presupuesto de cuenta activo. Si la cuenta se paga por adelantado, Google no publica "
                          "ese saldo por API: revísalo en Facturación."}
    r = max(live, key=lambda x: x.get("account_budget.approved_start_date_time") or "")
    infinite = "INFINITE" in (r.get("account_budget.adjusted_spending_limit_type"),
                              r.get("account_budget.approved_spending_limit_type"))
    limit = _micros(r.get("account_budget.adjusted_spending_limit_micros")) or \
        _micros(r.get("account_budget.approved_spending_limit_micros"))
    served = _micros(r.get("account_budget.amount_served_micros")) or 0.0
    if infinite or not limit:
        return {"kind": "sin_limite", "currency": currency, "remaining": None, "limit": None, "spent": served,
                "detail": None}
    return {"kind": "presupuesto_cuenta", "currency": currency, "remaining": max(limit - served, 0.0),
            "limit": limit, "spent": served, "detail": None}


def lasts(remaining: float | None, avg_day: float | None) -> float | None:
    """Days the money left lasts at `avg_day` (None without spend or without a known amount)."""
    if remaining is None or not avg_day or avg_day <= 0:
        return None
    return remaining / avg_day


def billing_link(platform: str, account_id: str) -> str | None:
    tpl = BILLING.get(platform)
    return tpl.format(id=str(account_id).removeprefix("act_").replace("-", "")) if tpl else None


def check(reg, client: str | None = None, today=None) -> dict:
    """Live reading for the client's Meta and Google Ads accounts (only those configured). Saves each reading in
    the local store (the parte uses it) and says how many days it lasts at the last 7 days' spend. Read-only on
    the platforms."""
    from datetime import timedelta
    from zoneinfo import ZoneInfo

    from .errlog import clean
    from .errors import ConfigError, VachoError
    from .parte import NAMES
    from .store.db import now as stamp

    s = reg.settings(client)
    clock = datetime.now(ZoneInfo(s.timezone))
    y = (today or clock.date()) - timedelta(days=1)
    accounts = []
    with reg.store.connect() as con:
        for platform in ("meta", "google_ads"):
            try:
                if platform == "meta":
                    src, account = reg.meta(s), s.meta_account
                else:
                    src, account = reg.google_ads(s), s.gads_customer_id.replace("-", "").strip()
            except ConfigError:
                continue
            row = {"platform": platform, "name": NAMES[platform], "account_id": account,
                   "billing": billing_link(platform, account)}
            try:
                if platform == "meta":
                    f = from_meta(src.funds_raw())
                else:
                    recs, cur = src.funds_records()
                    f = from_gads(recs, cur, clock.replace(tzinfo=None))
                reg.store.save_funds(con, s.client, platform, account, f, stamp())
            except Exception as exc:  # noqa: BLE001 - one platform failing must not hide the other
                msg = str(exc) if isinstance(exc, VachoError) else f"{type(exc).__name__}: {str(exc)[:200]}"
                accounts.append({**row, "status": "error", "error": clean(msg)[:300]})
                continue
            spend7 = con.execute("SELECT sum(spend) FROM fact_daily WHERE client = ? AND platform = ? AND account_id = ? "
                                 "AND level = 'campaign' AND date BETWEEN ? AND ?",
                                 [s.client, platform, account, y - timedelta(days=6), y]).fetchone()[0] or 0.0
            avg = spend7 / 7
            accounts.append({**row, "status": "ok", **f, "kind_text": KINDS.get(f["kind"], f["kind"]),
                             "avg_day_7d": round(avg, 2), "days": lasts(f["remaining"], avg)})
    if not accounts:
        raise ConfigError("Este cliente no tiene Meta ni Google Ads configurados.",
                          hint="Conéctalos con `vacho conectar`.")
    return {"client": s.client, "accounts": accounts,
            "note": "Lectura en vivo, sin cambiar nada en las cuentas. «days» = cuántos días alcanza con el gasto "
                    "promedio de los últimos 7 días (sin gasto guardado, no se calcula). El parte de mañana usa esta "
                    "misma lectura."}
