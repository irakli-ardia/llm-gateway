"""Filtered reads of the usage ledger (plain sync; call through the threadpool)."""

import re
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, localcontext
from typing import Any

from sqlalchemy import ColumnElement, Engine, Select, and_, or_, select
from sqlalchemy.orm import Session

from app.db import iso_utc
from app.errors import GatewayError
from app.usage.cost import EXACT
from app.usage.detail import _known_sum, estimate_fields
from app.usage.models import ChatRequest, DeploymentAttempt

MAX_DAYS = 366
CHUNK = 500  # rows fetched at once when a read streams the ledger
STATUSES = ("success", "error", "cancelled", "rejected", "in_flight")
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_CURSOR = re.compile(r"(?P<at>\d{4}-\d{2}-\d{2}T[0-9:.]+)Z\|(?P<id>[A-Za-z0-9_-]{1,64})")


def _bad(message: str) -> GatewayError:
    return GatewayError(400, "invalid_request_error", message)


def _day(text: str, name: str) -> date:
    try:
        if _DAY.fullmatch(text):
            return date.fromisoformat(text)
    except ValueError:
        pass
    raise _bad(f"{name} must be a date as YYYY-MM-DD.")


def day_range(start: str | None, end: str | None) -> tuple[datetime, datetime]:
    """UTC [start 00:00, end+1 day 00:00): both selected days included; default the last 7."""
    last = _day(end, "to") if end else datetime.now(UTC).date()
    try:
        first = _day(start, "from") if start else last - timedelta(days=6)
        stop = last + timedelta(days=1)
    except OverflowError:
        raise _bad("The date range is out of bounds.") from None
    if first > last:
        raise _bad("from must not be after to.")
    if (last - first).days >= MAX_DAYS:
        raise _bad(f"The date range is at most {MAX_DAYS} days.")
    midnight = datetime.min.time()
    return (
        datetime.combine(first, midnight, UTC),
        datetime.combine(stop, midnight, UTC),
    )


def population(
    window: tuple[datetime, datetime], key_id: int | None, model: str | None
) -> list[ColumnElement[bool]]:
    """The one filter every usage read shares, so totals, series and lists agree."""
    where = [ChatRequest.started_at >= window[0], ChatRequest.started_at < window[1]]
    if key_id is not None:
        where.append(ChatRequest.key_id == key_id)
    if model is not None:
        where.append(ChatRequest.alias == model)
    return where


def sum_costs(session: Session, stmt: Select[*tuple[Any, ...]]) -> dict[tuple[Any, ...], Decimal]:
    """Exact per-key sums of the last selected column from (key..., amount) rows, CHUNK at a time.

    Money is summed here, never in SQL (the column is TEXT). A key with no known cost is absent:
    unknown never becomes zero.
    """
    totals: dict[tuple[Any, ...], Decimal] = {}
    stmt = stmt.where(list(stmt.selected_columns)[-1].is_not(None)).execution_options(
        yield_per=CHUNK
    )
    with localcontext(EXACT):
        for *key, cost in session.execute(stmt):
            k = tuple(key)
            totals[k] = totals[k] + cost if k in totals else cost
    return totals


def _cursor(before: str) -> tuple[datetime, str]:
    found = _CURSOR.fullmatch(before)
    try:
        if found:
            return datetime.fromisoformat(found["at"]).replace(tzinfo=UTC), found["id"]
    except ValueError:
        pass
    raise _bad("before is not a valid cursor.")


def _row(request: ChatRequest, attempts: list[DeploymentAttempt]) -> dict[str, Any]:
    last = attempts[-1] if attempts else None
    return {
        "id": request.id,
        "key_id": request.key_id,
        "alias": request.alias,
        "stream": request.stream,
        "started_at": request.started_at,
        "latency_ms": request.latency_ms,
        "provider": last and last.provider,
        "deployment_id": request.deployment_id,
        "http_status": request.http_status,
        "outcome": request.outcome,
        "error_code": request.error_code,
        "input_tokens": _known_sum(a.input_tokens for a in attempts),
        "output_tokens": _known_sum(a.output_tokens for a in attempts),
        "cost": _known_sum(a.cost for a in attempts),
        "currency": last and last.currency,  # the catalog has one currency
        "usage_complete": request.usage_complete,
        **estimate_fields(attempts),
    }


def list_requests(
    engine: Engine,
    where: list[ColumnElement[bool]],
    status: str | None,
    limit: int,
    before: str | None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Newest first by (started_at, id); the second value is the cursor of the next page."""
    if status == "in_flight":
        where.append(ChatRequest.outcome.is_(None))
    elif status is not None:
        where.append(ChatRequest.outcome == status)
    if before is not None:
        at, last_id = _cursor(before)
        where.append(
            or_(
                ChatRequest.started_at < at,
                and_(ChatRequest.started_at == at, ChatRequest.id < last_id),
            )
        )
    with Session(engine) as session:
        page = session.scalars(
            select(ChatRequest)
            .where(*where)
            .order_by(ChatRequest.started_at.desc(), ChatRequest.id.desc())
            .limit(limit + 1)
        ).all()
        more = len(page) > limit
        page = page[:limit]
        attempts = session.scalars(
            select(DeploymentAttempt)
            .where(DeploymentAttempt.request_id.in_([r.id for r in page]))
            .order_by(DeploymentAttempt.request_id, DeploymentAttempt.attempt_no)
        ).all()
        by_request: dict[str, list[DeploymentAttempt]] = {r.id: [] for r in page}
        for attempt in attempts:
            by_request[attempt.request_id].append(attempt)
        rows = [_row(r, by_request[r.id]) for r in page]
    next_before = f"{iso_utc(page[-1].started_at)}|{page[-1].id}" if more else None
    return rows, next_before
