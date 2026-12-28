import base64
import hashlib
from uuid import uuid4

import pytest

from dorbit import Client


def test_managed_run_preview_submit_and_new_client_retrieval(monkeypatch):
    uid = uuid4()
    trace = []
    payload = b"input" * 130000
    answer = b"policy"

    def wire(self, method, path, statuses, *, body=None):
        trace.append((method, path, body))
        if method == "GET" and len(trace) == 2:
            from dorbit._http import DorbitError

            raise DorbitError(404, "run_not_found", "No such run")
        if "/parts/" in path:
            part = base64.b64decode(body["data"])
            return {"sha256": hashlib.sha256(part).hexdigest()}
        if path.endswith("/preview"):
            return {"dry_run": True}
        if path.endswith("/outputs/0"):
            return {"files": {"policy": {"data": base64.b64encode(answer).decode()}}}
        return {
            "id": str(uid),
            "state": "completed",
            "items": [
                {
                    "outputs": {
                        "policy": {
                            "size": 6,
                            "sha256": hashlib.sha256(b"policy").hexdigest(),
                        }
                    }
                }
            ],
        }

    monkeypatch.setattr(Client, "_request", wire)
    runs = Client("https://example.invalid", "fixture").runs
    job = {
        "command": ["train"],
        "min_cpu_cores": 8,
        "min_ram_gib": 32,
        "inputs": {"dataset": payload},
        "outputs": ["policy"],
        "expected_seconds": 300,
        "max_hourly_usd": "0.80",
        "max_total_usd": "1.00",
    }
    assert runs.preview(**job)["dry_run"]
    assert len(trace) == 1 and "data" not in trace[0][2]["inputs"][0]
    run = runs.submit(**job, run_id=uid)
    assert run.id == uid and len(trace) == 5
    assert trace[4][2] == trace[0][2]
    assert trace[0][2]["min_cpu_cores"] == 8 and trace[0][2]["min_ram_gib"] == 32
    assert b"".join(base64.b64decode(row[2]["data"]) for row in trace[2:4]) == payload
    other = Client("https://example.invalid", "new-key").runs.get(str(uid))
    assert other.wait(timeout=1)["state"] == "completed"
    assert other.outputs()["policy"] == answer
    answer = b"broken"
    with pytest.raises(ValueError, match="checksum"):
        other.outputs()
    assert [method for method, *_ in trace[5:]] == ["GET"] * 5


def test_no_automatic_resubmission_on_wait_timeout(monkeypatch):
    uid = uuid4()
    methods = []

    def wire(self, method, path, statuses, *, body=None):
        methods.append(method)
        return {"id": str(uid), "state": "running"}

    monkeypatch.setattr(Client, "_request", wire)
    run = Client("https://example.invalid", "fixture").runs.get(uid)
    with pytest.raises(TimeoutError):
        run.wait(timeout=0)
    assert methods == ["GET"]
    run.cancel()
    assert methods == ["GET", "POST"]


def test_resumable_transfer_and_no_credentials_in_preview(monkeypatch, tmp_path):
    uid = uuid4()
    payload = b"x" * (512 * 1024) + b"tail"

    def sha(data):
        return hashlib.sha256(data).hexdigest()

    calls = []

    def wire(self, method, path, statuses, *, body=None):
        calls.append(path)
        if path.endswith("/preview"):
            assert not ({"secrets", "registry_auth"} & body.keys())
            return {}
        if path.endswith("/parts/1"):
            assert base64.b64decode(body["data"]) == b"tail"
            return {"sha256": sha(b"tail")}
        if "?" in path:
            assert path.endswith("file=sub%2Foutput&offset=524288")
            return {
                "offset": 524288,
                "data": base64.b64encode(b"tail").decode(),
                "sha256": sha(b"tail"),
            }
        if method == "PUT":
            assert body["secrets"] == {"HF_TOKEN": "fixture"}
        return {
            "id": str(uid),
            "state": "uploading",
            "uploaded_parts": {"0": sha(payload[:-4])},
            "items": [
                {
                    "outputs": {
                        "sub/output": {"size": len(payload), "sha256": sha(payload)}
                    }
                }
            ],
        }

    monkeypatch.setattr(Client, "_request", wire)
    runs = Client("https://example.invalid", "fixture").runs
    job = {
        "command": ["train"],
        "inputs": {"dataset": payload},
        "secrets": {"HF_TOKEN": "fixture"},
    }
    runs.preview(**job)
    run = runs.submit(**job, run_id=uid)
    assert not any(c.endswith("/parts/0") for c in calls)
    dest = tmp_path / "out"
    (tmp_path / f"out.{uid.hex}.part").write_bytes(payload[:-4])
    assert run.download("sub/output", dest).read_bytes() == payload


def test_checkpoint_must_verify_and_deletion_is_explicit(monkeypatch):
    uid = uuid4()
    data = b"checkpoint"

    def wire(self, method, path, statuses, *, retry=True):
        if method == "DELETE":
            assert not retry and path == f"/runs/{uid}"
            return {"id": str(uid), "state": "retired"}
        assert path == f"/runs/{uid}/checkpoints/1"
        return {
            "size": len(data),
            "sha256": hashlib.sha256(b"checkpoint").hexdigest(),
            "data": base64.b64encode(data).decode(),
        }

    monkeypatch.setattr(Client, "_request", wire)
    run = Client("https://example.invalid", "fixture").runs.get(uid)
    assert run.checkpoint(1) == data
    data = b"corrupted"
    with pytest.raises(ValueError, match="checksum"):
        run.checkpoint(1)
    assert run.retire()["state"] == "retired"


def test_out_of_order_upload_must_verify_every_part_before_seal(monkeypatch):
    from threading import Barrier

    uuid4()
    parts = {}
    ready = Barrier(4, timeout=3)
    sealed = []
    block = 512 * 1024
    data = b"".join(bytes([i]) * block for i in range(5))

    def wire(self, method, path, statuses, *, body=None):
        if "/parts/" in path:
            i = int(path.rsplit("/", 1)[1])
            if i < 4:
                ready.wait()
            parts[i] = base64.b64decode(body["data"])
            return {"sha256": hashlib.sha256(parts[i]).hexdigest()}
        assert b"".join(parts[i] for i in range(5)) == data
        sealed.append(True)
        return {"id": path.split("/")[-1]}

    monkeypatch.setattr(Client, "_request", wire)
    runs = Client("https://example.invalid", "fixture").runs
    runs.submit(command=["train"], inputs={"data": data})
    assert sealed == [True]


def test_project_preview_nested_ignores_and_private_files(monkeypatch, tmp_path):
    paths = {
        ".gitignore": "*.bin\n*.tmp\ncache/\n",
        ".dorbitignore": "!keep.bin\nprivate-data.txt\n.env.bad\n!.env.bad\nlocal/\n",
        "src/.gitignore": "!allowed.tmp\n!private-data.txt\n/logs/\n",
        "src/.dorbitignore": "!use.bin\n",
        "src/allowed.tmp": "allowed",
        "src/private-data.txt": "private",
        "src/use.bin": "ok",
        "src/env.py": "code",
        "src/logs/local": "ignored",
        "src/nested/logs/result": "ok",
        "src/no.tmp": "ignored",
        "src/drop.bin": "ignored",
        "drop.bin": "ignored",
        "keep.bin": "ok",
        "cache/test.py": "ignored",
        "src/local/other": "ignored",
        ".env.bad": "private",
        "src/.pgpass": "private",
        "src/.s3cfg": "private",
        ".boto": "private",
        "terraform.tfstate": "private",
        "terraform.tfstate.backup": "private",
        "gcp-key.json": "private",
        "src/.aws/credentials": "private",
        "src/.ssh/id_ed25519": "private",
        "src/id_ed25519_work": "private",
        "src/id_rsa_deploy": "private",
        "id_ecdsa_sk": "private",
        "ID_ED25519_SK": "private",
        ".git/config": "private",
        ".venv/bin/python": "private",
        "sub/test.pem": "private",
        "src/secrets.json": "private",
    }
    for name, value in paths.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(value)
    (tmp_path / "link.py").symlink_to(tmp_path / ".env.bad")
    (tmp_path / "linked").symlink_to(tmp_path / ".git", target_is_directory=True)
    trace = []

    def wire(self, method, path, statuses, *, body):
        assert method == "POST" and path == "/runs/preview" and statuses == {200}
        trace.append(body)
        return {}

    monkeypatch.setattr(Client, "_request", wire)
    runs = Client("https://example.invalid", "fixture").runs
    runs.preview(
        project=tmp_path,
        image="example/training:test",
        setup="pip install -r requirements.txt",
        name="example",
        commands=["python train.py", ["python", "train.py", "two words"]],
        inputs={"params.json": b"{}"},
        outputs=["results/"],
        registry_auth={"username":"demo", "password": "none"},
        secrets={"SOME_TOKEN": "none"},
    )
    (body,) = trace
    assert body["project"] is True
    assert body["name"] == "example" and body["image"] == "example/training:test"
    assert body["outputs"] == ["results/"]
    assert body["setup_command"] == ["sh", "-ec", "pip install -r requirements.txt"]
    assert body["commands"] == [
        ["sh", "-ec", "python train.py"],
        ["python", "train.py", "two words"],
    ]
    assert not ({"runtime_image", "registry_auth", "secrets"} & body.keys())
    assert [r["path"] for r in body["inputs"]] == [
        "keep.bin",
        "params.json",
        "src/allowed.tmp",
        "src/env.py",
        "src/nested/logs/result",
        "src/use.bin",
    ]
    assert all(set(row) == {"path", "sha256", "size"} for row in body["inputs"])


def test_project_uploaded_only_missing_files_and_replay(monkeypatch, tmp_path):
    uid = uuid4()
    data = b"a" * (512 * 1024) + b"tail"
    digest = hashlib.sha256(data).hexdigest()
    (tmp_path / "train.py").write_bytes(data)
    (tmp_path / "empty").touch()
    trace, seals = [], []

    def wire(self, method, path, statuses, *, body):
        trace.append((method, path))
        if path.endswith("/prepare"):
            assert method == "POST" and statuses == {200}
            assert list(body) == ["inputs"]
            assert [r["path"] for r in body["inputs"]] == [
                "cached",
                "copy",
                "empty",
                "train.py",
            ]
            return {"missing": [] if seals else [digest, digest]}
        assert method == "PUT"
        if "/parts/" in path:
            part = base64.b64decode(body["data"], validate=True)
            index = int(path.rsplit("/", 1)[1])
            assert path == f"/runs/{uid}/files/{digest}/parts/{index}"
            assert part == (data[:-4], b"tail")[index]
            return {"sha256": hashlib.sha256(part).hexdigest()}
        assert statuses == {202} and path == f"/runs/{uid}"
        assert body["project"] is True and body["commands"] == [
            ["sh", "-ec", "python train.py"]
        ]
        assert (
            body["setup_command"] == ["true"]
            and body["runtime_image"] == "ubuntu@sha256:test"
        )
        assert "image" not in body
        seals.append(body)
        return {"id": str(uid)}

    monkeypatch.setattr(Client, "_request", wire)
    runs = Client("https://example.invalid", "fixture").runs
    for _ in range(2):
        run = runs.submit(
            "python train.py",
            run_id=uid,
            project=tmp_path,
            inputs={"copy": data, "cached": b"already present"},
            setup=["true"],
            runtime_image="ubuntu@sha256:test",
        )
        assert run.id == uid
    assert seals[0] == seals[1]
    assert [m for m, _ in trace] == ["POST", "PUT", "PUT", "PUT", "POST", "PUT"]


@pytest.mark.parametrize("bad_receipt", [False, True])
def test_invalid_project_receipt_cannot_seal(monkeypatch, tmp_path, bad_receipt):
    uid = uuid4()
    (tmp_path / "train.py").write_bytes(b"contents")

    def wire(self, method, path, statuses, *, body):
        if method == "POST":
            return {
                "missing": [
                    body["inputs"][0]["sha256"] if bad_receipt else "../another-file"
                ]
            }
        assert bad_receipt and "/parts/" in path
        return {"sha256": "bad"}

    monkeypatch.setattr(Client, "_request", wire)
    with pytest.raises(ValueError, match="unknown|checksum") as caught:
        Client("https://example.invalid", "fixture").runs.submit(
            "python", run_id=uid, project=tmp_path
        )
    assert str(uid) in caught.value.__notes__[0]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"inputs": {"src": b"shadow"}},
        {"inputs": {"src/main": b"duplicate"}},
        {"inputs": {"../escape": b"x"}},
        {"inputs": {".ssh/id_rsa": b"x"}},
        {"inputs": {"a\\b": b"x"}},
        {"image": "tag", "runtime_image": "digest"},
        {"setup": "command", "setup_command": ["command"]},
        {"name": "a" * 129},
    ],
)
def test_reject_unsafe_merge_before_any_request(tmp_path, kwargs):
    (tmp_path / "src").mkdir()
    (tmp_path / "src/main").write_bytes(b"code")
    with pytest.raises(ValueError):
        Client("https://example.invalid", "fixture").runs.preview(
            "train", project=tmp_path, **kwargs
        )


def test_project_limit_checked_locally(tmp_path):
    runs = Client("https://example.invalid", "fixture").runs
    with (tmp_path / "big").open("wb") as stream:
        stream.truncate((64 << 30) + 1)
    with pytest.raises(ValueError, match="allowance"):
        runs.preview("run", project=tmp_path)
    (tmp_path / "big").unlink()
    with pytest.raises(ValueError, match="4096"):
        runs.preview("run", project=tmp_path, inputs={str(i): b"" for i in range(4097)})


@pytest.mark.parametrize("state", ["settling", "failed", "cancelled", "completed"])
def test_directory_download_verified_even_after_partial_failure(
    monkeypatch, tmp_path, state
):
    uid = uuid4()
    data = {"results/metrics.json": b"ok", "results/nested/weights": b"bytes"}
    manifest = {
        k: {"size": len(v), "sha256": hashlib.sha256(v).hexdigest()}
        for k, v in data.items()
    }

    def wire(self, method, path, statuses, **kw):
        assert method == "GET"
        if path.endswith("outputs/1"):
            return {
                "files": {
                    k: {"data": base64.b64encode(v).decode()} for k, v in data.items()
                }
            }
        return {"id": str(uid), "state": state, "items": [{}, {"outputs": manifest}]}

    monkeypatch.setattr(Client, "_request", wire)
    run = Client("https://example.invalid", "fixture").runs.get(uid)
    assert run.outputs(1) == data
    target = run.download_outputs(tmp_path / "out", index=1)
    assert (target / "results/nested/weights").read_bytes() == b"bytes"
    assert (target / "results/metrics.json").read_bytes() == b"ok"
    with pytest.raises(FileExistsError):
        run.download_outputs(target, index=1)
    data["results/nested/weights"] = b"wrong"
    with pytest.raises(ValueError, match="checksum"):
        run.download_outputs(tmp_path / "corrupt", index=1)
    assert not (tmp_path / "corrupt").exists()


@pytest.mark.parametrize(
    "malicious",
    [
        "../escape",
        "x/../../escape",
        "/escape",
        "C:/config",
        "out\\escape",
        "dir//item",
        "./item",
        "NUL.txt",
    ],
)
def test_directory_download_does_not_publish_untrusted_paths(
    monkeypatch, tmp_path, malicious
):
    from dorbit import Run

    monkeypatch.setattr(Run, "_item", lambda self, index: ({}, "completed"))
    monkeypatch.setattr(
        Run, "outputs", lambda self, index: {"good": b"ok", malicious: b"bad"}
    )
    run = Client("https://example.invalid", "fixture").runs.get(uuid4())
    with pytest.raises(ValueError):
        run.download_outputs(tmp_path / "out")
    assert not list(tmp_path.iterdir())


def test_wait_retries_only_transient_polls_and_respects_budget(monkeypatch):
    from types import SimpleNamespace

    import httpx

    import dorbit.runs as module
    from dorbit import DorbitError

    uid = uuid4()
    trace = []
    clock = [0]
    monkeypatch.setattr(
        module,
        "time",
        SimpleNamespace(
            monotonic=lambda: clock[-1],
            sleep=lambda interval: clock.append(clock[-1] + interval),
        ),
    )
    responses = [
        DorbitError(503, "unavailable", "try later"),
        DorbitError(429, "rate_limit", "try later"),
        httpx.ConnectTimeout("transient"),
        {"id": str(uid), "state": "completed"},
    ]

    def wire(self, method, path, statuses, **kw):
        assert method == "GET" and path == f"/runs/{uid}"
        trace.append(self.timeout)
        result = responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(Client, "_request", wire)
    run = Client("https://example.invalid", "fixture").runs.get(uid)
    assert run.wait(timeout=7, interval=2)["state"] == "completed"
    assert clock == [0, 2, 4, 6]
    assert len(trace) == 4 and trace[-1] <= 1 and run.client.timeout == 30
    responses.append(DorbitError(502, "bad_gateway", "later"))
    with pytest.raises(TimeoutError, match=str(uid)):
        run.wait(timeout=1, interval=2)
    assert clock[-1] == 7 and len(trace) == 5
    responses.append(DorbitError(403, "forbidden", "denied"))
    with pytest.raises(DorbitError) as caught:
        run.wait(timeout=20)
    assert str(uid) in caught.value.__notes__[0]
    assert len(trace) == 6


def test_debug_requirements_and_public_env_apply_to_preview_and_submit(monkeypatch):
    uid = uuid4()
    trace = []

    def wire(self, method, path, statuses, *, body):
        trace.append((method, path, body))
        return {"id": str(uid), "debug_seconds": 120}

    monkeypatch.setattr(Client, "_request", wire)
    runs = Client("https://example.invalid", "fixture").runs
    job = {
        "command": "python train.py",
        "env": {"RUN_MODE": "synthetic", "PYTHONUNBUFFERED": "1"},
        "requirements": "deps/requirements.txt",
        "inputs": {"deps/requirements.txt": b""},
        "debug_seconds": 120,
    }
    runs.preview(**job)
    runs.submit(run_id=uid, **job)
    assert [(m, p) for m, p, _ in trace] == [
        ("POST", "/runs/preview"),
        ("PUT", f"/runs/{uid}"),
    ]
    assert (
        trace[0][2]
        == trace[1][2]
        == {
            "commands": [["sh", "-ec", "python train.py"]],
            "env": job["env"],
            "inputs": [{"path": "deps/requirements.txt", "size": 0, "sha256": hashlib.sha256(b"").hexdigest()}],
            "debug_seconds": 120,
            "setup_command": [
                "python",
                "-m",
                "pip",
                "install",
                "-r",
                "deps/requirements.txt",
            ],
        }
    )


@pytest.mark.parametrize(
    "options",
    [
        {"requirements": "../project"},
        {"requirements": "a", "setup": "pip install"},
        {"requirements": "a", "setup_command": ["true"]},
        {"debug_seconds": 0},
        {"debug_seconds": 601},
        {"debug_seconds": True},
        {"debug_seconds": 30, "secrets": {"HF_TOKEN": "private"}},
        {
            "debug_seconds": 30,
            "registry_auth": {"username": "dummy", "password": "dummy"},
        },
        {"debug_seconds": 60, "gpu_count": 2, "secrets": {"HF_TOKEN": "fixture"}},
        {"debug_seconds": 60, "commands": ["cmd1", "cmd2"]},
        {"env": {"CUDA_VISIBLE_DEVICES": "2"}},
        {"env": {"DORBIT_PROJECT": "a"}},
        {"env": {"_UPPER": 1}},
        {"env": {"bad name": "A"}},
        {"env": {"lower": "a\x00b"}},
        {"env": {"A" * 65: "a"}},
        {"env": {"SAFE": "é" * 2049}},
        {"env": {f"VAR_{i}": "1" for i in range(33)}},
        {"env": {"token": "redacted"}},
        {"env": {"foo_KeY": "redacted"}},
        {"env": {"foo_secret": "redacted"}},
        {"env": {"PASSWORD": "redacted"}},
        {"env": {"RUN_MODE": "public"}, "secrets": {"RUN_MODE": "private"}},
    ],
)
def test_invalid_debug_env_and_requirements_rejected_before_transmission(
    monkeypatch, options
):
    def reject(*args, **kwargs):
        pytest.fail("invalid request sent")

    monkeypatch.setattr(Client, "_request", reject)
    runs = Client("https://example.invalid", "fixture").runs
    for request in [runs.preview, runs.submit]:
        with pytest.raises(ValueError):
            request(**({"commands": ["python"]} | options))


def test_logs_snapshot_setup_and_follow_utf8_deltas(monkeypatch):
    from types import SimpleNamespace

    import dorbit.runs as module
    from dorbit import DorbitError

    uid = uuid4()
    text = "start\n✓ done\n"
    prefix = text.encode()[:7]
    replies = [
        (b"setup", True, False),
        (b"", False, False),
        (prefix, False, False),
        DorbitError(503, "later", "later"),
        (prefix, False, False),
        (text.encode(), False, True),
        (text.encode(), True, True),
    ]
    calls, sleeps = [], []
    monkeypatch.setattr(module, "time", SimpleNamespace(sleep=sleeps.append))

    def wire(self, method, path, statuses):
        assert method == "GET" and statuses == {200}
        if not calls:
            assert path == f"/runs/{uid}/logs/2?stream=stderr&task=-1"
        else:
            assert path == f"/runs/{uid}/logs/0?stream=stdout&task=1"
        calls.append(path)
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        data, complete, truncated = reply
        return {
            "data": base64.b64encode(data).decode(),
            "size": len(data),
            "complete": complete,
            "truncated": truncated,
        }

    monkeypatch.setattr(Client, "_request", wire)
    run = Client("https://example.invalid", "fixture").runs.get(uid)
    assert run.logs(2, stream="stderr", task=-1) == "setup"
    with pytest.warns(RuntimeWarning, match="truncated") as recorded:
        assert list(run.follow_logs(task=1, interval=1)) == ["start\n", "✓ done\n"]
    assert len(recorded) == 1
    assert len(calls) == 7 and sleeps == [1] * 5


def test_logs_integrity_and_truncation(monkeypatch):
    uid = uuid4()
    replies = [
        {"size": 1, "truncated": True, "complete": True, "data": "YQ=="},
        {"size": 2, "truncated": False, "complete": True, "data": "YQ=="},
        {"size": 1, "truncated": False, "complete": False, "data": "YQ=="},
        {"size": 1, "truncated": False, "complete": True, "data": "Yg=="},
    ]
    monkeypatch.setattr(Client, "_request", lambda *a, **kw: replies.pop(0))
    run = Client("https://example.invalid", "fixture").runs.get(uid)
    for kwargs in ({"index": -1}, {"task": -2}, {"stream": "both"}, {"task": True}):
        with pytest.raises(ValueError):
            run.logs(**kwargs)
    with pytest.warns(RuntimeWarning, match="truncated"):
        assert run.logs() == "a"
    with pytest.raises(ValueError, match="Invalid log"):
        run.logs()
    following = run.follow_logs(interval=0.001)
    assert next(following) == "a"
    with pytest.raises(ValueError, match="prefix changed"):
        next(following)


def test_credentialed_logs_and_ssh_keep_permission_errors(monkeypatch):
    from dorbit import DorbitError

    uid = uuid4()
    trace = []

    def wire(self, method, path, statuses, *, body=None, retry=True):
        trace.append((method, path))
        if method == "POST":
            assert not retry
        raise DorbitError(403, "forbidden", "forbidden")

    monkeypatch.setattr(Client, "_request", wire)
    run = Client("https://example.invalid", "fixture").runs.get(uid)
    with pytest.raises(DorbitError, match="403"):
        run.logs()
    with pytest.raises(DorbitError, match="403"):
        next(run.follow_logs())
    with pytest.raises(DorbitError, match="403"), run.connect():
        pytest.fail("opened session")
    assert len(trace) == 3


def test_debug_access_uses_fresh_certified_ssh_and_no_retry(monkeypatch, ssh_node):
    uid = uuid4()
    issued = []

    def wire(self, method, path, statuses, *, body, retry):
        assert method == "POST" and path == f"/runs/{uid}/access" and statuses == {200}
        assert retry is False and set(body) == {"public_key"}
        issued.append(body["public_key"])
        return ssh_node(body["public_key"])

    monkeypatch.setattr(Client, "_request", wire)
    run = Client("https://example.invalid", "fixture").runs.get(uid)
    for _ in range(2):
        with run.connect() as node:
            assert node.run(["printf", "%s", "debug"]).stdout == "debug"
    assert len(set(issued)) == 2


def test_local_preview_lists_exclusions_without_transmitting_them(
    tmp_path, monkeypatch
):
    project = tmp_path / "project"
    project.mkdir()
    for name in ("private", "data", "model"):
        (project / name).mkdir()
    for name in (
        "tokens.py",
        ".env",
        "model/special_tokens_map.json",
        "model/added_tokens.json",
        "private/private-key",
        "data/run",
        "model/auth_token.txt",
        "train.py",
    ):
        (project / name).write_bytes(b"fixture")
    (project / ".dorbitignore").write_text("data/\n")
    (project / "shortcut").symlink_to(project / ".env")
    trace = []

    def wire(self, method, path, statuses, *, body):
        trace.append(body)
        return {"dry_run": True}

    monkeypatch.setattr(Client, "_request", wire)
    runs = Client("https://example.invalid", "test").runs
    extra = {"generated/config.json": b"{}"}
    planned = runs.preview_files(project, inputs=extra)
    assert trace == []
    assert planned == {
        "included": [
            "generated/config.json",
            "model/added_tokens.json",
            "model/special_tokens_map.json",
            "train.py",
        ],
        "excluded": [
            ".dorbitignore",
            ".env",
            "data/",
            "model/auth_token.txt",
            "private/",
            "shortcut",
            "tokens.py",
        ],
    }
    runs.preview("python train.py", project=project, inputs=extra)
    (sent,) = trace
    assert [row["path"] for row in sent["inputs"]] == planned["included"]
    assert not any(path in str(sent) for path in planned["excluded"])
    assert "excluded" not in sent


@pytest.mark.parametrize("bad_path", ["not allowed.py", "μm.py"])
def test_local_preview_invalid_filename_identifies_the_path(tmp_path, bad_path):
    (tmp_path / bad_path).touch()
    runs = Client("https://example.invalid", "test").runs
    with pytest.raises(ValueError) as caught:
        runs.preview_files(tmp_path)
    assert bad_path in str(caught.value)


def test_final_checkpoint_is_separate_resumes_and_verifies_before_publish(
    monkeypatch, tmp_path
):
    from urllib.parse import parse_qs

    size = 4 * 1024**2
    payload = b"first" * 900000
    uid = uuid4()
    meta = {
        "path": "models/latest.pt",
        "size": len(payload),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "part_bytes": size,
    }
    options = {
        "checkpoint_output": meta["path"],
        "checkpoint_retention_seconds": 3 * 86400,
    }
    reads = []
    interrupted = False

    def wire(self, method, path, statuses, *, body=None):
        nonlocal interrupted
        if method in ("PUT", "POST"):
            assert body == dict(options, commands=[["train"]], inputs=[])
            return {"id": str(uid)}
        if "?" not in path:
            return {"id": str(uid), "items": [{"checkpoint_output": meta}]}
        params = parse_qs(path.split("?")[1])
        assert params["file"] == ["models/latest.pt"]
        offset = int(params["offset"][0])
        reads.append(offset)
        if offset and not interrupted:
            interrupted = True
            raise TimeoutError("network")
        block = payload[offset : offset + size]
        return {
            "offset": offset,
            "sha256": hashlib.sha256(block).hexdigest(),
            "data": base64.b64encode(block).decode(),
        }

    monkeypatch.setattr(Client, "_request", wire)
    runs = Client("https://example.invalid", "fixture").runs
    runs.preview(["train"], **options)
    run = runs.submit(["train"], run_id=uid, **options)
    target = tmp_path / "checkpoint.bin"
    with pytest.raises(TimeoutError):
        run.download_checkpoint(target)
    assert not target.exists()
    assert run.download("models/latest.pt", target).read_bytes() == payload
    assert reads == [0, size, size]
    assert not list(tmp_path.glob("*.part"))
    payload = b"x" * len(payload)
    with pytest.raises(ValueError, match="checksum"):
        run.download_checkpoint(tmp_path / "corrupt")
    assert not (tmp_path / "corrupt").exists()


@pytest.mark.parametrize(
    "options",
    [
        {"checkpoint_output": "../model"},
        {"checkpoint_output": "tree/model", "outputs": ["tree/"]},
        {"checkpoint_retention_seconds": 100000},
        {"checkpoint_output": "m", "checkpoint_retention_seconds": 604801},
    ],
)
def test_invalid_checkpoint_settings_are_rejected_locally(monkeypatch, options):
    monkeypatch.setattr(
        Client, "_request", lambda *a, **kw: pytest.fail("unexpected network request")
    )
    runs = Client("https://example.invalid", "fixture").runs
    with pytest.raises(ValueError):
        runs.preview(["train"], **options)


def test_checkpoint_five_independent_jobs_rejected_before_upload(monkeypatch):
    monkeypatch.setattr(
        Client, "_request", lambda *a, **kw: pytest.fail("unexpected network request")
    )
    runs = Client("https://example.invalid", "fixture").runs
    for method in (runs.preview, runs.submit):
        with pytest.raises(ValueError, match="4 independent"):
            method(commands=[["train"]] * 5, checkpoint_output="model.pt")


def test_submit_interrupted_before_reply_preserves_generated_run_id(monkeypatch):
    ids = []

    def interrupt(self, method, path, statuses, *, body):
        assert method == "PUT"
        ids.append(path.rsplit("/", 1)[-1])
        raise KeyboardInterrupt

    monkeypatch.setattr(Client, "_request", interrupt)
    with pytest.raises(KeyboardInterrupt) as caught:
        Client("https://example.invalid", "fixture").runs.submit(
            "true", expected_seconds=60, max_hourly_usd="1.50", max_total_usd="0.80"
        )
    assert len(ids) == 1
    assert ids[0] in caught.value.__notes__[0]


def test_provider_staging_and_account_cleanup(monkeypatch, tmp_path):
    requests = []

    def request(self, method, path, statuses, *, body=None, retry=True):
        if method == "DELETE":
            assert not retry
        requests.append((method, path))
        if path == "/runs/staging":
            return {"copies": [], "charged_usd": "0.00"}
        assert body["project"] and body["staging"] is True
        assert body["staging_retention_seconds"] == 3600
        return {"staging": {"eligible_bytes": 0}}

    monkeypatch.setattr(Client, "_request", request)
    runs = Client("https://example.invalid", "fixture").runs
    (tmp_path / "train.py").write_text("print(1)")
    assert (
        runs.preview(
            command=["python", "train.py"],
            project=tmp_path,
            staging=True,
            staging_retention_seconds=3600,
        )["staging"]["eligible_bytes"]
        == 0
    )
    assert runs.list_staging()["copies"] == []
    assert runs.clear_staging()["charged_usd"] == "0.00"
    assert requests == [
        ("POST", "/runs/preview"),
        ("GET", "/runs/staging"),
        ("DELETE", "/runs/staging"),
    ]


def test_delete_one_dataset_uses_a_uuid_and_does_not_clear_the_account(monkeypatch):
    uid = uuid4()
    requests = []

    def request(self, method, path, statuses, *, body=None):
        requests.append((method, path))
        return {"copies": []}

    monkeypatch.setattr(Client, "_request", request)
    runs = Client("https://example.invalid", "fixture").runs
    with pytest.raises(ValueError):
        runs.delete_staging("../staging")
    assert runs.delete_staging(uid) == {"copies": []}
    assert requests == [("DELETE", f"/runs/staging/{uid}")]


def test_project_upload_retries_only_the_transient_part(monkeypatch, tmp_path):
    from collections import Counter
    from types import SimpleNamespace

    import dorbit.runs as module
    from dorbit import DorbitError

    uid = uuid4()
    block = 512 * 1024
    data = b"a" * block + b"b" * block + b"tail"
    (tmp_path / "data.bin").write_bytes(data)
    errors = [DorbitError(status, "later", "later") for status in (503, 429)]
    calls, sleeps = [], []
    monkeypatch.setattr(module, "time", SimpleNamespace(sleep=sleeps.append))

    def wire(self, method, path, statuses, *, body):
        calls.append(path.removeprefix(f"/runs/{uid}"))
        if path.endswith("/prepare"):
            return {"missing": [body["inputs"][0]["sha256"]]}
        if "/parts/" in path:
            if path.endswith("/parts/1") and errors:
                raise errors.pop(0)
            part = base64.b64decode(body["data"])
            return {"sha256": hashlib.sha256(part).hexdigest()}
        return {"id": str(uid)}

    monkeypatch.setattr(Client, "_request", wire)
    Client("https://example.invalid", "fixture").runs.submit(
        "true", run_id=uid, project=tmp_path
    )
    root = f"/files/{hashlib.sha256(data).hexdigest()}/parts/"
    assert Counter(calls) == {
        "/prepare": 1,
        root + "0": 1,
        root + "1": 3,
        root + "2": 1,
        "": 1,
    }
    assert calls[-1] == "" and sleeps == [0.5, 1]


@pytest.mark.parametrize(
    ("target", "status", "attempts"),
    [
        ("/parts/0", 503, 4),
        ("/parts/0", 400, 1),
        ("/parts/0", 409, 1),
        ("/parts/0", 500, 1),
        ("/prepare", 503, 1),
        ("submit", 503, 1),
    ],
)
def test_upload_retries_are_bounded_to_transient_part_errors(
    monkeypatch, tmp_path, target, status, attempts
):
    from types import SimpleNamespace

    import dorbit.runs as module
    from dorbit import DorbitError

    uid = uuid4()
    (tmp_path / "train.py").write_bytes(b"code")
    calls, sleeps = [], []
    monkeypatch.setattr(module, "time", SimpleNamespace(sleep=sleeps.append))

    def wire(self, method, path, statuses, *, body):
        step = "submit" if path == f"/runs/{uid}" else path
        calls.append(step)
        if step.endswith(target):
            raise DorbitError(status, "fixture", "fixture")
        if step.endswith("/prepare"):
            return {"missing": [body["inputs"][0]["sha256"]]}
        return {"sha256": hashlib.sha256(b"code").hexdigest()}

    monkeypatch.setattr(Client, "_request", wire)
    with pytest.raises(DorbitError, match=str(status)):
        Client("https://example.invalid", "fixture").runs.submit(
            "true", run_id=uid, project=tmp_path
        )
    assert sum(step.endswith(target) for step in calls) == attempts
    assert calls[-1].endswith(target)
    assert sleeps == [0.5, 1, 2][: attempts - 1]


_IGNORE_FIXTURE = (
    "data/config.json",
    "data/large.bin",
    "data/sub/keep.txt",
    "data/sub/meta.json",
    "data/sub/weights.bin",
    "train.py",
)


def _write_tree(root, files):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)


@pytest.mark.parametrize(
    ("ignores", "expected"),
    [
        ({"": "data/**\n!data/config.json\n"}, ["data/config.json", "train.py"]),
        ({"": "*/**\n!data/config.json\n"}, ["data/config.json", "train.py"]),
        # A file cannot be restored if its parent directory is excluded.
        ({"": "data/\n!data/config.json\n"}, ["train.py"]),
        ({"": "data/**\n!data/sub/keep.txt\n"}, ["train.py"]),
        ({"": "*\n!data/\n!*.txt\n"}, []),
        (
            {"": "data/**\n!data/**/\n!data/**/*.json\n"},
            ["data/config.json", "data/sub/meta.json", "train.py"],
        ),
        ({"": "data/**\n!data/sub/\n!*.txt\n"}, ["data/sub/keep.txt", "train.py"]),
        ({"": "*\n!*/\n!*.json\n"}, ["data/config.json", "data/sub/meta.json"]),
        # Restoring a directory does not restore files ignored by another rule.
        (
            {"": "*.bin\n", "data/": "!sub/\n"},
            [
                "data/config.json",
                "data/sub/keep.txt",
                "data/sub/meta.json",
                "train.py",
            ],
        ),
    ],
)
def test_project_gitignore_matches_git(tmp_path, ignores, expected):
    import os
    import shutil
    import subprocess

    _write_tree(tmp_path, dict.fromkeys(_IGNORE_FIXTURE, "fixture"))
    rules = {folder + ".gitignore": text for folder, text in ignores.items()}
    _write_tree(tmp_path, rules)
    runs = Client("https://example.invalid", "fixture").runs
    assert runs.preview_files(tmp_path)["included"] == expected

    git = shutil.which("git")
    if git is None:
        return
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env |= {"GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}

    def run_git(*args):
        return subprocess.run(
            [git, *args], cwd=tmp_path, env=env, check=True, capture_output=True
        ).stdout.decode()

    run_git("init", "-q")
    listed = run_git("ls-files", "-z", "-o", "--exclude-per-directory=.gitignore")
    assert sorted(set(listed.split("\0")) - {"", *rules}) == expected


@pytest.mark.parametrize(
    ("dorbit", "expected"),
    [
        ("", ["train.py"]),
        ("!data/config.json\n", ["data/config.json", "train.py"]),
        ("!data/\n", ["train.py"]),
        ("!data/**\n", list(_IGNORE_FIXTURE)),
        (
            "!data/**\n*.bin\n",
            [
                "data/config.json",
                "data/sub/keep.txt",
                "data/sub/meta.json",
                "train.py",
            ],
        ),
    ],
)
def test_dorbitignore_restores_git_exclusions_but_never_private_files(
    tmp_path, dorbit, expected
):
    private = ["data/.env", "data/sub/api_key.json", "data/sub/id_rsa"]
    _write_tree(tmp_path, dict.fromkeys([*_IGNORE_FIXTURE, *private], "fixture"))
    _write_tree(
        tmp_path,
        {
            ".gitignore": "data/**\n*.bin\n",
            ".dorbitignore": dorbit + "".join(f"!{name}\n" for name in private),
        },
    )
    runs = Client("https://example.invalid", "fixture").runs
    assert runs.preview_files(tmp_path)["included"] == expected


@pytest.mark.parametrize(
    ("state", "items", "hint"),
    [
        ("queued", [], "run.wait"),
        ("running", [{}], "run.wait"),
        ("cancelled", [], "run.status"),
        ("failed", [{"outputs": None}], "run.status"),
    ],
)
def test_unavailable_outputs_explain_the_run_state(
    monkeypatch, tmp_path, state, items, hint
):
    uid = uuid4()

    def wire(self, method, path, statuses):
        assert (method, path) == ("GET", f"/runs/{uid}")
        return {"id": str(uid), "state": state, "items": items}

    monkeypatch.setattr(Client, "_request", wire)
    run = Client("https://example.invalid", "fixture").runs.get(uid)
    for request in (
        run.outputs,
        lambda: run.download("model.pt", tmp_path / "file"),
        lambda: run.download_checkpoint(tmp_path / "checkpoint"),
        lambda: run.download_outputs(tmp_path / "directory"),
    ):
        with pytest.raises(ValueError) as caught:
            request()
        message = str(caught.value)
        assert str(uid) in message and state in message and hint in message
    assert not list(tmp_path.iterdir())

@pytest.mark.parametrize("method", ["preview", "submit"])
def test_requirements_must_be_present_after_exclusions(tmp_path, monkeypatch, method):
    runs = Client("https://example.invalid", "fixture").runs
    monkeypatch.setattr(Client, "_request", lambda *a, **kw: pytest.fail("unexpected HTTP"))
    (tmp_path / "train.py").write_text("pass")
    (tmp_path / "deps.txt").write_text("torch")
    (tmp_path / ".dorbitignore").write_text("deps.txt")
    for opts in ({"project": tmp_path}, {"inputs": {"train.py": b"pass"}}, {}):
        with pytest.raises(ValueError, match="Missing requirements file"):
            getattr(runs, method)(command="python train.py", requirements="deps.txt", **opts)


@pytest.mark.parametrize("name", [".gitignore", ".dorbitignore"])
def test_ignore_link_never_silently_disables_exclusions(name, tmp_path):
    project = tmp_path / "train"
    project.mkdir()
    rules = tmp_path / "rules"
    rules.write_text("local")
    (project / name).symlink_to(rules)
    (project / "local").write_bytes(b"local")
    runs = Client("https://example.invalid", "fixture").runs
    with pytest.raises(ValueError, match="regular file"):
        runs.preview_files(project)


@pytest.mark.parametrize("name", ["MY_APIKEY", "DB_PASSWD", "SERVICE_CREDENTIALS"])
def test_credential_like_env_rejected_before_preview(monkeypatch, name):
    runs = Client("https://example.invalid", "fixture").runs
    monkeypatch.setattr(Client, "_request", lambda *a, **k: pytest.fail("unexpected HTTP"))
    with pytest.raises(ValueError, match="environment"):
        runs.preview(command="true", env={name: "test"})


def test_private_python_source_skipped_with_local_warning(monkeypatch, tmp_path):
    runs = Client("https://example.invalid", "fixture").runs
    (tmp_path / "train.py").write_text("import tokens")
    (tmp_path / "tokens.py").write_bytes(b"omitted")
    assert "tokens.py" in runs.preview_files(tmp_path)["excluded"]

    def request(self, method, path, statuses, *, body):
        assert [entry["path"] for entry in body["inputs"]] == ["train.py"]
        return {"dry_run": True}

    monkeypatch.setattr(Client, "_request", request)
    with pytest.warns(UserWarning, match="preview_files"):
        runs.preview(command="python train.py", project=tmp_path)


def test_requirements_path_suggests_removing_dot_prefix():
    runs = Client("https://example.invalid", "fixture").runs
    for request in (runs.preview, runs.submit):
        with pytest.raises(ValueError, match="Remove the leading"):
            request(command=["python"], requirements="./requirements.txt")


def test_shared_pool_keeps_submission_order_and_can_read_task_19(monkeypatch):
    uid = uuid4()
    calls = []

    def wire(self, method, path, statuses, *, body=None):
        calls.append(path)
        if method == "POST":
            assert path == "/runs/preview"
            assert body["commands"] == commands
            assert body["gpu_count"] == 4 and body["gpus_per_command"] == 2
            return {"command_parallelism": 2, "estimated_waves": 10}
        assert path == f"/runs/{uid}/logs/0?stream=stdout&task=19"
        return {"size": 1, "truncated": False, "complete": True, "data": "YQ=="}

    monkeypatch.setattr(Client, "_request", wire)
    runs = Client("https://example.invalid", "fixture").runs
    commands = [["python", "train.py", str(i)] for i in range(20)]
    assert runs.preview(commands=commands, gpu_count=4, gpus_per_command=2)["estimated_waves"] == 10
    assert runs.get(uid).logs(0, task=19) == "a"
    with pytest.raises(ValueError):
        runs.get(uid).logs(0, task=20)
    with pytest.raises(ValueError):
        runs.preview(commands=commands + [["extra"]])
    with pytest.raises(ValueError, match="Too few commands"):
        runs.preview(commands=commands[:3], gpu_count=4)
    for group in (False, 0, 3, 4.0):
        with pytest.raises(ValueError):
            runs.preview(commands=commands, gpu_count=4, gpus_per_command=group)
    assert len(calls) == 2


def test_credential_hints_only_preview_and_shared_debug(monkeypatch):
    captured = []

    def wire(self, method, path, statuses, *, body=None):
        captured.append(body)
        return {}

    monkeypatch.setattr(Client, "_request", wire)
    runs = Client("https://example.invalid", "fixture").runs
    runs.preview("train", image="team/private:test", secrets={"HF_TOKEN": "very-sensitive"},
                 registry_auth={"username": "login-user", "password": "login-token"},
                 redacted_logs=True, staging=True)
    body = captured[0]
    assert body["has_secrets"] and body["has_registry_auth"] and body["redacted_logs"]
    assert all(token not in str(body) for token in ("very-sensitive", "login-user", "login-token", "HF_TOKEN"))
    with pytest.raises(ValueError, match="4 to 4096"):
        runs.submit("train", secrets={"HF_TOKEN": "bad"}, redacted_logs=True)
    runs.preview(commands=["train", "evaluate"], gpu_count=2, debug_seconds=90)
    assert captured[1]["debug_seconds"] == 90


def test_new_log_pages_disconnect_utf8_and_recovery(monkeypatch):
    from urllib.parse import parse_qs, urlsplit
    from dorbit import DorbitError

    uid = uuid4()
    first = "progress ✓".encode()
    old, new = "a" * 64, "b" * 64

    def page(data, offset, end, *, complete=False, attempt=0):
        return dict(data=base64.b64encode(data).decode(), size=len(data), attempt=attempt,
                    cursor=old if attempt == 0 else new, offset=offset, next_offset=offset + len(data),
                    end_offset=end, complete=complete, truncated=False, final_snapshot=complete)

    replies = [
        page(first[:-1], 0, len(first)), DorbitError(503, "later", "later"),
        page(first[-1:], len(first)-1, len(first)),
        DorbitError(409, "log_reset", "Restart"),
        page(b"final", 0, 5, attempt=1, complete=True),
    ]
    queries = []

    def wire(self, method, path, statuses):
        queries.append(parse_qs(urlsplit(path).query))
        result = replies.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(Client, "_request", wire)
    run = Client("https://example.invalid", "fixture").runs.get(uid)
    with pytest.warns(RuntimeWarning, match="new attempt"):
        assert "".join(run.follow_logs(interval=0.001)) == "progress ✓final"
    assert queries[1] == queries[2] and queries[2]["cursor"] == [old]
    assert queries[3]["offset"] == [str(len(first))]
    assert "cursor" not in queries[4]
    replies.append(page(b"last", 999, 1003, complete=True))
    with pytest.warns(RuntimeWarning, match="truncated"):
        assert list(run.follow_logs(offset=10, cursor=old)) == ["last"]
    replies.append(page(b"wrong", 0, 5, attempt=1, complete=True))
    with pytest.raises(ValueError, match="cursor response"):
        run.log_page(cursor=old)
    replies.extend([page(b"failure: ", 0, 12, complete=True), page(b"oom", 9, 12, complete=True)])
    assert run.logs(attempt=0) == "failure: oom"


@pytest.mark.parametrize("options", [
    {"secrets":{"QA_CANARY":"fixture"}},
    {"secrets":{"HF_TOKEN":"bad\x00value"}},
    {"registry_auth":{"username":"demo","password":"ok"}},
    {"image":"fixture:v1","registry_auth":{"password":"missing-user"}},
])
def test_bad_credentials_are_rejected_before_preview_or_upload(monkeypatch, options):
    client=Client("https://example.invalid", "fixture")
    monkeypatch.setattr(client,"_request",lambda *a,**kw:pytest.fail("must validate locally"))
    for op in (client.runs.preview, client.runs.submit):
        with pytest.raises(ValueError):
            op("train",inputs={"data":b"sample"},**options)

@pytest.mark.parametrize("key,bad", [("min_cpu_cores", True), ("min_cpu_cores", 4097),
                                     ("min_ram_gib", -1), ("min_ram_gib", "8")])
def test_invalid_host_minimum_before_io(key, bad):
    runs = Client("https://example.invalid", "fixture").runs
    with pytest.raises(ValueError, match=key):
        runs.preview(command=["python", "train.py"], **{key: bad})


@pytest.mark.parametrize("clouds", [
    (),
    ["vast"],
    ["runpod"],
    ("vast", "runpod"),
    ["vast", "runpod", "lambda"],
])
def test_provider_limits_match_in_preview_and_submission(monkeypatch, clouds):
    from conftest import validate

    uid = uuid4()
    sent = []

    def wire(self, method, path, statuses, *, body=None):
        schema = "ManagedPreviewRequest" if method == "POST" else "ManagedRun"
        validate({"$ref": "#/components/schemas/" + schema}, body)
        sent.append((method, body))
        return {"id": str(uid), "state": "queued"}

    monkeypatch.setattr(Client, "_request", wire)
    runs = Client("https://example.invalid", "fixture").runs
    job = dict(command=["nvidia-smi"], clouds=clouds, expected_seconds=30,
               max_hourly_usd="1.50", max_total_usd="1.00")
    runs.preview(**job)
    runs.submit(**job, run_id=uid)
    assert [method for method, _ in sent] == ["POST", "PUT"]
    for _, body in sent:
        if clouds:
            assert body["clouds"] == list(clouds)
        else:
            assert "clouds" not in body


@pytest.mark.parametrize("clouds", [
    "vast", "", None, [" "], ["vast", 1], {}, ["vast"] * 4,
    ["salad"], ["hyperstack"], ["vast", "salad"], ("hyperstack", "runpod"),
])
def test_malformed_provider_list_is_never_sent(monkeypatch, clouds):
    monkeypatch.setattr(Client, "_request", lambda *a, **k: pytest.fail("sent request"))
    runs = Client("https://example.invalid", "fixture").runs
    for operation in runs.preview, runs.submit:
        with pytest.raises(ValueError, match="clouds"):
            operation("nvidia-smi", clouds=clouds, inputs={"model": b"demo"})
