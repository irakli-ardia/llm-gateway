import asyncio
import sqlite3
import threading
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import test_limits
from alembic.command import downgrade, upgrade
from alembic.config import Config
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import inspect
from sqlalchemy.orm import Session
from test_limits import (  # fixtures and helpers shared with the budget tests
    ADMIN,
    CAPPED,
    NO_USAGE,
    PATH,
    TIMEOUT,
    Upstream,
    admin_key,
    amounts,
    held,
    new_key,
    ok,
    total,
    with_app,
)

from app.db import make_engine
from app.keys.manage import settle
from app.seed import ALEMBIC_INI

api, app, upstream = test_limits.api, test_limits.app, test_limits.upstream  # shared fixtures


def holds(api: TestClient, key_id: int) -> list[dict[str, Any]]:
    response = api.get(f"/admin/keys/{key_id}/holds", headers=ADMIN)
    assert response.status_code == 200
    data: list[dict[str, Any]] = response.json()["data"]
    return data


def release(api: TestClient, key_id: int, **body: Any) -> Any:  # the TestClient's response
    payload = {"hold_ids": [], "acknowledge": True, "reason": "provider confirmed no charge"}
    return api.post(f"/admin/keys/{key_id}/holds/release", json=payload | body, headers=ADMIN)


def key_with_hold(api: TestClient, app: FastAPI, upstream: Upstream) -> tuple[int, dict[str, str]]:
    """A capped key whose first call failed upstream, so its primary hold is still charged."""
    headers = new_key(api, budget=str(total(app) * Decimal("1.5")))
    upstream.reply = lambda _: httpx.Response(500, json={"error": "x"})
    assert api.post(PATH, json=CAPPED, headers=headers).status_code == 500
    upstream.reply = ok
    key_id = api.get("/admin/keys", headers=ADMIN).json()["data"][0]["id"]
    return key_id, headers


@pytest.mark.parametrize("ending", ["upstream_error", "no_usage"])
def test_unknown_cost_keeps_its_hold_and_a_capped_key_reaches_429(
    api: TestClient, app: FastAPI, upstream: Upstream, db: Path, ending: str
) -> None:
    headers = new_key(api, budget=str(total(app) * Decimal("1.5")))
    if ending == "upstream_error":
        upstream.reply = lambda _: httpx.Response(500, json={"error": "x"})
        assert api.post(PATH, json=CAPPED, headers=headers).status_code == 500
    else:
        upstream.reply = lambda _: httpx.Response(200, json=NO_USAGE)
        assert api.post(PATH, json=CAPPED, headers=headers).status_code == 200
    assert held(db) == [amounts(app)[0]]
    upstream.reply = ok
    response = api.post(PATH, json=CAPPED, headers=headers)
    assert (response.status_code, response.json()["error"]["code"]) == (429, "budget_exceeded")


def test_cancellation_while_awaiting_admission_leaves_no_hold(
    app: FastAPI, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.keys import manage

    real_admit = manage.admit
    entered, proceed = threading.Event(), threading.Event()

    def slow_admit(*args: Any) -> None:
        entered.set()
        assert proceed.wait(TIMEOUT)
        real_admit(*args)

    monkeypatch.setattr(manage, "admit", slow_admit)

    async def scenario(client: httpx.AsyncClient) -> None:
        key = await admin_key(client, budget=str(total(app) * 2))
        task = asyncio.create_task(client.post(PATH, json=CAPPED, headers=key))
        while not entered.is_set():
            await asyncio.sleep(0.01)
        task.cancel()  # the client went away while the call waited for admission
        proceed.set()
        await asyncio.gather(task, return_exceptions=True)
        await asyncio.sleep(0.3)  # the worker thread finishes inserting its holds

    with_app(app, scenario)
    assert held(db) == []


def test_holds_are_listed_with_their_context(
    api: TestClient, app: FastAPI, upstream: Upstream
) -> None:
    key_id, _ = key_with_hold(api, app, upstream)
    (hold,) = holds(api, key_id)
    assert hold["amount"] == str(amounts(app)[0])
    assert hold["deployment_id"] == "smart-chat-primary"
    assert hold["attempt_outcome"] == "error"
    assert hold["request_id"]
    assert hold["age_seconds"] is not None and hold["age_seconds"] >= 0
    listed = api.get("/admin/keys", headers=ADMIN).json()["data"][0]
    assert Decimal(listed["held_amount"]) == amounts(app)[0]


def test_release_needs_the_admin_token_and_an_explicit_request(
    api: TestClient, app: FastAPI, upstream: Upstream, db: Path
) -> None:
    key_id, gateway = key_with_hold(api, app, upstream)
    (hold,) = holds(api, key_id)
    url = f"/admin/keys/{key_id}/holds/release"
    body = {"hold_ids": [hold["id"]], "acknowledge": True, "reason": "r"}
    assert api.post(url, json=body).status_code == 401
    assert api.post(url, json=body, headers=gateway).status_code == 401
    assert api.get(f"/admin/keys/{key_id}/holds", headers=gateway).status_code == 401
    for bad in (
        {**body, "acknowledge": False},
        {**body, "acknowledge": "yes"},
        {**body, "reason": "  "},
        {**body, "hold_ids": []},
        {**body, "hold_ids": [hold["id"], hold["id"]]},
        {k: v for k, v in body.items() if k != "reason"},
    ):
        assert api.post(url, json=bad, headers=ADMIN).status_code == 400, bad
    assert held(db) == [amounts(app)[0]]  # nothing above freed anything


def test_release_frees_exactly_that_amount_and_keeps_usage_unknown(
    api: TestClient, app: FastAPI, upstream: Upstream, db: Path
) -> None:
    key_id, headers = key_with_hold(api, app, upstream)
    assert api.post(PATH, json=CAPPED, headers=headers).status_code == 429
    (hold,) = holds(api, key_id)
    response = release(api, key_id, hold_ids=[hold["id"]], reason="provider confirmed")
    assert response.status_code == 200
    assert response.json()["released"] == [{"id": hold["id"], "amount": hold["amount"]}]
    assert holds(api, key_id) == []
    listed = api.get("/admin/keys", headers=ADMIN).json()["data"][0]
    assert Decimal(listed["held_amount"]) == 0
    assert api.post(PATH, json=CAPPED, headers=headers).status_code == 200
    engine = make_engine(db)
    with engine.connect() as conn:
        audit = conn.exec_driver_sql(
            "select amount, release_reason, released_at from budget_holds where id = ?",
            (hold["id"],),
        ).one()
        costs = conn.exec_driver_sql(
            "select cost from deployment_attempts where deployment_id = 'smart-chat-primary' "
            "and outcome = 'error'"
        ).all()
    engine.dispose()
    assert Decimal(audit[0]) == amounts(app)[0]
    assert audit[1] == "provider confirmed" and audit[2] is not None
    assert costs == [(None,)]  # the spend stays unknown, not zero


def test_release_refuses_another_keys_hold_unknown_ids_and_repeats(
    api: TestClient, app: FastAPI, upstream: Upstream
) -> None:
    key_id, _ = key_with_hold(api, app, upstream)
    other = api.post("/admin/keys", json={"name": "o"}, headers=ADMIN).json()["id"]
    (hold,) = holds(api, key_id)
    assert release(api, other, hold_ids=[hold["id"]]).status_code == 404
    assert release(api, key_id, hold_ids=[hold["id"], hold["id"] + 99]).status_code == 404
    assert len(holds(api, key_id)) == 1  # a refused batch releases none of it
    assert release(api, key_id, hold_ids=[hold["id"]]).status_code == 200
    assert release(api, key_id, hold_ids=[hold["id"]]).status_code == 409


def test_two_concurrent_releases_free_the_hold_once(
    api: TestClient, app: FastAPI, upstream: Upstream
) -> None:
    key_id, _ = key_with_hold(api, app, upstream)
    (hold,) = holds(api, key_id)
    codes: list[int] = []
    barrier = threading.Barrier(2)

    def attempt() -> None:
        barrier.wait()
        codes.append(release(api, key_id, hold_ids=[hold["id"]]).status_code)

    threads = [threading.Thread(target=attempt) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(TIMEOUT)
    assert sorted(codes) == [200, 409]


def test_settling_after_a_release_cannot_free_it_twice(
    api: TestClient, app: FastAPI, upstream: Upstream, db: Path
) -> None:
    key_id, headers = key_with_hold(api, app, upstream)
    (hold,) = holds(api, key_id)
    assert release(api, key_id, hold_ids=[hold["id"]]).status_code == 200
    settle(app.state.engine, hold["request_id"])  # a late settlement of the same call
    listed = api.get("/admin/keys", headers=ADMIN).json()["data"][0]
    assert Decimal(listed["held_amount"]) == 0
    engine = make_engine(db)
    with engine.connect() as conn:
        rows = conn.exec_driver_sql("select count(*) from budget_holds").scalar()
    engine.dispose()
    assert rows == 1  # the released hold stays as its own audit record
    assert api.post(PATH, json=CAPPED, headers=headers).status_code == 200


def test_a_settle_that_read_a_hold_before_its_release_cannot_delete_it(
    api: TestClient, app: FastAPI, upstream: Upstream, db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    key_id, _ = key_with_hold(api, app, upstream)
    (primary,) = holds(api, key_id)
    with app.state.engine.begin() as conn:  # a deployment the call never tried: settle deletes it
        conn.exec_driver_sql(
            "insert into budget_holds (key_id, request_id, deployment_id, amount) "
            "values (?, ?, 'smart-chat-fallback', '0.5')",
            (key_id, primary["request_id"]),
        )
    (spare,) = [h for h in holds(api, key_id) if h["deployment_id"] == "smart-chat-fallback"]
    read, proceed = threading.Event(), threading.Event()

    class Paused(Session):  # test double: pauses only the settle thread
        def get(self, *args: Any, **kwargs: Any) -> Any:
            if threading.current_thread().name == "settler":  # holds are read, nothing deleted yet
                read.set()
                assert proceed.wait(TIMEOUT)
            return super().get(*args, **kwargs)

    monkeypatch.setattr("app.keys.manage.Session", Paused)
    settler = threading.Thread(
        target=settle, args=(app.state.engine, primary["request_id"]), name="settler"
    )
    settler.start()
    assert read.wait(TIMEOUT)
    assert release(api, key_id, hold_ids=[spare["id"]], reason="late").status_code == 200
    proceed.set()
    settler.join(TIMEOUT)
    engine = make_engine(db)
    with engine.connect() as conn:
        row = conn.exec_driver_sql(
            "select amount, released_at, release_reason from budget_holds where id = ?",
            (spare["id"],),
        ).one_or_none()
    engine.dispose()
    assert row is not None, "settle deleted the released hold's audit row"
    assert Decimal(row[0]) == Decimal("0.5") and row[1] is not None and row[2] == "late"
    listed = api.get("/admin/keys", headers=ADMIN).json()["data"][0]
    assert Decimal(listed["held_amount"]) == amounts(app)[0]  # only the unreleased primary counts


def test_nothing_releases_a_hold_by_age(
    api: TestClient, app: FastAPI, upstream: Upstream, db: Path
) -> None:
    key_id, headers = key_with_hold(api, app, upstream)
    engine = make_engine(db)
    with engine.begin() as conn:
        conn.exec_driver_sql("update budget_holds set created_at = '2000-01-01 00:00:00'")
    engine.dispose()
    assert len(holds(api, key_id)) == 1
    assert api.post(PATH, json=CAPPED, headers=headers).status_code == 429


def test_migration_adds_and_removes_the_hold_columns(tmp_path: Path) -> None:
    path = tmp_path / "m.db"
    config = Config(ALEMBIC_INI)
    config.attributes["db_path"] = path
    upgrade(config, "head")
    engine = make_engine(path)
    names = {c["name"] for c in inspect(engine).get_columns("budget_holds")}
    assert {"created_at", "released_at", "release_reason"} <= names
    downgrade(config, "0004")
    names = {c["name"] for c in inspect(make_engine(path)).get_columns("budget_holds")}
    assert not {"created_at", "released_at", "release_reason"} & names
    engine.dispose()


TABLES = {
    "gateway_keys": "SELECT * FROM gateway_keys ORDER BY id",
    "chat_requests": "SELECT * FROM chat_requests ORDER BY id",
    "deployment_attempts": "SELECT * FROM deployment_attempts ORDER BY id",
    "budget_holds": (
        "SELECT id, key_id, request_id, deployment_id, amount FROM budget_holds ORDER BY id"
    ),
}
EXACT = "0.00000123456789012345678901234567890123"


def _snapshot(path: Path) -> dict[str, list[tuple[Any, ...]]]:
    with sqlite3.connect(path) as db:
        return {name: db.execute(query).fetchall() for name, query in TABLES.items()}


def test_migration_keeps_existing_hold_rows_and_their_relations_both_ways(tmp_path: Path) -> None:
    path = tmp_path / "m.db"
    config = Config(ALEMBIC_INI)
    config.attributes["db_path"] = path
    upgrade(config, "0004")
    with sqlite3.connect(path) as db:
        db.execute("PRAGMA foreign_keys = ON")
        db.execute(
            "INSERT INTO gateway_keys (id, name, prefix, key_hash, created_at, budget)"
            " VALUES (1, 'old', 'gw_old', 'hash-old', '2026-01-02 03:04:05', '1.5')"
        )
        db.execute(
            "INSERT INTO chat_requests (id, key_id, alias, stream, started_at, outcome)"
            " VALUES ('req-old', 1, 'smart-chat', 0, '2026-01-02 03:04:06', 'success')"
        )
        db.execute(
            "INSERT INTO deployment_attempts (request_id, attempt_no, provider, deployment_id,"
            " upstream_model, input_price_per_1m, output_price_per_1m, currency, started_at,"
            " finished_at, latency_ms, outcome, injected, cost, usage_complete)"
            " VALUES ('req-old', 1, 'kodikrouter', 'd1', 'm', '0.1', '0.4', 'USD',"
            " '2026-01-02 03:04:06', '2026-01-02 03:04:07', 1000, 'success', 0, ?, 1)",
            (EXACT,),
        )
        db.execute(
            "INSERT INTO budget_holds (key_id, request_id, deployment_id, amount)"
            " VALUES (1, 'req-old', 'd1', ?)",
            (EXACT,),
        )
    before = _snapshot(path)
    assert before["budget_holds"] == [(1, 1, "req-old", "d1", EXACT)]

    upgrade(config, "0005")
    assert _snapshot(path) == before  # same rows, same exact values, in every old column
    with sqlite3.connect(path) as db:
        added = db.execute(
            "SELECT created_at, released_at, release_reason FROM budget_holds"
        ).fetchall()
        assert added == [(None, None, None)]  # existing holds get NULL, never an invented time
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        joined = db.execute(
            "SELECT h.amount, a.cost, r.alias FROM budget_holds h"
            " JOIN chat_requests r ON r.id = h.request_id"
            " JOIN deployment_attempts a ON a.request_id = r.id"
        ).fetchall()
        assert joined == [(EXACT, EXACT, "smart-chat")]
        db.execute("UPDATE budget_holds SET released_at = '2026-02-03', release_reason = 'x'")

    downgrade(config, "0004")
    assert _snapshot(path) == before  # still the original rows after the columns are dropped
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        keys = db.execute("PRAGMA foreign_key_list(budget_holds)").fetchall()
        assert [(k[2], k[3], k[4]) for k in keys] == [("gateway_keys", "key_id", "id")]
    names = {c["name"] for c in inspect(make_engine(path)).get_columns("budget_holds")}
    assert not {"created_at", "released_at", "release_reason"} & names
