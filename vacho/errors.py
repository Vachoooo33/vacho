"""Error hierarchy.

Every failure surfaced to Claude goes through one of these classes, so the
message is always actionable (what failed, on which platform, what to do).
"""


class VachoError(Exception):
    """Base error. `platform` prefixes the message so Claude knows the source."""

    def __init__(self, message: str, platform: str | None = None, hint: str | None = None):
        self.platform = platform
        self.hint = hint
        prefix = f"[{platform}] " if platform else ""
        suffix = f" Hint: {hint}" if hint else ""
        super().__init__(f"{prefix}{message}{suffix}")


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


class GuardrailError(VachoError):
    """A write was blocked by a safety rule (limit exceeded, no confirm...)."""
