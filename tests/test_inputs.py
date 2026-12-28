"""Run input streaming, negotiation, replay and signed request isolation."""

import base64
import hashlib
from contextlib import nullcontext
from uuid import uuid4

import pytest

from dorbit import Client, DorbitError, _inputs
from dorbit._project import snapshot


def checksum(data):
    return base64.b64encode(hashlib.sha256(data).digest()).decode()


def test_project_stream_across_boundaries_and_resume_after_restart(monkeypatch, tmp_path):
    uid = uuid4()
    (tmp_path / "src").mkdir()
    for n in range(130):
        (tmp_path / "src" / f"f{n:03d}").write_bytes(bytes([n]) * 3)
    (tmp_path / "z-empty").touch()
    (tmp_path / ".env").write_bytes(b"excluded")
    monkeypatch.setattr(_inputs, "PART_BYTES", 128)
    uploaded = {}
    events = []
    aborted = [False]
    assembled = b"".join(bytes([n]) * 3 for n in range(130))

    def put(url, digest, data):
        assert checksum(data) == digest
        number = int(url.rpartition("/")[2])
        if number == 3 and not aborted[0]:
            aborted[0] = True
            raise KeyboardInterrupt()
        assert number not in uploaded
        uploaded[number] = bytes(data)

    def wire(self, method, path, statuses, *, body=None, **kwargs):
        events.append(path)
        assert path.startswith(f"/runs/{uid}")
        if path.endswith("/input-limits"):
            return {"max_bytes": 64 << 30, "part_bytes": 128, "max_files": 4096}
        if path.endswith("/prepare"):
            assert len(body["inputs"]) == 131
            assert all(f["path"] != ".env" for f in body["inputs"])
            assert body["part_sha256"] == [
                checksum(assembled[i:i + 128]) for i in range(0, len(assembled), 128)
            ]
            return {"missing_parts": sorted(set(range(1, 5)) - uploaded.keys())}
        if "/input-parts/" in path:
            assert list(body) == ["sha256"]
            return {"url": path}
        if path.endswith("/seal-inputs"):
            assert b"".join(uploaded.values()) == assembled
            return {"sealed": True}
        assert events[-2].endswith("/seal-inputs") and body["project"]
        return {"id": str(uid)}

    monkeypatch.setattr(Client, "_request", wire)
    monkeypatch.setattr(_inputs, "_put", put)
    with pytest.raises(KeyboardInterrupt) as error:
        Client("https://example.invalid", "key").runs.submit("true", project=tmp_path, run_id=uid)
    assert str(uid) in error.value.__notes__[0] and sorted(uploaded) == [1, 2]
    Client("https://example.invalid", "new-key").runs.submit("true", project=tmp_path, run_id=uid)
    assert sorted(uploaded) == [1, 2, 3, 4]


def test_byte_inputs_promote_automatically_and_fail_closed_on_unsupported_server(monkeypatch):
    monkeypatch.setattr(_inputs, "RAW_BYTES", 1)
    calls = []

    def wire(self, method, path, statuses, *, body=None, **kwargs):
        calls.append(path)
        if path.endswith("/preview"):
            assert body["project"] and body["inputs"][0]["size"] == 2
            return {}
        assert path.endswith("/input-limits")
        raise DorbitError(404, "not_found", "Unknown route")

    monkeypatch.setattr(Client, "_request", wire)
    runs = Client("https://example.invalid", "key").runs
    runs.preview("true", inputs={"data": b"xx"})
    with pytest.raises(ValueError, match="128 files"):
        runs.submit("true", inputs={str(i): b"x" for i in range(129)})
    assert len(calls) == 2


def test_legacy_server_receives_no_part_hashes(monkeypatch, tmp_path):
    (tmp_path / "file").write_bytes(b"a" * (8 << 20))

    def wire(self, method, path, statuses, *, body=None, **kwargs):
        if path.endswith("/input-limits"):
            raise DorbitError(404, "not_found", "Unknown route")
        if path.endswith("/prepare"):
            assert list(body) == ["inputs"]
            return {"missing": []}
        return {"id": path.rpartition("/")[2]}

    monkeypatch.setattr(Client, "_request", wire)
    Client("https://example.invalid", "key").runs.submit("true", project=tmp_path)


def test_source_changes_between_manifest_and_upload_are_rejected(tmp_path):
    path = tmp_path / "input"
    path.write_bytes(b"hello")
    _, sources, _ = _inputs.describe(snapshot(tmp_path, {}))
    path.unlink()
    path.write_bytes(b"world")
    with pytest.raises(ValueError, match="changed"):
        list(_inputs.packed(sources, 16))
    path.unlink()
    path.symlink_to(tmp_path / ".env")
    (tmp_path / ".env").write_bytes(b"private")
    with pytest.raises(ValueError, match="symlink"):
        list(_inputs.packed(sources, 16))


def test_pack_has_bounded_storage_and_preserves_legacy_parallel_part_contents():
    data = b"0123456789abcdef"
    outputs = _inputs.packed([data] * 1000, 16, reuse=True)
    assert len({id(part.obj) for part in outputs}) == 1
    assert list(_inputs.packed([data, b"tail"], 7)) == [data[:7], data[7:14], b"eftail"]


def test_signed_put_retries_with_new_grants_and_without_api_credentials(monkeypatch):
    run = Client("https://example.invalid", "dorbit-key").runs.get(uuid4())
    data = b"part"
    digest = checksum(data)
    seen = []

    class Connection:
        def __init__(self, host, timeout):
            assert host == "bucket.s3.us-east-1.amazonaws.com"

        def request(self, method, path, body, headers):
            assert method == "PUT" and bytes(body) == data
            assert headers == {"x-amz-checksum-sha256": digest, "Content-Length": "4"}
            seen.append(path)

        def getresponse(self):
            self.status = 403 if len(seen) == 1 else 200
            return nullcontext(self)

        def getheader(self, name):
            return digest

        def close(self):
            pass

    def wire(self, *args, **kwargs):
        return {"url": f"https://bucket.s3.us-east-1.amazonaws.com/k?signature={len(seen)}"}

    monkeypatch.setattr(Client, "_request", wire)
    monkeypatch.setattr(_inputs.time, "sleep", lambda _: None)
    monkeypatch.setattr(_inputs.http.client, "HTTPSConnection", Connection)
    _inputs._send(run, 1, digest, memoryview(data))
    assert seen == ["/k?signature=0", "/k?signature=1"]
    for url in ("https://example.invalid", "http://s3.amazonaws.com", "https://s3.amazonaws.com.evil"):
        with pytest.raises(ValueError, match="destination"):
            _inputs._put(url, digest, data)


def test_manifest_size_is_bounded():
    with pytest.raises(ValueError, match="768 KiB"):
        _inputs.describe({"x" * 200 + str(i): b"" for i in range(4096)})


def test_auto_id_available_after_abrupt_exit(monkeypatch):
    import re
    import subprocess
    import sys
    from uuid import UUID

    child = """
import os
from dorbit import Client
def crash(self, method, path, statuses, **kwargs):
    if path.endswith('/input-limits'):
        return {'max_bytes': 1 << 30, 'max_files': 4096, 'part_bytes': 16 << 20}
    assert path.endswith('/prepare')
    os._exit(71)
Client._request = crash
Client('https://example.invalid', 'key').runs.submit('true', inputs={str(i): b'x' for i in range(129)})
"""
    outcome = subprocess.run([sys.executable, "-c", child], text=True, capture_output=True)
    assert outcome.returncode == 71, outcome.stderr
    uid = UUID(re.search(r"Run ID ([a-f0-9-]{36})", outcome.stderr).group(1))

    def wire(self, method, path, statuses, **kwargs):
        assert path.startswith(f"/runs/{uid}")
        if path.endswith("/input-limits"):
            return {"max_bytes": 1 << 30, "max_files": 4096, "part_bytes": 16 << 20}
        if path.endswith("/prepare"):
            return {"missing_parts": []}
        if path.endswith("/seal-inputs"):
            return {"sealed": True}
        return {"id": str(uid)}

    monkeypatch.setattr(Client, "_request", wire)
    Client("https://example.invalid", "key").runs.submit(
        "true", run_id=uid, inputs={str(i): b"x" for i in range(129)}
    )


@pytest.mark.parametrize("suffix", ["/prepare", "/input-limits", "/seal-inputs", "/input-parts/1"])
def test_retry_grant_and_lost_seal(suffix, monkeypatch):
    import httpx

    attempts = []
    run = Client("https://example.invalid", "key").runs.get(uuid4())

    def wire(self, method, path, statuses, **kwargs):
        attempts.append(path)
        if len(attempts) == 1:
            raise DorbitError(503, "temporary", "retry")
        if len(attempts) == 2:
            raise httpx.ReadTimeout("response lost")
        return {"ok": True}

    monkeypatch.setattr(Client, "_request", wire)
    monkeypatch.setattr(_inputs.time, "sleep", lambda _: None)
    assert _inputs._control(run, suffix)["ok"]
    assert attempts == [run._path + suffix] * 3


def test_example_can_preview_and_resume_at_requested_id(monkeypatch, tmp_path, capsys):
    import runpy
    from pathlib import Path
    from types import SimpleNamespace

    calls = []
    uid = uuid4()
    fake = SimpleNamespace(
        preview_files=lambda project: {"included": ["train.py"]},
        preview=lambda **job: calls.append(job) or {},
        submit=lambda **job: calls.append(job) or SimpleNamespace(id=job["run_id"]),
    )
    monkeypatch.setattr(Client, "from_env", lambda: SimpleNamespace(runs=fake, url="https://example.invalid"))
    example = Path(__file__).parents[1] / "examples" / "large_inputs.py"
    main = runpy.run_path(str(example))["main"]
    main([str(tmp_path)])
    main([str(tmp_path), "--submit", "--run-id", str(uid)])
    assert calls[1] == dict(calls[0], run_id=uid)
    output = capsys.readouterr().out
    assert str(uid) in output and "https://example.invalid" in output
    assert calls[0]["timeout_seconds"] == 1800


def test_control_retries_proxy_failure_and_respects_capacity(monkeypatch):
    import httpx

    run = Client("https://example.invalid", "key").runs.get(uuid4())
    replies = iter([
        httpx.Response(502, text="temporary proxy failure"),
        httpx.Response(429, json={"error": {"code": "input_capacity", "message": "full"}}),
    ])
    delays = []
    monkeypatch.setattr(run.client, "_send", lambda *args, **kw: next(replies), raising=False)
    monkeypatch.setattr(_inputs.time, "sleep", delays.append)
    with pytest.raises(DorbitError, match="input_capacity"):
        _inputs._control(run, "/prepare")
    assert delays == [1]


@pytest.mark.parametrize("failure", [False, True])
def test_legacy_upload_spans_several_worker_batches(monkeypatch, failure):
    parts = {}
    seals = []
    source = bytes(range(256)) * (24 << 10)  # 12 legacy parts
    runs = Client("https://example.invalid", "key").runs

    def wire(self, method, path, statuses, *, body=None, **kwargs):
        if "/parts/" in path:
            n = int(path.rpartition("/")[2])
            if failure and n == 5:
                raise DorbitError(409, "run_conflict", "part already sealed")
            parts[n] = base64.b64decode(body["data"])
            return {"sha256": hashlib.sha256(parts[n]).hexdigest()}
        seals.append(path)
        return {"id": path.rpartition("/")[2]}

    monkeypatch.setattr(Client, "_request", wire)
    if failure:
        with pytest.raises(DorbitError, match="run_conflict"):
            runs.submit("true", inputs={"model": source})
        assert not seals and 5 not in parts
    else:
        runs.submit("true", inputs={"model": source})
        assert len(seals) == 1
        assert b"".join(parts[i] for i in range(12)) == source


def test_retained_project_seals_a_new_run_without_uploading(monkeypatch, tmp_path):
    data = b"1" * (8 << 20)
    (tmp_path / "input.bin").write_bytes(data)
    ids = [uuid4(), uuid4()]
    events = []
    manifests = []

    def request(self, method, path, statuses, *, body=None, **kwargs):
        uid = path.split("/")[2]
        action = path.split("/")[3:]
        events.append((uid, method, action))
        if action == ["input-limits"]:
            return {"max_bytes": 64 << 30, "part_bytes": _inputs.PART_BYTES, "max_files": 4096}
        if action == ["prepare"]:
            manifests.append(body)
            return {"missing_parts": [1] if uid == str(ids[0]) else []}
        if action == ["input-parts", "1"]:
            assert uid == str(ids[0])
            return {"url": "first"}
        if action == ["seal-inputs"]:
            return {"sealed": True}
        assert not action and method == "PUT" and body["project"]
        return {"id": uid}

    puts = []
    monkeypatch.setattr(Client, "_request", request)
    monkeypatch.setattr(_inputs, "_put", lambda url, digest, block: puts.append((url, len(block))))
    client = Client("https://example.invalid", "key")
    for uid in ids:
        client.runs.submit("true", project=tmp_path, run_id=uid, staging=uid == ids[0])
        assert events[-2:] == [(str(uid), "POST", ["seal-inputs"]), (str(uid), "PUT", [])]
    assert len(manifests) == 2 and manifests[0] == manifests[1]
    assert puts == [("first", len(data))]
