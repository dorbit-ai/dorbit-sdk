"""Loopback fixtures for the wire contract and certificate-only SSH server."""

import asyncio
import json
import secrets
import shlex
import socket
import sys
import threading
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import UUID

import asyncssh
import pytest
import yaml
from jsonschema import Draft202012Validator

from dorbit import Client

CONTRACT = yaml.safe_load(
    (Path(__file__).parents[1] / "openapi/gpu-lease.openapi.yaml").read_text()
)


def validate(schema, data):
    Draft202012Validator({"components": CONTRACT["components"], **schema}).validate(
        data
    )


class API:
    def __init__(self):
        self.key = secrets.token_hex(24)
        self.other_key = secrets.token_hex(24)
        self.leases = {}
        self.requests = []
        self.expired_ids = set()
        self.drop_first_put = False
        self.put_error = None
        self.on_get = lambda lease: None
        self.issue = None

    def handle(self, handler):
        parts = handler.path.split("/")
        method = handler.command
        assert parts[1:4] == ["compute", "v1", "leases"]
        lease_id = str(UUID(parts[4]))
        suffix = parts[5] if len(parts) == 6 else ""
        operation = CONTRACT["paths"][
            "/leases/{lease_id}" + ("/" + suffix if suffix else "")
        ][method.lower()]
        owner = handler.headers.get("Authorization", "").removeprefix("Bearer ")
        data = json.loads(
            handler.rfile.read(int(handler.headers.get("Content-Length", 0))) or b"null"
        )
        self.requests.append((method, lease_id, suffix, data))
        entry = self.leases.get((owner, lease_id))
        if owner not in {self.key, self.other_key}:
            return 401, {"error": {"code": "invalid_api_key", "message": "Invalid key"}}
        if (owner, lease_id) in self.expired_ids:
            return 410, {"error": {"code": "lease_gone", "message": "Lease retired"}}
        if "requestBody" in operation:
            validate(
                operation["requestBody"]["content"]["application/json"]["schema"], data
            )
        if method == "PUT":
            if self.put_error and not self.drop_first_put:
                return self.put_error
            normalized = json.loads(json.dumps(data))
            normalized.setdefault("min_disk_gib", 0)
            if "models" in normalized["gpu"]:
                normalized["gpu"]["models"].sort()
            if entry and {k: v for k, v in entry[0].items() if k != "registry_auth"} != {
                k: v for k, v in normalized.items() if k != "registry_auth"
            }:
                return 409, {
                    "error": {
                        "code": "lease_spec_conflict",
                        "message": "Immutable spec",
                    }
                }
            if not entry:
                lease = {
                    "id": lease_id,
                    "state": "queued",
                    "cleanup": "not_required",
                    "expires_at": (
                        datetime.now(UTC) + timedelta(seconds=data["ttl_seconds"])
                    ).isoformat(),
                }
                self.leases[owner, lease_id] = normalized, lease
                if self.drop_first_put:
                    self.drop_first_put = False
                    handler.connection.shutdown(socket.SHUT_RDWR)
                    return None
                return 201, lease
            return 200, entry[1]
        if not entry:
            return 404, {"error": {"code": "not_found", "message": "Unknown lease"}}
        lease = entry[1]
        if method == "GET":
            return self.on_get(lease) or (200, lease)
        if suffix == "release":
            if lease["state"] in {"released", "failed"}:
                return 200, lease
            lease.update(state="releasing", cleanup="pending", reason="client_release")
            return 202, lease
        if lease["state"] != "ready":
            return 409, {
                "error": {"code": "lease_not_ready", "message": "Access unavailable"}
            }
        return 200, self.issue(data["public_key"])


@pytest.fixture
def api():
    fixture = API()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            result = fixture.handle(self)
            if result is None:
                return
            status, body = result
            schema = (
                "Error"
                if status >= 400
                else "Access"
                if self.path.endswith("/access")
                else "Lease"
            )
            validate({"$ref": "#/components/schemas/" + schema}, body)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            if schema == "Access":
                self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

        do_PUT = do_POST = do_GET

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    fixture.url = f"http://127.0.0.1:{server.server_port}"
    fixture.client = Client(fixture.url, fixture.key)
    try:
        yield fixture
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


@pytest.fixture
def ssh_node(tmp_path):
    ca = asyncssh.generate_private_key("ssh-ed25519")
    host = asyncssh.generate_private_key("ssh-ed25519")
    public_ca = ca.convert_to_public()

    class Server(asyncssh.SSHServer):
        def begin_auth(self, username):
            return True

        def public_key_auth_supported(self):
            return True

        def validate_ca_key(self, username, key):
            return username == "worker" and key == public_ca

    async def process(session):
        if session.command is None:
            # A deterministic interactive peer. Never execute test keystrokes locally.
            width, height, *_ = session.term_size
            session.stdout.write(f"connected {session.term_type} {width}x{height}\n")
            command = await session.stdin.readline()
            if command.strip() == "exit":
                session.stdout.write("goodbye\n")
                session.exit(7)
            else:
                session.exit(1)
            return
        argv = shlex.split(session.command)
        if argv[:1] == ["printf"]:
            command = ["/usr/bin/printf", *argv[1:]]
        elif argv == ["cat"]:
            command = ["/bin/cat"]
        elif argv == ["large-output"]:
            command = [
                sys.executable,
                "-c",
                "import sys; sys.stderr.write('e'*3000000); sys.stdout.write('o'*3000000)",
            ]
        elif argv == ["sleep"]:
            command = ["/bin/sleep", "0.3"]
        else:
            session.stderr.write(session.command)
            session.exit(23)
            return
        child = await asyncio.create_subprocess_exec(
            *command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await child.communicate((await session.stdin.read()).encode())
        session.stdout.write(stdout.decode())
        session.stderr.write(stderr.decode())
        session.exit(child.returncode)

    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()

    async def start():
        return await asyncssh.create_server(
            Server,
            "127.0.0.1",
            0,
            server_host_keys=[host],
            process_factory=process,
            sftp_factory=lambda chan: asyncssh.SFTPServer(chan, chroot=bytes(tmp_path)),
        )

    server = asyncio.run_coroutine_threadsafe(start(), loop).result(timeout=10)

    def issue(public, *, valid_after="-5s"):
        cert = ca.generate_user_certificate(
            asyncssh.import_public_key(public),
            "test",
            principals=["worker"],
            valid_after=valid_after,
            valid_before="+2m",
        )
        return {
            "host": "127.0.0.1",
            "port": server.get_port(),
            "username": "worker",
            "host_public_key": host.export_public_key().decode().strip(),
            "user_certificate": cert.export_certificate().decode().strip(),
            "expires_at": (datetime.now(UTC) + timedelta(minutes=2)).isoformat(),
        }

    try:
        yield issue
    finally:

        async def close():
            server.close()
            await server.wait_closed()
            pending = asyncio.all_tasks() - {asyncio.current_task()}
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)

        asyncio.run_coroutine_threadsafe(close(), loop).result(timeout=10)
        loop.call_soon_threadsafe(loop.stop)
        thread.join()
        loop.close()
