"""Usage totals, daily series, groups and provider error rates (plain sync; use the threadpool).

Counts and tokens are SQL aggregates; costs are summed with Decimal over a streamed read, so the
rows held at once never depend on the size of the ledger.
"""

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, Engine, and_, case, func, or_, select
from sqlalchemy.orm import Session

from app.usage.detail import _known_sum
from app.usage.models import ChatRequest, DeploymentAttempt
from app.usage.query import sum_costs

GROUP_BY = ("day", "model", "key")
MAX_MODELS = 50  # model groups returned; the rest are summed into `other`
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
        "estimated_requests": sum(c["estimated_requests"] for c in cells),
        "estimated_input_tokens": _known_sum(c["estimated_input_tokens"] for c in cells),
        "estimated_output_tokens": _known_sum(c["estimated_output_tokens"] for c in cells),
        "estimated_cost": _known_sum(c["estimated_cost"] for c in cells),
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
            "output_tokens": None, "cost": None, "currency": None, "estimated_requests": 0,
            "estimated_input_tokens": None, "estimated_output_tokens": None,
            "estimated_cost": None,
        }  # fmt: skip
    guessed = DeploymentAttempt.estimated_input_tokens.is_not(None) | (
        DeploymentAttempt.estimated_output_tokens.is_not(None)
    )
    for *key, tokens_in, tokens_out, currency, est_in, est_out, est_requests in session.execute(
        attempts.add_columns(
            func.sum(DeploymentAttempt.input_tokens),
            func.sum(DeploymentAttempt.output_tokens),
            func.max(DeploymentAttempt.currency),
            func.sum(DeploymentAttempt.estimated_input_tokens),
            func.sum(DeploymentAttempt.estimated_output_tokens),
            func.count(DeploymentAttempt.request_id.distinct()).filter(guessed),
        )
        .where(*where, done)
        .group_by(*cols)
    ):
        cells[tuple(key)].update(
            input_tokens=tokens_in, output_tokens=tokens_out, currency=currency,
            estimated_input_tokens=est_in, estimated_output_tokens=est_out,
            estimated_requests=est_requests,
        )  # fmt: skip
    for column, name in (
        (DeploymentAttempt.cost, "cost"),
        (DeploymentAttempt.estimated_cost, "estimated_cost"),
    ):
        for k, cost in sum_costs(session, attempts.add_columns(column).where(*where, done)).items():
            cells[k[:n]][name] = cost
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


def _top_models(session: Session, where: list[ColumnElement[bool]]) -> tuple[list[Any], int]:
    """The MAX_MODELS busiest aliases (count desc, alias asc) and how many distinct ones exist."""
    alias = ChatRequest.alias
    finished = [*where, ChatRequest.outcome.is_not(None)]
    top = session.scalars(
        select(alias)
        .where(*finished)
        .group_by(alias)
        .order_by(func.count().desc(), alias.asc())
        .limit(MAX_MODELS)
    ).all()
    total = session.scalar(
        select(func.count()).select_from(select(alias).where(*finished).group_by(alias).subquery())
    )
    return list(top), total or 0


def _model_groups(
    session: Session, where: list[ColumnElement[bool]], day: ColumnElement[str], days: list[str]
) -> tuple[dict[tuple[Any, ...], Cell], dict[str, Any] | None]:
    """Cells of the selected aliases, and the exact `other` totals of every alias beyond them."""
    names, total = _top_models(session, where)
    if not names:
        return {}, None
    alias = ChatRequest.alias
    known = [n for n in names if n is not None]
    null_in = None in names
    picked = or_(alias.in_(known), alias.is_(None)) if null_in else alias.in_(known)
    cells = _cells(session, [*where, picked], [day, alias])
    if total <= len(names):
        return cells, None
    rest = (
        and_(alias.not_in(known), alias.is_not(None))
        if null_in
        else or_(alias.is_(None), alias.not_in(known))
    )
    left = _cells(session, [*where, rest], [day])
    other = {"group_count": total - len(names), "totals": _totals(list(left.values())),
             "series": _series(days, left)}  # fmt: skip
    return cells, other


def usage_summary(
    engine: Engine,
    window: tuple[datetime, datetime],
    where: list[ColumnElement[bool]],
    group_by: str,
) -> dict[str, Any]:
    """In-flight requests are counted apart; the rest are aggregated by day (and group).

    Model groups are the MAX_MODELS busiest aliases; `other` sums the rest (null when none).
    """
    day = func.substr(ChatRequest.started_at, 1, 10)  # stored as UTC text
    days = _days(window)
    other = None
    with Session(engine) as session:
        in_flight = session.scalar(
            select(func.count()).where(*where, ChatRequest.outcome.is_(None))
        )
        if group_by == "model":
            cells = _cells(session, where, [day])
            grouped_cells, other = _model_groups(session, where, day, days)
        else:
            cells = grouped_cells = _cells(
                session, where, [day] if group_by == "day" else [day, ChatRequest.key_id]
            )
        providers = _providers(session, where)
    result: dict[str, Any] = {
        "totals": {**_totals(list(cells.values())), "in_flight": in_flight},
        "series": _series(days, cells),
        "providers": providers,
    }
    if group_by != "day":
        grouped: dict[Any, dict[tuple[Any, ...], Cell]] = defaultdict(dict)
        for key, cell in grouped_cells.items():
            grouped[key[1]][key] = cell
        result["groups"] = [
            {"key": key, "totals": _totals(list(group.values())), "series": _series(days, group)}
            for key, group in sorted(
                grouped.items(),
                key=lambda g: (-sum(c["requests"] for c in g[1].values()), str(g[0])),
            )
        ]
        result["other"] = other
    return result
