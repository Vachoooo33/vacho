"""Meta Marketing API insights → common schema.

Decisions:
- `time_increment=all_days` by default: reach & frequency are deduplicated
  over the whole period. Summing daily reach is a classic reporting error
  (the same person counted on 7 days = 7 "people"). Use daily=True only for trends.
- `results` = sum of META_RESULT_ACTIONS (default: messaging conversations
  started + leads). 'lead' is already Meta's aggregate of all lead types,
  so adding it to messaging does not double count.
- `use_unified_attribution_setting=true` so numbers match Ads Manager.
- 0.60: purchases and their value come apart from `results` (see vacho.sales): a campaign that sells on the
  website is measured in purchases and ROAS, one that opens chats in conversations.
"""

from __future__ import annotations

import json
from datetime import timedelta

from ..dates import DateRange
from ..errors import APIError, BusyError, InputError
from ..schema import PerfRow, safe_div
from .meta_http import MetaReadClient

LEVELS = {"campaign", "adset", "ad"}
BASE_FIELDS = ["account_currency", "campaign_id", "campaign_name", "spend", "impressions", "reach",
               "frequency", "cpm", "ctr", "cpc", "clicks", "inline_link_clicks", "actions",
               "cost_per_action_type", "video_thruplay_watched_actions", "date_start", "date_stop"]
LEVEL_FIELDS = {"campaign": [], "adset": ["adset_id", "adset_name"],
                "ad": ["adset_id", "adset_name", "ad_id", "ad_name"]}
MESSAGING = "onsite_conversion.messaging_conversation_started_7d"
# Campaign type, for the portal's "Tipo de campaña" filter. Optional: if Meta rejects them,
# the sync goes on without them (see MetaSource.raw).
TYPE_FIELDS = ["objective", "optimization_goal"]
VALUE_FIELDS = ["action_values"]  # what the purchases were worth (0.60); optional in the same way
# What a sync can live without if one of them breaks on Meta's side, the least missed first (0.60.2)
SPARE_FIELDS = [["cost_per_action_type"], VALUE_FIELDS, TYPE_FIELDS, ["video_thruplay_watched_actions"], ["reach", "frequency"]]


def _num(x, cast=float):
    try:
        return cast(float(x)) if x not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _actions(items: list[dict] | None) -> dict[str, float]:
    return {a["action_type"]: float(a.get("value", 0)) for a in items or [] if "action_type" in a}


def normalize_meta_row(row: dict, level: str, result_actions: list[str], dr: DateRange,
                       daily: bool, values: bool = True) -> PerfRow:
    """values=False: Meta refused `action_values`, so the value of the purchases is unknown, not zero."""
    from ..sales import meta_purchases
    actions = _actions(row.get("actions"))
    purchases, value = meta_purchases(actions, _actions(row.get("action_values")))
    cpa = _actions(row.get("cost_per_action_type"))
    results = sum(actions.get(a, 0.0) for a in result_actions)
    spend = _num(row.get("spend")) or 0.0
    entity_id = row.get(f"{level}_id") if level != "campaign" else row.get("campaign_id")
    entity_name = row.get(f"{level}_name") if level != "campaign" else row.get("campaign_name")
    return PerfRow(
        platform="meta",
        campaign=row.get("campaign_name", "(unknown)"),
        date=row.get("date_start") if daily else dr.interval,
        spend=spend,
        impressions=_num(row.get("impressions"), int),
        clicks=_num(row.get("clicks"), int),
        results=results,
        cost_per_result=safe_div(spend, results),
        level=level,
        entity_id=entity_id,
        entity_name=entity_name,
        result_type="+".join(result_actions),
        currency=row.get("account_currency"),
        extra={
            "campaign_id": row.get("campaign_id"),
            "adset_name": row.get("adset_name"),
            "objective": row.get("objective"),
            "optimization_goal": row.get("optimization_goal"),
            "reach": _num(row.get("reach"), int),
            "frequency": _num(row.get("frequency")),
            "cpm": _num(row.get("cpm")),
            "ctr_pct": _num(row.get("ctr")),
            "cpc": _num(row.get("cpc")),
            "link_clicks": _num(row.get("inline_link_clicks"), int),
            "messaging_conversations_started": actions.get(MESSAGING, 0.0),
            "leads": actions.get("lead", 0.0),
            "purchases": purchases,
            "purchase_value": round(value, 2) if values else None,
            "roas": safe_div(value, spend) if values and value else None,
            # Meta leaves the field out on days without ThruPlays: requested, so missing = 0
            "thruplays": sum(_actions(row.get("video_thruplay_watched_actions")).values()),
            "actions": actions,
            "cost_per_action_type": cpa,
        },
    )


class MetaSource:
    def __init__(self, client: MetaReadClient, account: str, result_actions: list[str]):
        self.client, self.account, self.result_actions = client, account, result_actions
        self.refused: set[str] = set()  # optional fields this account or API version does not take
        self._events: dict[str, str] | None = None
        self.missed: dict[str, list] | None = None  # a sync sets {} here: {level: days Meta would not hand over}
        self._streak = 0  # days in a row without an answer
        self._tried: set[str] = set()  # levels where every optional field was already tried

    @property
    def has_values(self) -> bool:
        return not self.refused & set(VALUE_FIELDS)

    def raw(self, dr: DateRange, level: str = "campaign", daily: bool = False) -> list[dict]:
        """Insights rows exactly as the Graph API returns them (used by the local store)."""
        if level not in LEVELS:
            raise InputError(f"level must be one of {sorted(LEVELS)}, got '{level}'.", platform="Meta")
        optional = [f for f in TYPE_FIELDS + VALUE_FIELDS if f not in self.refused]
        fields = BASE_FIELDS + LEVEL_FIELDS[level] + optional
        params = {
            "level": level,
            "fields": ",".join(fields),
            "time_range": json.dumps({"since": dr.start.isoformat(), "until": dr.end.isoformat()}),
            "time_increment": 1 if daily else "all_days",
            "use_unified_attribution_setting": "true",
            "limit": 500,
        }
        try:
            return self._insights(params, dr) if daily else self.client.get_all(f"{self.account}/insights", params)
        except APIError as exc:
            bad = {f for f in optional if f in str(exc)}
            if not bad:
                raise
            # an API version without them: keep syncing, just untyped or without the value of the purchases
            self.refused |= set(TYPE_FIELDS) if bad & set(TYPE_FIELDS) else bad
            return self.raw(dr, level, daily)

    def adset_events(self) -> dict[str, str]:
        """0.60: ad set id → the event it optimises for (PURCHASE, LEAD…), to tell a store's campaign from one that
        looks for forms: Meta calls both OFFSITE_CONVERSIONS. Read once; {} if Meta refuses it."""
        if self._events is None:
            try:
                got = self.client.get_all(f"{self.account}/adsets", {"fields": "id,promoted_object", "limit": 500})
            except APIError:
                got = []
            self._events = {str(a["id"]): po["custom_event_type"] for a in got or []
                            if (po := a.get("promoted_object") or {}).get("custom_event_type") and a.get("id")}
        return self._events

    def _ask(self, params: dict, tries: int, without: set[str] = frozenset()) -> list[dict]:
        out = self.refused | set(without)
        fields = ",".join(f for f in params["fields"].split(",") if f not in out)
        return self.client.get_all(f"{self.account}/insights", {**params, "fields": fields}, busy_tries=tries)

    def _insights(self, params: dict, dr: DateRange) -> list[dict]:
        """0.60.2: daily rows. When Meta keeps stumbling on a long range, ask for it in halves, down to one day.
        Only for daily rows: reach over a whole period cannot be added up from its parts."""
        params = {**params, "time_range": json.dumps({"since": dr.start.isoformat(), "until": dr.end.isoformat()})}
        one_day = dr.start >= dr.end
        try:
            # patient with the first stuck day only: after it, waiting out every day would take minutes
            rows = self._ask(params, 4 if one_day and not self._streak else 2)
            self._streak = 0
            return rows
        except BusyError:
            if one_day:
                return self._stuck_day(params, dr.start)
        mid = dr.start + (dr.end - dr.start) // 2
        return (self._insights(params, DateRange(dr.start, mid, dr.label))
                + self._insights(params, DateRange(mid + timedelta(days=1), dr.end, dr.label)))

    def _stuck_day(self, params: dict, day) -> list[dict]:
        """One day that Meta refuses: smaller pages, then without each optional field (Meta answers the same vague
        error when one field breaks on its side). A sync then leaves that day out and says so, instead of never
        getting past it; more than a week in a row means the trouble is not that day, and that is an error."""
        rows = None
        try:
            rows = self._ask({**params, "limit": 50}, 1)
        except BusyError:
            if params["level"] not in self._tried:
                self._tried.add(params["level"])
                rows = self._without_a_field(params)
        if rows is not None:
            self._streak = 0
            return rows
        self._streak += 1
        if self.missed is None or self._streak > 7:
            raise BusyError(f"Meta would not answer for {day.isoformat()} ({params['level']}), not even in small parts "
                            "(code 2).", platform="Meta", hint="Run the same thing again in a few minutes.")
        self.missed.setdefault(params["level"], []).append(day)
        return []

    def _without_a_field(self, params: dict) -> list[dict] | None:
        asked = set(params["fields"].split(",")) - self.refused
        for group in SPARE_FIELDS:
            if not asked & set(group):
                continue
            try:
                rows = self._ask(params, 1, without=set(group))
            except BusyError:
                continue
            try:
                return self._ask(params, 1)  # it was a passing hiccup: nothing to give up
            except BusyError:
                self.refused |= set(group)
                return rows
        return None

    def performance(self, dr: DateRange, level: str = "campaign", daily: bool = False) -> list[PerfRow]:
        rows = self.raw(dr, level, daily)
        return [normalize_meta_row(r, level, self.result_actions, dr, daily, self.has_values) for r in rows]

    def age_raw(self, dr: DateRange) -> list[dict]:
        """0.55: campaign insights per day broken down by age (18-24 … 65+)."""
        params = {"level": "campaign", "breakdowns": "age",
                  "fields": "campaign_id,campaign_name,spend,impressions,clicks,actions",
                  "time_range": json.dumps({"since": dr.start.isoformat(), "until": dr.end.isoformat()}),
                  "time_increment": 1, "use_unified_attribution_setting": "true", "limit": 500}
        return self._insights(params, dr)

    def adset_dates_raw(self) -> list[dict]:
        """0.61: ACTIVE ad sets with an end date. Meta keeps saying ACTIVE after the date, when they spend nothing."""
        from ..dates import meta_time
        from ..writes.meta_write import OFFSET_1
        rows = self.client.get_all(f"{self.account}/adsets", {
            "fields": "id,name,end_time,daily_budget,effective_status", "limit": 200,
            "effective_status": json.dumps(["ACTIVE"])})
        k = 1 if str(self.client.get(self.account, {"fields": "currency"}).get("currency") or "").upper() in OFFSET_1 \
            else 100
        return [{"id": str(a["id"]), "name": a.get("name"), "end": t,
                 "daily_budget": int(a["daily_budget"]) / k if a.get("daily_budget") else None}
                for a in rows if a.get("effective_status") == "ACTIVE" and (t := meta_time(a.get("end_time")))]

    def funds_raw(self) -> dict:
        """0.58.6: the account fields that say what is left to spend (see vacho.funds)."""
        from ..funds import META_FIELDS
        try:
            return self.client.get(self.account, {"fields": META_FIELDS})
        except BusyError:
            raise
        except APIError:
            # some tokens or account types refuse one of the fields: read them one by one, keep what answers
            got: dict = {}
            for f in META_FIELDS.split(","):
                try:
                    got.update(self.client.get(self.account, {"fields": f}))
                except APIError:
                    continue
            if not got:
                raise
            return got

    def segment_raw(self, dr: DateRange, dim: str) -> list[dict]:
        """0.56: campaign insights per day broken down by gender or region."""
        params = {"level": "campaign", "breakdowns": dim,
                  "fields": "campaign_id,campaign_name,spend,impressions,clicks,actions",
                  "time_range": json.dumps({"since": dr.start.isoformat(), "until": dr.end.isoformat()}),
                  "time_increment": 1, "use_unified_attribution_setting": "true", "limit": 500}
        return self._insights(params, dr)

