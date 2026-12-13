"""Generic retry with exponential backoff + jitter.

Decision: one retry policy for all platforms; each source only supplies a
`classify(exc) -> (retryable, delay_hint)` function, because what counts as
"throttled" differs (Meta error codes, gRPC RESOURCE_EXHAUSTED, HTTP 429...).
`sleep` is injectable so tests run instantly.
"""

from __future__ import annotations

import random
import time
from typing import Callable, TypeVar

T = TypeVar("T")


def call_with_retry(
    fn: Callable[[], T],
    classify: Callable[[Exception], tuple[bool, float | None]],
    *,
    max_attempts: int = 4,
    base_delay: float = 2.0,
    max_delay: float = 60.0,
    sleep: Callable[[float], None] = time.sleep,
) -> T:
    attempt = 0
    while True:
        attempt += 1
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - classified below
            retryable, hint = classify(exc)
            if not retryable or attempt >= max_attempts:
                raise
            delay = hint if hint is not None else base_delay * 2 ** (attempt - 1)
            sleep(min(max_delay, delay) + random.uniform(0, 0.5))
