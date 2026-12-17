"""Retry transient reads only. Counters count actual attempts, including the initial call."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import TypeVar

from .errors import Problem

T = TypeVar("T")


def read_with_retry(call: Callable[[], T], retries: int, on_retry: Callable[[], None]) -> T:
    for attempt in range(retries + 1):
        try:
            return call()
        except Problem as err:
            if not err.retryable or attempt == retries:
                raise
            on_retry()
            time.sleep(min(0.25 * 2**attempt, 3))
    raise ValueError("Negative retry budget")
