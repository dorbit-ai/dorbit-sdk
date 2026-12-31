"""Managed Run policy validation and transport contract."""

from uuid import uuid4

import pytest

from dorbit import Client


@pytest.mark.parametrize("scratch", [True, False])
def test_preview_and_submit_send_identical_recovery_policy(monkeypatch, scratch):
    runs = Client("https://example.invalid", "fixture").runs
    uid = uuid4()
    sent = []

    def request(self, method, path, statuses, *, body=None):
        sent.append((method, body))
        return {"id": str(uid), "state": "queued"}

    monkeypatch.setattr(Client, "_request", request)
    job = {
        "command": "python train.py",
        "checkpoint": "training/step",
        "clouds": ["vast"],
        "max_restarts": 2,
        "timeout_seconds": 600,
        "expected_seconds": 60,
        "max_total_usd": "2.50",
        "max_hourly_usd": "1.00",
    }
    if scratch:
        job.pop("checkpoint")
        job["restart_from_scratch"] = True
    runs.preview(**job)
    runs.submit(run_id=uid, **job)
    assert [method for method, _ in sent] == ["POST", "PUT"]
    for _, body in sent:
        for key in (
            "timeout_seconds",
            "max_restarts",
            "expected_seconds",
            "restart_from_scratch" if scratch else "checkpoint",
        ):
            assert body[key] == job[key]


@pytest.mark.parametrize(
    "bad",
    [
        {"restart_from_scratch": True, "max_restarts": 1},
        {"restart_from_scratch": True, "checkpoint": None},
        {"restart_from_scratch": "true", "checkpoint": None, "max_restarts": 1},
        {"max_restarts": True},
        {"max_restarts": 3},
        {"max_restarts": 1, "clouds": []},
        {"max_restarts": 1, "checkpoint": None},
        {"max_restarts": 1, "checkpoint": "../step"},
        {"max_restarts": 1, "debug_seconds": 30},
        {"max_restarts": 1, "commands": ["one", "two"]},
        {"timeout_seconds": 0},
        {"timeout_seconds": True},
        {"timeout_seconds": 86401},
    ],
)
def test_bad_policy_fails_before_any_upload(monkeypatch, bad):
    runs = Client("https://example.invalid", "fixture").runs
    monkeypatch.setattr(
        Client, "_request", lambda *a, **kw: pytest.fail("sent invalid request")
    )
    opts = {"commands": ["train"], "checkpoint": "progress", "clouds": ["vast"]}
    opts.update(bad)
    for operation in (runs.submit, runs.preview):
        with pytest.raises(ValueError):
            operation(**opts)
