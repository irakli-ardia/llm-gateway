import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
from alembic.command import downgrade, upgrade
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import inspect
from test_chat import BODY, COMPLETION, MESSAGES

from app.chat.routes import _ReleasingResponse
from app.config import Settings
from app.db import make_engine
from app.main import create_app
from app.seed import ALEMBIC_INI

ADMIN = {"Authorization": "Bearer admin-test-token"}
PATH = "/v1/chat/completions"


Reply = Callable[[httpx.Request], httpx.Response | Awaitable[httpx.Response]]


class Upstream:
    """Mock provider transport whose `reply` may be async, so a test can hold a call open."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.reply: Reply = lambda _: httpx.Response(200, json=COMPLETION)

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        result = self.reply(request)
        return result if isinstance(result, httpx.Response) else await result


@pytest.fixture
def upstream() -> Upstream:
    return Upstream()


@pytest.fixture
def app(db: Path, upstream: Upstream) -> FastAPI:
    settings = Settings("upstream-test-key", "admin-test-token", db)
    return create_app(settings, httpx.MockTransport(upstream))


@pytest.fixture
def api(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


def new_key(api: TestClient, **limits: Any) -> dict[str, str]:
    response = api.post("/admin/keys", json={"name": "k", **limits}, headers=ADMIN)
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['secret']}"}


def test_migration_adds_and_removes_the_columns(tmp_path: Path) -> None:
    path = tmp_path / "m.db"
    config = Config(ALEMBIC_INI)
    config.attributes["db_path"] = path
    upgrade(config, "head")
    engine = make_engine(path)
    names = {c["name"] for c in inspect(engine).get_columns("gateway_keys")}
    assert {"rate_limit_per_minute", "budget"} <= names
    downgrade(config, "0002")
    names = {c["name"] for c in inspect(make_engine(path)).get_columns("gateway_keys")}
    assert not {"rate_limit_per_minute", "budget"} & names
    engine.dispose()


def test_limits_are_stored_and_listed(api: TestClient) -> None:
    new_key(api, rate_limit_per_minute=5, budget="1.50")
    new_key(api)
    first, second = api.get("/admin/keys", headers=ADMIN).json()["data"][::-1]
    assert (first["rate_limit_per_minute"], first["budget"]) == (5, "1.50")
    assert (second["rate_limit_per_minute"], second["budget"]) == (None, None)


@pytest.mark.parametrize(
    "limits",
    [
        {"rate_limit_per_minute": 0},
        {"rate_limit_per_minute": "5"},
        {"budget": "-1"},
        {"budget": "abc"},
        {"budget": "NaN"},
        {"budget": "Infinity"},
        {"budget": 1},
    ],
)
def test_bad_limits_are_400(api: TestClient, limits: dict[str, Any]) -> None:
    response = api.post("/admin/keys", json={"name": "k", **limits}, headers=ADMIN)
    assert response.status_code == 400


def test_rate_limit_gives_429_with_retry_after(api: TestClient) -> None:
    key = new_key(api, rate_limit_per_minute=2)
    assert [api.post(PATH, json=BODY, headers=key).status_code for _ in range(2)] == [200, 200]
    response = api.post(PATH, json=BODY, headers=key)
    assert response.status_code == 429
    assert response.json()["error"]["code"] == "rate_limit_exceeded"
    assert 1 <= int(response.headers["Retry-After"]) <= 60
    other = new_key(api, rate_limit_per_minute=2)
    assert api.post(PATH, json=BODY, headers=other).status_code == 200


MAX_TOKENS = 5
TIMEOUT = 10  # seconds: a regression must fail, never hang
CAPPED = BODY | {"max_tokens": MAX_TOKENS}
ACTUAL = Decimal("0.00000165")  # 3 prompt + 2 completion tokens at the primary's 0.15 / 0.60
NO_USAGE = {k: v for k, v in COMPLETION.items() if k != "usage"}
SMALLEST = Decimal("0.000000000000000000000000000001")


def amounts(app: FastAPI) -> list[Decimal]:
    """The per-deployment reservations of CAPPED, worked out here from the catalog prices."""
    prompt = sum(len(m["content"].encode()) + 16 for m in MESSAGES)
    return [
        (prompt * d.input_price_per_1m + MAX_TOKENS * d.output_price_per_1m) / 1_000_000
        for d in app.state.catalog.deployments("smart-chat")
    ]


def total(app: FastAPI) -> Decimal:
    return sum(amounts(app), Decimal(0))


def held(db: Path) -> list[Decimal]:
    engine = make_engine(db)
    try:
        with engine.connect() as conn:
            rows = conn.exec_driver_sql("select amount from budget_holds order by id").all()
        return [Decimal(amount) for (amount,) in rows]
    finally:
        engine.dispose()


def with_app(app: FastAPI, scenario: Callable[[httpx.AsyncClient], Awaitable[None]]) -> None:
    async def run() -> None:
        async with app.router.lifespan_context(app):
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
                await scenario(client)

    asyncio.run(asyncio.wait_for(run(), TIMEOUT))


async def admin_key(client: httpx.AsyncClient, **limits: Any) -> dict[str, str]:
    response = await client.post("/admin/keys", json={"name": "k", **limits}, headers=ADMIN)
    return {"Authorization": f"Bearer {response.json()['secret']}"}


def ok(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=COMPLETION)


def test_budget_needs_max_tokens_and_unknown_alias_is_still_404(api: TestClient) -> None:
    key = new_key(api, budget="1")
    response = api.post(PATH, json=BODY, headers=key)
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "max_tokens_required"
    assert api.post(PATH, json=BODY | {"model": "nope"}, headers=key).status_code == 404
    assert api.post(PATH, json=BODY, headers=new_key(api)).status_code == 200  # no cap: unchanged


def test_reservation_boundary_is_exact_and_covers_every_deployment(
    api: TestClient, app: FastAPI, db: Path
) -> None:
    fits = new_key(api, budget=str(total(app)))
    assert api.post(PATH, json=CAPPED, headers=fits).status_code == 200
    for budget in (total(app) - SMALLEST, max(amounts(app))):  # the dearest one alone is not enough
        short = new_key(api, budget=str(budget))
        response = api.post(PATH, json=CAPPED, headers=short)
        assert response.status_code == 429
        assert response.json()["error"]["code"] == "budget_exceeded"
        assert "Retry-After" not in response.headers
    assert held(db) == []  # the admitted call settled; the refused ones held nothing


def test_recorded_spend_counts_against_the_cap(api: TestClient, app: FastAPI) -> None:
    key = new_key(api, budget=str(total(app) + 2 * ACTUAL))
    codes = [api.post(PATH, json=CAPPED, headers=key).status_code for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_missing_usage_stays_charged_instead_of_freeing_the_budget(
    api: TestClient, app: FastAPI, upstream: Upstream, db: Path
) -> None:
    key = new_key(api, budget=str(total(app) * Decimal("1.5")))
    upstream.reply = lambda _: httpx.Response(200, json=NO_USAGE)
    assert api.post(PATH, json=CAPPED, headers=key).status_code == 200
    assert held(db) == [amounts(app)[0]]  # the winning attempt's cost is unknown: still charged
    upstream.reply = ok
    response = api.post(PATH, json=CAPPED, headers=key)
    assert response.status_code == 429  # with usage reported, the same call would have fit


def test_a_failed_fallback_attempt_stays_charged_with_the_successful_one_settled(
    api: TestClient, app: FastAPI, upstream: Upstream, db: Path
) -> None:
    key = new_key(api, budget=str(total(app) * 2))
    replies = iter([httpx.Response(503, json={"error": "x"}), httpx.Response(200, json=COMPLETION)])
    upstream.reply = lambda _: next(replies)
    assert api.post(PATH, json=CAPPED, headers=key).status_code == 200
    assert len(upstream.requests) == 2  # both deployments were tried
    assert held(db) == [amounts(app)[0]]  # the failed attempt could have been billed


def test_overlapping_calls_cannot_both_reserve_the_same_budget(
    app: FastAPI, upstream: Upstream, db: Path
) -> None:
    started, proceed = asyncio.Event(), asyncio.Event()

    async def gated(request: httpx.Request) -> httpx.Response:
        started.set()
        await asyncio.wait_for(proceed.wait(), TIMEOUT)
        return httpx.Response(200, json=COMPLETION)

    async def scenario(client: httpx.AsyncClient) -> None:
        key = await admin_key(client, budget=str(total(app) * Decimal("1.5")))
        upstream.reply = gated
        first = asyncio.create_task(client.post(PATH, json=CAPPED, headers=key))
        try:
            await asyncio.wait_for(started.wait(), TIMEOUT)
            second = await client.post(PATH, json=CAPPED, headers=key)  # overlaps the first
            assert second.status_code == 429
            assert len(upstream.requests) == 1  # never reached the provider
        finally:
            proceed.set()  # always let the first call end, so a failure cannot leave it hanging
        assert (await first).status_code == 200
        upstream.reply = ok
        assert (await client.post(PATH, json=CAPPED, headers=key)).status_code == 200

    with_app(app, scenario)
    assert held(db) == []


@pytest.mark.parametrize("ending", ["upstream_error", "cancelled"])
def test_calls_with_unknown_cost_keep_a_conservative_charge(
    app: FastAPI, upstream: Upstream, db: Path, ending: str
) -> None:
    started = asyncio.Event()

    async def hang(request: httpx.Request) -> httpx.Response:
        started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async def scenario(client: httpx.AsyncClient) -> None:
        key = await admin_key(client, budget=str(total(app) * Decimal("1.5")))
        if ending == "upstream_error":
            upstream.reply = lambda _: httpx.Response(500, json={"error": "x"})
            assert (await client.post(PATH, json=CAPPED, headers=key)).status_code == 500
        else:
            upstream.reply = hang
            task = asyncio.create_task(client.post(PATH, json=CAPPED, headers=key))
            await asyncio.wait_for(started.wait(), TIMEOUT)
            task.cancel()  # the call never finalized: whether it was billed is unknown
            await asyncio.gather(task, return_exceptions=True)
        upstream.reply = ok
        assert (await client.post(PATH, json=CAPPED, headers=key)).status_code == 429

    with_app(app, scenario)
    assert held(db) != []


def test_holds_are_shared_across_workers_and_survive_a_restart(db: Path) -> None:
    gate, started = asyncio.Event(), asyncio.Event()

    async def gated(request: httpx.Request) -> httpx.Response:
        started.set()
        await asyncio.wait_for(gate.wait(), TIMEOUT)
        return httpx.Response(200, json=COMPLETION)

    def worker(handler: Callable[[httpx.Request], Any]) -> FastAPI:
        settings = Settings("upstream-test-key", "admin-test-token", db)
        return create_app(settings, httpx.MockTransport(handler))

    one, two = worker(gated), worker(lambda _: httpx.Response(200, json=COMPLETION))

    async def call(app: FastAPI, key: dict[str, str]) -> httpx.Response:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://t"
        ) as c:
            return await c.post(PATH, json=CAPPED, headers=key)

    async def run() -> None:
        async with one.router.lifespan_context(one), two.router.lifespan_context(two):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=one), base_url="http://t"
            ) as admin:
                key = await admin_key(admin, budget=str(total(one) * Decimal("1.5")))
            first = asyncio.create_task(call(one, key))
            await asyncio.wait_for(started.wait(), TIMEOUT)
            assert (await call(two, key)).status_code == 429  # another worker sees the hold
            first.cancel()  # the first worker dies mid-call: its hold is never settled
            await asyncio.gather(first, return_exceptions=True)
        restarted = worker(lambda _: httpx.Response(200, json=COMPLETION))
        async with restarted.router.lifespan_context(restarted):
            assert (await call(restarted, key)).status_code == 429  # a restart forgets nothing

    asyncio.run(asyncio.wait_for(run(), TIMEOUT))
    assert held(db) != []


def test_the_rate_limit_window_is_per_worker(db: Path) -> None:
    def worker() -> FastAPI:
        return create_app(
            Settings("upstream-test-key", "admin-test-token", db), httpx.MockTransport(Upstream())
        )

    one, two = worker(), worker()

    async def run() -> None:
        async with one.router.lifespan_context(one), two.router.lifespan_context(two):
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=one), base_url="http://t"
            ) as admin:
                key = await admin_key(admin, rate_limit_per_minute=1)
            for app in (one, two):  # one allowed call per worker: the limit is not shared
                transport = httpx.ASGITransport(app=app)
                async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
                    assert (await c.post(PATH, json=BODY, headers=key)).status_code == 200
                    assert (await c.post(PATH, json=BODY, headers=key)).status_code == 429

    asyncio.run(asyncio.wait_for(run(), TIMEOUT))


def test_stream_settles_after_the_relay_is_finalized() -> None:
    events: list[str] = []

    class FakeRelay:
        deployment_id = "d"

        async def body(self) -> AsyncIterator[bytes]:
            await asyncio.Event().wait()  # a stream that never ends: the client disconnects
            yield b""

        async def close(self, outcome: str, *_: object) -> None:
            events.append(f"close:{outcome}")

    async def receive() -> dict[str, Any]:
        return {"type": "http.disconnect"}

    async def send(_: Any) -> None:
        return None

    response = _ReleasingResponse(FakeRelay(), lambda: events.append("settle"))  # type: ignore[arg-type]  # duck-typed relay: only these members are used
    scope = {"type": "http", "asgi": {"spec_version": "2.3"}}
    asyncio.run(asyncio.wait_for(response(scope, receive, send), TIMEOUT))
    assert events == ["close:cancelled", "settle"]


def test_a_failed_attempt_record_keeps_every_hold(
    api: TestClient, app: FastAPI, upstream: Upstream, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object) -> None:
        raise RuntimeError("ledger down")

    key = new_key(api, budget=str(total(app) * 2))
    upstream.reply = lambda _: httpx.Response(503, json={"error": "x"})  # primary falls back
    monkeypatch.setattr("app.chat.router.record_attempt", fail)
    response = api.post(PATH, json=CAPPED, headers=key)
    assert response.status_code == 500
    assert held(db) == amounts(app)  # the primary may have been billed: nothing is released


def test_holds_of_a_call_that_never_started_are_released(
    api: TestClient, app: FastAPI, upstream: Upstream, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_: object) -> None:
        raise RuntimeError("ledger down")

    key = new_key(api, budget=str(total(app)))
    monkeypatch.setattr("app.chat.routes.start_request", fail)
    assert api.post(PATH, json=CAPPED, headers=key).status_code == 500
    assert upstream.requests == []  # nothing was sent, so nothing can have been billed
    assert held(db) == []
    monkeypatch.undo()
    assert api.post(PATH, json=CAPPED, headers=key).status_code == 200  # the budget is intact
