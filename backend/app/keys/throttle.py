"""Per-IP limit on failed auth attempts (admin token and gateway key share one bucket).

Only wrong credentials are throttled: a valid gateway key or admin token is accepted from any
address and never counted. Accepted residual risk (Low under D1, audit finding f3): a locked
address can
still keep guessing and a correct guess succeeds, so gateway keys and the admin token must stay
high-entropy.
"""

import math
import threading
import time
from collections import deque
from collections.abc import Callable

from fastapi import FastAPI, Request

from app.errors import GatewayError

MAX_FAILURES = 5
WINDOW_SECONDS = 60.0
_create_lock = threading.Lock()


class FailureThrottle:
    # ponytail: per process and in memory; a shared store if the gateway runs as several workers.
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: dict[str, deque[float]] = {}

    def _recent(self, ip: str, now: float) -> deque[float]:
        times = self._failures.get(ip, deque())
        while times and now - times[0] >= WINDOW_SECONDS:
            times.popleft()
        if not times:
            self._failures.pop(ip, None)
        return times

    def check(self, ip: str) -> None:
        """Raise 429 once `ip` has MAX_FAILURES failures inside the window."""
        with self._lock:
            now = self._clock()
            times = self._recent(ip, now)
            if len(times) >= MAX_FAILURES:
                retry = max(1, math.ceil(WINDOW_SECONDS - (now - times[0])))
                raise GatewayError(
                    429,
                    "too_many_failed_attempts",
                    "Too many failed authentication attempts. Try again later.",
                    headers={"Retry-After": str(retry)},
                )

    def record_failure(self, ip: str) -> None:
        with self._lock:
            now = self._clock()
            # ponytail: sweeps every bucket per failure, O(distinct failing IPs in the window).
            for other in list(self._failures):
                self._recent(other, now)
            self._failures.setdefault(ip, deque()).append(now)


def throttle_for(app: FastAPI) -> FailureThrottle:
    with _create_lock:
        if not hasattr(app.state, "auth_throttle"):
            app.state.auth_throttle = FailureThrottle()
        throttle: FailureThrottle = app.state.auth_throttle
        return throttle


def client_ip(request: Request) -> str:
    """The socket peer; X-Forwarded-For is client-controlled, so it is ignored."""
    return request.client.host if request.client else "unknown"
