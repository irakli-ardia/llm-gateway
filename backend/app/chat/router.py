"""Tries an alias's deployments in strategy order, maps failures, and records every attempt."""

import asyncio
import logging
import time
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, TypeVar

import anyio
from sqlalchemy import Engine
from starlette.concurrency import run_in_threadpool

from app.chat.breaker import breaker_for
from app.chat.catalog import Catalog, Deployment
from app.chat.schemas import ChatRequest, Chunk, Completion
from app.chat.strategy import order
from app.config import Fault
from app.errors import GatewayError
from app.keys.models import utcnow
from app.providers.base import Provider, UpstreamError
from app.usage.estimate import estimate_output_tokens, estimate_prompt_tokens
from app.usage.ledger import finish_request, record_attempt
from app.usage.models import DeploymentAttempt

if TYPE_CHECKING:
    from app.chat.stream import Relay

logger = logging.getLogger(__name__)
T = TypeVar("T")

FALLBACK_STATUSES = frozenset({429, 502, 503, 504})
_FAILURES = {
    "timeout": (504, "upstream_timeout", "Upstream provider timed out.", True),
    "connection": (502, "upstream_unavailable", "Upstream provider is unreachable.", False),
    "bad_response": (
        502,
        "upstream_bad_response",
        "Upstream provider sent an invalid response.",
        False,
    ),
}


@dataclass(frozen=True)
class Call:
    """One chat call being recorded: its request row already exists."""

    engine: Engine
    request_id: str
    started: float  # time.monotonic() when the route started
    fault: Fault | None


def _classify(error: UpstreamError) -> tuple[GatewayError, bool]:
    """The gateway error for an upstream failure and whether the next deployment may be tried."""
    if error.status is not None:
        if error.status in (401, 403):  # the gateway's own upstream credential was rejected
            message = "Upstream provider rejected the gateway's credentials."
            return GatewayError(502, "upstream_auth_failed", message, "api_error"), False
        message = f"Upstream provider returned HTTP {error.status}."
        gateway = GatewayError(error.status, "upstream_error", message, "api_error")
        return gateway, error.status in FALLBACK_STATUSES
    status, code, message, fallback = _FAILURES[error.kind]
    return GatewayError(status, code, message, "api_error"), fallback


def _ms(since: float) -> int:
    return round((time.monotonic() - since) * 1000)


def _attempt(
    call: Call, no: int, deployment: Deployment, currency: str, started_at: datetime, began: float
) -> DeploymentAttempt:
    return DeploymentAttempt(
        request_id=call.request_id,
        attempt_no=no,
        provider=deployment.provider,
        deployment_id=deployment.id,
        upstream_model=deployment.upstream_model,
        input_price_per_1m=deployment.input_price_per_1m,
        output_price_per_1m=deployment.output_price_per_1m,
        currency=currency,
        started_at=started_at,
        finished_at=utcnow(),
        latency_ms=_ms(began),
        injected=False,
    )


def prompt_estimate(request: ChatRequest) -> int:
    return estimate_prompt_tokens([m.content for m in request.messages])


def estimate_usage(attempt: DeploymentAttempt, prompt_tokens: int, output_chars: int) -> None:
    """Rough tokens for an attempt whose provider reported none; reported fields stay null."""
    attempt.estimated_input_tokens = prompt_tokens
    attempt.estimated_output_tokens = estimate_output_tokens(output_chars)


async def _finish(
    call: Call,
    outcome: str,
    http_status: int,
    error_code: str | None = None,
    deployment_id: str | None = None,
    final_attempt: DeploymentAttempt | None = None,
) -> None:
    await run_in_threadpool(
        lambda: finish_request(
            call.engine,
            call.request_id,
            outcome=outcome,
            http_status=http_status,
            latency_ms=_ms(call.started),
            deployment_id=deployment_id,
            error_code=error_code,
            final_attempt=final_attempt,
        )
    )


async def close_upstream(upstream: AsyncIterator[Chunk], request_id: str) -> None:
    """Closes the upstream HTTP response; a failing close is logged, never raised."""
    with anyio.CancelScope(shield=True):  # runs to the end even while being cancelled
        try:
            if isinstance(upstream, AsyncGenerator):
                await upstream.aclose()
        except Exception:  # it must not stop the request from being finalized
            logger.warning("Request %s: closing the upstream failed", request_id)


async def _abort(
    call: Call, attempt: DeploymentAttempt, outcome: str, error_code: str | None
) -> None:
    """Finalizes the row after an exception the router does not map; runs even when cancelled."""
    attempt.outcome, attempt.error_code = outcome, error_code
    with anyio.CancelScope(shield=True):
        await _finish(
            call,
            outcome=outcome,
            http_status=500 if outcome == "error" else 499,
            deployment_id=attempt.deployment_id,
            error_code=error_code,
            final_attempt=attempt,
        )


async def _record(call: Call, attempt: DeploymentAttempt) -> None:
    try:
        await run_in_threadpool(record_attempt, call.engine, attempt)
    except Exception:  # the ledger failed: never leave the request row unfinished
        await _finish(call, outcome="error", http_status=500, error_code="internal_error")
        raise


async def _route(
    request: ChatRequest, catalog: Catalog, call: Call, send: Callable[[Deployment], Awaitable[T]]
) -> tuple[Deployment, DeploymentAttempt, float, T]:
    """Try each deployment in order; record every failed attempt and finalize a terminal failure.

    Returns the winner, its unfinished attempt row, its monotonic start and what `send` returned.
    """
    model = catalog.model(request.model)
    if model is None:
        await _finish(call, outcome="rejected", http_status=404, error_code="model_not_found")
        raise GatewayError(404, "model_not_found", "The requested model does not exist.")
    deployments = order(call.engine, model)
    breaker = breaker_for(call.engine)
    for no, deployment in enumerate(deployments, start=1):
        started_at, began = utcnow(), time.monotonic()
        if not breaker.allow(deployment.id):  # open: nothing is sent; record why it was skipped
            skipped = _attempt(call, no, deployment, catalog.currency, started_at, began)
            skipped.outcome, skipped.error_code = "skipped", "circuit_open"
            skipped.input_tokens = skipped.output_tokens = 0
            if no < len(deployments):
                await _record(call, skipped)
                continue
            message = "Every deployment is temporarily unavailable."
            await _finish(
                call,
                outcome="error",
                http_status=503,
                deployment_id=deployment.id,
                error_code="circuit_open",
                final_attempt=skipped,
            )
            raise GatewayError(503, "circuit_open", message, "api_error")
        fault = call.fault if call.fault and call.fault.deployment_id == deployment.id else None
        try:
            if fault is not None:  # raised just before the provider call; nothing is sent
                if fault.status is None:
                    raise UpstreamError("timeout")
                raise UpstreamError("status", fault.status)
            result = await send(deployment)
        except UpstreamError as error:
            gateway, fallback = _classify(error)
            if fallback or error.kind == "connection":  # health signals; not only retryable ones
                breaker.failure(deployment.id)
            attempt = _attempt(call, no, deployment, catalog.currency, started_at, began)
            attempt.outcome, attempt.error_code = "error", gateway.code
            attempt.upstream_status, attempt.injected = error.status, fault is not None
            if fault is not None:  # nothing was sent: known zero usage
                attempt.input_tokens = attempt.output_tokens = 0
            logger.warning(
                "Request %s: deployment %s failed: %s", call.request_id, deployment.id, gateway.code
            )
            if fallback and no < len(deployments):
                await _record(call, attempt)
                continue
            await _finish(
                call,
                outcome="error",
                http_status=gateway.status,
                deployment_id=deployment.id,
                error_code=gateway.code,
                final_attempt=attempt,
            )
            raise gateway from None
        except asyncio.CancelledError:
            attempt = _attempt(call, no, deployment, catalog.currency, started_at, began)
            await _abort(call, attempt, "cancelled", None)
            raise
        except Exception as error:  # the type only: a message may carry request content
            logger.error("Request %s: unexpected %s", call.request_id, type(error).__name__)
            attempt = _attempt(call, no, deployment, catalog.currency, started_at, began)
            await _abort(call, attempt, "error", "internal_error")
            raise
        breaker.success(deployment.id)
        attempt = _attempt(call, no, deployment, catalog.currency, started_at, began)
        attempt.upstream_status = 200
        return deployment, attempt, began, result
    raise AssertionError("a catalog alias always has at least one deployment")


async def complete(
    request: ChatRequest, catalog: Catalog, providers: Mapping[str, Provider], call: Call
) -> tuple[Deployment, Completion]:
    deployment, attempt, _, completion = await _route(
        request,
        catalog,
        call,
        lambda d: providers[d.provider].complete(d.upstream_model, request),
    )
    attempt.outcome = "success"
    if completion.usage is not None:
        attempt.input_tokens = completion.usage.prompt_tokens
        attempt.output_tokens = completion.usage.completion_tokens
    else:
        text = sum(len(c.message.content or "") for c in completion.choices)
        estimate_usage(attempt, prompt_estimate(request), text)
    await _finish(
        call,
        outcome="success",
        http_status=200,
        deployment_id=deployment.id,
        final_attempt=attempt,
    )
    return deployment, completion


async def stream(
    request: ChatRequest, catalog: Catalog, providers: Mapping[str, Provider], call: Call
) -> "Relay":
    """Prime the first deployment that yields a chunk; failures before it may fall back."""
    from app.chat.stream import Relay  # stream.py maps mid-stream failures with this module

    async def prime(deployment: Deployment) -> tuple[AsyncIterator[Chunk], Chunk]:
        upstream = providers[deployment.provider].stream(deployment.upstream_model, request)
        try:
            return upstream, await anext(upstream)
        except StopAsyncIteration:  # [DONE] before any chunk: nothing to relay
            raise UpstreamError("bad_response") from None
        except BaseException:  # nothing else holds the primed upstream
            await close_upstream(upstream, call.request_id)
            raise

    deployment, attempt, began, (upstream, first) = await _route(request, catalog, call, prime)
    return Relay(call, request, deployment.id, attempt, began, upstream, first)
