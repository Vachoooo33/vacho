"""Shared error classification for Google gRPC APIs (GA4 Data API, Google Ads)."""

from __future__ import annotations

from google.api_core import exceptions as gexc

from ..errors import APIError, AuthError, RateLimitError, VachoError

RETRYABLE = (gexc.ResourceExhausted, gexc.ServiceUnavailable, gexc.DeadlineExceeded,
             gexc.InternalServerError, gexc.TooManyRequests)


def classify(exc: Exception) -> tuple[bool, float | None]:
    return isinstance(exc, RETRYABLE), None


def translate(exc: Exception, platform: str, auth_hint: str) -> VachoError:
    if isinstance(exc, VachoError):
        return exc
    if isinstance(exc, (gexc.ResourceExhausted, gexc.TooManyRequests)):
        return RateLimitError(f"Quota exhausted after retries: {exc.message}", platform=platform,
                              hint="Wait and retry, or request fewer dimensions / a shorter range.")
    if isinstance(exc, (gexc.PermissionDenied, gexc.Unauthenticated)):
        return AuthError(f"Permission denied: {exc.message}", platform=platform, hint=auth_hint)
    if isinstance(exc, gexc.InvalidArgument):
        return APIError(f"Invalid request: {exc.message}", platform=platform)
    if isinstance(exc, gexc.GoogleAPICallError):
        return APIError(f"{type(exc).__name__}: {exc.message}", platform=platform)
    return APIError(f"{type(exc).__name__}: {exc}", platform=platform)
