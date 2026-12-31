from dataclasses import asdict
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from dorbit import Client, DorbitError, RegistryAuth

REQUIREMENTS = {
    "max_hourly_usd": "0.50",
    "ttl_seconds": 600,
    "gpu_count": 2,
    "min_vram_gib_per_gpu": 24,
    "models": ["B", "A"],
    "runtime_image": "registry/worker@sha256:" + "f" * 64,
}


def test_from_env_defaults_to_dorbit_ai(monkeypatch):
    monkeypatch.setenv("DORBIT_API_KEY", "test-key")
    monkeypatch.delenv("DORBIT_COMPUTE_URL", raising=False)
    assert Client.from_env().url == "https://dorbit.ai/api/compute/v1"


def test_direct_operations_fail_without_http_or_cleanup(api):
    auth = RegistryAuth("reader", "example-token")
    attempt = api.existing_lease()
    lease = api.client.get(attempt)
    api.requests.clear()
    for operation in (
        lambda: api.client.acquire(uuid4(), **REQUIREMENTS, registry_auth=auth),
        lambda: api.client.acquire(attempt, **REQUIREMENTS),
        lambda: api.client.lease(**REQUIREMENTS),
        lambda: api.client.connect(attempt),
        lease.connect,
        lambda: api.client._lease_request("PUT", attempt, {200, 201}, body={}),
    ):
        with pytest.raises(DorbitError) as exc:
            operation()
        assert (exc.value.status, exc.value.code) == (403, "direct_leases_disabled")
        assert auth.password not in str(exc.value)
    assert api.requests == []
    assert api.client.get(attempt).state == "queued"


def test_bundled_compute_contract_only_publishes_managed_runs():
    from conftest import CONTRACT

    assert CONTRACT["servers"] == [{"url": "/api/compute/v1"}]
    paths = CONTRACT["paths"]
    assert "/runs/{run_id}/access" in paths
    assert all(path == "/runs" or path.startswith("/runs/") for path in paths)
    assert "LeaseRequest" not in CONTRACT["components"]["schemas"]


def test_from_env_uses_configured_server(api, monkeypatch):
    monkeypatch.setenv("DORBIT_API_KEY", api.key)
    monkeypatch.setenv("DORBIT_COMPUTE_URL", api.url)
    attempt = api.existing_lease()
    assert Client.from_env().get(attempt).id == attempt


def test_owner_visibility_and_cleanup(api):
    attempt = api.existing_lease()
    assert api.client.get(attempt).billing is None
    other = Client(api.url, api.other_key)
    for action in (other.get, other.release):
        with pytest.raises(DorbitError) as exc:
            action(attempt)
        assert exc.value.status == 404
    with pytest.raises(DorbitError) as exc:
        Client(api.url, "invalid").get(attempt)
    assert exc.value.status == 401
    assert api.client.release(attempt).state == "releasing"
    api.on_get = lambda lease: lease.update(state="released", cleanup="confirmed")
    assert api.client.get(attempt).cleanup == "confirmed"
    assert api.client.release(attempt).state == "released"


@pytest.mark.parametrize(("status", "held_units"), [("held", 8), ("waived", 0)])
def test_pending_billing_receipt_on_get(api, status, held_units):
    lease = api.client.get(api.existing_lease())
    receipt = {
        "status": status,
        "held_credit_units": held_units,
        "charged_credit_units": None,
        "refunded_credit_units": None,
        "billed_seconds": None,
        "ready_at": None,
        "cutoff_at": lease.expires_at.isoformat(),
        "settled_at": None,
        "hourly_usd": None,
    }
    api.on_get = lambda record: record.update(billing=receipt)
    billing = api.client.get(lease.id).billing
    assert asdict(billing) == {**receipt, "cutoff_at": lease.expires_at}


def test_settled_billing_receipt_on_get_and_release(api):
    lease = api.client.get(api.existing_lease())
    ready = datetime(2026, 11, 25, 20, 0, tzinfo=UTC)
    cutoff = ready.replace(minute=3)
    settled = cutoff.replace(second=5)
    receipt = {
        "status": "settled",
        "held_credit_units": 8,
        "charged_credit_units": 2,
        "refunded_credit_units": 6,
        "billed_seconds": 180,
        "ready_at": ready.isoformat(),
        "cutoff_at": cutoff.isoformat(),
        "settled_at": settled.isoformat(),
        "hourly_usd": "0.40",
    }
    api.on_get = lambda record: record.update(
        state="released", cleanup="confirmed", billing=receipt
    )
    billing = api.client.get(lease.id).billing
    assert asdict(billing) == {
        **receipt,
        "ready_at": ready,
        "cutoff_at": cutoff,
        "settled_at": settled,
    }
    assert api.client.release(lease.id).billing == billing


def test_url_rejects_plaintext_bearer_off_loopback():
    with pytest.raises(ValueError):
        Client("http://dorbit.example", "api-key")
