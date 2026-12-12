"""Admin-only Prometheus text exposition, derived from the ledger at scrape time.

Labels are the outcome and the catalog deployment id only: never a key, prompt or output.
"""

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.keys.auth import require_admin
from app.usage.models import ChatRequest, DeploymentAttempt, RejectionCounter
from app.usage.query import sum_costs

router = APIRouter(dependencies=[Depends(require_admin)])


def _label(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _lines(name: str, help_text: str, samples: list[tuple[str, str]]) -> list[str]:
    if not samples:
        return []
    return [f"# HELP {name} {help_text}", f"# TYPE {name} counter"] + [
        f"{name}{{{labels}}} {value}" for labels, value in samples
    ]


@router.get("/metrics")
def metrics(request: Request) -> PlainTextResponse:
    with Session(request.app.state.engine) as session:
        requests: dict[str, list[int]] = {
            str(outcome): [count, latency or 0]
            for outcome, count, latency in session.execute(
                select(ChatRequest.outcome, func.count(), func.sum(ChatRequest.latency_ms))
                .where(ChatRequest.outcome.is_not(None))  # in flight is not counted
                .group_by(ChatRequest.outcome)
            )
        }
        keys = (DeploymentAttempt.deployment_id, DeploymentAttempt.outcome)
        attempts: dict[tuple[str, str], list[int]] = {
            (deployment, outcome): [count, latency or 0]
            for deployment, outcome, count, latency in session.execute(
                select(*keys, func.count(), func.sum(DeploymentAttempt.latency_ms)).group_by(*keys)
            )
        }
        rejected = [
            (f'error_code="{_label(code)}"', str(count))
            for code, count in session.execute(
                select(RejectionCounter.error_code, RejectionCounter.count)
                .where(RejectionCounter.count > 0)
                .order_by(RejectionCounter.error_code)
            )
        ]
        costs = sum_costs(session, select(*keys, DeploymentAttempt.cost))  # unknown is omitted

    def by_outcome(index: int) -> list[tuple[str, str]]:
        return [(f'outcome="{_label(o)}"', str(v[index])) for o, v in sorted(requests.items())]

    def by_attempt(index: int) -> list[tuple[str, str]]:
        return [
            (f'deployment="{_label(d)}",outcome="{_label(o)}"', str(v[index]))
            for (d, o), v in sorted(attempts.items())
        ]

    cost_samples = [
        (f'deployment="{_label(d)}",outcome="{_label(o)}"', format(total, "f"))
        for (d, o), total in sorted(costs.items())
    ]
    lines = [
        *_lines("gateway_requests_total", "Finished chat requests.", by_outcome(0)),
        *_lines("gateway_request_latency_ms_total", "Summed request latency in ms.", by_outcome(1)),
        *_lines("gateway_attempts_total", "Deployment attempts.", by_attempt(0)),
        *_lines("gateway_attempt_latency_ms_total", "Summed attempt latency in ms.", by_attempt(1)),
        *_lines("gateway_cost_total", "Summed known cost in the catalog currency.", cost_samples),
        *_lines(
            "gateway_rejected_before_auth_total",
            "Chat calls rejected before successful authentication.",
            rejected,
        ),
    ]
    return PlainTextResponse(
        "\n".join(lines) + "\n", media_type="text/plain; version=0.0.4; charset=utf-8"
    )
