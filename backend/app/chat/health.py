"""Admin-only view of the circuit breaker: one row per catalog deployment."""

from typing import Any

from fastapi import APIRouter, Depends, Request

from app.chat.breaker import breaker_for
from app.keys.auth import require_admin

router = APIRouter(prefix="/admin/health", dependencies=[Depends(require_admin)])

NOTE = "State is per worker and held in memory: it resets on restart and is not shared."


@router.get("/deployments")
def deployment_health(request: Request) -> dict[str, Any]:
    breaker = breaker_for(request.app.state.engine)
    rows = []
    for model in request.app.state.catalog.models:
        for d in model.deployments:
            state, failures, wait = breaker.status(d.id)
            rows.append({
                "deployment_id": d.id,
                "provider": d.provider,
                "state": state,
                "consecutive_failures": failures,
                "probe_in_seconds": None if wait is None else round(wait, 1),
            })  # fmt: skip
    return {"note": NOTE, "deployments": rows}
