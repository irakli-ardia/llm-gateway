"""In-memory cache of deterministic non-streaming completions, private to each gateway key.

Nothing here touches the database or the logs: entries live in this process and vanish on restart.
"""

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI

from app.chat.catalog import Deployment
from app.chat.schemas import ChatRequest
from app.keys.models import utcnow
from app.usage.models import DeploymentAttempt

TTL_SECONDS = 300
MAX_ENTRIES = 256


@dataclass(frozen=True)
class Entry:
    expires: float
    deployment: Deployment  # the winner of the call that filled the entry, with its prices
    body: dict[str, Any]  # the response exactly as first returned


class Cache:
    # ponytail: per process, oldest entry evicted first; a shared store if there are many workers.
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._entries: dict[str, Entry] = {}

    def get(self, key: str) -> Entry | None:
        entry = self._entries.get(key)
        if entry is not None and entry.expires <= self._clock():
            del self._entries[key]
            return None
        return entry

    def put(self, key: str, deployment: Deployment, body: dict[str, Any]) -> None:
        self._entries.pop(key, None)
        self._entries[key] = Entry(self._clock() + TTL_SECONDS, deployment, body)
        if len(self._entries) > MAX_ENTRIES:
            del self._entries[next(iter(self._entries))]


def cacheable(body: ChatRequest) -> bool:
    """Only a non-streaming call at temperature 0 repeats; unset means the provider's default."""
    return not body.stream and body.temperature == 0


def cache_key(key_id: int, body: ChatRequest) -> str:
    """The gateway key id is part of the digest, so one key never reads another's entries."""
    return hashlib.sha256(f"{key_id}:{body.model_dump_json()}".encode()).hexdigest()


def cache_for(app: FastAPI) -> Cache:
    # Called from the event loop only, with no await in between, so no lock is needed.
    if not hasattr(app.state, "chat_cache"):
        app.state.chat_cache = Cache()
    cache: Cache = app.state.chat_cache
    return cache


def hit_attempt(request_id: str, deployment: Deployment, currency: str) -> DeploymentAttempt:
    """The ledger row of a hit: nothing was sent upstream, so usage is known to be zero (cost 0)."""
    now = utcnow()
    return DeploymentAttempt(
        request_id=request_id,
        attempt_no=1,
        provider=deployment.provider,
        deployment_id=deployment.id,
        upstream_model=deployment.upstream_model,
        input_price_per_1m=deployment.input_price_per_1m,
        output_price_per_1m=deployment.output_price_per_1m,
        currency=currency,
        started_at=now,
        finished_at=now,
        latency_ms=0,
        outcome="cached",
        injected=False,
        input_tokens=0,
        output_tokens=0,
    )
