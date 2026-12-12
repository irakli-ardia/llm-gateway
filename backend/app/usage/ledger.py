"""Plain sync writes, each in its own short transaction (call through the threadpool)."""

from sqlalchemy import Engine, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.keys.models import utcnow
from app.usage.cost import cost
from app.usage.models import ChatRequest, DeploymentAttempt, RejectionCounter


def _priced(attempt: DeploymentAttempt) -> DeploymentAttempt:
    attempt.cost = cost(
        attempt.input_tokens,
        attempt.output_tokens,
        attempt.input_price_per_1m,
        attempt.output_price_per_1m,
    )
    attempt.usage_complete = attempt.cost is not None
    if attempt.usage_complete:  # reported usage wins: an estimate is never kept beside it
        attempt.estimated_input_tokens = attempt.estimated_output_tokens = None
    attempt.estimated_cost = cost(
        attempt.estimated_input_tokens,
        attempt.estimated_output_tokens,
        attempt.input_price_per_1m,
        attempt.output_price_per_1m,
    )
    return attempt


def start_request(
    engine: Engine, request_id: str, key_id: int | None, alias: str | None, stream: bool | None
) -> None:
    with Session(engine) as session, session.begin():
        session.add(
            ChatRequest(
                id=request_id, key_id=key_id, alias=alias, stream=stream, started_at=utcnow()
            )
        )


def record_rejection(
    engine: Engine,
    request_id: str,
    *,
    key_id: int | None,
    http_status: int,
    error_code: str | None,
    latency_ms: int,
) -> None:
    """A chat call the route never started (auth or validation failed): zero attempts."""
    now = utcnow()
    with Session(engine) as session, session.begin():
        session.add(
            ChatRequest(
                id=request_id,
                key_id=key_id,
                started_at=now,
                finished_at=now,
                latency_ms=latency_ms,
                http_status=http_status,
                outcome="rejected",
                error_code=error_code,
                usage_complete=True,
            )
        )


REJECTION_CODES = frozenset(
    {"invalid_api_key", "too_many_failed_attempts", "invalid_request_error", "other"}
)


def count_rejection(engine: Engine, error_code: str | None) -> None:
    """One atomic upsert; any code outside the fixed set is stored as `other`, so at most 4 rows."""
    code = error_code if error_code in REJECTION_CODES else "other"
    stmt = insert(RejectionCounter).values(error_code=code, count=1, last_at=utcnow())
    with engine.begin() as conn:
        conn.execute(
            stmt.on_conflict_do_update(
                index_elements=["error_code"],
                set_={"count": RejectionCounter.count + 1, "last_at": stmt.excluded.last_at},
            )
        )


def record_attempt(engine: Engine, attempt: DeploymentAttempt) -> None:
    """Store a finished attempt; cost and usage completeness are derived, never passed in."""
    with Session(engine) as session, session.begin():
        session.add(_priced(attempt))


def finish_request(
    engine: Engine,
    request_id: str,
    *,
    outcome: str,
    http_status: int,
    latency_ms: int,
    deployment_id: str | None = None,
    error_code: str | None = None,
    final_attempt: DeploymentAttempt | None = None,
) -> bool:
    """Finalize at most once: False (and nothing written) if the request was already finished."""
    with Session(engine) as session, session.begin():
        known = list(
            session.scalars(
                select(DeploymentAttempt.usage_complete).where(
                    DeploymentAttempt.request_id == request_id
                )
            )
        )
        if final_attempt is not None:
            known.append(_priced(final_attempt).usage_complete)
        finished = session.scalar(
            update(ChatRequest)
            .where(ChatRequest.id == request_id, ChatRequest.finished_at.is_(None))
            .values(
                finished_at=utcnow(),
                outcome=outcome,
                http_status=http_status,
                latency_ms=latency_ms,
                deployment_id=deployment_id,
                error_code=error_code,
                usage_complete=all(known),  # no attempts: nothing unknown was sent upstream
            )
            .returning(ChatRequest.id)
        )
        if finished is None:
            return False
        if final_attempt is not None:
            session.add(final_attempt)
        return True
