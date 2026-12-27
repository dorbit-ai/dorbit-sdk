from dataclasses import asdict
from datetime import UTC, datetime
from uuid import uuid4

import httpx
import pytest

from dorbit import Client, DorbitError, LeaseUnavailable, RegistryAuth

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


def test_private_image_pull_credentials(api):
    auth = RegistryAuth("pull-user", "example-token")
    assert auth.password not in repr(auth)
    lease = api.client.acquire(uuid4(), **REQUIREMENTS, registry_auth=auth)
    assert api.client.acquire(lease.id, **REQUIREMENTS).id == lease.id
    request, stored_lease = next(iter(api.leases.values()))
    assert stored_lease["id"] == str(lease.id)
    assert request["runtime_image"] == REQUIREMENTS["runtime_image"]
    assert request["registry_auth"] == {"username": auth.username, "password": auth.password}
    with pytest.raises(ValueError, match="runtime_image"):
        api.client.acquire(uuid4(), max_hourly_usd="1", ttl_seconds=60, registry_auth=auth)


def test_from_env_uses_configured_server(api, monkeypatch):
    monkeypatch.setenv("DORBIT_API_KEY", api.key)
    monkeypatch.setenv("DORBIT_COMPUTE_URL", api.url)
    attempt = uuid4()
    assert Client.from_env().acquire(attempt, **REQUIREMENTS).id == attempt


def test_lost_response_replay_and_conflict(api):
    attempt = uuid4()
    api.drop_first_put = True
    assert api.client.acquire(attempt, **REQUIREMENTS).id == attempt
    lease = Client(api.url + "/compute/v1", api.key).acquire(
        attempt,
        **(REQUIREMENTS | {"models": ["A", "B"]}),
        min_disk_gib=0,
    )
    assert lease.state == "queued"
    assert len(api.leases) == 1 and [r[0] for r in api.requests] == ["PUT"] * 3
    with pytest.raises(DorbitError) as exc:
        api.client.acquire(attempt, **(REQUIREMENTS | {"gpu_count": 1}))
    assert (exc.value.status, exc.value.code) == (409, "lease_spec_conflict")
    api.expired_ids.add((api.key, str(attempt)))
    with pytest.raises(DorbitError) as exc:
        api.client.acquire(attempt, **REQUIREMENTS)
    assert exc.value.status == 410


def test_owner_visibility_and_cleanup(api):
    attempt = uuid4()
    lease = api.client.acquire(attempt, **REQUIREMENTS)
    assert lease.billing is None
    with pytest.raises(DorbitError) as exc, lease.connect():
        pytest.fail()
    assert exc.value.status == 409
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
def test_pending_billing_receipt_on_get_and_acquire_replay(api, status, held_units):
    lease = api.client.acquire(uuid4(), **REQUIREMENTS)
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
    assert api.client.acquire(lease.id, **REQUIREMENTS).billing == billing


def test_settled_billing_receipt_on_get_and_release(api):
    lease = api.client.acquire(uuid4(), **REQUIREMENTS)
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


def test_context_releases_after_body_error(api):
    api.on_get = lambda lease: lease.update(
        state="ready",
        allocation={"gpu_model": "A", "gpu_count": 2, "hourly_usd": "0.43"},
    )
    with (
        pytest.raises(RuntimeError, match="user error"),
        api.client.lease(**REQUIREMENTS, poll_interval=0.001) as lease,
    ):
        assert lease.allocation.hourly_usd == "0.43"
        raise RuntimeError("user error")
    assert api.requests[-1][2] == "release"


def test_context_keeps_waiting_through_temporary_errors(api):
    errors = [(503, {"error": {"code": "unavailable", "message": "Try again"}})]

    def on_get(lease):
        if errors:
            return errors.pop()
        lease.update(
            state="ready",
            allocation={"gpu_model": "A", "gpu_count": 2, "hourly_usd": "0.43"},
        )

    api.on_get = on_get
    with api.client.lease(**REQUIREMENTS, poll_interval=0.001) as lease:
        assert lease.state == "ready"
    assert [request[2] for request in api.requests].count("release") == 1


def test_context_handles_failure_and_expiry_while_waiting(api):
    api.on_get = lambda lease: lease.update(state="failed", reason="no_capacity")
    with (
        pytest.raises(LeaseUnavailable, match="no_capacity"),
        api.client.lease(**REQUIREMENTS, poll_interval=0.001),
    ):
        pytest.fail()
    api.on_get = lambda lease: lease.update(expires_at=datetime.now(UTC).isoformat())
    with (
        pytest.raises(TimeoutError),
        api.client.lease(**REQUIREMENTS, poll_interval=0.001),
    ):
        pytest.fail()
    assert api.requests[-1][2] == "release"


def test_context_releases_when_replayed_acquire_is_refused(api):
    # The first PUT creates the lease but its reply is lost, and the retry is
    # rate limited. The lease exists, so it has to be released.
    api.drop_first_put = True
    api.put_error = 429, {"error": {"code": "rate_limited", "message": "Slow down"}}
    with (
        pytest.raises(DorbitError, match="rate_limited"),
        api.client.lease(**REQUIREMENTS, poll_interval=0.001),
    ):
        pytest.fail()
    lease_id = api.requests[0][1]
    assert api.requests[-1][1:3] == (lease_id, "release")
    assert api.leases[api.key, lease_id][1]["state"] == "releasing"


@pytest.mark.parametrize("error", [ValueError, TypeError])
def test_context_releases_after_invalid_acquire_response(api, monkeypatch, error):
    request = httpx.request

    def corrupt_reply(method, *args, **kwargs):
        response = request(method, *args, **kwargs)
        if method != "PUT":
            return response
        if error is ValueError:
            return httpx.Response(201, content=b"{")
        return httpx.Response(201, json={**response.json(), "expires_at": None})

    monkeypatch.setattr(httpx, "request", corrupt_reply)
    with pytest.raises(error), api.client.lease(**REQUIREMENTS):
        pytest.fail()
    lease_id = api.requests[0][1]
    assert api.requests[-1][1:3] == (lease_id, "release")
    assert api.leases[api.key, lease_id][1]["state"] == "releasing"


def test_context_reports_missing_lease_after_successful_acquire(api):
    api.on_get = lambda lease: lease.update(state="ready")
    with (
        pytest.raises(RuntimeError, match="user error") as exc,
        api.client.lease(**REQUIREMENTS, poll_interval=0.001) as lease,
    ):
        del api.leases[api.key, str(lease.id)]
        raise RuntimeError("user error")
    assert str(lease.id) in exc.value.__notes__[0]


def test_context_failed_acquire_without_lease_adds_no_note(api):
    api.put_error = 429, {"error": {"code": "rate_limited", "message": "Slow down"}}
    with (
        pytest.raises(DorbitError) as exc,
        api.client.lease(**REQUIREMENTS, poll_interval=0.001),
    ):
        pytest.fail()
    assert api.requests[-1][2] == "release"
    assert not getattr(exc.value, "__notes__", None)


def test_context_rejects_bad_arguments_without_requests(api):
    with (
        pytest.raises(TypeError),
        api.client.lease(**REQUIREMENTS | {"models": "A"}, poll_interval=0.001),
    ):
        pytest.fail()
    bad_auth = REQUIREMENTS | {
        "runtime_image": None,
        "registry_auth": RegistryAuth("user", "token"),
    }
    with pytest.raises(ValueError, match="runtime_image"), api.client.lease(**bad_auth):
        pytest.fail()
    assert api.requests == []


def test_url_rejects_plaintext_bearer_off_loopback():
    with pytest.raises(ValueError):
        Client("http://dorbit.example", "api-key")


@pytest.mark.parametrize("code", ["not_found", "lease_cancelled"])
def test_uncertain_acquire_preserves_id_unless_cancellation_confirmed(api, monkeypatch, code):
    ids = []

    def lost(lease_id, body):
        ids.append(lease_id)
        raise httpx.ReadTimeout("No reply")

    def missing(lease_id):
        assert ids == [lease_id]
        raise DorbitError(404, code, "Not found")

    monkeypatch.setattr(api.client, "_put_lease", lost)
    monkeypatch.setattr(api.client, "release", missing)
    with pytest.raises(httpx.ReadTimeout) as exc, api.client.lease(**REQUIREMENTS):
        pytest.fail()
    notes = getattr(exc.value, "__notes__", [])
    assert any(str(ids[0]) in note for note in notes) == (code == "not_found")


@pytest.mark.parametrize("status,expected_attempts", [(503, 2), (429, 2), (403, 1)])
def test_unconfirmed_release_reports_id_and_bounds_retries(api, monkeypatch, status, expected_attempts):
    api.on_get = lambda lease: lease.update(state="ready")
    attempts = []

    def fail(lease_id):
        attempts.append(lease_id)
        raise DorbitError(status, "error", "Release failed")

    monkeypatch.setattr(api.client, "release", fail)
    with pytest.raises(DorbitError) as exc, api.client.lease(**REQUIREMENTS, poll_interval=0.001) as lease:
        pass
    assert attempts == [lease.id] * expected_attempts
    assert str(lease.id) in exc.value.__notes__[0]


def test_release_retry_recovers_with_same_lease(api, monkeypatch):
    api.on_get = lambda lease: lease.update(state="ready")
    release = api.client.release
    attempts = []

    def fail_once(lease_id):
        attempts.append(lease_id)
        if len(attempts) == 1:
            raise DorbitError(503, "unavailable", "Retry")
        return release(lease_id)

    monkeypatch.setattr(api.client, "release", fail_once)
    with api.client.lease(**REQUIREMENTS, poll_interval=0.001) as lease:
        pass
    assert attempts == [lease.id, lease.id]
    assert api.leases[api.key, str(lease.id)][1]["state"] == "releasing"
