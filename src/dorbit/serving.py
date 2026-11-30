"""Bearer-authenticated management of private inference endpoints."""

import re
from collections.abc import Mapping
from typing import Any, Literal

from ._http import ApiClient


def _endpoint_path(endpoint_id: str) -> str:
    if not re.fullmatch(r"[a-zA-Z0-9_-]+", endpoint_id):
        raise ValueError("Expected a Dorbit endpoint ID")
    return f"/endpoints/{endpoint_id}"


class ServingClient(ApiClient):
    _path = "/serving/v1"
    _url_env = "DORBIT_SERVING_URL"

    def sources(self) -> dict[str, Any]:
        """List catalog models and owned checkpoints available to this account."""
        return self._request("GET", "/sources", {200})

    def options(
        self,
        *,
        source: Mapping[str, str],
        requested_duration_seconds: int,
        resource_policy: Literal["cheapest", "fastest", "balance"] = "balance",
    ) -> dict[str, Any]:
        """Quote options in credits. Select an ID from the returned data list."""
        return self._request("POST", "/options", {200}, body={
            "source": dict(source),
            "requested_duration_seconds": requested_duration_seconds,
            "resource_policy": resource_policy,
        }, retry=False)

    def create(
        self,
        *,
        source: Mapping[str, str],
        requested_duration_seconds: int,
        resource_option_id: str,
        idempotency_key: str,
        display_name: str | None = None,
        notify_on_startup_email: bool = False,
    ) -> dict[str, Any]:
        """Create one billable endpoint. Reuse the key and same body on replay."""
        body = {
            "source": dict(source),
            "requested_duration_seconds": requested_duration_seconds,
            "resource_option_id": resource_option_id,
            "idempotency_key": idempotency_key,
            "notify_on_startup_email": notify_on_startup_email,
        }
        if display_name is not None:
            body["display_name"] = display_name
        return self._request("POST", "/endpoints", {200}, body=body)

    def status(self, endpoint_id: str) -> dict[str, Any]:
        """Poll startup or shutdown without fetching the inference credential."""
        return self._request("GET", _endpoint_path(endpoint_id) + "/status", {200})

    def get(self, endpoint_id: str) -> dict[str, Any]:
        """Get endpoint details, including the inference token when ready."""
        return self._request("GET", _endpoint_path(endpoint_id), {200})

    def stop(self, endpoint_id: str) -> dict[str, Any]:
        """Request shutdown. Repeating this operation is safe."""
        return self._request("POST", _endpoint_path(endpoint_id) + "/stop", {200})
