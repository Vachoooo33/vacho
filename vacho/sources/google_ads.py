"""Google Ads API (GAQL) → common schema.

Decisions:
- Only GoogleAdsService.search_stream is used. GAQL is a SELECT-only
  language, so reports are read-only by design. Google Ads has no read-only
  OAuth scope, so README also recommends giving the OAuth user "Read only"
  access in the Google Ads account (defence in depth).
- search_stream instead of search: one streamed request returns ALL rows
  (pagination is handled by the stream) and costs a single quota operation.
- Levels: campaign, ad_group, ad, asset_group. Performance Max has no ad
  groups; its creative unit is the asset group, so PMax at ad_group/ad level
  would look empty. Demand Gen does have ad groups/ads.
- conversions = only conversion actions marked "Primary". CPA = cost/conversions.
"""

from __future__ import annotations

import enum

from ..dates import DateRange
from ..errors import APIError, InputError
from ..retry import call_with_retry
from ..schema import PerfRow, safe_div
from . import google_errors

METRICS = ("metrics.cost_micros, metrics.impressions, metrics.clicks, metrics.conversions, "
           "metrics.conversions_value")
CAMPAIGN = ("customer.currency_code, campaign.id, campaign.name, campaign.status, "
            "campaign.advertising_channel_type")
LEVELS = {
    "campaign": ("campaign", "", "campaign.id", "campaign.name"),
    "ad_group": ("ad_group", "ad_group.id, ad_group.name, ", "ad_group.id", "ad_group.name"),
    "ad": ("ad_group_ad", "ad_group.id, ad_group.name, ad_group_ad.ad.id, ad_group_ad.ad.name, ",
           "ad_group_ad.ad.id", "ad_group_ad.ad.name"),
    "asset_group": ("asset_group", "asset_group.id, asset_group.name, ", "asset_group.id",
                    "asset_group.name"),
}
AUTH_HINT = ("Check the Google Ads API access level of the Cloud project (Explorer or higher for "
             "real accounts), the refresh token (`vacho google-auth`), that the OAuth user has access "
             "to GOOGLE_ADS_CUSTOMER_ID, and GOOGLE_ADS_LOGIN_CUSTOMER_ID if accessing via an MCC.")


def build_query(dr: DateRange, level: str, daily: bool) -> str:
    if level not in LEVELS:
        raise InputError(f"level must be one of {sorted(LEVELS)}, got '{level}'.",
                         platform="Google Ads")
    resource, extra, _, _ = LEVELS[level]
    date_sel = "segments.date, " if daily else ""
    return (f"SELECT {date_sel}{CAMPAIGN}, {extra}{METRICS} FROM {resource} "
            f"WHERE segments.date BETWEEN '{dr.start.isoformat()}' AND '{dr.end.isoformat()}' "
            f"AND campaign.status != 'REMOVED'")


def _get(obj, dotted: str):
    for part in dotted.split("."):
        obj = getattr(obj, part, None)
        if obj is None:
            return None
    return obj


def _enum(v) -> str | None:
    return getattr(v, "name", None) or (str(v) if v is not None else None)


def query_fields(query: str) -> list[str]:
    """Field names of a GAQL SELECT, in order."""
    sel = query.split(" FROM ", 1)[0].removeprefix("SELECT ")
    return [f.strip() for f in sel.split(",") if f.strip()]


def row_payload(row, fields: list[str]) -> dict:
    """GAQL row → {field: value} with enums as names: the raw record the local store keeps."""
    out = {}
    for f in fields:
        v = _get(row, f)
        # Google's enums are IntEnum: they ARE ints, so test for Enum first or they stay numbers
        is_enum = isinstance(v, enum.Enum) or (hasattr(v, "name") and not isinstance(v, (str, int, float)))
        out[f] = v.name if is_enum else v
    return out


def normalize_gads_row(row, level: str, dr: DateRange, daily: bool) -> PerfRow:
    _, _, id_path, name_path = LEVELS[level]
    cost = (_get(row, "metrics.cost_micros") or 0) / 1_000_000
    conv = float(_get(row, "metrics.conversions") or 0)
    value = float(_get(row, "metrics.conversions_value") or 0)
    return PerfRow(
        platform="google_ads",
        campaign=_get(row, "campaign.name") or "(unknown)",
        date=_get(row, "segments.date") if daily else dr.interval,
        spend=cost,
        impressions=int(_get(row, "metrics.impressions") or 0),
        clicks=int(_get(row, "metrics.clicks") or 0),
        results=conv,
        cost_per_result=safe_div(cost, conv),
        level=level,
        entity_id=str(_get(row, id_path)),
        entity_name=_get(row, name_path),
        result_type="conversions (primary)",
        currency=_get(row, "customer.currency_code"),
        extra={
            "channel_type": _enum(_get(row, "campaign.advertising_channel_type")),
            "campaign_status": _enum(_get(row, "campaign.status")),
            "ad_group": _get(row, "ad_group.name"),
            "conversions_value": round(value, 2),
            "roas": round(value / cost, 2) if cost else None,
            "cpa": round(cost / conv, 2) if conv else None,
        },
    )


class GoogleAdsSource:
    def __init__(self, client, customer_id: str, sleep=None):
        self.client = client
        self.customer_id = customer_id.replace("-", "").strip()
        self._retry_kw = {"sleep": sleep} if sleep else {}

    def _stream(self, query: str) -> list:
        service = self.client.get_service("GoogleAdsService")

        def run() -> list:  # a broken stream must be restarted from scratch
            return [r for batch in service.search_stream(customer_id=self.customer_id, query=query)
                    for r in batch.results]

        try:
            return call_with_retry(run, _classify, **self._retry_kw)
        except Exception as exc:  # noqa: BLE001
            raise _translate(exc) from exc

    def raw(self, dr: DateRange, level: str = "campaign", daily: bool = False) -> list[tuple]:
        """[(raw payload dict, normalised PerfRow)], all-zero rows dropped (used by the local store)."""
        query = build_query(dr, level, daily)
        fields = query_fields(query)
        out = []
        for r in self._stream(query):
            perf = normalize_gads_row(r, level, dr, daily)
            if perf.impressions or perf.spend or perf.results:
                out.append((row_payload(r, fields), perf))
        return out

    def records(self, query: str) -> list[dict]:
        """Any read-only GAQL SELECT → [{field: value}] (enums as names). Used by the Search audit."""
        fields = query_fields(query)
        return [row_payload(r, fields) for r in self._stream(query)]

    def purchase_records(self, dr: DateRange, level: str = "campaign") -> tuple[list[dict], str]:
        """0.60: conversions and their value per day and category, to tell purchases from calls or forms.
        → (records, id field). Conversion segments only combine with conversion metrics: no cost here."""
        resource, _, id_field, _ = LEVELS[level]
        return self.records(
            f"SELECT segments.date, campaign.id, {'' if level == 'campaign' else id_field + ', '}"
            "segments.conversion_action_category, metrics.conversions, metrics.conversions_value "
            f"FROM {resource} WHERE segments.date BETWEEN '{dr.start.isoformat()}' AND '{dr.end.isoformat()}' "
            "AND campaign.status != 'REMOVED'"), id_field

    def funds_records(self) -> tuple[list[dict], str | None]:
        """0.58.6: approved account budgets and the account currency (see vacho.funds)."""
        from ..funds import GADS_CURRENCY, GADS_QUERY
        cur = self.records(GADS_CURRENCY)
        return self.records(GADS_QUERY), (cur[0].get("customer.currency_code") if cur else None)

    def age_records(self, dr: DateRange) -> list[dict]:
        """0.55: cost and conversions per day, campaign and age range (age_range_view: Search, Display, Video,
        Demand Gen; Performance Max does not report ages)."""
        return self.records(
            "SELECT segments.date, campaign.id, campaign.name, ad_group_criterion.age_range.type, "
            "metrics.cost_micros, metrics.impressions, metrics.clicks, metrics.conversions FROM age_range_view "
            f"WHERE segments.date BETWEEN '{dr.start.isoformat()}' AND '{dr.end.isoformat()}' "
            "AND campaign.status != 'REMOVED'")

    def segment_records(self, dr: DateRange, dim: str) -> tuple[list[dict], dict]:
        """0.56: cost and conversions per day and campaign by gender (gender_view) or by the region where people
        were (user_location_view). → (records, {geoTargetConstants/…: name})."""
        when = (f"WHERE segments.date BETWEEN '{dr.start.isoformat()}' AND '{dr.end.isoformat()}' "
                "AND campaign.status != 'REMOVED'")
        m = "metrics.cost_micros, metrics.impressions, metrics.clicks, metrics.conversions"
        if dim == "gender":
            return self.records(f"SELECT segments.date, campaign.id, campaign.name, ad_group_criterion.gender.type, "
                                f"{m} FROM gender_view {when}"), {}
        # unlike the other views, this one only filters by campaign.status when it is also selected (0.60.2)
        recs = self.records(f"SELECT segments.date, campaign.id, campaign.name, campaign.status, segments.geo_target_region, {m} "
                            f"FROM user_location_view {when}")
        ids = sorted({r["segments.geo_target_region"] for r in recs if r.get("segments.geo_target_region")})
        names = {}
        for i in range(0, len(ids), 200):
            chunk = ", ".join(f"'{x}'" for x in ids[i:i + 200])
            for g in self.records("SELECT geo_target_constant.resource_name, geo_target_constant.name FROM "
                                  f"geo_target_constant WHERE geo_target_constant.resource_name IN ({chunk})"):
                names[g["geo_target_constant.resource_name"]] = g["geo_target_constant.name"]
        return recs, names

    def performance(self, dr: DateRange, level: str = "campaign", daily: bool = False) -> list[PerfRow]:
        rows = self._stream(build_query(dr, level, daily))
        out = [normalize_gads_row(r, level, dr, daily) for r in rows]
        return [r for r in out if r.impressions or r.spend or r.results]  # drop all-zero rows


def _is_quota(exc) -> bool:
    try:
        return any("RESOURCE_EXHAUSTED" in str(e.error_code) or "quota" in str(e.error_code).lower()
                   for e in exc.failure.errors)
    except AttributeError:
        return False


def _classify(exc: Exception) -> tuple[bool, float | None]:
    if type(exc).__name__ == "GoogleAdsException":
        return _is_quota(exc), None
    return google_errors.classify(exc)


def _translate(exc: Exception):
    if type(exc).__name__ == "GoogleAdsException":
        try:
            msgs = "; ".join(f"{e.error_code}: {e.message}" for e in exc.failure.errors)
        except AttributeError:
            msgs = str(exc)
        rid = getattr(exc, "request_id", None)
        kind = "Quota exhausted" if _is_quota(exc) else "Google Ads API error"
        return APIError(f"{kind}: {msgs} (request_id {rid})", platform="Google Ads",
                        hint=AUTH_HINT if "auth" in msgs.lower() else None)
    return google_errors.translate(exc, "Google Ads", AUTH_HINT)


def build_google_ads_client(s) -> object:
    from google.ads.googleads.client import GoogleAdsClient
    # Since Sept 2026 API access belongs to the Google Cloud project of the OAuth client;
    # the developer token is optional and only sent if configured.
    cfg = {
        "client_id": s.gads_client_id, "client_secret": s.gads_client_secret,
        "refresh_token": s.gads_refresh_token, "use_proto_plus": True,
    }
    if s.gads_developer_token:
        cfg["developer_token"] = s.gads_developer_token
    if s.gads_login_customer_id:
        cfg["login_customer_id"] = s.gads_login_customer_id.replace("-", "")
    return GoogleAdsClient.load_from_dict(cfg)
