"""Usage totals, daily series, groups and provider error rates (plain sync; use the threadpool).

Counts and tokens are SQL aggregates; costs are summed with Decimal over a streamed read, so the
rows held at once never depend on the size of the ledger.
"""

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, Engine, case, func, select
from sqlalchemy.orm import Session

from app.usage.detail import _known_sum
from app.usage.models import ChatRequest, DeploymentAttempt
from app.usage.query import sum_costs

GROUP_BY = ("day", "model", "key")
Cell = dict[str, Any]  # one (day[, group]) bucket of finished requests


def _days(window: tuple[datetime, datetime]) -> list[str]:
    count = (window[1] - window[0]).days
    return [(window[0] + timedelta(days=n)).date().isoformat() for n in range(count)]


def _series(days: list[str], cells: dict[tuple[Any, ...], Cell]) -> list[dict[str, Any]]:
    counts: dict[str, int] = defaultdict(int)
    for key, cell in cells.items():
        counts[key[0]] += cell["requests"]
    return [{"date": day, "requests": counts[day]} for day in days]


def _totals(cells: list[Cell]) -> dict[str, Any]:
    tokens_in = _known_sum(c["input_tokens"] for c in cells)
    tokens_out = _known_sum(c["output_tokens"] for c in cells)
    return {
        "requests": sum(c["requests"] for c in cells),
        "incomplete": sum(c["incomplete"] for c in cells),
        "input_tokens": tokens_in,
        "output_tokens": tokens_out,
        "total_tokens": None if tokens_in is None or tokens_out is None else tokens_in + tokens_out,
        "cost": _known_sum(c["cost"] for c in cells),
        "currency": max((c["currency"] for c in cells if c["currency"]), default=None),
    }  # one catalog currency


def _cells(
    session: Session, where: list[ColumnElement[bool]], cols: list[Any]
) -> dict[tuple[Any, ...], Cell]:
    """Finished requests bucketed by `cols` (the day first, then the group when there is one)."""
    done = ChatRequest.outcome.is_not(None)
    n = len(cols)
    attempts = (
        select(*cols)
        .select_from(DeploymentAttempt)
        .join(ChatRequest, ChatRequest.id == DeploymentAttempt.request_id)
    )
    cells: dict[tuple[Any, ...], Cell] = {}
    for *key, count, incomplete in session.execute(
        select(
            *cols, func.count(), func.sum(case((ChatRequest.usage_complete.is_(True), 0), else_=1))
        )
        .where(*where, done)
        .group_by(*cols)
    ):
        cells[tuple(key)] = {
            "requests": count, "incomplete": incomplete, "input_tokens": None,
            "output_tokens": None, "cost": None, "currency": None,
        }  # fmt: skip
    for *key, tokens_in, tokens_out, currency in session.execute(
        attempts.add_columns(
            func.sum(DeploymentAttempt.input_tokens),
            func.sum(DeploymentAttempt.output_tokens),
            func.max(DeploymentAttempt.currency),
        )
        .where(*where, done)
        .group_by(*cols)
    ):
        cells[tuple(key)].update(
            input_tokens=tokens_in, output_tokens=tokens_out, currency=currency
        )
    for k, cost in sum_costs(
        session, attempts.add_columns(DeploymentAttempt.cost).where(*where, done)
    ).items():
        cells[k[:n]]["cost"] = cost
    return cells


def _providers(session: Session, where: list[ColumnElement[bool]]) -> list[dict[str, Any]]:
    zero = {"error": 0, "success": 0, "cancelled": 0}
    counts: dict[str, dict[str, int]] = defaultdict(lambda: dict(zero))
    for provider, outcome, count in session.execute(
        select(DeploymentAttempt.provider, DeploymentAttempt.outcome, func.count())
        .select_from(DeploymentAttempt)
        .join(ChatRequest, ChatRequest.id == DeploymentAttempt.request_id)
        .where(*where, ChatRequest.outcome.is_not(None))
        .group_by(DeploymentAttempt.provider, DeploymentAttempt.outcome)
    ):
        if outcome in zero:
            counts[provider][outcome] += count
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
    """In-flight requests are counted apart; the rest are aggregated by day (and group)."""
    day = func.substr(ChatRequest.started_at, 1, 10)  # stored as UTC text
    cols = (
        [day]
        if group_by == "day"
        else [day, ChatRequest.alias if group_by == "model" else ChatRequest.key_id]
    )
    with Session(engine) as session:
        in_flight = session.scalar(
            select(func.count()).where(*where, ChatRequest.outcome.is_(None))
        )
        cells = _cells(session, where, cols)
        providers = _providers(session, where)
    days = _days(window)
    result: dict[str, Any] = {
        "totals": {**_totals(list(cells.values())), "in_flight": in_flight},
        "series": _series(days, cells),
        "providers": providers,
    }
    if group_by != "day":
        grouped: dict[Any, dict[tuple[Any, ...], Cell]] = defaultdict(dict)
        for key, cell in cells.items():
            grouped[key[1]][key] = cell
        result["groups"] = [
            {"key": key, "totals": _totals(list(group.values())), "series": _series(days, group)}
            for key, group in sorted(
                grouped.items(),
                key=lambda g: (-sum(c["requests"] for c in g[1].values()), str(g[0])),
            )
        ]
    return result
