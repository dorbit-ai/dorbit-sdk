import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID, uuid4

import httpx

from ._http import ApiClient, DorbitError
from .runs import Runs
from .ssh import Node, open_node


class LeaseUnavailable(Exception):
    def __init__(self, lease: "Lease"):
        super().__init__(
            f"Lease {lease.id} is {lease.state} ({lease.reason or lease.cleanup})"
        )
        self.lease = lease


@dataclass(frozen=True)
class RegistryAuth:
    """Credentials for pulling runtime_image from its Docker registry."""

    username: str
    password: str = field(repr=False)


@dataclass(frozen=True)
class Allocation:
    gpu_model: str
    gpu_count: int
    hourly_usd: str


@dataclass(frozen=True)
class BillingReceipt:
    """Wallet amounts are in credit units. One Dorbit credit is 100 units."""

    status: Literal["held", "waived", "settled"]
    held_credit_units: int
    charged_credit_units: int | None
    refunded_credit_units: int | None
    billed_seconds: int | None
    ready_at: datetime | None
    cutoff_at: datetime
    settled_at: datetime | None
    hourly_usd: str | None


def _billing_receipt(data: dict | None) -> BillingReceipt | None:
    if data is None:
        return None
    ready_at = data["ready_at"]
    settled_at = data["settled_at"]
    return BillingReceipt(
        status=data["status"],
        held_credit_units=data["held_credit_units"],
        charged_credit_units=data["charged_credit_units"],
        refunded_credit_units=data["refunded_credit_units"],
        billed_seconds=data["billed_seconds"],
        ready_at=datetime.fromisoformat(ready_at) if ready_at is not None else None,
        cutoff_at=datetime.fromisoformat(data["cutoff_at"]),
        settled_at=datetime.fromisoformat(settled_at) if settled_at is not None else None,
        hourly_usd=data["hourly_usd"],
    )


@dataclass(frozen=True)
class Lease:
    id: UUID
    state: str
    expires_at: datetime
    cleanup: str
    allocation: Allocation | None
    reason: str | None
    _client: "Client" = field(repr=False, compare=False)
    billing: BillingReceipt | None = None

    def connect(self):
        return self._client.connect(self.id)


class Client(ApiClient):
    _path = "/compute/v1"
    _url_env = "DORBIT_COMPUTE_URL"

    @property
    def runs(self) -> Runs:
        """Server-managed GPU jobs."""
        return Runs(self)

    def _lease_request(self, method, lease_id, statuses, *, suffix="", body=None):
        lease_id = UUID(str(lease_id))
        data = self._request(method, f"/leases/{lease_id}{suffix}", statuses, body=body)
        if UUID(data["id"]) != lease_id:
            raise ValueError("Dorbit returned a different lease ID")
        allocation = data.get("allocation")
        return Lease(
            lease_id,
            data["state"],
            datetime.fromisoformat(data["expires_at"]),
            data["cleanup"],
            Allocation(
                allocation["gpu_model"],
                allocation["gpu_count"],
                allocation["hourly_usd"],
            )
            if allocation is not None
            else None,
            data.get("reason"),
            self,
            billing=_billing_receipt(data.get("billing")),
        )

    def acquire(
        self,
        lease_id: UUID | str,
        *,
        max_hourly_usd: str,
        ttl_seconds: int,
        gpu_count: int = 1,
        models: Sequence[str] | None = None,
        min_vram_gib_per_gpu: int | None = None,
        min_disk_gib: int | None = None,
        runtime_image: str | None = None,
        registry_auth: RegistryAuth | None = None,
    ) -> Lease:
        """Create or recover one attempt. Reuse its UUID and requirements after a restart."""
        body = self._lease_body(
            max_hourly_usd=max_hourly_usd,
            ttl_seconds=ttl_seconds,
            gpu_count=gpu_count,
            models=models,
            min_vram_gib_per_gpu=min_vram_gib_per_gpu,
            min_disk_gib=min_disk_gib,
            runtime_image=runtime_image,
            registry_auth=registry_auth,
        )
        return self._put_lease(lease_id, body)

    @staticmethod
    def _lease_body(
        *,
        max_hourly_usd,
        ttl_seconds,
        gpu_count=1,
        models=None,
        min_vram_gib_per_gpu=None,
        min_disk_gib=None,
        runtime_image=None,
        registry_auth=None,
    ):
        gpu = {"count": gpu_count}
        if models is not None:
            if isinstance(models, str):
                raise TypeError("models must be a sequence of GPU model names")
            gpu["models"] = list(models)
        if min_vram_gib_per_gpu is not None:
            gpu["min_vram_gib_per_gpu"] = min_vram_gib_per_gpu
        body = {
            "gpu": gpu,
            "max_hourly_usd": max_hourly_usd,
            "ttl_seconds": ttl_seconds,
        }
        if min_disk_gib is not None:
            body["min_disk_gib"] = min_disk_gib
        if runtime_image is not None:
            body["runtime_image"] = runtime_image
        if registry_auth is not None:
            if not runtime_image:
                raise ValueError("Specify runtime_image when supplying registry_auth")
            body["registry_auth"] = {"username": registry_auth.username, "password": registry_auth.password}
        return body

    def _put_lease(self, lease_id, body) -> Lease:
        return self._lease_request("PUT", lease_id, {200, 201}, body=body)

    def get(self, lease_id: UUID | str) -> Lease:
        return self._lease_request("GET", lease_id, {200})

    def release(self, lease_id: UUID | str) -> Lease:
        """Request release. Inspect cleanup and state for confirmation."""
        return self._lease_request("POST", lease_id, {200, 202}, suffix="/release")

    @contextmanager
    def connect(self, lease_id: UUID | str) -> Iterator[Node]:
        path = f"/leases/{UUID(str(lease_id))}/access"

        def issue(public_key):
            return self._request("POST", path, {200}, body={"public_key": public_key}, retry=False)

        with open_node(issue, self.timeout) as node:
            yield node

    @contextmanager
    def lease(self, *, poll_interval: float = 2, **requirements) -> Iterator[Lease]:
        """Wait for a ready lease and request release on exit, including on exceptions."""
        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive")
        body = self._lease_body(**requirements)
        lease_id = uuid4()
        lease = None
        try:
            # A lost PUT reply can leave a live lease even if the retry gets a 4xx.
            lease = self._put_lease(lease_id, body)
            while lease.state in {"queued", "provisioning"}:
                remaining = (lease.expires_at - datetime.now(UTC)).total_seconds()
                if remaining <= 0:
                    raise TimeoutError(
                        f"Lease {lease_id} expired while waiting for readiness"
                    )
                time.sleep(min(poll_interval, remaining))
                try:
                    lease = self.get(lease_id)
                except DorbitError as exc:
                    # Temporary failures are retried until the lease expires.
                    if exc.status not in {429, 502, 503, 504}:
                        raise
            if lease.state != "ready":
                raise LeaseUnavailable(lease)
            yield lease
        except BaseException as exc:
            self._release_after_error(lease_id, exc, missing_ok=lease is None)
            raise
        else:
            try:
                self._release_on_exit(lease_id)
            except Exception as exc:
                exc.add_note(f"Check lease {lease_id} before retrying release. Billing may continue.")
                raise

    def _release_on_exit(self, lease_id):
        try:
            return self.release(lease_id)
        except DorbitError as exc:
            if exc.status not in {408, 429, 500, 502, 503, 504}:
                raise
        # Releasing the same ID is idempotent. Bound the time spent on cleanup.
        time.sleep(0.5)
        return self.release(lease_id)

    def _release_after_error(self, lease_id, exc, *, missing_ok: bool):
        try:
            self._release_on_exit(lease_id)
        except Exception as cleanup_error:  # noqa: BLE001 - preserve the original exception
            if (
                missing_ok
                and isinstance(cleanup_error, DorbitError)
                and cleanup_error.status == 404
                and (cleanup_error.code == "lease_cancelled" or not isinstance(exc, httpx.TransportError))
            ):
                return
            exc.add_note(
                f"Release of {lease_id} could not be confirmed ({type(cleanup_error).__name__})"
            )
