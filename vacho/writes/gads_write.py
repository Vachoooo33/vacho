"""Guarded Google Ads writes: keywords (add, add negatives, pause/enable) and, since 0.47, the texts of an
existing responsive search ad (AdTextWriter, at the end of this file).

Deliberately NOT possible: bids, bidding strategies, creating or removing ads, removing anything, campaign
settings. Budgets and campaign pause/enable only through Free Roam (FreeRoamWriter), inside the media plan.

Guardrail layers (each one alone would block a bad write):
1. Tools exist only with VACHO_ENABLE_WRITES=true in .env AND GOOGLE_ADS_ENABLE_WRITES=true in
   that client's own profile (never inherited from the root .env).
2. Allow-list: each writer names its mutate calls in REQUESTS: AdGroupCriterionService (create keyword,
   update status) and CampaignCriterionService (create negative keyword); AdTextWriter adds AdService
   (update the texts of one RSA); FreeRoamWriter adds campaign budget and campaign status. No remove
   operation is ever built.
3. Every target is read first with GAQL: it must belong to the client's customer id and to a
   SEARCH campaign that is not removed.
4. dry_run=True by default and it is a real check: the request goes to Google with
   validate_only=True, so policy and format errors show up without changing anything.
   Executing needs dry_run=False AND confirm=True AND a reason.
5. At most 20 keywords per call and GOOGLE_ADS_MAX_DAILY_WRITES (default 50) executed
   operations per client per day, counted from the changelog.
6. Duplicates (same text and match type already in the ad group / campaign) are skipped.
7. Every executed or failed operation is written to the CSV changelog, then read back.
"""

from __future__ import annotations

import re

from ..errors import GuardrailError, InputError
from .changelog import Changelog

MATCH = ("EXACT", "PHRASE", "BROAD")
NEG_MATCH = ("EXACT", "PHRASE", "BROAD")
STATUS = ("ENABLED", "PAUSED")
MAX_PER_CALL = 20
BAD_CHARS = re.compile(r"[!@%^*()={};~`<>?\\|,]")


def clean_keyword(text: str) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip().strip('"[]+').strip()
    if not t:
        raise InputError("Empty keyword.", platform="Google Ads")
    if len(t) > 80 or len(t.split()) > 10:
        raise InputError(f"Keyword too long (max 80 characters and 10 words): '{t}'.", platform="Google Ads")
    if BAD_CHARS.search(t):
        raise InputError(f"Keyword has characters Google Ads rejects: '{t}'.", platform="Google Ads")
    return t


def _unique(keywords) -> list[str]:
    """Clean and dedupe case-insensitively (Google treats keyword text that way), first spelling wins."""
    seen: dict[str, str] = {}
    for k in keywords:
        c = clean_keyword(k)
        seen.setdefault(c.lower(), c)
    return list(seen.values())


def _digits(v, what: str) -> str:
    v = str(v or "").replace("-", "").strip()
    if not v.isdigit():
        raise InputError(f"{what} must be numeric, got '{v}'.", platform="Google Ads")
    return v


class GoogleAdsWriter:
    def __init__(self, client, customer_id: str, changelog: Changelog, client_name: str,
                 max_daily: int = 50):
        self.gc = client                       # google.ads.googleads.client.GoogleAdsClient
        self.cid = _digits(customer_id, "customer id")
        self.log, self.client_name, self.max_daily = changelog, client_name, max_daily

    # ------------------------------------------------------------------ reads
    def _search(self, query: str) -> list:
        svc = self.gc.get_service("GoogleAdsService")
        return [r for batch in svc.search_stream(customer_id=self.cid, query=query) for r in batch.results]

    def _ad_group(self, ad_group_id: str) -> dict:
        ag = _digits(ad_group_id, "ad_group_id")
        rows = self._search(
            "SELECT ad_group.id, ad_group.name, ad_group.status, campaign.id, campaign.name, "
            "campaign.status, campaign.advertising_channel_type FROM ad_group "
            f"WHERE ad_group.id = {ag}")
        if not rows:
            raise GuardrailError(f"Ad group {ag} is not in this client's account ({self.cid}).",
                                 platform="Google Ads")
        r = rows[0]
        info = {"ad_group_id": ag, "ad_group": r.ad_group.name, "campaign_id": str(r.campaign.id),
                "campaign": r.campaign.name, "channel": r.campaign.advertising_channel_type.name,
                "campaign_status": r.campaign.status.name}
        self._check_campaign(info)
        return info

    def _campaign(self, campaign_id: str) -> dict:
        c = _digits(campaign_id, "campaign_id")
        rows = self._search("SELECT campaign.id, campaign.name, campaign.status, "
                            f"campaign.advertising_channel_type FROM campaign WHERE campaign.id = {c}")
        if not rows:
            raise GuardrailError(f"Campaign {c} is not in this client's account ({self.cid}).",
                                 platform="Google Ads")
        r = rows[0]
        info = {"campaign_id": c, "campaign": r.campaign.name,
                "channel": r.campaign.advertising_channel_type.name, "campaign_status": r.campaign.status.name}
        self._check_campaign(info)
        return info

    @staticmethod
    def _check_campaign(info: dict) -> None:
        if info["channel"] != "SEARCH":
            raise GuardrailError(f"Only Search campaigns can be changed here; '{info['campaign']}' "
                                 f"is {info['channel']}.", platform="Google Ads")
        if info["campaign_status"] == "REMOVED":
            raise GuardrailError("That campaign is removed.", platform="Google Ads")

    def _existing(self, where: str, resource: str) -> set[tuple[str, str]]:
        prefix = "ad_group_criterion" if resource == "ad_group_criterion" else "campaign_criterion"
        rows = self._search(f"SELECT {prefix}.keyword.text, {prefix}.keyword.match_type, {prefix}.negative "
                            f"FROM {resource} WHERE {where} AND {prefix}.type = 'KEYWORD' "
                            f"AND {prefix}.status != 'REMOVED'")
        out = set()
        for r in rows:
            c = getattr(r, prefix)
            out.add((c.keyword.text.lower(), c.keyword.match_type.name, bool(c.negative)))
        return out

    # ------------------------------------------------------------------ gates
    @staticmethod
    def _gate(dry_run: bool, confirm: bool, reason: str) -> None:
        if not dry_run and not confirm:
            raise GuardrailError("Execution requires confirm=True. Run with dry_run=True first, "
                                 "review the preview, then call again with dry_run=False, confirm=True.",
                                 platform="Google Ads")
        if not dry_run and not (reason or "").strip():
            raise GuardrailError("A `reason` is required to execute a change (it goes to the changelog).",
                                 platform="Google Ads")

    def _executed_today(self) -> int:
        today = self.log.now().date().isoformat()
        return sum(1 for r in self.log.rows() if r["timestamp"][:10] == today and r["client"] == self.client_name
                   and r["platform"] == "google_ads" and r["status"] == "executed")

    def _budget_left(self, n: int, dry_run: bool) -> None:
        if dry_run:
            return
        used = self._executed_today()
        if used + n > self.max_daily:
            raise GuardrailError(f"Daily limit: {used} Google Ads changes already today for "
                                 f"'{self.client_name}', max {self.max_daily}.", platform="Google Ads",
                                 hint="Raise GOOGLE_ADS_MAX_DAILY_WRITES in the client profile if this is intended.")

    # The only two mutate calls Vacho can make on Google Ads
    REQUESTS = {"mutate_ad_group_criteria": "MutateAdGroupCriteriaRequest",
                "mutate_campaign_criteria": "MutateCampaignCriteriaRequest"}

    def _send(self, service: str, method: str, ops: list, dry_run: bool):
        if method not in self.REQUESTS:
            raise GuardrailError(f"Mutate '{method}' is not allowed.", platform="Google Ads")
        req = self.gc.get_type(self.REQUESTS[method])
        req.customer_id = self.cid
        req.operations.extend(ops)
        req.validate_only = bool(dry_run)
        return getattr(self.gc.get_service(service), method)(request=req)

    def _log(self, target: dict, action: str, after: str, reason: str, status: str, error: str = "",
             entity_id: str = "", before: str = "", entity_type: str = "keyword") -> None:
        self.log.append(client=self.client_name, platform="google_ads",
                        entity_type=entity_type, entity_id=entity_id,
                        entity_name=f"{target.get('campaign')} / {target.get('ad_group', '(campaign)')}",
                        action=action, field=entity_type, before=before, after=after,
                        reason=(reason or "").strip(), status=status, error=error)

    # ------------------------------------------------------------------ actions
    def add_keywords(self, ad_group_id: str, keywords: list[str], match_type: str = "EXACT", *,
                     negative: bool = False, dry_run: bool = True, confirm: bool = False,
                     reason: str = "") -> dict:
        match_type = str(match_type).upper()
        if match_type not in MATCH:
            raise InputError(f"match_type must be one of {MATCH}.", platform="Google Ads")
        if not keywords or len(keywords) > MAX_PER_CALL:
            raise InputError(f"Send 1 to {MAX_PER_CALL} keywords per call.", platform="Google Ads")
        self._gate(dry_run, confirm, reason)
        target = self._ad_group(ad_group_id)
        have = self._existing(f"ad_group.id = {target['ad_group_id']}", "ad_group_criterion")
        todo, skipped = [], []
        for k in _unique(keywords):
            (skipped if (k.lower(), match_type, negative) in have else todo).append(k)
        preview = {"target": target, "action": "add_negative_keywords" if negative else "add_keywords",
                   "match_type": match_type, "to_add": todo, "skipped_existing": skipped}
        if not todo:
            return {"dry_run": dry_run, "preview": preview, "note": "Nothing new to add."}
        self._budget_left(len(todo), dry_run)

        ag_path = self.gc.get_service("AdGroupService").ad_group_path(self.cid, target["ad_group_id"])
        ops = []
        for k in todo:
            op = self.gc.get_type("AdGroupCriterionOperation")
            c = op.create
            c.ad_group = ag_path
            c.keyword.text = k
            c.keyword.match_type = getattr(self.gc.enums.KeywordMatchTypeEnum, match_type)
            if negative:
                c.negative = True
            else:
                c.status = self.gc.enums.AdGroupCriterionStatusEnum.ENABLED
            ops.append(op)
        return self._run("AdGroupCriterionService", "mutate_ad_group_criteria", ops, todo, target, preview,
                         dry_run, reason, preview["action"])

    def add_campaign_negatives(self, campaign_id: str, keywords: list[str], match_type: str = "PHRASE", *,
                               dry_run: bool = True, confirm: bool = False, reason: str = "") -> dict:
        match_type = str(match_type).upper()
        if match_type not in NEG_MATCH:
            raise InputError(f"match_type must be one of {NEG_MATCH}.", platform="Google Ads")
        if not keywords or len(keywords) > MAX_PER_CALL:
            raise InputError(f"Send 1 to {MAX_PER_CALL} keywords per call.", platform="Google Ads")
        self._gate(dry_run, confirm, reason)
        target = self._campaign(campaign_id)
        have = self._existing(f"campaign.id = {target['campaign_id']}", "campaign_criterion")
        todo, skipped = [], []
        for k in _unique(keywords):
            (skipped if (k.lower(), match_type, True) in have else todo).append(k)
        preview = {"target": target, "action": "add_campaign_negatives", "match_type": match_type,
                   "to_add": todo, "skipped_existing": skipped}
        if not todo:
            return {"dry_run": dry_run, "preview": preview, "note": "Nothing new to add."}
        self._budget_left(len(todo), dry_run)
        c_path = self.gc.get_service("CampaignService").campaign_path(self.cid, target["campaign_id"])
        ops = []
        for k in todo:
            op = self.gc.get_type("CampaignCriterionOperation")
            c = op.create
            c.campaign = c_path
            c.negative = True
            c.keyword.text = k
            c.keyword.match_type = getattr(self.gc.enums.KeywordMatchTypeEnum, match_type)
            ops.append(op)
        return self._run("CampaignCriterionService", "mutate_campaign_criteria", ops, todo, target, preview,
                         dry_run, reason, "add_campaign_negatives")

    def set_keyword_status(self, ad_group_id: str, criterion_id: str, status: str, *, dry_run: bool = True,
                           confirm: bool = False, reason: str = "") -> dict:
        status = str(status).upper()
        if status not in STATUS:
            raise GuardrailError("status must be ENABLED or PAUSED (removing is not allowed).",
                                 platform="Google Ads")
        self._gate(dry_run, confirm, reason)
        target = self._ad_group(ad_group_id)
        crit = _digits(criterion_id, "criterion_id")
        rows = self._search("SELECT ad_group_criterion.criterion_id, ad_group_criterion.keyword.text, "
                            "ad_group_criterion.keyword.match_type, ad_group_criterion.status, "
                            "ad_group_criterion.negative FROM ad_group_criterion "
                            f"WHERE ad_group.id = {target['ad_group_id']} "
                            f"AND ad_group_criterion.criterion_id = {crit} AND ad_group_criterion.type = 'KEYWORD'")
        if not rows:
            raise GuardrailError(f"Keyword {crit} is not in ad group {target['ad_group_id']}.", platform="Google Ads")
        k = rows[0].ad_group_criterion
        before = k.status.name
        label = f"{k.keyword.text} [{k.keyword.match_type.name}]"
        preview = {"target": target, "keyword": label, "criterion_id": crit, "before": before, "after": status}
        if before == status:
            return {"dry_run": dry_run, "preview": preview, "note": f"Already {status}."}
        self._budget_left(1, dry_run)
        from google.api_core import protobuf_helpers
        svc = self.gc.get_service("AdGroupCriterionService")
        op = self.gc.get_type("AdGroupCriterionOperation")
        op.update.resource_name = svc.ad_group_criterion_path(self.cid, target["ad_group_id"], crit)
        op.update.status = getattr(self.gc.enums.AdGroupCriterionStatusEnum, status)
        self.gc.copy_from(op.update_mask, protobuf_helpers.field_mask(None, op.update._pb))
        out = self._run("AdGroupCriterionService", "mutate_ad_group_criteria", [op], [label], target, preview,
                        dry_run, reason, f"set_status_{status.lower()}", entity_id=crit, before=before)
        if out.get("executed"):
            again = self._search("SELECT ad_group_criterion.status FROM ad_group_criterion "
                                 f"WHERE ad_group.id = {target['ad_group_id']} "
                                 f"AND ad_group_criterion.criterion_id = {crit}")
            out["verified_after"] = again[0].ad_group_criterion.status.name if again else None
        return out

    def _run(self, service, method, ops, labels, target, preview, dry_run, reason, action,
             entity_id: str = "", before: str = "", entity_type: str = "keyword") -> dict:
        try:
            resp = self._send(service, method, ops, dry_run)
        except Exception as exc:  # noqa: BLE001
            msg = _error_text(exc)
            if not dry_run:
                for lab in labels:
                    self._log(target, action, lab, reason, "failed", msg, entity_id, before, entity_type)
            return {"dry_run": dry_run, "preview": preview, "ok": False,
                    "google_says": msg, "note": "Google rejected it; nothing was changed."}
        if dry_run:
            return {"dry_run": True, "preview": preview, "ok": True,
                    "note": "Google validated it (validate_only): nothing changed. To apply, call again "
                            "with dry_run=False, confirm=True and a reason."}
        names = [getattr(r, "resource_name", "") for r in getattr(resp, "results", [])]
        for lab, rn in zip(labels, names or [""] * len(labels)):
            self._log(target, action, lab, reason, "executed", "", entity_id or rn.split("~")[-1], before,
                      entity_type)
        return {"dry_run": False, "executed": True, "preview": preview, "resource_names": names,
                "logged_to": str(self.log.path)}


def _error_text(exc: Exception) -> str:
    """Google's reason, including which policy fired and whether an exemption can be requested."""
    try:
        parts = []
        for e in exc.failure.errors:
            code = str(e.error_code).strip().replace("\n", " ")
            bits = [f"{code}: {e.message}"]
            d = getattr(e, "details", None)
            pv = getattr(d, "policy_violation_details", None)
            if pv and getattr(pv, "external_policy_name", ""):
                bits.append(f"policy '{pv.external_policy_name}'"
                            + (" (se puede pedir excepción)" if getattr(pv, "is_exemptible", False) else ""))
            pf = getattr(d, "policy_finding_details", None)
            topics = [t.topic for t in getattr(pf, "policy_topic_entries", []) or [] if getattr(t, "topic", "")]
            if topics:
                bits.append("topics: " + ", ".join(topics))
            trig = getattr(getattr(e, "trigger", None), "string_value", "")
            if trig:
                bits.append(f"en '{trig}'")
            parts.append(" · ".join(bits))
        return "; ".join(parts)[:800]
    except AttributeError:
        return str(exc)[:800]


class FreeRoamWriter(GoogleAdsWriter):
    """Google Ads Free Roam (EXPERIMENTAL): adds campaign budget and campaign pause/enable on top of
    keywords. Only free roam uses it, and only for campaigns named in the client's media plan; the
    engine (vacho/freeroam.py) decides the amounts and never exceeds the plan."""

    REQUESTS = {**GoogleAdsWriter.REQUESTS,
                "mutate_campaign_budgets": "MutateCampaignBudgetsRequest",
                "mutate_campaigns": "MutateCampaignsRequest"}

    def set_campaign_budget(self, campaign_id: str, budget_resource: str, amount: float, *,
                            dry_run: bool = True, reason: str = "", before: float | None = None) -> dict:
        from google.api_core import protobuf_helpers
        target = self._campaign_any(campaign_id)
        micros = int(round(float(amount), 2) * 100) * 10_000
        if micros <= 0:
            raise GuardrailError("Budget must be positive; use pause instead.", platform="Google Ads")
        self._budget_left(1, dry_run)
        op = self.gc.get_type("CampaignBudgetOperation")
        op.update.resource_name = budget_resource
        op.update.amount_micros = micros
        self.gc.copy_from(op.update_mask, protobuf_helpers.field_mask(None, op.update._pb))
        preview = {"target": target, "budget_before": before, "budget_after": micros / 1e6}
        return self._run("CampaignBudgetService", "mutate_campaign_budgets", [op], [f"{micros / 1e6:.2f}"],
                         target, preview, dry_run, reason, "freeroam_budget", entity_id=str(campaign_id),
                         before="" if before is None else f"{before:.2f}", entity_type="campaign_budget")

    def set_campaign_status(self, campaign_id: str, status: str, *, dry_run: bool = True,
                            reason: str = "") -> dict:
        from google.api_core import protobuf_helpers
        status = str(status).upper()
        if status not in STATUS:
            raise GuardrailError("Campaign status must be ENABLED or PAUSED.", platform="Google Ads")
        target = self._campaign_any(campaign_id)
        self._budget_left(1, dry_run)
        op = self.gc.get_type("CampaignOperation")
        op.update.resource_name = self.gc.get_service("CampaignService").campaign_path(self.cid, target["campaign_id"])
        op.update.status = getattr(self.gc.enums.CampaignStatusEnum, status)
        self.gc.copy_from(op.update_mask, protobuf_helpers.field_mask(None, op.update._pb))
        preview = {"target": target, "before": target["campaign_status"], "after": status}
        return self._run("CampaignService", "mutate_campaigns", [op], [status], target, preview, dry_run,
                         reason, f"freeroam_campaign_{status.lower()}", entity_id=target["campaign_id"],
                         before=target["campaign_status"], entity_type="campaign")

    def _campaign_any(self, campaign_id: str) -> dict:
        c = _digits(campaign_id, "campaign_id")
        rows = self._search("SELECT campaign.id, campaign.name, campaign.status, "
                            f"campaign.advertising_channel_type FROM campaign WHERE campaign.id = {c}")
        if not rows:
            raise GuardrailError(f"Campaign {c} is not in this client's account ({self.cid}).",
                                 platform="Google Ads")
        r = rows[0]
        if r.campaign.status.name == "REMOVED":
            raise GuardrailError("That campaign is removed.", platform="Google Ads")
        return {"campaign_id": c, "campaign": r.campaign.name,
                "channel": r.campaign.advertising_channel_type.name, "campaign_status": r.campaign.status.name}


class AdTextWriter(GoogleAdsWriter):
    """Responsive search ad texts (0.47): replace headlines and/or descriptions of ONE existing Search RSA, in place
    (same ad, its history stays). Adds exactly one mutate (AdService.mutate_ads, update) to the keyword writer.

    Guards on top of the keyword ones (Search campaign of this account, dry run = Google's validate_only, confirm +
    reason, daily limit, changelog):
    - the ad must be a responsive search ad of that ad group and not removed;
    - 3-15 headlines of up to 30 characters, 2-4 descriptions of up to 90, no duplicates (accents, case and
      punctuation ignored), pins only on HEADLINE_1-3 / DESCRIPTION_1-2;
    - at most 5 headlines and 2 descriptions change per call (small steps);
    - texts Google rates BEST or GOOD are kept unless replace_good=True;
    - the previous texts go to the changelog and come back as `undo`.
    """

    REQUESTS = {**GoogleAdsWriter.REQUESTS, "mutate_ads": "MutateAdsRequest"}

    def _rsa(self, ad_group_id: str, ad_id: str) -> tuple[dict, dict]:
        from ..rsa import text_assets
        target = self._ad_group(ad_group_id)
        aid = _digits(ad_id, "ad_id")
        rows = self._search(
            "SELECT ad_group_ad.ad.id, ad_group_ad.ad.type, ad_group_ad.status, ad_group_ad.ad_strength, "
            "ad_group_ad.ad.responsive_search_ad.headlines, ad_group_ad.ad.responsive_search_ad.descriptions "
            f"FROM ad_group_ad WHERE ad_group.id = {target['ad_group_id']} AND ad_group_ad.ad.id = {aid}")
        if not rows:
            raise GuardrailError(f"Ad {aid} is not in ad group {target['ad_group_id']}.", platform="Google Ads")
        a = rows[0].ad_group_ad
        if a.ad.type.name != "RESPONSIVE_SEARCH_AD":
            raise GuardrailError(f"Ad {aid} is {a.ad.type.name}; only responsive search ads can be changed here.",
                                 platform="Google Ads")
        if a.status.name == "REMOVED":
            raise GuardrailError("That ad is removed.", platform="Google Ads")
        rsa = a.ad.responsive_search_ad
        return target, {"ad_id": aid, "strength": a.ad_strength.name, "status": a.status.name,
                        "headlines": text_assets(rsa.headlines), "descriptions": text_assets(rsa.descriptions)}

    @staticmethod
    def _clean(items, kind: str, old: list[dict]) -> list[dict]:
        from ..rsa import D_LIMIT, D_MAX, D_MIN, D_PINS, H_LIMIT, H_MAX, H_MIN, H_PINS, norm
        mx, lo, hi, pins = (H_MAX, H_MIN, H_LIMIT, H_PINS) if kind == "headlines" else (D_MAX, D_MIN, D_LIMIT, D_PINS)
        out, seen = [], set()
        for it in items or []:
            if isinstance(it, str):
                text, pin, given = it, None, False
            else:
                text, pin, given = it.get("text"), it.get("pin"), "pin" in it
            text = re.sub(r"\s+", " ", str(text or "")).strip()
            if not text:
                raise InputError(f"Empty text in {kind}.", platform="Google Ads")
            if len(text) > mx:
                raise InputError(f"'{text}' has {len(text)} characters; max {mx} for {kind}.", platform="Google Ads")
            k = norm(text)
            if k in seen:
                raise InputError(f"'{text}' is repeated (accents, case and punctuation ignored).",
                                 platform="Google Ads")
            seen.add(k)
            pin = str(pin).upper() if pin else None
            if pin and pin not in pins:
                raise InputError(f"pin must be one of {pins} for {kind}, got '{pin}'.", platform="Google Ads")
            out.append({"text": text, **({"pin": pin} if pin else {}), "_keep_pin": not given})
        if not lo <= len(out) <= hi:
            raise InputError(f"Send {lo} to {hi} {kind} (the full list the ad will have), got {len(out)}.",
                             platform="Google Ads")
        for t, i in zip(out, AdTextWriter._match(old, out)):  # a text that stays keeps its pin unless one was sent
            if t.pop("_keep_pin") and i is not None and old[i].get("pin"):
                t["pin"] = old[i]["pin"]
        return out

    @staticmethod
    def _match(old: list[dict], new: list[dict]) -> list[int | None]:
        """For each new text, the index of the old text it keeps (same text first, then the same text with accents,
        case and punctuation ignored), or None if it is new. Each old text is used once, so near duplicates already
        in the ad ("Cita Hoy" and "¡Cita hoy!") stay apart."""
        from ..rsa import norm
        used: set[int] = set()
        out: list[int | None] = []
        for t in new:
            hit = next((i for i, o in enumerate(old) if i not in used and o["text"] == t["text"]), None)
            if hit is None:
                hit = next((i for i, o in enumerate(old) if i not in used and norm(o["text"]) == norm(t["text"])),
                           None)
            if hit is not None:
                used.add(hit)
            out.append(hit)
        return out

    @classmethod
    def _diff(cls, old: list[dict], new: list[dict]) -> dict:
        m = cls._match(old, new)
        used = {i for i in m if i is not None}
        return {"removed": [o for i, o in enumerate(old) if i not in used],
                "added": [t for t, i in zip(new, m) if i is None],
                "kept": [t for t, i in zip(new, m) if i is not None],
                "pin_changes": [{"text": t["text"], "before": old[i].get("pin"), "after": t.get("pin")}
                                for t, i in zip(new, m) if i is not None and old[i].get("pin") != t.get("pin")]}

    def update_rsa_texts(self, ad_group_id: str, ad_id: str, headlines: list | None = None,
                         descriptions: list | None = None, *, replace_good: bool = False, dry_run: bool = True,
                         confirm: bool = False, reason: str = "") -> dict:
        import json

        from ..rsa import MAX_D_CHANGES, MAX_H_CHANGES
        if headlines is None and descriptions is None:
            raise InputError("Send headlines and/or descriptions (the full list the ad will have).",
                             platform="Google Ads")
        self._gate(dry_run, confirm, reason)
        target, cur = self._rsa(ad_group_id, ad_id)
        new = {"headlines": cur["headlines"], "descriptions": cur["descriptions"]}
        diffs, warnings = {}, []
        for kind, items, cap in (("headlines", headlines, MAX_H_CHANGES), ("descriptions", descriptions, MAX_D_CHANGES)):
            if items is None:
                continue
            new[kind] = self._clean(items, kind, cur[kind])
            d = self._diff(cur[kind], new[kind])
            diffs[kind] = d
            changes = max(len(d["removed"]), len(d["added"]))
            if changes > cap:
                raise GuardrailError(f"{changes} {kind} change at once; max {cap} per call, so the ad keeps its "
                                     "learning. Do it in steps.", platform="Google Ads")
            good = [t["text"] for t in d["removed"] if t.get("label") in ("BEST", "GOOD")]
            if good and not replace_good:
                raise GuardrailError(f"Google rates these {kind} BEST or GOOD: {good}. They are kept unless "
                                     "replace_good=True (say why in the reason).", platform="Google Ads")
            if good:
                warnings.append(f"Se reemplazan {kind} que Google califica como buenos: {good}.")
        if not diffs or not any(d["removed"] or d["added"] or d["pin_changes"] for d in diffs.values()):
            return {"dry_run": dry_run, "preview": {"target": target, "ad": cur}, "note": "Nothing changes."}
        self._budget_left(1, dry_run)
        op = self.gc.get_type("AdOperation")
        ad = op.update
        ad.resource_name = self.gc.get_service("AdService").ad_path(self.cid, cur["ad_id"])
        paths = []
        for kind in diffs:
            field = getattr(ad.responsive_search_ad, kind)
            for t in new[kind]:
                a = self.gc.get_type("AdTextAsset")
                a.text = t["text"]
                if t.get("pin"):
                    a.pinned_field = getattr(self.gc.enums.ServedAssetFieldTypeEnum, t["pin"])
                field.append(a)
            paths.append(f"responsive_search_ad.{kind}")
        op.update_mask.paths.extend(paths)
        strip = lambda ts: [{k: v for k, v in t.items() if k in ("text", "pin")} for t in ts]  # noqa: E731
        undo = {k: strip(cur[k]) for k in diffs}
        preview = {"target": {**target, "ad_id": cur["ad_id"], "strength_before": cur["strength"]},
                   "changes": diffs, "after": {k: strip(new[k]) for k in diffs}, "warnings": warnings,
                   "note": "Google revisa el anuncio otra vez después del cambio (unas horas); la fuerza se "
                           "recalcula sola."}
        before = json.dumps(undo, ensure_ascii=False)
        after = json.dumps({k: strip(new[k]) for k in diffs}, ensure_ascii=False)
        out = self._run("AdService", "mutate_ads", [op], [after], target, preview, dry_run, reason,
                        "update_rsa_texts", entity_id=cur["ad_id"], before=before, entity_type="ad")
        out["undo"] = {"ad_group_id": target["ad_group_id"], "ad_id": cur["ad_id"], **undo,
                       "how": "Para volver atrás: la misma herramienta con estos textos (dry run primero)."}
        if out.get("executed"):
            try:
                _, again = self._rsa(target["ad_group_id"], cur["ad_id"])
                out["verified_after"] = {"strength": again["strength"], "headlines": strip(again["headlines"]),
                                         "descriptions": strip(again["descriptions"])}
            except Exception as exc:  # noqa: BLE001
                out["verified_after"] = {"error": str(exc)[:200]}
        return out
