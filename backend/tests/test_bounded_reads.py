"""Usage and metrics reads hold a constant number of rows at once, whatever the ledger size."""

import re
import sqlite3
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlalchemy.engine.cursor import CursorFetchStrategy
from test_admin_requests import ADMIN, DAY, seed

from app.db import make_engine
from app.usage import query

CHUNK = 50


def _rows(n: int, costed: int) -> list[dict[str, Any]]:
    """`costed` successes with a sub-cent cost, the rest rejected rows with no attempt."""
    rows: list[dict[str, Any]] = [
        {"id": f"s{i}", "started_at": DAY, "outcome": "success", "usage_complete": True,
         "attempts": [("p", "success", 3, Decimal("0.0000003") + Decimal(i % 3) / 10**7)]}
        for i in range(costed)
    ]  # fmt: skip
    rows += [
        {"id": f"r{i}", "started_at": DAY, "outcome": "rejected", "usage_complete": None}
        for i in range(n - costed)
    ]
    return rows


@pytest.fixture
def peak(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Most rows any one fetch returns, counted at SQLAlchemy's cursor strategy."""
    seen = {"max": 0}
    for name in ("fetchall", "fetchmany", "fetchone"):
        real = getattr(CursorFetchStrategy, name)

        def counted(self: Any, *args: Any, _real: Any = real, **kw: Any) -> Any:
            rows = _real(self, *args, **kw)
            seen["max"] = max(seen["max"], len(rows) if isinstance(rows, list) else 1)
            return rows

        monkeypatch.setattr(CursorFetchStrategy, name, counted)
    monkeypatch.setattr(query, "CHUNK", CHUNK, raising=False)
    return seen


def _read_all(client: TestClient) -> tuple[Any, str]:
    params = {"from": "2026-12-10", "to": "2026-12-10"}
    usage = client.get("/admin/usage", params=params | {"group_by": "model"}, headers=ADMIN)
    metrics = client.get("/metrics", headers=ADMIN)
    assert usage.status_code == metrics.status_code == 200
    return usage.json(), metrics.text


def test_peak_rows_are_the_same_at_both_sizes(
    client: TestClient, db: Path, peak: dict[str, int]
) -> None:
    peaks = []
    for n in (500, 4000):
        seed(db, _rows(n, n // 5))
        peak["max"] = 0
        usage, _ = _read_all(client)
        assert usage["totals"]["requests"] == n  # every row is still stored and counted
        peaks.append(peak["max"])
        with make_engine(db).begin() as conn:
            conn.execute(text("DELETE FROM deployment_attempts"))
            conn.execute(text("DELETE FROM chat_requests"))
    assert peaks[0] == peaks[1] <= CHUNK


def test_cost_sum_is_exact_and_no_sql_sum_touches_money(client: TestClient, db: Path) -> None:
    rows = _rows(3000, 3000)
    with localcontext() as ctx:
        ctx.prec = 60
        oracle = format(sum(r["attempts"][0][3] for r in rows), "f")
    seed(db, rows)
    statements: list[str] = []
    event.listen(
        client.app.state.engine,  # type: ignore[attr-defined]
        "before_cursor_execute",
        lambda _c, _cur, statement, *_: statements.append(statement),
    )
    usage, metrics = _read_all(client)
    assert usage["totals"]["cost"] == oracle
    assert f'gateway_cost_total{{deployment="d",outcome="success"}} {oracle}' in metrics
    assert statements
    for statement in statements:
        assert "CAST" not in statement.upper()
        assert not re.search(r"\b(sum|total|avg)\([^)]*(cost|price)", statement, re.I)


def test_a_range_over_the_cap_is_rejected(client: TestClient) -> None:
    response = client.get(
        "/admin/usage", params={"from": "2025-01-01", "to": "2026-12-10"}, headers=ADMIN
    )
    assert response.status_code == 400


def test_writes_are_not_blocked_by_an_open_read(db: Path) -> None:
    seed(db, _rows(20, 5))
    engine = make_engine(db)
    with engine.connect() as conn:
        assert conn.execute(text("PRAGMA busy_timeout")).scalar_one() == 5000
        assert conn.execute(text("PRAGMA journal_mode")).scalar_one() == "wal"
        cursor = conn.execute(text("SELECT id FROM chat_requests"))
        cursor.fetchone()
        writer = sqlite3.connect(db, timeout=0.1)  # fail fast instead of waiting
        with writer:
            writer.execute("UPDATE chat_requests SET http_status = 200 WHERE id = 's0'")
        writer.close()
    engine.dispose()
