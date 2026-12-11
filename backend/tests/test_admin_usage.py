from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from test_admin_requests import ADMIN, DAY, seed


def get(client: TestClient, **params: Any) -> Any:
    return client.get(
        "/admin/usage", params={"from": "2026-12-09", "to": "2026-12-10"} | params, headers=ADMIN
    )


def _dataset(db: Path) -> None:
    prev = datetime(2026, 12, 9, 23, 59, tzinfo=UTC)
    seed(db, [
        {"id": "a", "started_at": DAY, "outcome": "success", "usage_complete": True, "key_id": None,
         "attempts": [("p1", "error", None, None), ("p2", "success", 10, Decimal("0.0000001"))]},
        {"id": "b", "started_at": DAY, "outcome": "success", "usage_complete": True,
         "alias": "fast-chat", "attempts": [("p1", "success", 5, Decimal("0.0000002"))]},
        {"id": "c", "started_at": prev, "outcome": "error", "usage_complete": False,
         "attempts": [("p1", "error", None, None)]},
        {"id": "d", "started_at": DAY, "outcome": "cancelled", "usage_complete": False,
         "attempts": [("p2", "cancelled", None, None)]},
        {"id": "open", "started_at": DAY, "outcome": None,
         "attempts": [("p1", "success", 99, Decimal(9))]},
        {"id": "rej", "started_at": DAY, "outcome": "rejected",
         "alias": None, "usage_complete": True},
    ])  # fmt: skip


@pytest.fixture
def api(client: TestClient, db: Path) -> TestClient:
    _dataset(db)
    return client


def test_auth_required(api: TestClient, add_key: Callable[..., str]) -> None:
    assert api.get("/admin/usage").status_code == 401
    bearer = {"Authorization": f"Bearer {add_key()}"}
    assert api.get("/admin/usage", headers=bearer).status_code == 401


def test_totals_series_and_providers(api: TestClient) -> None:
    body = get(api).json()
    assert (body["from"], body["to"], body["group_by"]) == ("2026-12-09", "2026-12-10", "day")
    assert body["aliases"] == ["smart-chat"] and "groups" not in body
    totals = body["totals"]
    assert totals["requests"] == 5 and totals["in_flight"] == 1 and totals["incomplete"] == 2
    tokens = [totals[k] for k in ("input_tokens", "output_tokens", "total_tokens")]
    assert tokens == [15, None, None]  # total is null unless both sides are known
    assert totals["cost"] == "0.0000003" and totals["currency"] == "USD"
    assert body["series"] == [
        {"date": "2026-12-09", "requests": 1},
        {"date": "2026-12-10", "requests": 4},
    ]
    assert body["providers"] == [
        {"provider": "p1", "failed": 2, "succeeded": 1, "cancelled": 0, "error_rate": 2 / 3},
        {"provider": "p2", "failed": 0, "succeeded": 1, "cancelled": 1, "error_rate": 0.0},
    ]


def test_unknown_is_null_and_zero_denominator(api: TestClient) -> None:
    body = get(api, **{"from": "2026-12-10", "model": "nothing"}).json()
    assert body["totals"]["cost"] is None and body["totals"]["currency"] is None
    assert body["providers"] == [] and body["totals"]["requests"] == 0
    only_cancel = get(api, **{"from": "2026-12-10", "to": "2026-12-10"}).json()["providers"]
    assert [p["error_rate"] for p in only_cancel if p["provider"] == "p2"] == [0.0]


def test_total_cost_keeps_every_digit_beyond_28(api: TestClient, db: Path) -> None:
    big, tiny = Decimal("0.1"), Decimal("0." + "0" * 29 + "1")  # the sum needs 30 digits
    seed(db, [
        {"id": f"x{n}", "started_at": DAY, "outcome": "success", "usage_complete": True,
         "alias": "exact-chat", "attempts": [("p1", "success", 1, cost)]}
        for n, cost in enumerate((big, tiny))
    ])  # fmt: skip
    totals = get(api, model="exact-chat").json()["totals"]
    assert totals["cost"] == "0.100000000000000000000000000001"


def test_filter_by_model(api: TestClient) -> None:
    totals = get(api, model="fast-chat").json()["totals"]
    assert (totals["requests"], totals["cost"]) == (1, "0.0000002")


@pytest.mark.parametrize("group_by", ["model", "key"])
def test_groups_sum_to_totals(api: TestClient, group_by: str) -> None:
    body = get(api, group_by=group_by).json()
    groups = body["groups"]
    assert sum(g["totals"]["requests"] for g in groups) == body["totals"]["requests"]
    assert sum(sum(s["requests"] for s in g["series"]) for g in groups) == 5
    assert all(len(g["series"]) == 2 for g in groups)
    assert None in {g["key"] for g in groups}  # null alias / null key


def test_group_by_model_values(api: TestClient) -> None:
    keys = {g["key"]: g["totals"]["requests"] for g in get(api, group_by="model").json()["groups"]}
    assert keys == {"smart-chat": 3, "fast-chat": 1, None: 1}


@pytest.mark.parametrize(
    "params",
    [
        {"group_by": "week"},
        {"key_id": 0},
        {"from": "2026-12-11"},
        {"from": "2025-01-01"},
        {"to": "0001-01-02"},
        {"to": "9999-12-31"},
    ],
)
def test_invalid_input_is_rejected(api: TestClient, params: dict[str, Any]) -> None:
    assert get(api, **params).status_code in (400, 422)
