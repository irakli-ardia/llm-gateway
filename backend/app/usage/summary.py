"""Usage totals, daily series, groups and provider error rates (plain sync; use the threadpool)."""

from collections import defaultdict
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, Engine, select
from sqlalchemy.orm import Session

from app.db import iso_utc
from app.usage.detail import _known_sum
from app.usage.models import ChatRequest, DeploymentAttempt

GROUP_BY = ("day", "model", "key")
Rows = list[tuple[ChatRequest, list[DeploymentAttempt]]]


def _days(window: tuple[datetime, datetime]) -> list[str]:
    count = (window[1] - window[0]).days
    return [(window[0] + timedelta(days=n)).date().isoformat() for n in range(count)]


def _series(days: list[str], rows: Rows) -> list[dict[str, Any]]:
    counts: dict[str, int] = defaultdict(int)
    for request, _ in rows:
        counts[str(iso_utc(request.started_at))[:10]] += 1
    return [{"date": day, "requests": counts[day]} for day in days]


def _totals(rows: Rows) -> dict[str, Any]:
    attempts = [a for _, group in rows for a in group]
    tokens_in = _known_sum(a.input_tokens for a in attempts)
    tokens_out = _known_sum(a.output_tokens for a in attempts)
    known = [t for t in (tokens_in, tokens_out) if t is not None]
    return {
        "requests": len(rows),
        "incomplete": sum(1 for request, _ in rows if not request.usage_complete),
        "input_tokens": tokens_in,
        "output_tokens": tokens_out,
        "total_tokens": sum(known) if known else None,
        "cost": _known_sum(a.cost for a in attempts),
        "currency": attempts[-1].currency if attempts else None,  # one catalog currency
    }


def _providers(rows: Rows) -> list[dict[str, Any]]:
    zero = {"error": 0, "success": 0, "cancelled": 0}
    counts: dict[str, dict[str, int]] = defaultdict(lambda: dict(zero))
    for _, attempts in rows:
        for attempt in attempts:
            if attempt.outcome in counts[attempt.provider]:
                counts[attempt.provider][attempt.outcome] += 1
    result = []
    for provider, n in sorted(counts.items()):
        tried = n["error"] + n["success"]
        result.append({
            "provider": provider, "failed": n["error"], "succeeded": n["success"],
            "cancelled": n["cancelled"], "error_rate": n["error"] / tried if tried else None,
        })  # fmt: skip
    return result


def usage_summary(
    engine: Engine,
    window: tuple[datetime, datetime],
    where: list[ColumnElement[bool]],
    group_by: str,
) -> dict[str, Any]:
    """In-flight requests are counted apart; the rest are aggregated in Python with Decimal."""
    # ponytail: all filtered rows in memory; push into SQL if the ledger outgrows the demo
    with Session(engine) as session:
        requests = session.scalars(select(ChatRequest).where(*where)).all()
        by_request: dict[str, list[DeploymentAttempt]] = {r.id: [] for r in requests}
        for attempt in session.scalars(
            select(DeploymentAttempt)
            .join(ChatRequest, ChatRequest.id == DeploymentAttempt.request_id)
            .where(*where)
            .order_by(DeploymentAttempt.request_id, DeploymentAttempt.attempt_no)
        ):
            by_request[attempt.request_id].append(attempt)
    done: Rows = [(r, by_request[r.id]) for r in requests if r.outcome is not None]
    days = _days(window)
    result: dict[str, Any] = {
        "totals": {**_totals(done), "in_flight": len(requests) - len(done)},
        "series": _series(days, done),
        "providers": _providers(done),
    }
    if group_by != "day":
        pick: Callable[[ChatRequest], Any] = (
            (lambda r: r.alias) if group_by == "model" else (lambda r: r.key_id)
        )
        grouped: dict[Any, Rows] = defaultdict(list)
        for row in done:
            grouped[pick(row[0])].append(row)
        result["groups"] = [
            {"key": key, "totals": _totals(rows), "series": _series(days, rows)}
            for key, rows in sorted(grouped.items(), key=lambda g: (-len(g[1]), str(g[0])))
        ]
    return result
