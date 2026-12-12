# ruff: noqa: F401, F811  (make_api is a fixture imported from test_request_detail)
from collections.abc import Callable
from typing import Any

import httpx
from fastapi.testclient import TestClient
from test_request_detail import (
    ADMIN,
    OK,
    USAGE,
    chat,
    completion,
    detail,
    make_api,
    new_secret,
)

KEYS = ("usage_estimated", "estimated_input_tokens", "estimated_output_tokens", "estimated_cost")


def _unreported(make_api: Callable[..., TestClient]) -> tuple[TestClient, str]:
    """A client whose upstream reports no usage, and the ID of one request through it."""
    client = make_api(lambda _: httpx.Response(200, json=completion(None)))
    _, rid, _ = chat(client, new_secret(client))
    return client, rid


def test_detail_and_list_expose_estimates_apart_from_reported(
    make_api: Callable[..., TestClient],
) -> None:
    client, rid = _unreported(make_api)
    body = detail(client, rid)
    assert body["usage_estimated"] is True
    assert body["input_tokens"] is None and body["output_tokens"] is None and body["cost"] is None
    assert body["estimated_input_tokens"] > 0 and body["estimated_output_tokens"] > 0
    assert isinstance(body["estimated_cost"], str)
    (attempt,) = body["attempts"]
    assert attempt["estimated_cost"] == body["estimated_cost"] and attempt["cost"] is None

    (row,) = client.get("/admin/requests", headers=ADMIN).json()["data"]
    assert row["usage_estimated"] is True and row["cost"] is None
    assert row["estimated_cost"] == body["estimated_cost"]


def test_reported_request_has_no_estimate(make_api: Callable[..., TestClient]) -> None:
    client = make_api(OK)
    _, rid, _ = chat(client, new_secret(client))
    body = detail(client, rid)
    assert body["usage_estimated"] is False
    assert [body[k] for k in KEYS[1:]] == [None, None, None]
    assert body["cost"] is not None


def test_totals_keep_estimated_apart(make_api: Callable[..., TestClient]) -> None:
    client, rid = _unreported(make_api)
    totals: Any = client.get("/admin/usage", headers=ADMIN).json()["totals"]
    assert totals["requests"] == 1 and totals["incomplete"] == 1
    assert totals["cost"] is None and totals["input_tokens"] is None
    assert totals["estimated_requests"] == 1
    assert totals["estimated_input_tokens"] > 0 and totals["estimated_output_tokens"] > 0
    assert totals["estimated_cost"] == detail(client, rid)["estimated_cost"]


def test_mixed_window_never_blends_reported_and_estimated(
    make_api: Callable[..., TestClient],
) -> None:
    replies = iter([completion(USAGE), completion(None)])  # reported first, then none
    client = make_api(lambda _: httpx.Response(200, json=next(replies)))
    secret = new_secret(client)
    _, reported, _ = chat(client, secret)
    _, guessed, _ = chat(client, secret)

    totals: Any = client.get("/admin/usage", headers=ADMIN).json()["totals"]
    ours, theirs = detail(client, reported), detail(client, guessed)
    assert (ours["input_tokens"], ours["output_tokens"]) == (3, 2)
    assert theirs["estimated_input_tokens"] not in (None, 3)  # distinct from the reported values
    assert theirs["estimated_output_tokens"] not in (None, 2)

    assert totals["requests"] == 2 and totals["incomplete"] == 1
    assert (totals["input_tokens"], totals["output_tokens"]) == (3, 2)
    assert totals["cost"] == ours["cost"] != theirs["estimated_cost"]
    assert totals["estimated_requests"] == 1
    assert totals["estimated_input_tokens"] == theirs["estimated_input_tokens"]
    assert totals["estimated_output_tokens"] == theirs["estimated_output_tokens"]
    assert totals["estimated_cost"] == theirs["estimated_cost"]
