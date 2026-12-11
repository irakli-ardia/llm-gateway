from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from app.db import make_engine
from app.usage.models import ChatRequest, DeploymentAttempt

ADMIN = {"Authorization": "Bearer admin-test-token"}
DAY = datetime(2026, 12, 10, 12, 0, tzinfo=UTC)


def seed(db: Path, rows: list[dict[str, Any]]) -> None:
    """Insert requests (`attempts` lists (provider, outcome, input, cost) per row)."""
    engine = make_engine(db)
    with Session(engine) as session, session.begin():
        for row in rows:
            attempts = row.pop("attempts", [])
            request = ChatRequest(**{"alias": "smart-chat", "key_id": None} | row)
            session.add(request)
            session.flush()
            for no, (provider, outcome, tokens, cost) in enumerate(attempts, 1):
                session.add(
                    DeploymentAttempt(
                        request_id=request.id, attempt_no=no, provider=provider,
                        deployment_id="d", upstream_model="m", input_price_per_1m=Decimal(1),
                        output_price_per_1m=Decimal(1), currency="USD",
                        started_at=request.started_at, finished_at=request.started_at,
                        latency_ms=1, outcome=outcome, injected=False, input_tokens=tokens,
                        output_tokens=None, cost=cost, usage_complete=cost is not None,
                    )
                )  # fmt: skip
    engine.dispose()


def get(client: TestClient, **params: Any) -> Any:
    return client.get(
        "/admin/requests", params={"from": "2026-12-10", "to": "2026-12-10"} | params, headers=ADMIN
    )


@pytest.fixture
def api(client: TestClient, db: Path) -> TestClient:
    return client


def test_auth_required(api: TestClient, add_key: Callable[..., str]) -> None:
    assert api.get("/admin/requests").status_code == 401
    assert (
        api.get("/admin/requests", headers={"Authorization": f"Bearer {add_key()}"}).status_code
        == 401
    )


def test_row_fields_and_exact_cost(api: TestClient, db: Path) -> None:
    attempts = [("a", "error", None, None), ("b", "success", 1, Decimal("0.0000001"))]
    seed(db, [{"id": "r1", "started_at": DAY, "outcome": "success", "attempts": attempts,
               "http_status": 200, "usage_complete": True}])  # fmt: skip
    body = get(api).json()
    row = body["data"][0]
    assert body["next_before"] is None
    assert (row["provider"], row["input_tokens"], row["cost"], row["currency"]) == (
        "b",
        1,
        "0.0000001",
        "USD",
    )
    assert row["started_at"] == "2026-12-10T12:00:00Z"


def test_filters_and_day_boundaries(api: TestClient, db: Path) -> None:
    edge = datetime(2026, 12, 11, tzinfo=UTC)
    before = datetime(2026, 12, 10, tzinfo=UTC) - timedelta(microseconds=1)
    seed(db, [
        {"id": "in-start", "started_at": datetime(2026, 12, 10, tzinfo=UTC), "outcome": "success"},
        {"id": "before", "started_at": before, "outcome": "success"},
        {"id": "after", "started_at": edge, "outcome": "success"},
        {"id": "other", "started_at": DAY, "outcome": "error", "alias": "fast-chat"},
        {"id": "open", "started_at": DAY, "outcome": None},
    ])  # fmt: skip

    def ids(**params: Any) -> list[str]:
        return sorted(r["id"] for r in get(api, **params).json()["data"])

    assert ids() == ["in-start", "open", "other"]
    assert ids(model="fast-chat") == ["other"]
    assert ids(status="in_flight") == ["open"]
    assert ids(status="error", model="smart-chat") == []


def test_pagination_across_equal_timestamps(api: TestClient, db: Path) -> None:
    seed(db, [{"id": f"r{i}", "started_at": DAY, "outcome": "success"} for i in range(5)])
    seen: list[str] = []
    cursor = None
    while True:
        body = get(api, limit=2, **({"before": cursor} if cursor else {})).json()
        seen += [r["id"] for r in body["data"]]
        cursor = body["next_before"]
        if cursor is None:
            break
    assert seen == ["r4", "r3", "r2", "r1", "r0"]


@pytest.mark.parametrize(
    "params",
    [
        {"before": "nope"}, {"before": "2026-13-45T00:00:00Z|x"},
        {"before": "2026-12-10T00:00:00Z|a b"},
        {"limit": 0}, {"limit": 101}, {"status": "weird"}, {"key_id": 2**63}, {"key_id": 0},
        {"from": "2026-12-11", "to": "2026-12-10"}, {"from": "2025-12-09"}, {"from": "2026-02-30"},
        {"from": "1700000000"}, {"to": "x"}, {"to": "9999-12-31"},
    ],
)  # fmt: skip
def test_invalid_input_is_rejected(api: TestClient, params: dict[str, Any]) -> None:
    response = get(api, **params)
    assert response.status_code == 400
    assert response.json()["error"]["type"] == "invalid_request_error"
