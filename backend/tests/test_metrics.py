from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

from fastapi.testclient import TestClient
from test_admin_requests import ADMIN, DAY, seed


def _dataset(db: Path) -> None:
    seed(db, [
        {"id": "a", "started_at": DAY, "outcome": "success", "latency_ms": 30,
         "attempts": [("p1", "error", None, None), ("p2", "success", 10, Decimal("0.0000001"))]},
        {"id": "b", "started_at": DAY, "outcome": "success", "latency_ms": 20,
         "attempts": [("p2", "success", 5, Decimal("0.0000002"))]},
        {"id": "c", "started_at": DAY, "outcome": "cancelled", "latency_ms": 5,
         "attempts": [("p2", "cancelled", None, None)]},
        {"id": "open", "started_at": DAY, "outcome": None,
         "attempts": [("p1", "success", 99, Decimal(9))]},
    ])  # fmt: skip


def test_metrics_needs_the_admin_token(
    client: TestClient, db: Path, add_key: Callable[..., str]
) -> None:
    assert client.get("/metrics").status_code == 401
    assert (
        client.get("/metrics", headers={"Authorization": f"Bearer {add_key()}"}).status_code == 401
    )
    assert client.get("/metrics", headers=ADMIN).status_code == 200


def test_counts_latency_and_exact_cost_by_outcome(client: TestClient, db: Path) -> None:
    _dataset(db)
    response = client.get("/metrics", headers=ADMIN)
    assert response.headers["content-type"].startswith("text/plain; version=0.0.4")
    lines = response.text.splitlines()
    assert 'gateway_requests_total{outcome="success"} 2' in lines
    assert 'gateway_requests_total{outcome="cancelled"} 1' in lines
    assert 'gateway_request_latency_ms_total{outcome="success"} 50' in lines
    # A finished attempt of an in-flight request still counts; the seed's deployment id is "d".
    assert 'gateway_attempts_total{deployment="d",outcome="success"} 3' in lines
    assert 'gateway_attempts_total{deployment="d",outcome="error"} 1' in lines
    assert 'gateway_cost_total{deployment="d",outcome="success"} 9.0000003' in lines
    # No known cost for the error and cancelled attempts: omitted, not zero.
    assert not [x for x in lines if x.startswith("gateway_cost_total") and 'outcome="error"' in x]
    assert not [x for x in lines if x.startswith("gateway_cost_total") and "cancelled" in x]


def test_empty_ledger_is_valid_and_labels_carry_no_identity(client: TestClient, db: Path) -> None:
    assert client.get("/metrics", headers=ADMIN).text == "\n"
    _dataset(db)
    text = client.get("/metrics", headers=ADMIN).text
    labels = {part.split("=")[0] for line in text.splitlines() if "{" in line
              for part in line.split("{")[1].split("}")[0].split(",")}  # fmt: skip
    assert labels == {"outcome", "deployment"}


def test_rejection_counters_are_exposed_by_fixed_code(client: TestClient, db: Path) -> None:
    from app.db import make_engine
    from app.usage.ledger import count_rejection

    engine = make_engine(db)
    for code in ["invalid_api_key"] * 3 + ["too_many_failed_attempts", "client-made-up"]:
        count_rejection(engine, code)
    engine.dispose()
    lines = client.get("/metrics", headers=ADMIN).text.splitlines()
    assert 'gateway_rejected_before_auth_total{error_code="invalid_api_key"} 3' in lines
    assert 'gateway_rejected_before_auth_total{error_code="too_many_failed_attempts"} 1' in lines
    assert 'gateway_rejected_before_auth_total{error_code="other"} 1' in lines
    assert not [x for x in lines if "invalid_request_error" in x]  # zero counts are omitted
