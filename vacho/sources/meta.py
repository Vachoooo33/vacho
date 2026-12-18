"""Meta Marketing API insights → common schema.

Decisions:
- `time_increment=all_days` by default: reach & frequency are deduplicated
  over the whole period. Summing daily reach is a classic reporting error
  (the same person counted on 7 days = 7 "people"). Use daily=True only for trends.
- `results` = sum of META_RESULT_ACTIONS (default: messaging conversations
  started + leads). 'lead' is already Meta's aggregate of all lead types,
  so adding it to messaging does not double count.
- `use_unified_attribution_setting=true` so numbers match Ads Manager.
"""

from __future__ import annotations

import json

from ..dates import DateRange
from ..errors import APIError, InputError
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


def _num(x, cast=float):
    try:
        return cast(float(x)) if x not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _actions(items: list[dict] | None) -> dict[str, float]:
    return {a["action_type"]: float(a.get("value", 0)) for a in items or [] if "action_type" in a}


def normalize_meta_row(row: dict, level: str, result_actions: list[str], dr: DateRange,
                       daily: bool) -> PerfRow:
    actions = _actions(row.get("actions"))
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
            # Meta leaves the field out on days without ThruPlays: requested, so missing = 0
            "thruplays": sum(_actions(row.get("video_thruplay_watched_actions")).values()),
            "actions": actions,
            "cost_per_action_type": cpa,
        },
    )


class MetaSource:
    def __init__(self, client: MetaReadClient, account: str, result_actions: list[str]):
        self.client, self.account, self.result_actions = client, account, result_actions
        self.no_type_fields = False

    def raw(self, dr: DateRange, level: str = "campaign", daily: bool = False) -> list[dict]:
        """Insights rows exactly as the Graph API returns them (used by the local store)."""
        if level not in LEVELS:
            raise InputError(f"level must be one of {sorted(LEVELS)}, got '{level}'.", platform="Meta")
        fields = BASE_FIELDS + LEVEL_FIELDS[level] + ([] if self.no_type_fields else TYPE_FIELDS)
        params = {
            "level": level,
            "fields": ",".join(fields),
            "time_range": json.dumps({"since": dr.start.isoformat(), "until": dr.end.isoformat()}),
            "time_increment": 1 if daily else "all_days",
            "use_unified_attribution_setting": "true",
            "limit": 500,
        }
        try:
            return self.client.get_all(f"{self.account}/insights", params)
        except APIError as exc:
            if self.no_type_fields or not any(f in str(exc) for f in TYPE_FIELDS):
                raise
            self.no_type_fields = True  # an API version without them: keep syncing, just untyped
            return self.raw(dr, level, daily)

    def performance(self, dr: DateRange, level: str = "campaign", daily: bool = False) -> list[PerfRow]:
        return [normalize_meta_row(r, level, self.result_actions, dr, daily)
                for r in self.raw(dr, level, daily)]

    def age_raw(self, dr: DateRange) -> list[dict]:
        """0.55: campaign insights per day broken down by age (18-24 … 65+)."""
        params = {"level": "campaign", "breakdowns": "age",
                  "fields": "campaign_id,campaign_name,spend,impressions,clicks,actions",
                  "time_range": json.dumps({"since": dr.start.isoformat(), "until": dr.end.isoformat()}),
                  "time_increment": 1, "use_unified_attribution_setting": "true", "limit": 500}
        return self.client.get_all(f"{self.account}/insights", params)

    def funds_raw(self) -> dict:
        """0.58.6: the account fields that say what is left to spend (see vacho.funds)."""
        from ..funds import META_FIELDS
        try:
            return self.client.get(self.account, {"fields": META_FIELDS})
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
        return self.client.get_all(f"{self.account}/insights", params)

