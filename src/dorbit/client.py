from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Never
from uuid import UUID

from ._http import ApiClient, DorbitError
from .runs import Runs


def _direct_leases_disabled() -> Never:
    raise DorbitError(
        403,
        "direct_leases_disabled",
        "Direct GPU leases are temporarily unavailable. You can still check or release an existing lease.",
    )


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
        # Existing coordinators can also cancel an admission whose reply was lost.
        if (method, suffix) not in {
            ("GET", ""),
            ("POST", "/release"),
            ("POST", "/release?cancel_pending=true"),
        }:
            _direct_leases_disabled()
        lease_id = UUID(str(lease_id))
        data = self._request(method, f"/leases/{lease_id}{suffix}", statuses)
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

    def get(self, lease_id: UUID | str) -> Lease:
        """Read the status and billing receipt for an existing lease."""
        return self._lease_request("GET", lease_id, {200})

    def release(self, lease_id: UUID | str) -> Lease:
        """Request release. Inspect cleanup and state for confirmation."""
        return self._lease_request("POST", lease_id, {200, 202}, suffix="/release")

    # Preserve a clear, non-retryable error for callers upgrading during the pause.
    def acquire(self, lease_id: UUID | str, **requirements) -> Never:
        _direct_leases_disabled()

    def lease(self, **requirements) -> Never:
        _direct_leases_disabled()

    def connect(self, lease_id: UUID | str) -> Never:
        _direct_leases_disabled()
