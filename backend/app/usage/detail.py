"""One request's recorded accounting (plain sync read; call through the threadpool)."""

from collections.abc import Iterable
from decimal import Decimal, localcontext
from typing import Any, TypeVar

from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from app.usage.cost import EXACT
from app.usage.models import ChatRequest, DeploymentAttempt

N = TypeVar("N", int, Decimal)


def _known_sum(values: Iterable[N | None]) -> N | None:
    """Sum of the known values; None when none is known (unknown never becomes zero)."""
    known = [v for v in values if v is not None]
    with localcontext(EXACT):
        return sum(known[1:], known[0]) if known else None


def estimate_fields(attempts: Iterable[DeploymentAttempt]) -> dict[str, Any]:
    """Gateway estimates of unreported usage, kept apart from the provider-reported fields."""
    found = list(attempts)
    tokens_in = _known_sum(a.estimated_input_tokens for a in found)
    tokens_out = _known_sum(a.estimated_output_tokens for a in found)
    return {
        "usage_estimated": tokens_in is not None or tokens_out is not None,
        "estimated_input_tokens": tokens_in,
        "estimated_output_tokens": tokens_out,
        "estimated_cost": _known_sum(a.estimated_cost for a in found),
    }


def request_detail(engine: Engine, request_id: str) -> dict[str, Any] | None:
    with Session(engine) as session:
        request = session.get(ChatRequest, request_id)
        if request is None:
            return None
        attempts = session.scalars(
            select(DeploymentAttempt)
            .where(DeploymentAttempt.request_id == request_id)
            .order_by(DeploymentAttempt.attempt_no)
        ).all()
        last = attempts[-1] if attempts else None
        return {
            "id": request.id,
            "alias": request.alias,
            "stream": request.stream,
            "key_id": request.key_id,
            "started_at": request.started_at,
            "finished_at": request.finished_at,
            "latency_ms": request.latency_ms,
            "outcome": request.outcome,
            "http_status": request.http_status,
            "error_code": request.error_code,
            "deployment_id": request.deployment_id,
            "provider": last and last.provider,
            "usage_complete": request.usage_complete,
            "input_tokens": _known_sum(a.input_tokens for a in attempts),
            "output_tokens": _known_sum(a.output_tokens for a in attempts),
            "cost": _known_sum(a.cost for a in attempts),
            "currency": last and last.currency,  # the catalog has one currency
            **estimate_fields(attempts),
            "attempts": [
                {
                    "attempt_no": a.attempt_no,
                    "provider": a.provider,
                    "deployment_id": a.deployment_id,
                    "upstream_model": a.upstream_model,
                    "upstream_status": a.upstream_status,
                    "outcome": a.outcome,
                    "error_code": a.error_code,
                    "injected": a.injected,
                    "latency_ms": a.latency_ms,
                    "input_tokens": a.input_tokens,
                    "output_tokens": a.output_tokens,
                    "cost": a.cost,
                    "currency": a.currency,
                    "estimated_input_tokens": a.estimated_input_tokens,
                    "estimated_output_tokens": a.estimated_output_tokens,
                    "estimated_cost": a.estimated_cost,
                }
                for a in attempts
            ],
        }
