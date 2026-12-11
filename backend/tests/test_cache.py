# ruff: noqa: F401, F811  (api, chat_app and upstream are fixtures imported from test_chat)
import logging
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from test_chat import BODY, COMPLETION, PATH, Upstream, api, chat_app, upstream

from app.chat.cache import MAX_ENTRIES, TTL_SECONDS, Cache
from app.chat.catalog import Deployment
from app.db import make_engine

ZERO = BODY | {"temperature": 0}
DEPLOYMENT = Deployment.model_validate(  # prices are decimal strings in the catalog
    {
        "id": "d",
        "provider": "kodikrouter",
        "upstream_model": "m",
        "input_price_per_1m": "1",
        "output_price_per_1m": "1",
    }
)


def attempts(db: Path) -> list[tuple[str, str | None, str | None]]:
    engine = make_engine(db)
    try:
        with engine.connect() as conn:
            rows = conn.exec_driver_sql(
                "select a.outcome, a.cost, r.outcome from deployment_attempts a "
                "join chat_requests r on r.id = a.request_id order by r.started_at"
            ).all()
    finally:
        engine.dispose()
    return [(a, c, r) for a, c, r in rows]


def test_a_repeated_call_at_temperature_zero_is_served_from_memory(
    api: TestClient, upstream: Upstream, db: Path
) -> None:
    first = api.post(PATH, json=ZERO)
    second = api.post(PATH, json=ZERO)
    assert len(upstream.requests) == 1
    assert second.json() == first.json()
    assert "X-Gateway-Cache" not in first.headers
    assert second.headers["X-Gateway-Cache"] == "hit"
    assert second.headers["X-Gateway-Deployment"] == first.headers["X-Gateway-Deployment"]
    (_, paid, _), (outcome, free, _) = attempts(db)
    assert (outcome, Decimal(str(paid)), Decimal(str(free))) == (
        "cached",
        Decimal("0.00000165"),
        Decimal(0),
    )


def test_a_different_request_is_a_miss(api: TestClient, upstream: Upstream) -> None:
    api.post(PATH, json=ZERO)
    api.post(PATH, json=ZERO | {"max_tokens": 5})
    assert len(upstream.requests) == 2


def test_keys_cannot_see_each_others_entries(
    api: TestClient, upstream: Upstream, add_key: Callable[..., str]
) -> None:
    api.post(PATH, json=ZERO)
    other = {"Authorization": f"Bearer {add_key()}"}
    response = api.post(PATH, json=ZERO, headers=other)
    assert "X-Gateway-Cache" not in response.headers
    assert len(upstream.requests) == 2


@pytest.mark.parametrize("change", [{"temperature": 0.5}, {"temperature": None}, {"stream": True}])
def test_only_temperature_zero_non_streaming_calls_are_cached(
    api: TestClient, upstream: Upstream, change: dict[str, object]
) -> None:
    body = BODY | change
    api.post(PATH, json=body).read()
    per_call = len(upstream.requests)
    response = api.post(PATH, json=body)
    response.read()
    assert len(upstream.requests) == 2 * per_call
    assert "X-Gateway-Cache" not in response.headers


def test_no_prompt_or_output_reaches_the_logs(
    api: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    body = ZERO | {"messages": [{"role": "user", "content": "secret-prompt-text"}]}
    api.post(PATH, json=body)
    api.post(PATH, json=body)
    assert "secret-prompt-text" not in caplog.text
    assert "Hi!" not in caplog.text


def test_an_entry_expires_and_the_oldest_is_evicted() -> None:
    now = [0.0]
    cache = Cache(clock=lambda: now[0])
    cache.put("a", DEPLOYMENT, {})
    assert cache.get("a") is not None
    now[0] = TTL_SECONDS
    assert cache.get("a") is None
    for i in range(MAX_ENTRIES + 1):
        cache.put(str(i), DEPLOYMENT, {})
    assert cache.get("0") is None
    assert cache.get(str(MAX_ENTRIES)) is not None
