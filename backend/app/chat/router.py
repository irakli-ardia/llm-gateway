"""Picks the deployment for an alias. M1 makes one attempt; M2 adds the fallback loop here."""

from collections.abc import Mapping

from app.chat.catalog import Catalog, Deployment
from app.chat.schemas import ChatRequest, Completion
from app.errors import GatewayError
from app.providers.base import Provider, UpstreamError

_FAILURES = {
    "timeout": (504, "upstream_timeout", "Upstream provider timed out."),
    "connection": (502, "upstream_unavailable", "Upstream provider is unreachable."),
    "bad_response": (502, "upstream_bad_response", "Upstream provider sent an invalid response."),
}


def _gateway_error(error: UpstreamError) -> GatewayError:
    if error.status is not None:
        message = f"Upstream provider returned HTTP {error.status}."
        return GatewayError(error.status, "upstream_error", message, "api_error")
    status, code, message = _FAILURES[error.kind]
    return GatewayError(status, code, message, "api_error")


async def complete(
    request: ChatRequest, catalog: Catalog, providers: Mapping[str, Provider]
) -> tuple[Deployment, Completion]:
    deployments = catalog.deployments(request.model)
    if deployments is None:
        raise GatewayError(404, "model_not_found", "The requested model does not exist.")
    deployment = deployments[0]
    try:
        completion = await providers[deployment.provider].complete(
            deployment.upstream_model, request
        )
    except UpstreamError as error:
        raise _gateway_error(error) from None
    return deployment, completion
