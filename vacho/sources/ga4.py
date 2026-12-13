"""GA4 Data API → common schema.

Decisions:
- GA4 renamed "conversions" to "key events" (2024). We request `keyEvents`
  (all key events) and, if GA4_KEY_EVENTS is set, `keyEvents:<event>` per event
  so you can separate e.g. generate_lead from purchase.
- Session-scoped dimensions (sessionSource/Medium/CampaignName) = what the
  UTMs of the landing session said. That is the right scope to audit UTMs.
- GA4 has no cost data for Meta → spend=None, cost_per_result=None.
- Credentials use the `analytics.readonly` scope: the token itself cannot write.
"""

from __future__ import annotations

import re

from ..dates import DateRange
from ..errors import InputError
from ..retry import call_with_retry
from ..schema import PerfRow
from . import google_errors

READONLY_SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
DIMENSION_ALIASES = {
    "source": "sessionSource", "medium": "sessionMedium", "campaign": "sessionCampaignName",
    "source_medium": "sessionSourceMedium", "channel": "sessionDefaultChannelGroup",
    "date": "date", "landing_page": "landingPage", "device": "deviceCategory",
    "country": "country", "campaign_id": "sessionCampaignId",
}
RAW_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_:]*$")
PAGE_SIZE = 10_000
AUTH_HINT = ("Give Viewer access to the GA4 property (Admin → Property access management) to the "
             "Google user of `vacho google-auth` (or to the service account, if you use one), and "
             "check GA4_PROPERTY_ID is the numeric property ID. If the error mentions scopes, run "
             "`vacho google-auth` again: older logins only covered Google Ads.")


def resolve_dimensions(dims: list[str] | None) -> list[str]:
    dims = dims or ["source", "medium", "campaign"]
    out = []
    for d in dims:
        name = DIMENSION_ALIASES.get(d.strip().lower(), d.strip())
        if not RAW_NAME.match(name):
            raise InputError(f"Invalid GA4 dimension '{d}'. Aliases: {sorted(DIMENSION_ALIASES)}",
                             platform="GA4")
        out.append(name)
    if len(out) > 9:
        raise InputError("GA4 allows at most 9 dimensions per report.", platform="GA4")
    return out


class GA4Source:
    def __init__(self, client, property_id: str, key_events: list[str] | None = None, sleep=None):
        self.client = client
        self.property = f"properties/{str(property_id).removeprefix('properties/')}"
        self.key_events = key_events or []
        self._retry_kw = {"sleep": sleep} if sleep else {}

    def metrics(self) -> list[str]:
        return ["sessions", "totalUsers", "keyEvents"] + [f"keyEvents:{e}" for e in self.key_events][:7]

    def raw_report(self, dr: DateRange, dimensions: list[str]) -> list[dict]:
        """Returns rows as {dimension/metric name: value}, all pages."""
        metrics = self.metrics()
        rows, offset = [], 0
        while True:
            request = {
                "property": self.property,
                "dimensions": [{"name": d} for d in dimensions],
                "metrics": [{"name": m} for m in metrics],
                "date_ranges": [{"start_date": dr.start.isoformat(), "end_date": dr.end.isoformat()}],
                "limit": PAGE_SIZE, "offset": offset,
            }
            try:
                resp = call_with_retry(lambda: self.client.run_report(request=request),
                                       google_errors.classify, **self._retry_kw)
            except Exception as exc:  # noqa: BLE001
                raise google_errors.translate(exc, "GA4", AUTH_HINT) from exc
            dnames = [h.name for h in resp.dimension_headers]
            mnames = [h.name for h in resp.metric_headers]
            for r in resp.rows:
                rec = {n: v.value for n, v in zip(dnames, r.dimension_values)}
                rec.update({n: float(v.value or 0) for n, v in zip(mnames, r.metric_values)})
                rows.append(rec)
            offset += len(resp.rows)
            if not resp.rows or offset >= resp.row_count:
                return rows

    def performance(self, dr: DateRange, dimensions: list[str] | None = None) -> list[PerfRow]:
        dims = resolve_dimensions(dimensions)
        out = []
        for rec in self.raw_report(dr, dims):
            campaign = rec.get("sessionCampaignName", "(all)")
            date = rec.get("date")
            date = f"{date[:4]}-{date[4:6]}-{date[6:]}" if date else dr.interval
            out.append(PerfRow(
                platform="ga4", campaign=campaign, date=date, spend=None, impressions=None,
                clicks=None, results=rec.get("keyEvents", 0.0), level="session",
                result_type="keyEvents",
                extra={"dimensions": {d: rec.get(d) for d in dims},
                       "sessions": int(rec.get("sessions", 0)),
                       "users": int(rec.get("totalUsers", 0)),
                       **{k: v for k, v in rec.items() if k.startswith("keyEvents:")}},
            ))
        return out


def build_ga4_client(s, root=None):
    """Credentials, in order: a service account file that exists (GA4_CREDENTIALS_FILE) → the
    Google user of `vacho google-auth` (same OAuth as Google Ads, with analytics.readonly) →
    Application Default Credentials."""
    from pathlib import Path

    from google.analytics.data_v1beta import BetaAnalyticsDataClient

    from ..errors import ConfigError
    path = s.ga4_credentials_file
    if path and root is not None and not Path(path).is_absolute():
        path = str(Path(root) / path)
    if path and Path(path).is_file():
        from google.oauth2 import service_account
        creds = service_account.Credentials.from_service_account_file(path, scopes=[READONLY_SCOPE])
        return BetaAnalyticsDataClient(credentials=creds)
    if s.gads_client_id and s.gads_client_secret and s.gads_refresh_token:
        from google.oauth2.credentials import Credentials
        creds = Credentials(None, refresh_token=s.gads_refresh_token, client_id=s.gads_client_id,
                            client_secret=s.gads_client_secret,
                            token_uri="https://oauth2.googleapis.com/token", scopes=[READONLY_SCOPE])
        return BetaAnalyticsDataClient(credentials=creds)
    if path:
        raise ConfigError(f"GA4_CREDENTIALS_FILE points to a file that does not exist: {path}",
                          platform="GA4", hint="Leave it empty and run `vacho google-auth` to use your "
                                               "Google login, or fix the path.")
    import google.auth
    creds, _ = google.auth.default(scopes=[READONLY_SCOPE])  # ADC fallback
    return BetaAnalyticsDataClient(credentials=creds)
