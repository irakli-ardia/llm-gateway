"""Per-deployment circuit breaker: skips a deployment after repeated retryable failures."""

import time
from collections.abc import Callable
from dataclasses import dataclass
from weakref import WeakKeyDictionary

from sqlalchemy import Engine

THRESHOLD = 3  # consecutive retryable failures that open a deployment
COOLDOWN = 30.0  # seconds an open deployment is skipped before one probe is allowed


@dataclass
class _State:
    failures: int = 0
    opened_at: float | None = None


class Breaker:
    """In-memory and per worker; state is lost on restart. Called only from the event loop."""

    def __init__(
        self,
        threshold: int = THRESHOLD,
        cooldown: float = COOLDOWN,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._threshold, self._cooldown, self._clock = threshold, cooldown, clock
        self._states: dict[str, _State] = {}

    def allow(self, deployment_id: str) -> bool:
        state = self._states.get(deployment_id)
        if state is None or state.opened_at is None:
            return True
        if self._clock() - state.opened_at < self._cooldown:
            return False
        state.opened_at = self._clock()  # half-open: one probe now, others wait a new cooldown
        return True

    def status(self, deployment_id: str) -> tuple[str, int, float | None]:
        """(state, consecutive failures, seconds until the probe) without changing anything."""
        state = self._states.get(deployment_id)
        if state is None:
            return "closed", 0, None
        if state.opened_at is None:
            return "closed", state.failures, None
        remaining = self._cooldown - (self._clock() - state.opened_at)
        return (
            ("open", state.failures, remaining)
            if remaining > 0
            else ("probe_due", state.failures, None)
        )

    def success(self, deployment_id: str) -> None:
        self._states.pop(deployment_id, None)

    def failure(self, deployment_id: str) -> None:
        state = self._states.setdefault(deployment_id, _State())
        state.failures += 1
        if state.opened_at is not None or state.failures >= self._threshold:
            state.opened_at = self._clock()  # a failed probe re-opens at once


_breakers: "WeakKeyDictionary[Engine, Breaker]" = WeakKeyDictionary()


def breaker_for(engine: Engine) -> Breaker:
    """One breaker per app (each app owns its engine), so tests and apps never share state."""
    return _breakers.setdefault(engine, Breaker())
