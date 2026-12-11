"""Admin-only Prometheus text exposition, derived from the ledger at scrape time.

Labels are the outcome and the catalog deployment id only: never a key, prompt or output.
"""

from collections import defaultdict
from decimal import Decimal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.keys.auth import require_admin
from app.usage.detail import _known_sum
from app.usage.models import ChatRequest, DeploymentAttempt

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
    requests: dict[str, list[int]] = defaultdict(lambda: [0, 0])  # outcome -> [count, latency ms]
    attempts: dict[tuple[str, str], list[int]] = defaultdict(lambda: [0, 0])
    costs: dict[tuple[str, str], list[Decimal | None]] = defaultdict(list)
    with Session(request.app.state.engine) as session:
        for outcome, latency in session.execute(
            select(ChatRequest.outcome, ChatRequest.latency_ms)
        ):
            if outcome is None:  # in flight
                continue
            requests[outcome][0] += 1
            requests[outcome][1] += latency or 0
        for deployment, outcome, latency, cost in session.execute(
            select(
                DeploymentAttempt.deployment_id,
                DeploymentAttempt.outcome,
                DeploymentAttempt.latency_ms,
                DeploymentAttempt.cost,
            )
        ):
            attempts[deployment, outcome][0] += 1
            attempts[deployment, outcome][1] += latency
            costs[deployment, outcome].append(cost)

    def by_outcome(index: int) -> list[tuple[str, str]]:
        return [(f'outcome="{_label(o)}"', str(v[index])) for o, v in sorted(requests.items())]

    def by_attempt(index: int) -> list[tuple[str, str]]:
        return [
            (f'deployment="{_label(d)}",outcome="{_label(o)}"', str(v[index]))
            for (d, o), v in sorted(attempts.items())
        ]

    cost_samples = []
    for (deployment, outcome), values in sorted(costs.items()):
        total = _known_sum(values)  # unknown cost is omitted, never reported as 0
        if total is not None:
            labels = f'deployment="{_label(deployment)}",outcome="{_label(outcome)}"'
            cost_samples.append((labels, format(total, "f")))
    lines = [
        *_lines("gateway_requests_total", "Finished chat requests.", by_outcome(0)),
        *_lines("gateway_request_latency_ms_total", "Summed request latency in ms.", by_outcome(1)),
        *_lines("gateway_attempts_total", "Deployment attempts.", by_attempt(0)),
        *_lines("gateway_attempt_latency_ms_total", "Summed attempt latency in ms.", by_attempt(1)),
        *_lines("gateway_cost_total", "Summed known cost in the catalog currency.", cost_samples),
    ]
    return PlainTextResponse(
        "\n".join(lines) + "\n", media_type="text/plain; version=0.0.4; charset=utf-8"
    )
