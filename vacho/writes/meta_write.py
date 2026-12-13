"""Guarded Meta writes: status (ACTIVE/PAUSED) and daily budget only.

Guardrail layers (each one alone would block a bad write):
1. Tools are not registered unless VACHO_ENABLE_WRITES=true.
2. Separate write token (ads_management), must differ from the read token.
3. MetaWriteClient.post() accepts ONLY {status, daily_budget}, and status
   only ACTIVE/PAUSED. There is no delete method; DELETED/ARCHIVED are refused.
4. The entity must belong to the client's configured ad account.
5. dry_run=True by default (shows before/after); executing requires
   dry_run=False AND confirm=True AND a non-empty reason.
6. Budget change capped at ±N% (default 20) vs the start-of-day budget.
7. Every executed/failed write is logged to the CSV changelog, then read back
   from the API to report the real "after".
"""

from __future__ import annotations

import time
from typing import Any, Callable

import requests

from ..errors import APIError, GuardrailError, InputError, RateLimitError
from ..retry import call_with_retry
from ..sources.meta_http import MetaReadClient, _Retryable, _retry_delay, parse_meta_error
from .changelog import Changelog

ENTITY_FIELDS = {
    "campaign": "id,name,status,effective_status,account_id,daily_budget,lifetime_budget",
    "adset": "id,name,status,effective_status,account_id,campaign_id,daily_budget,lifetime_budget",
    "ad": "id,name,status,effective_status,account_id,adset_id",
}
ALLOWED_STATUS = {"ACTIVE", "PAUSED"}
# Meta stores budgets in the currency's minimum unit. Most currencies → cents
# (offset 100); these have offset 1 (no decimals). Getting this wrong would
# multiply a COP/CLP budget by 100, so we read the account currency first.
OFFSET_1 = {"CLP", "COP", "CRC", "HUF", "ISK", "IDR", "JPY", "KRW", "PYG", "TWD", "VND"}
ALLOWED_PARAMS = {"status", "daily_budget"}


class MetaWriteClient(MetaReadClient):
    """Reads (for before/after) + a POST restricted to an allow-list. No DELETE."""

    def post(self, object_id: str, params: dict[str, Any]) -> dict:
        bad = set(params) - ALLOWED_PARAMS
        if bad:
            raise GuardrailError(f"Refusing to write fields {sorted(bad)}; allowed: "
                                 f"{sorted(ALLOWED_PARAMS)}.", platform="Meta")
        if "status" in params and params["status"] not in ALLOWED_STATUS:
            raise GuardrailError(f"Status '{params['status']}' not allowed (no delete/archive).",
                                 platform="Meta")
        if not object_id.isdigit():
            raise InputError(f"Invalid Meta object id '{object_id}'.", platform="Meta")
        url = f"{self.base}/{object_id}"

        def once() -> dict:
            try:
                resp = self._session.post(url, data={**params, **self._auth}, timeout=self._timeout)
            except requests.RequestException as exc:
                # Network errors on writes are NOT retried: the write may have landed.
                raise APIError(f"Network error during write (state unknown, re-check entity): "
                               f"{exc}", platform="Meta") from exc
            if resp.status_code >= 400:
                err = parse_meta_error(resp)
                if isinstance(err, RateLimitError):  # throttled = not applied, safe to retry
                    raise _Retryable(err, _retry_delay(resp))
                raise err
            return resp.json()

        try:
            return call_with_retry(once, lambda e: (isinstance(e, _Retryable), getattr(e, "delay", None)),
                                   max_attempts=3, sleep=self._sleep)
        except _Retryable as r:
            raise r.err from None


class MetaWriter:
    def __init__(self, client: MetaWriteClient, account: str, changelog: Changelog, client_name: str,
                 max_budget_change_pct: float = 20.0):
        self.client, self.account, self.log = client, account, changelog
        self.client_name, self.max_pct = client_name, max_budget_change_pct

    # ------------------------------------------------------------------ helpers
    def _fetch(self, entity_type: str, entity_id: str) -> dict:
        if entity_type not in ENTITY_FIELDS:
            raise InputError(f"entity_type must be one of {sorted(ENTITY_FIELDS)}.", platform="Meta")
        if not str(entity_id).isdigit():
            raise InputError(f"Invalid Meta id '{entity_id}'.", platform="Meta")
        obj = self.client.get(str(entity_id), {"fields": ENTITY_FIELDS[entity_type]})
        expected = self.account.removeprefix("act_")
        if str(obj.get("account_id")) != expected:
            raise GuardrailError(f"{entity_type} {entity_id} belongs to ad account "
                                 f"{obj.get('account_id')}, not this client's ({expected}).",
                                 platform="Meta")
        return obj

    @staticmethod
    def _gate(dry_run: bool, confirm: bool, reason: str) -> None:
        if not dry_run and not confirm:
            raise GuardrailError("Execution requires confirm=True. Run with dry_run=True first, "
                                 "review before/after, then call again with dry_run=False, "
                                 "confirm=True.", platform="Meta")
        if not dry_run and not (reason or "").strip():
            raise GuardrailError("A `reason` is required to execute a change (it goes to the "
                                 "changelog).", platform="Meta")

    def _execute(self, entity_type, obj, field, before, after, reason, params, action,
                 fmt=lambda v: v) -> dict:
        base = dict(client=self.client_name, platform="meta", entity_type=entity_type,
                    entity_id=obj["id"], entity_name=obj.get("name"), action=action, field=field,
                    before=before, reason=reason.strip())
        try:
            self.client.post(obj["id"], params)
        except Exception as exc:
            self.log.append(**base, after=after, status="failed", error=str(exc))
            raise
        actual = fmt(self.client.get(obj["id"], {"fields": ENTITY_FIELDS[entity_type]}).get(field))
        self.log.append(**base, after=actual, status="executed")
        return {"executed": True, "verified_after": actual, "logged_to": str(self.log.path)}

    # ------------------------------------------------------------------ actions
    def set_status(self, entity_type: str, entity_id: str, status: str, *, dry_run: bool = True,
                   confirm: bool = False, reason: str = "") -> dict:
        status = (status or "").strip().upper()
        if status not in ALLOWED_STATUS:
            raise GuardrailError(f"status must be ACTIVE or PAUSED, got '{status}'. Deleting or "
                                 "archiving is not allowed.", platform="Meta")
        self._gate(dry_run, confirm, reason)
        obj = self._fetch(entity_type, entity_id)
        preview = {"entity_type": entity_type, "entity_id": obj["id"], "name": obj.get("name"),
                   "field": "status", "before": obj.get("status"), "after": status,
                   "effective_status_now": obj.get("effective_status"), "dry_run": dry_run}
        if obj.get("status") == status:
            return {**preview, "no_op": True, "message": f"Already {status}; nothing to do."}
        if status == "ACTIVE" and obj.get("effective_status") not in (None, "PAUSED", "ACTIVE"):
            preview["warning"] = (f"Parent/review state is {obj.get('effective_status')}; activating "
                                  "this entity may not make it deliver.")
        if dry_run:
            return {**preview, "message": "Dry run. To apply: dry_run=False, confirm=True, reason=..."}
        action = "pause" if status == "PAUSED" else "activate"
        return {**preview, **self._execute(entity_type, obj, "status", obj.get("status"), status,
                                           reason, {"status": status}, action)}

    def set_daily_budget(self, entity_type: str, entity_id: str, new_daily_budget: float, *,
                         dry_run: bool = True, confirm: bool = False, reason: str = "") -> dict:
        """new_daily_budget is in account currency major units (e.g. 150.50 PEN).
        Meta stores budgets in minor units (cents), converted here."""
        if entity_type not in ("campaign", "adset"):
            raise InputError("Budgets live on campaigns (CBO/Advantage+) or ad sets.", platform="Meta")
        if new_daily_budget is None or new_daily_budget <= 0:
            raise GuardrailError("Budget must be > 0. To stop spend, pause instead.", platform="Meta")
        self._gate(dry_run, confirm, reason)
        obj = self._fetch(entity_type, entity_id)
        if not obj.get("daily_budget"):
            where = "a lifetime budget" if obj.get("lifetime_budget") else \
                "no budget at this level (CBO: budget is on the campaign; ABO: on the ad sets)"
            raise GuardrailError(f"{entity_type} {entity_id} has {where}; can't change daily budget.",
                                 platform="Meta")
        currency = self.client.get(self.account, {"fields": "currency"}).get("currency", "")
        k = 1 if currency.upper() in OFFSET_1 else 100
        current = int(obj["daily_budget"])
        new = int(round(new_daily_budget * k))
        start_of_day = self.log.start_of_day_value(self.client_name, obj["id"], "daily_budget")
        baseline = int(round(float(start_of_day) * k)) if start_of_day else current
        change_pct = 100 * (new - baseline) / baseline
        lo, hi = baseline * (1 - self.max_pct / k), baseline * (1 + self.max_pct / k)
        preview = {
            "entity_type": entity_type, "entity_id": obj["id"], "name": obj.get("name"),
            "field": "daily_budget", "currency": currency, "before": current / k, "after": new / k,
            "start_of_day_budget": baseline / k, "change_vs_start_of_day_pct": round(change_pct, 1),
            "allowed_range_today": [round(lo / k, 2), round(hi / k, 2)], "dry_run": dry_run,
        }
        if new == current:
            return {**preview, "no_op": True, "message": "Budget unchanged; nothing to do."}
        if abs(change_pct) > self.max_pct + 1e-9:
            raise GuardrailError(
                f"Change of {change_pct:+.1f}% vs start-of-day budget {baseline / k:.2f} exceeds the "
                f"±{self.max_pct:g}%/day limit. Allowed today: {lo / k:.2f}–{hi / k:.2f}.",
                platform="Meta", hint="Scale gradually across days; big jumps also reset Meta's "
                                      "learning phase.")
        if dry_run:
            return {**preview, "message": "Dry run. To apply: dry_run=False, confirm=True, reason=..."}
        return {**preview, **self._execute(entity_type, obj, "daily_budget", f"{current / k:.2f}",
                                           f"{new / k:.2f}", reason, {"daily_budget": new},
                                           "change_daily_budget",
                                           fmt=lambda v: f"{int(v) / k:.2f}" if v else v)}
