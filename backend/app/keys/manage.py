"""Gateway key management: plain sync functions, one short transaction each (call off the loop)."""

import math
import threading
import time
from collections import deque
from collections.abc import Callable
from decimal import Decimal, localcontext

from fastapi import FastAPI
from sqlalchemy import Connection, Engine, delete, insert, select, update
from sqlalchemy.orm import Session

from app.chat.catalog import Deployment
from app.chat.schemas import ChatRequest as ChatBody
from app.errors import GatewayError
from app.keys.auth import new_key
from app.keys.models import BudgetHold, GatewayKey, utcnow
from app.usage.cost import EXACT, cost
from app.usage.models import ChatRequest, DeploymentAttempt

WINDOW_SECONDS = 60.0
FRAMING_TOKENS = 16  # per message, on top of one token per UTF-8 byte
_create_lock = threading.Lock()


def create_key(
    engine: Engine,
    name: str,
    rate_limit_per_minute: int | None = None,
    budget: Decimal | None = None,
) -> tuple[GatewayKey, str]:
    """Store a new key and return it with its secret; only the prefix and digest are stored."""
    secret, prefix, digest = new_key()
    key = GatewayKey(
        name=name,
        prefix=prefix,
        key_hash=digest,
        created_at=utcnow(),
        rate_limit_per_minute=rate_limit_per_minute,
        budget=budget,
    )
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.add(key)
    return key, secret


def list_keys(engine: Engine) -> list[GatewayKey]:
    with Session(engine) as session:
        query = select(GatewayKey).order_by(GatewayKey.created_at.desc(), GatewayKey.id.desc())
        return list(session.scalars(query))


def revoke_key(engine: Engine, key_id: int) -> GatewayKey | None:
    """Set `revoked_at` once; revoking again leaves the row unchanged. None if there is no key."""
    with Session(engine, expire_on_commit=False) as session, session.begin():
        session.execute(
            update(GatewayKey)
            .where(GatewayKey.id == key_id, GatewayKey.revoked_at.is_(None))
            .values(revoked_at=utcnow())
        )
        return session.get(GatewayKey, key_id)


class RateLimiter:
    # ponytail: per process and in memory; a shared store if the gateway runs as several workers.
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._hits: dict[int, deque[float]] = {}

    def hit(self, key_id: int, limit: int) -> int | None:
        """Count a call; return the Retry-After seconds if `key_id` is over `limit` per minute."""
        with self._lock:
            now = time.monotonic()
            times = self._hits.setdefault(key_id, deque())
            while times and now - times[0] >= WINDOW_SECONDS:
                times.popleft()
            if len(times) >= limit:
                return max(1, math.ceil(WINDOW_SECONDS - (now - times[0])))
            times.append(now)
            return None


def _limiter_for(app: FastAPI) -> RateLimiter:
    with _create_lock:
        if not hasattr(app.state, "rate_limiter"):
            app.state.rate_limiter = RateLimiter()
        limiter: RateLimiter = app.state.rate_limiter
        return limiter


def _held_and_recorded(conn: Connection, key_id: int) -> Decimal:
    """Recorded attempt costs (unknown ones skipped) plus every hold still charged to the key."""
    costs = conn.scalars(
        select(DeploymentAttempt.cost)
        .join(ChatRequest, ChatRequest.id == DeploymentAttempt.request_id)
        .where(ChatRequest.key_id == key_id)
    )
    holds = conn.scalars(select(BudgetHold.amount).where(BudgetHold.key_id == key_id))
    with localcontext(EXACT):
        return sum((c for c in (*costs, *holds) if c is not None), Decimal(0))


def reservations(
    body: ChatBody, max_tokens: int, deployments: list[Deployment]
) -> dict[str, Decimal]:
    """What each deployment could cost this call, by an unverified estimate: one token per UTF-8
    byte of the prompt (message text, tool-call names and arguments, and tool definitions) plus
    FRAMING_TOKENS per message, and `max_tokens` of output. Every
    deployment gets one, because a fallback may bill more than one attempt. The provider has not
    promised this bound: a finer tokenizer or an ignored `max_tokens` would exceed it."""
    prompt = sum(len(m.content.encode()) + FRAMING_TOKENS for m in body.messages)
    prompt += sum(
        len(c.function.name.encode()) + len(c.function.arguments.encode())
        for m in body.messages
        for c in m.tool_calls or []
    )
    prompt += sum(len(t.model_dump_json(exclude_none=True).encode()) for t in body.tools or [])
    priced = {
        d.id: cost(prompt, max_tokens, d.input_price_per_1m, d.output_price_per_1m)
        for d in deployments
    }
    return {deployment: amount for deployment, amount in priced.items() if amount is not None}


def admit(
    engine: Engine, key_id: int, budget: Decimal, request_id: str, amounts: dict[str, Decimal]
) -> None:
    """Record the holds if recorded spend + holds + this call's holds fit the budget, else 429.

    BEGIN IMMEDIATE takes SQLite's write lock before reading, so concurrent calls, other worker
    processes and restarts all see each other's holds: the check and the insert are one step.
    """
    with engine.connect() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        with localcontext(EXACT):
            if _held_and_recorded(conn, key_id) + sum(amounts.values(), Decimal(0)) > budget:
                raise GatewayError(
                    429,
                    "budget_exceeded",
                    "This call could exceed the spending cap of this key.",
                    "quota_error",
                )
        for deployment_id, amount in amounts.items():
            conn.execute(
                insert(BudgetHold).values(
                    key_id=key_id, request_id=request_id, deployment_id=deployment_id, amount=amount
                )
            )
        conn.commit()


def settle(engine: Engine, request_id: str) -> None:
    """Drop the holds whose cost is now recorded or whose deployment was never tried.

    A hold stays, as a conservative charge, when the call never finalized, finalized without a
    deployment, or its attempt has no cost (failed, timed out, or reported no usage): unknown is
    not free.
    """
    with Session(engine) as session, session.begin():
        holds = list(session.scalars(select(BudgetHold).where(BudgetHold.request_id == request_id)))
        request = session.get(ChatRequest, request_id)
        # No deployment on a finalized request means the router failed before it could record
        # what was tried (e.g. the ledger write failed): billing is unknown, so every hold stays.
        if not holds or request is None or request.outcome is None or request.deployment_id is None:
            return
        attempts = {
            a.deployment_id: a.cost
            for a in session.scalars(
                select(DeploymentAttempt).where(DeploymentAttempt.request_id == request_id)
            )
        }
        for hold in holds:
            if attempts.get(hold.deployment_id, Decimal(0)) is not None:
                session.delete(hold)


def release_unused(engine: Engine, request_id: str) -> None:
    """Delete the holds of a call that failed before any upstream call, so nothing was billed."""
    with Session(engine) as session, session.begin():
        session.execute(delete(BudgetHold).where(BudgetHold.request_id == request_id))


def enforce_limits(
    app: FastAPI, key_id: int, body: ChatBody, request_id: str
) -> Callable[[], None]:
    """Raise 429/400 when the key may not make this call; else return the `settle` to run once
    the call is finalized (sync: threadpool).

    A budget is a gateway admission policy on recorded cost plus conservative holds, kept in the
    shared SQLite file, so it survives restarts and holds across worker processes on one host.
    It is not a spending cap enforced by the provider: it rests on the `reservations` estimate,
    and `max_tokens` is required because without it no estimate exists. The rate limit is in
    memory: each worker process, and each restart, has its own window.
    """
    with Session(app.state.engine) as session:
        key = session.get(GatewayKey, key_id)
        if key is None:
            return lambda: None
        limit, budget = key.rate_limit_per_minute, key.budget
    deployments = app.state.catalog.deployments(body.model) if budget is not None else None
    if deployments is not None and body.max_tokens is None:
        raise GatewayError(
            400, "max_tokens_required", "Keys with a spending cap must set max_tokens."
        )
    if limit is not None and (retry := _limiter_for(app).hit(key_id, limit)) is not None:
        raise GatewayError(
            429,
            "rate_limit_exceeded",
            "Rate limit for this key exceeded. Try again later.",
            headers={"Retry-After": str(retry)},
        )
    if budget is None or deployments is None or body.max_tokens is None:
        return lambda: None  # no cap, or an unknown alias the route answers with 404
    engine = app.state.engine
    admit(engine, key_id, budget, request_id, reservations(body, body.max_tokens, deployments))
    return lambda: settle(engine, request_id)
