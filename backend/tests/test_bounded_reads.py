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
from app.usage import query, summary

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


def _models(n: int, extra: dict[str, int] | None = None) -> list[dict[str, Any]]:
    """`n` aliases with one rejected request each (all tied), plus `extra` {alias: count}."""
    counts = {f"m{i:05d}": 1 for i in range(n)} | (extra or {})
    return [
        {"id": f"{alias}-{j}", "started_at": DAY, "outcome": "rejected", "alias": alias,
         "usage_complete": None}
        for alias, count in counts.items()
        for j in range(count)
    ]  # fmt: skip


def _models_usage(client: TestClient) -> Any:
    params = {"from": "2026-12-10", "to": "2026-12-10", "group_by": "model"}
    response = client.get("/admin/usage", params=params, headers=ADMIN)
    assert response.status_code == 200
    return response.json()


def test_other_appears_only_beyond_fifty_models(client: TestClient, db: Path) -> None:
    seed(db, _models(50))
    body = _models_usage(client)
    assert len(body["groups"]) == 50 and body["other"] is None
    seed(db, [{"id": "extra", "started_at": DAY, "outcome": "rejected", "alias": "zz-last",
               "usage_complete": None}])  # fmt: skip
    body = _models_usage(client)
    assert len(body["groups"]) == 50 and body["other"]["group_count"] == 1
    assert body["other"]["totals"]["requests"] == 1
    assert "zz-last" not in {g["key"] for g in body["groups"]}  # tie: alias ascending drops it
    assert body["totals"]["requests"] == 51


def test_selection_is_busiest_first_then_alias(client: TestClient, db: Path) -> None:
    seed(db, _models(120, {"zz-busy": 3, "m00099": 2}))
    keys = [g["key"] for g in _models_usage(client)["groups"]]
    assert keys[:2] == ["zz-busy", "m00099"]
    assert keys[2:] == [f"m{i:05d}" for i in range(48) if i != 99]


@pytest.mark.parametrize("costed", [True, False])
def test_cells_held_do_not_grow_with_distinct_aliases(
    client: TestClient, db: Path, monkeypatch: pytest.MonkeyPatch, costed: bool
) -> None:
    held: dict[str, list[int]] = {"cells": [], "costs": [], "top": []}
    for name, slot in (("_cells", "cells"), ("sum_costs", "costs"), ("_top_models", "top")):
        real = getattr(summary, name)

        def spy(*args: Any, _real: Any = real, _slot: str = slot) -> Any:
            result = _real(*args)
            held[_slot].append(len(result[0] if _slot == "top" else result))
            return result

        monkeypatch.setattr(summary, name, spy)
    seen: list[dict[str, Any]] = []
    others: list[Any] = []
    calls: list[dict[str, int]] = []
    for n in (300, 3000):
        rows = _models(n)  # rejected, uncosted aliases; costed successes also fill sum_costs
        for row in rows if costed else []:
            row.update(outcome="success", usage_complete=True)
            row["attempts"] = [("p", "success", 3, Decimal("0.0000003"))]
        seed(db, rows)
        for sizes in held.values():
            sizes.clear()
        body = _models_usage(client)
        others.append(body.get("other"))
        seen.append({k: max(v, default=0) for k, v in held.items()})
        calls.append({k: len(v) for k, v in held.items()})
        assert body["totals"]["requests"] == n  # overall totals cover every row
        assert sum(s["requests"] for s in body["series"]) == n
        with make_engine(db).begin() as conn:
            conn.execute(text("DELETE FROM deployment_attempts"))
            conn.execute(text("DELETE FROM chat_requests"))
    assert 0 < seen[0]["top"] <= 50 and 0 < seen[0]["cells"] <= 52
    assert (0 < seen[0]["costs"] <= 52) if costed else seen[0]["costs"] == 0
    assert seen[0] == seen[1]
    assert calls[0] == calls[1]
    assert [o["group_count"] for o in others] == [250, 2950]


def test_other_sums_are_exact_and_reported_apart_from_estimated(
    client: TestClient, db: Path
) -> None:
    low = Decimal("0.0000003")
    rows = [
        {"id": f"o{i}", "started_at": DAY, "outcome": "success", "usage_complete": True,
         "alias": f"o{i:02d}", "attempts": [("p", "success", 3, low)]}
        for i in range(2)
    ]  # fmt: skip
    seed(db, _models(50, {"zz": 5}) + rows)
    other = _models_usage(client)["other"]["totals"]
    assert other["cost"] == format(low * 2, "f") and other["input_tokens"] == 6
    assert other["estimated_cost"] is None and other["estimated_requests"] == 0


def _ok(alias: str | None, i: int, cost: str, tokens: int = 3) -> dict[str, Any]:
    attempts = [("p", "success", tokens, Decimal(cost))]
    return {
        "id": f"ok-{alias}-{i}", "started_at": DAY, "outcome": "success", "alias": alias,
        "usage_complete": True, "attempts": attempts,
    }  # fmt: skip


def _null_overflow_usage(client: TestClient, db: Path, null_selected: bool) -> Any:
    """51+ groups: a NULL alias that is kept in the top 50 or pushed into `other`."""
    a, b = "0.0000003", "0.0000007"
    if null_selected:  # NULL has 2 requests; the 60 aliases have 1 (m00059 costed, in overflow)
        rows = _models(59) + [_ok("m00059", 0, b)]
        rows += [_ok(None, i, a) for i in range(2)]
    else:  # 50 aliases have 2 requests; NULL and "zz" have 1 and tie below them
        rows = _models(50, {f"m{i:05d}": 2 for i in range(50)})
        rows += [_ok(None, 0, a), _ok("zz", 0, b)]
    seed(db, rows)
    return _models_usage(client)


def test_null_alias_selected_with_overflow(client: TestClient, db: Path) -> None:
    body = _null_overflow_usage(client, db, null_selected=True)
    groups = {g["key"]: g["totals"] for g in body["groups"]}
    assert len(groups) == 50 and groups[None]["requests"] == 2
    assert groups[None]["cost"] == "0.0000006"
    other = body["other"]  # 61 groups, 50 kept: the 11 aliases m00049..m00059
    assert other["group_count"] == 11 and other["totals"]["requests"] == 11
    assert other["totals"]["cost"] == "0.0000007" and other["totals"]["input_tokens"] == 3
    assert other["totals"]["estimated_cost"] is None and other["totals"]["estimated_requests"] == 0
    assert body["totals"]["requests"] == 62 and body["totals"]["cost"] == "0.0000013"
    assert sum(s["requests"] for s in other["series"]) == 11


def test_null_alias_pushed_into_overflow(client: TestClient, db: Path) -> None:
    body = _null_overflow_usage(client, db, null_selected=False)
    assert None not in {g["key"] for g in body["groups"]} and len(body["groups"]) == 50
    other = body["other"]
    assert other["group_count"] == 2 and other["totals"]["requests"] == 2
    assert other["totals"]["cost"] == "0.0000010" and other["totals"]["input_tokens"] == 6
    assert other["totals"]["estimated_cost"] is None and other["totals"]["estimated_requests"] == 0
    assert body["totals"]["requests"] == 102 and body["totals"]["cost"] == "0.0000010"


def test_no_sql_sum_or_cast_on_money_when_models_overflow(client: TestClient, db: Path) -> None:
    seed(db, [_ok(f"m{i:03d}", 0, "0.0000003") for i in range(60)] + [_ok(None, 0, "0.0000003")])
    statements: list[str] = []
    event.listen(
        client.app.state.engine,  # type: ignore[attr-defined]
        "before_cursor_execute",
        lambda _c, _cur, statement, *_: statements.append(statement),
    )
    assert _models_usage(client)["other"]["group_count"] == 11
    assert any("LIMIT" in s.upper() for s in statements)  # the selection ran
    assert any("NOT IN" in s.upper() for s in statements)  # and the overflow cells
    for statement in statements:
        assert "CAST" not in statement.upper()
        assert not re.search(r"\b(sum|total|avg)\([^)]*(cost|price)", statement, re.I)
