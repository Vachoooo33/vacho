"""Meta Graph API transport.

`MetaReadClient` only exposes `get()`: read-only is enforced by construction.
The write client (vacho/writes/meta_write.py) is a separate class with its
own token, so a read code path can never accidentally mutate anything.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from typing import Any, Callable

import requests

from ..errors import APIError, AuthError, BusyError, RateLimitError
from ..retry import call_with_retry

GRAPH = "https://graph.facebook.com"
# Throttling codes: 4 app limit, 17 user limit, 32 page limit, 613 calls,
# 80000-80014 business-use-case (ads insights / ads management) limits.
THROTTLE_CODES = {4, 17, 32, 613, *range(80000, 80015)}
TRANSIENT_CODES = {1, 2}  # Meta stumbled on its side: it often answers these with HTTP 400, not 500
AUTH_CODES = {102, 190, 200, 210, 272, 294, 10}
MAX_PAGES = 100
HICCUP = ("Meta had a hiccup on its side, not your keys. A read: run it again in a few minutes. A change: check in Ads "
          "Manager whether it went through before repeating it.")


class _Retryable(Exception):
    def __init__(self, err: Exception, delay: float | None = None):
        self.err, self.delay = err, delay


def appsecret_proof(token: str, secret: str | None) -> dict:
    """Meta best practice: proves the call comes from your app (stolen token alone fails)."""
    if not secret:
        return {}
    return {"appsecret_proof": hmac.new(secret.encode(), token.encode(), hashlib.sha256).hexdigest()}


def _error_of(resp: requests.Response) -> dict:
    """The error Meta sent. When its service is struggling the JSON can arrive cut or with something glued on
    (0.60.2): what matters is still read from it, or a passing hiccup would look like an unknown error."""
    try:
        body = resp.json()
    except ValueError:
        body = None
        text = resp.text or ""
        if "{" in text:
            try:
                body, _ = json.JSONDecoder().raw_decode(text, text.index("{"))
            except ValueError:
                pass
    if isinstance(body, dict):
        return body["error"] if isinstance(body.get("error"), dict) else {}
    err: dict[str, Any] = {}
    for key, value in re.findall(r'"(code|error_subcode|message|error_user_msg|fbtrace_id|is_transient)"\s*:\s*'
                                 r'(\d+|true|false|"(?:[^"\\]|\\.)*")', resp.text or ""):
        try:
            err.setdefault(key, json.loads(value))
        except ValueError:
            pass
    return err


def parse_meta_error(resp: requests.Response) -> Exception:
    err = _error_of(resp)
    code = err.get("code")
    msg = err.get("error_user_msg") or err.get("message") or resp.text[:300]
    detail = f"{msg} (HTTP {resp.status_code}, code {code}, subcode {err.get('error_subcode')}, " \
             f"fbtrace_id {err.get('fbtrace_id')})"
    if code in THROTTLE_CODES or resp.status_code == 429:
        return RateLimitError(f"Rate limited: {detail}", platform="Meta",
                              hint="Meta throttles per ad account; wait a few minutes or use a "
                                   "shorter date range / higher level.")
    if code in AUTH_CODES or resp.status_code in (401, 403):
        return AuthError(f"Auth/permission error: {detail}", platform="Meta",
                         hint="Check the token is valid, not expired, has ads_read on this ad "
                              "account, and META_AD_ACCOUNT_ID is correct.")
    if code in TRANSIENT_CODES or err.get("is_transient") is True or resp.status_code >= 500:
        return BusyError(detail, platform="Meta", hint=HICCUP)
    return APIError(detail, platform="Meta")


def _retry_delay(resp: requests.Response) -> float | None:
    ra = resp.headers.get("Retry-After")
    return float(ra) if ra and ra.replace(".", "", 1).isdigit() else None


def usage(resp) -> dict:
    """{"pct": 0-100+, "wait_min": minutes or 0} from the usage headers Meta sends with its answers (0.61): how
    close the ad account is to being throttled. Missing or odd headers read as 0: they never stop a call."""
    headers = getattr(resp, "headers", None) or {}
    pct, wait = 0.0, 0.0

    def num(v) -> float:
        return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0
    for name in ("X-Business-Use-Case-Usage", "X-Ad-Account-Usage"):
        try:
            data = json.loads(headers.get(name) or headers.get(name.lower()) or "{}")
        except (ValueError, TypeError):
            continue
        if not isinstance(data, dict):
            continue
        rows = [data] if "acc_id_util_pct" in data else \
            [r for v in data.values() if isinstance(v, list) for r in v if isinstance(r, dict)]
        for r in rows:
            pct = max(pct, *(num(r.get(k)) for k in ("call_count", "total_cputime", "total_time", "acc_id_util_pct")))
            wait = max(wait, num(r.get("estimated_time_to_regain_access")))
    return {"pct": pct, "wait_min": wait}


class MetaReadClient:
    def __init__(self, token: str, app_secret: str | None = None, version: str = "v24.0",
                 session: requests.Session | None = None,
                 sleep: Callable[[float], None] = time.sleep, timeout: float = 60):
        self._token = token
        self._auth = {"access_token": token, **appsecret_proof(token, app_secret)}
        self.base = f"{GRAPH}/{version}"
        self._session = session or requests.Session()
        self._sleep = sleep
        self._timeout = timeout

    def get(self, path_or_url: str, params: dict[str, Any] | None = None, busy_tries: int = 4) -> dict:
        """busy_tries: how many times to ask when Meta stumbles (codes 1 and 2); throttling always waits its turn."""
        url = path_or_url if path_or_url.startswith("http") else f"{self.base}/{path_or_url.lstrip('/')}"
        # `paging.next` URLs already embed all params incl. token.
        query = None if path_or_url.startswith("http") else {**(params or {}), **self._auth}

        stumbles = 0

        def once() -> dict:
            nonlocal stumbles
            try:
                resp = self._session.get(url, params=query, timeout=self._timeout)
            except requests.RequestException as exc:
                raise _Retryable(APIError(f"Network error: {exc}", platform="Meta")) from exc
            if resp.status_code < 400:
                try:
                    body = resp.json()
                except ValueError:
                    err = BusyError("The answer arrived cut.", platform="Meta", hint=HICCUP)
                else:
                    if not (isinstance(body, dict) and isinstance(body.get("error"), dict) and "data" not in body):
                        return body
                    err = parse_meta_error(resp)
            else:
                err = parse_meta_error(resp)
            stumbles += isinstance(err, BusyError)
            if stumbles >= busy_tries:
                raise err
            if isinstance(err, (RateLimitError, BusyError)):
                raise _Retryable(err, _retry_delay(resp))
            raise err

        try:
            return call_with_retry(once, lambda e: (isinstance(e, _Retryable),
                                                    getattr(e, "delay", None)), sleep=self._sleep)
        except _Retryable as r:
            raise r.err from None

    def get_all(self, path: str, params: dict[str, Any], **how) -> list[dict]:
        """Follow cursor pagination (`paging.next`) until exhausted."""
        data, page = [], self.get(path, params, **how)
        for _ in range(MAX_PAGES):
            data.extend(page.get("data", []))
            nxt = page.get("paging", {}).get("next")
            if not nxt:
                return data
            page = self.get(nxt, **how)
        raise APIError(f"More than {MAX_PAGES} pages; narrow the date range or use a higher level.",
                       platform="Meta")
