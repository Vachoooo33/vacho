"""Error hierarchy.

Every failure surfaced to Claude goes through one of these classes, so the
message is always actionable (what failed, on which platform, what to do).
"""

import re

# A network failure quotes the whole address, and some addresses carry the key (Meta's reads): it never gets out of here
_KEYS = re.compile(r"(?i)((?:access_token|refresh_token|client_secret|appsecret_proof|input_token)(?:=|%3D))[^\s&'\")\]}]+")
_META_TOKEN = re.compile(r"\bEAA[A-Za-z0-9]{10,}")


class VachoError(Exception):
    """Base error. `platform` prefixes the message so Claude knows the source."""

    def __init__(self, message: str, platform: str | None = None, hint: str | None = None):
        self.platform = platform
        self.hint = hint
        prefix = f"[{platform}] " if platform else ""
        suffix = f" Hint: {hint}" if hint else ""
        super().__init__(_META_TOKEN.sub("[token]", _KEYS.sub(r"\1[oculto]", f"{prefix}{message}{suffix}")))


class ConfigError(VachoError):
    """Missing or invalid configuration (.env)."""


class InputError(VachoError):
    """Bad tool arguments (date range, level, dimension...)."""


class AuthError(VachoError):
    """Token expired, missing permissions, wrong account."""


class RateLimitError(VachoError):
    """Still throttled after all retries."""


class APIError(VachoError):
    """Any other error returned by the platform API."""


class BusyError(APIError):
    """The platform stumbled on its side; asking again usually works."""


class LostAnswer(APIError):
    """A write went out and its answer never came: it may be done. Look before asking again."""


def may_have_landed(exc: BaseException) -> bool:
    """False only when the platform clearly said no to a write."""
    return isinstance(exc, (LostAnswer, BusyError)) or not isinstance(exc, VachoError)


class GuardrailError(VachoError):
    """A write was blocked by a safety rule (limit exceeded, no confirm...)."""
