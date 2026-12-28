"""Direct Run downloads use the API for grants and isolated HTTPS for bytes."""

import base64
import hashlib
import http.client
import io
import ipaddress
import logging
import os
import re
import ssl
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from dorbit import Client, DorbitError, _objects


def metadata(data):
    return {"size": len(data), "sha256": hashlib.sha256(data).hexdigest()}


class Response(io.BytesIO):
    will_close = False

    def __init__(self, data, status, span):
        super().__init__(data)
        self.status = status
        self.span = span

    def getheader(self, name, default=None):
        return self.span if name.lower() == "content-range" else default

    def read(self, size=-1):
        assert 0 < size <= 1024**2, "Storage reads must stay bounded"
        return super().read(size)


class Download:
    """Serve a receipt and issue distinct, versioned grants without any network."""

    def __init__(self):
        self.uid = uuid4()
        self.client = Client("https://api.invalid", "api-key-for-test")
        self.client._send = self.api
        self.run = self.client.runs.get(self.uid)
        self.files = {"results/model+1.bin": b"0123456789abc"}
        self.name = next(iter(self.files))
        self.state = "completed"
        self.snapshot = b"checkpoint"
        self.inline = False
        self.version = "stable"
        self.api_calls = []
        self.grants = {}
        self.requests = []
        self.connections = []
        self.respond = lambda name, start, end: 206
        self.ticket = lambda ticket: ticket
        self.data = lambda body: body

    def api(self, method, url, *, headers, **kwargs):
        assert method == "GET" and headers["Authorization"] == "Bearer api-key-for-test"
        assert url.startswith(f"{self.client.url}/runs/{self.uid}")
        assert "X-Amz" not in url
        parsed = urlsplit(url)
        suffix = parsed.path.partition(str(self.uid))[2]
        self.api_calls.append((suffix, parsed.query))
        if suffix == "":
            manifest = {k: dict(metadata(v), storage="s3") for k, v in self.files.items()}
            item = {"outputs": manifest}
            return httpx.Response(200, json={"id": str(self.uid), "items": [{}, item], "state": self.state})
        query = parse_qs(parsed.query)
        assert query["direct"] == ["true"]
        if suffix == "/checkpoints/1":
            name = "snapshot"
            data = self.snapshot
            if self.inline:
                return httpx.Response(200, json=dict(metadata(data), data=base64.b64encode(data).decode()))
        else:
            assert suffix == "/outputs/1"
            name = query["file"][0]
            data = self.files[name]
        path = f"/object/{len(self.grants)}?X-Amz-Signature=storage-secret"
        self.grants[path] = name, data
        grant = dict(metadata(data), expires_in=300, version=self.version,
                     url="https://files.s3.us-east-1.amazonaws.com" + path)
        return httpx.Response(200, json=self.ticket(grant))

    def connect(self, hostname, timeout):
        assert hostname in {"files.s3.us-east-1.amazonaws.com", "other.s3.amazonaws.com"}
        assert timeout > 0
        assert all(c.closed for c in self.connections)

        def request(method, path, *, headers):
            assert not connection.closed and connection.debuglevel == 0
            if connection.paths:
                assert connection.response.closed
            connection.paths.append(path)
            assert method == "GET" and path in self.grants
            assert "api-key-for-test" not in str((headers, path))
            assert not ({"cookie", "authorization", "proxy-authorization"} & {h.lower() for h in headers})
            name, data = self.grants[path]
            start, end = map(int, re.fullmatch(r"bytes=(\d+)-(\d+)", headers["Range"]).groups())
            assert 0 <= start <= end < len(data)
            self.requests.append((name, start, end))
            status = self.respond(name, start, end)
            span = f"bytes {start}-{end}/{len(data)}"
            payload = self.data(data[start:end + 1])
            connection.response = Response(payload, status, span)

        connection = SimpleNamespace(
            hostname=hostname, paths=[], closed=False, debuglevel=1,
            request=request, getresponse=lambda: connection.response,
            set_debuglevel=lambda level: setattr(connection, "debuglevel", level),
            close=lambda: setattr(connection, "closed", True),
        )
        self.connections.append(connection)
        return connection


@pytest.fixture
def wire(monkeypatch):
    fixture = Download()
    monkeypatch.setattr(http.client, "HTTPSConnection", fixture.connect)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda *a: pytest.fail("Unexpected network"))
    monkeypatch.setattr(_objects.time, "sleep", lambda _: None)
    monkeypatch.setattr(_objects, "_RANGE", 4)
    return fixture


def test_download_published_task_before_other_tasks_finish(wire, tmp_path, caplog):
    wire.state = "running"
    wire.files.update({"tasks/0/checkpoints/final.pt": b"weights", "empty": b""})
    target = tmp_path / "outputs"
    with caplog.at_level(logging.DEBUG), pytest.warns(RuntimeWarning, match="currently available"):
        assert wire.run.download_outputs(target, index=1) == target
    assert {name: (target / name).read_bytes() for name in wire.files} == wire.files
    assert [start for name, start, _ in wire.requests if name == wire.name] == [0, 4, 8, 12]
    assert len(wire.grants) == 2
    assert [len(c.paths) for c in wire.connections] == [4, 2]
    assert all(c.closed for c in wire.connections)
    assert not any(name == "empty" for name, *_ in wire.requests)
    assert "storage-secret" not in caplog.text and "api-key-for-test" not in caplog.text
    with pytest.raises(FileExistsError):
        wire.run.download_outputs(target, index=1)


def test_refresh_changes_url_and_switches_connection_only_for_new_host(wire, tmp_path):
    def refresh(grant):
        if len(wire.grants) > 2:
            grant["url"] = grant["url"].replace("files.s3.us-east-1.", "other.s3.")
        grant["expires_in"] = 5
        return grant

    wire.ticket = refresh
    result = wire.run.download(wire.name, tmp_path / "model", index=1)
    assert result.read_bytes() == wire.files[wire.name]
    first, second = wire.connections
    assert first.closed and second.closed
    assert first.hostname == "files.s3.us-east-1.amazonaws.com"
    assert second.hostname == "other.s3.amazonaws.com"
    assert first.paths == list(wire.grants)[:2] and second.paths == list(wire.grants)[2:]


def test_refresh_rejects_untrusted_url_before_reusing_connected_host(wire, tmp_path):
    def refresh(grant):
        if len(wire.grants) > 1:
            return dict(grant, url="https://not-storage.invalid/key?secret")
        return dict(grant, expires_in=5)

    wire.ticket = refresh
    with pytest.raises(ValueError, match="storage location"):
        wire.run.download(wire.name, tmp_path / "model", index=1)
    assert wire.requests == [(wire.name, 0, 3)]
    assert len(wire.connections) == 1 and wire.connections[0].closed


def test_peer_requests_close_after_each_range(wire, tmp_path, monkeypatch):
    monkeypatch.setattr(Response, "will_close", True)
    result = wire.run.download(wire.name, tmp_path / "model", index=1)
    assert result.read_bytes() == wire.files[wire.name]
    assert [len(c.paths) for c in wire.connections] == [1, 1, 1, 1]
    assert len(wire.grants) == 1 and all(c.closed for c in wire.connections)


def test_tls_reuses_socket_until_peer_requests_close(tmp_path, monkeypatch, capsys):
    # Exercise the actual HTTPSConnection and HTTPResponse framing on loopback.
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "localhost")])
    now = datetime.now(UTC)
    san = x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))])
    cert = (
        x509.CertificateBuilder().subject_name(name).issuer_name(name)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(hours=1))
        .add_extension(san, critical=False).sign(key, hashes.SHA256())
    )
    pem = serialization.Encoding.PEM
    bundle = tmp_path / "loopback.pem"
    bundle.write_bytes(cert.public_bytes(pem) + key.private_bytes(
        pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ))
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(bundle)
    trust = ssl.create_default_context(cadata=cert.public_bytes(pem).decode())
    data = b"abcdefghijkl"
    connections = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def do_GET(self):
            connections.append(self.connection)
            start, end = map(int, self.headers["Range"].removeprefix("bytes=").split("-"))
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.send_header("Content-Length", str(end - start + 1))
            if start == 4:
                self.send_header("Connection", "close")
            self.end_headers()
            self.wfile.write(data[start:end + 1])

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        https = http.client.HTTPSConnection
        init = https.__init__

        def loopback(self, hostname, timeout):
            assert hostname == "files.s3.amazonaws.com"
            init(self, "127.0.0.1", server.server_port, timeout=3, context=trust)

        monkeypatch.setattr(https, "debuglevel", 1)
        monkeypatch.setattr(https, "__init__", loopback)
        monkeypatch.setattr(_objects, "_RANGE", 4)
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            url = "https://files.s3.amazonaws.com/test?signature=private"
            ticket = dict(metadata(data), expires_in=300, version="stable", url=url)
            result = _objects.fetch(lambda: ticket, metadata(data), tmp_path / "file", "test")
        finally:
            server.shutdown()
            thread.join()
    assert result.read_bytes() == data
    first, second, third = connections
    assert first is second and second is not third
    assert "signature=private" not in str(capsys.readouterr())


def test_short_body_with_clean_eof_reconnects_from_first_missing_byte(wire, tmp_path):
    wire.data = lambda block: block[:2] if len(wire.requests) == 1 else block
    result = wire.run.download(wire.name, tmp_path / "model", index=1)
    assert result.read_bytes() == wire.files[wire.name]
    assert [start for _, start, _ in wire.requests] == [0, 2, 6, 10]
    assert [len(c.paths) for c in wire.connections] == [1, 3]


@pytest.mark.parametrize("error", [BrokenPipeError, http.client.RemoteDisconnected])
def test_stale_connection_is_discarded_and_range_retried(wire, tmp_path, error):
    def drop_once(name, start, end):
        if len(wire.requests) == 2:
            raise error("closed after idle")
        return 206

    wire.respond = drop_once
    result = wire.run.download(wire.name, tmp_path / "model", index=1)
    assert result.read_bytes() == wire.files[wire.name]
    assert [start for _, start, _ in wire.requests] == [0, 4, 4, 8, 12]
    assert [len(c.paths) for c in wire.connections] == [2, 3]
    assert all(c.closed for c in wire.connections)


def test_single_output_refreshes_403_from_same_offset(wire, tmp_path):
    statuses = iter([206, 403, 206, 206, 206])
    wire.respond = lambda *args: next(statuses)
    target = tmp_path / "weights"
    assert wire.run.download(wire.name, target, index=1) == target
    assert target.read_bytes() == wire.files[wire.name]
    assert [start for _, start, _ in wire.requests] == [0, 4, 4, 8, 12]
    assert len(wire.grants) == 2
    assert [len(c.paths) for c in wire.connections] == [2, 3]
    assert all("file=results%2Fmodel%2B1.bin" in q for path, q in wire.api_calls if path)


def test_snapshot_download_is_independent_of_final_outputs(wire, tmp_path):
    target = tmp_path / "snapshot"
    assert wire.run.download_snapshot(target, index=1) == target
    assert target.read_bytes() == wire.snapshot
    assert wire.api_calls == [("/checkpoints/1", "direct=true")]
    assert [start for _, start, _ in wire.requests] == [0, 4, 8]
    wire.inline = True
    wire.snapshot = b"old-server"
    wire.run.download_snapshot(target, index=1)
    assert target.read_bytes() == b"old-server"
    assert len(wire.requests) == 3
    with pytest.raises(ValueError):
        wire.run.download_snapshot(target, index=True)


@pytest.mark.parametrize("change", ["sha256", "size", "version"])
def test_snapshot_refresh_cannot_splice_versions(wire, tmp_path, change):
    def mutate(ticket):
        if len(wire.grants) > 1:
            ticket[change] = {"sha256": "a" * 64, "size": 1, "version": "replacement"}[change]
        return ticket

    target = tmp_path / "good"
    target.write_bytes(b"prior")
    wire.ticket = mutate
    wire.respond = lambda name, start, end: 403 if start else 206
    with pytest.raises(ValueError, match="replaced|version"):
        wire.run.download_snapshot(target, index=1)
    assert target.read_bytes() == b"prior"
    assert len(wire.requests) == 2


def test_directory_retry_keeps_completed_siblings_and_partial_range(wire, tmp_path):
    wire.files["second"] = b"second model"
    wire.respond = lambda name, start, end: 503 if name == "second" and start >= 4 else 206
    target = tmp_path / "out"
    with pytest.raises(OSError, match="interrupted"):
        wire.run.download_outputs(target, index=1)
    assert not target.exists()
    assert all("storage-secret" not in path.name for path in tmp_path.iterdir())
    wire.requests.clear()
    wire.respond = lambda *args: 206
    wire.run.download_outputs(target, index=1)
    assert wire.requests == [("second", 4, 7), ("second", 8, 11)]
    assert {path.name for path in tmp_path.iterdir()} == {"out"}
    for name, data in wire.files.items():
        assert (target / name).read_bytes() == data


def test_corrupt_output_is_not_published_and_can_be_retried(wire, tmp_path):
    target = tmp_path / "model"
    target.write_bytes(b"prior")
    wire.data = lambda block: b"x" * len(block)
    with pytest.raises(ValueError, match="checksum"):
        wire.run.download(wire.name, target, index=1)
    assert target.read_bytes() == b"prior"
    wire.data = lambda block: block
    wire.requests.clear()
    wire.run.download(wire.name, target, index=1)
    assert wire.requests[0][1] == 0
    assert target.read_bytes() == wire.files[wire.name]


@pytest.mark.parametrize("fault", ["range", "overflow", "redirect", "truncated"])
def test_invalid_storage_response_cannot_publish_files(wire, tmp_path, monkeypatch, fault):
    if fault == "range":
        monkeypatch.setattr(Response, "getheader", lambda *args: "bytes 0-4/13")
    elif fault == "overflow":
        wire.data = lambda block: block + b"!"
    elif fault == "redirect":
        wire.respond = lambda *args: 302
    else:
        wire.data = lambda block: b""
    target = tmp_path / "out"
    with pytest.raises((ValueError, OSError)) as error:
        wire.run.download_outputs(target, index=1)
    assert "storage-secret" not in str(error.value)
    assert not target.exists()
    if fault == "redirect":
        assert len(wire.requests) == 1
    if fault == "truncated":
        assert [len(c.paths) for c in wire.connections] == [1, 1, 1]


@pytest.mark.parametrize("name", ["../escape", "/tmp/bad", "a\\evil", "aux.txt", "a//b", "./file"])
def test_direct_directory_validates_every_path_before_grant(wire, tmp_path, name):
    wire.files[name] = b"evil"
    with pytest.raises(ValueError):
        wire.run.download_outputs(tmp_path / "out", index=1)
    assert not wire.grants and not list(tmp_path.iterdir())


@pytest.mark.parametrize("url", [
    "http://files.s3.amazonaws.com/key?query",
    "https://files.s3.amazonaws.com.invalid/key?query",
    "https://user@files.s3.amazonaws.com/key?query",
    "https://files.s3.amazonaws.com:8080/key?query",
    "https://files.s3.amazonaws.com/key?query#fragment",
    "https://127.0.0.1/private?query",
])
def test_reject_unsigned_or_untrusted_storage_origin(wire, tmp_path, url):
    wire.ticket = lambda ticket: dict(ticket, url=url)
    with pytest.raises(ValueError, match="storage location"):
        wire.run.download(wire.name, tmp_path / "file", index=1)
    assert not wire.requests and not (tmp_path / "file").exists()


@pytest.mark.parametrize("link", ["symlink", "hardlink"])
def test_untrusted_resume_file_cannot_overwrite_another_file(wire, tmp_path, link):
    target = tmp_path / "out"
    wire.respond = lambda name, start, end: 503 if start > 0 else 206
    with pytest.raises(OSError):
        wire.run.download(wire.name, target, index=1)
    partial, = tmp_path.iterdir()
    assert partial.read_bytes() == wire.files[wire.name][:4]
    partial.unlink()
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    if link == "symlink":
        partial.symlink_to(victim)
    else:
        os.link(victim, partial)
    with pytest.raises(ValueError, match="Unsafe"):
        wire.run.download(wire.name, target, index=1)
    assert victim.read_bytes() == b"keep" and not target.exists()


def test_large_manifest_requires_streaming_and_expired_grant_propagates(wire, tmp_path):
    wire.files[wire.name] = bytes((16 << 20) + 1)
    with pytest.raises(ValueError, match="download_outputs"):
        wire.run.outputs(index=1)
    assert wire.api_calls == [("", "")]

    def expired(ticket):
        raise DorbitError(410, "outputs_expired", "Output expired.")

    wire.ticket = expired
    with pytest.raises(DorbitError, match="outputs_expired"):
        wire.run.download_outputs(tmp_path / "out", index=1)
    assert not (tmp_path / "out").exists()


def test_directory_download_streams_past_legacy_in_memory_limit(wire, tmp_path, monkeypatch):
    monkeypatch.setattr(_objects, "_RANGE", 8 << 20)
    wire.files = {"models/a.bin": b"a" * (16 << 20) + b"tail", "models/b.bin": b"b"}
    directory = wire.run.download_outputs(tmp_path / "large", index=1)
    assert wire.requests == [
        ("models/a.bin", 0, (8 << 20) - 1),
        ("models/a.bin", 8 << 20, (16 << 20) - 1),
        ("models/a.bin", 16 << 20, (16 << 20) + 3),
        ("models/b.bin", 0, 0),
    ]
    for name, expected in wire.files.items():
        with (directory / name).open("rb") as saved:
            assert hashlib.file_digest(saved, "sha256").digest() == hashlib.sha256(expected).digest()


def test_dropped_body_refreshes_grant_from_last_written_byte(wire, tmp_path, monkeypatch):
    read = Response.read
    steps = iter(("short", "disconnect"))

    def partial(self, size):
        action = next(steps, None)
        if action == "disconnect":
            raise ConnectionResetError("interrupted body")
        return read(self, 2 if action == "short" else size)

    monkeypatch.setattr(Response, "read", partial)
    target = wire.run.download(wire.name, tmp_path / "model", index=1)
    assert target.read_bytes() == wire.files[wire.name]
    assert [(start, end) for _, start, end in wire.requests] == [(0, 3), (2, 5), (6, 9), (10, 12)]
    assert len(wire.grants) == 2
    assert [len(c.paths) for c in wire.connections] == [1, 3]


def test_corrupt_existing_partial_cannot_publish_mixed_output(wire, tmp_path):
    target = tmp_path / "out"
    wire.respond = lambda name, start, end: 503 if start else 206
    with pytest.raises(OSError):
        wire.run.download(wire.name, target, index=1)
    part, = tmp_path.iterdir()
    part.write_bytes(b"bad!")
    wire.respond = lambda *args: 206
    with pytest.raises(ValueError, match="checksum"):
        wire.run.download(wire.name, target, index=1)
    assert not target.exists()
    assert wire.run.download(wire.name, target, index=1).read_bytes() == wire.files[wire.name]


def test_empty_or_malformed_output_manifest_never_publishes(wire, tmp_path):
    wire.files.clear()
    with pytest.raises(ValueError, match="No saved outputs"):
        wire.run.download_outputs(tmp_path / "empty", index=1)
    for size in (-1, False, (64 << 30) + 1):
        with pytest.raises(ValueError, match="Invalid output manifest"):
            _objects.fetch(lambda: pytest.fail("Unexpected grant"),
                           {"size": size, "sha256": "a" * 64}, tmp_path / "bad", "id")
    assert not list(tmp_path.iterdir())
