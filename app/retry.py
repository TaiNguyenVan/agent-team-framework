"""Retry policy for model calls: which errors to retry and how long to wait."""

from __future__ import annotations

import random
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

# 408 Request Timeout, 429 Too Many Requests and server errors are usually
# temporary. 501 Not Implemented and 505 HTTP Version Not Supported are not.
RETRYABLE_STATUSES = frozenset({408, 429, 500, 502, 503, 504})

# A Retry-After longer than this is not waited for: the run fails instead of
# sitting silent for a long time.
MAX_RETRY_AFTER_SECONDS = 600.0


def is_retryable_status(status: int) -> bool:
    return status in RETRYABLE_STATUSES or (500 <= status <= 599 and status not in {501, 505})


def parse_retry_after(value: str | None, now: datetime | None = None) -> float | None:
    """Seconds to wait from a Retry-After header (seconds or an HTTP date)."""
    if not value:
        return None
    value = value.strip()
    try:
        seconds = float(value)
    except ValueError:
        try:
            when = parsedate_to_datetime(value)
        except (TypeError, ValueError, IndexError):
            return None
        if when is None:
            return None
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        seconds = (when - (now or datetime.now(timezone.utc))).total_seconds()
    if seconds != seconds:  # NaN
        return None
    return max(seconds, 0.0)


def backoff_delay(
    attempt: int,
    base: float,
    cap: float,
    rng: random.Random | None = None,
) -> float:
    """Exponential backoff with jitter for the wait after failed ``attempt`` (1-based).

    The ceiling doubles each attempt (base, 2*base, 4*base...) up to ``cap``;
    the wait is a random value between half the ceiling and the ceiling, so
    several runs that fail together do not all retry at the same moment.
    """
    if base <= 0:
        return 0.0
    ceiling = min(cap, base * (2 ** max(attempt - 1, 0)))
    rng = rng or random
    return ceiling / 2 + rng.uniform(0, ceiling / 2)


def retry_delay(
    attempt: int,
    base: float,
    cap: float,
    retry_after: float | None = None,
    rng: random.Random | None = None,
) -> float | None:
    """Wait before the next attempt, or None if the server asks for too long.

    A Retry-After from the server is followed as given (it knows when it will
    accept requests again); otherwise exponential backoff is used.
    """
    if retry_after is not None:
        if retry_after > MAX_RETRY_AFTER_SECONDS:
            return None
        return retry_after
    return backoff_delay(attempt, base, cap, rng)
