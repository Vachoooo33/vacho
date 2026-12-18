"""Google Search Console (0.59): organic Google search, read-only.

- Same Google login as Google Ads and GA4 (`vacho google-auth`), with the webmasters.readonly scope.
- One property per client: GSC_SITE_URL in clients/<client>.env, as Search Console writes it:
  `sc-domain:example.com` (domain property) or `https://www.example.com/` (URL prefix).
- Two reads per window: totals per day (complete) and the detail per day, query, page, country and device.
  Google leaves anonymised queries out of any report with the query dimension, so the detail adds up to
  less than the totals: totals always come from the first read.
- dataState "all": the last 2-3 days are still provisional; the incremental sync re-reads the last 7 days.
"""
from __future__ import annotations

import time
from urllib.parse import quote

from ..dates import DateRange
from ..errors import APIError, ConfigError, RateLimitError
from ..retry import call_with_retry

SCOPE = "https://www.googleapis.com/auth/webmasters.readonly"
BASE = "https://searchconsole.googleapis.com/webmasters/v3"
DETAIL = ["date", "query", "page", "country", "device"]
PAGE = 25000          # Search Console's maximum rows per request
MAX_ROWS = 250_000    # per window: a guard for very large sites


class _Retry(Exception):
    def __init__(self, err: Exception, delay: float | None = None):
        super().__init__(str(err))
        self.err, self.delay = err, delay


def _error(resp) -> Exception:
    try:
        msg = (resp.json().get("error") or {}).get("message") or resp.text[:300]
    except ValueError:
        msg = resp.text[:300]
    low = msg.lower()
    if resp.status_code == 429 or "quota" in low or "rate" in low:
        return RateLimitError(f"Search Console: {msg}", platform="Search Console")
    if resp.status_code == 403 and "scope" in low:
        return ConfigError("Your Google login does not include Search Console yet.", platform="Search Console",
                           hint="Run `vacho google-auth` again (it now asks for Search Console too); it replaces "
                                "the previous login.")
    if resp.status_code == 403 and ("has not been used" in low or "is disabled" in low):
        return ConfigError("The Search Console API is not enabled in your Google Cloud project.",
                           platform="Search Console",
                           hint="Enable «Google Search Console API» in the same project as Google Ads / GA4: "
                                "https://console.cloud.google.com/apis/library/searchconsole.googleapis.com "
                                "(wait 2 minutes and sync again).")
    if resp.status_code == 403:
        return ConfigError(f"Search Console refused the property: {msg}", platform="Search Console",
                           hint="Add the Google user of `vacho google-auth` in Search Console → Settings → Users "
                                "and permissions (Restricted is enough), or check GSC_SITE_URL.")
    if resp.status_code == 404:
        return ConfigError(f"Search Console has no such property: {msg}", platform="Search Console",
                           hint="GSC_SITE_URL is written as in Search Console: sc-domain:example.com or "
                                "https://www.example.com/ (with the final slash). `gsc_sites` lists yours.")
    if resp.status_code == 401:
        return ConfigError("Google rejected the login for Search Console.", platform="Search Console",
                           hint="Run `vacho google-auth` again.")
    return APIError(f"Search Console {resp.status_code}: {msg}", platform="Search Console")


class GSCSource:
    def __init__(self, session, site_url: str, sleep=None):
        self.session, self.site = session, site_url.strip()
        self._sleep = sleep or time.sleep

    def _call(self, method: str, url: str, body: dict | None = None) -> dict:
        def once() -> dict:
            try:
                resp = self.session.request(method, url, json=body, timeout=120)
            except Exception as exc:  # noqa: BLE001 - network or token refresh
                name = type(exc).__name__
                if "RefreshError" in name:
                    raise ConfigError("Google could not refresh the login for Search Console.",
                                      platform="Search Console", hint="Run `vacho google-auth` again.") from exc
                raise _Retry(APIError(f"Network error: {exc}", platform="Search Console")) from exc
            if resp.status_code >= 400:
                err = _error(resp)
                if isinstance(err, RateLimitError) or resp.status_code >= 500:
                    raise _Retry(err)
                raise err
            return resp.json()

        try:
            return call_with_retry(once, lambda e: (isinstance(e, _Retry), getattr(e, "delay", None)),
                                   sleep=self._sleep)
        except _Retry as r:
            raise r.err from None

    def sites(self) -> list[dict]:
        """Properties this Google login can see: [{siteUrl, permissionLevel}]."""
        return self._call("GET", f"{BASE}/sites").get("siteEntry") or []

    def query(self, dr: DateRange, dimensions: list[str]) -> list[dict]:
        """searchAnalytics.query for every row (paged) → [{dimension: value…, clicks, impressions, position}]."""
        url = f"{BASE}/sites/{quote(self.site, safe='')}/searchAnalytics/query"
        out, start = [], 0
        while True:
            body = {"startDate": dr.start.isoformat(), "endDate": dr.end.isoformat(), "dimensions": dimensions,
                    "type": "web", "dataState": "all", "rowLimit": PAGE, "startRow": start}
            rows = self._call("POST", url, body).get("rows") or []
            for r in rows:
                rec = dict(zip(dimensions, r.get("keys") or []))
                rec.update(clicks=float(r.get("clicks") or 0), impressions=float(r.get("impressions") or 0),
                           position=float(r.get("position") or 0))
                out.append(rec)
            start += len(rows)
            if len(rows) < PAGE or start >= MAX_ROWS:
                return out

    def totals(self, dr: DateRange) -> list[dict]:
        return self.query(dr, ["date"])

    def detail(self, dr: DateRange) -> list[dict]:
        return self.query(dr, DETAIL)


def build_gsc_session(s):
    """The Google login of `vacho google-auth` (root .env), as an authorised HTTP session."""
    if not (s.gads_client_id and s.gads_client_secret and s.gads_refresh_token):
        raise ConfigError("Search Console needs the Google login.", platform="Search Console",
                          hint="Run `vacho google-auth` (or `vacho conectar` → Google).")
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2.credentials import Credentials
    creds = Credentials(None, refresh_token=s.gads_refresh_token, client_id=s.gads_client_id,
                        client_secret=s.gads_client_secret, token_uri="https://oauth2.googleapis.com/token",
                        scopes=[SCOPE])
    return AuthorizedSession(creds)
