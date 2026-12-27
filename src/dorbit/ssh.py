import base64
import io
import os
import select
import shlex
import sys
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from threading import Event, Timer

import paramiko
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
    SSHCertificate,
    SSHCertificateType,
    load_ssh_public_identity,
)


class Node:
    """An authenticated SSH session. Operations share the verified transport."""

    def __init__(self, ssh):
        self._ssh = ssh

    def run(
        self,
        argv: Sequence[str],
        *,
        input: bytes = b"",
        check: bool = True,
        timeout: float | None = None,
    ) -> CompletedProcess[str]:
        if isinstance(argv, (str, bytes)) or not argv:
            raise ValueError("Pass a nonempty sequence of command arguments")
        expired = Event()
        transport = self._ssh.get_transport()
        with transport.open_session(timeout=timeout) as channel:

            def abort():
                expired.set()
                channel.close()

            timer = Timer(timeout, abort) if timeout is not None else None
            if timer:
                timer.start()
            try:
                channel.exec_command(shlex.join(argv))
                with ThreadPoolExecutor(max_workers=2) as pool:
                    # Both streams share a channel window. Drain them while sending stdin.
                    out = pool.submit(channel.makefile("rb").read)
                    err = pool.submit(channel.makefile_stderr("rb").read)
                    try:
                        if input:
                            channel.sendall(input)
                        channel.shutdown_write()
                        stdout = out.result().decode("utf-8", "replace")
                        stderr = err.result().decode("utf-8", "replace")
                        result = CompletedProcess(
                            list(argv), channel.recv_exit_status(), stdout, stderr
                        )
                    finally:
                        channel.close()
            finally:
                if timer:
                    timer.cancel()
                if expired.is_set():
                    raise TimeoutExpired(list(argv), timeout)
        if check:
            result.check_returncode()
        return result

    def shell(self) -> int:
        """Attach a local POSIX terminal until the remote shell exits. Return its exit code."""
        if os.name != "posix" or not sys.stdin.isatty() or not sys.stdout.isatty():
            raise RuntimeError(
                "shell() requires a POSIX terminal on stdin and stdout. Use run() for pipes."
            )
        import termios
        import tty

        stdin, stdout = sys.stdin.fileno(), sys.stdout.fileno()
        sys.stdout.flush()

        def dimensions():
            width, height = os.get_terminal_size(stdout)
            return width or 80, height or 24

        width, height = dimensions()
        term = os.environ.get("TERM") or "xterm-256color"
        with self._ssh.get_transport().open_session() as channel:
            channel.set_combine_stderr(True)
            channel.get_pty(term=term, width=width, height=height)
            channel.invoke_shell()
            saved = termios.tcgetattr(stdin)
            try:
                tty.setraw(stdin, when=termios.TCSANOW)
                readers = [stdin, channel]
                while True:
                    ready, _, _ = select.select(readers, [], [], 0.2)
                    if channel in ready:
                        data = channel.recv(32768)
                        if not data:
                            return channel.recv_exit_status()
                        pending = memoryview(data)
                        while pending:
                            pending = pending[os.write(stdout, pending) :]
                    if stdin in ready:
                        data = os.read(stdin, 8192)
                        if data:
                            channel.sendall(data)
                        else:
                            channel.shutdown_write()
                            readers.remove(stdin)
                    size = dimensions()
                    if size != (width, height) and not channel.closed:
                        width, height = size
                        channel.resize_pty(width=width, height=height)
            finally:
                # Restore immediately even if a terminal is not draining its output.
                termios.tcsetattr(stdin, termios.TCSANOW, saved)
                termios.tcflush(stdin, termios.TCIFLUSH)

    def upload(self, local_path: str | Path, remote_path: str) -> None:
        with self._ssh.open_sftp() as sftp:
            sftp.put(str(local_path), remote_path)

    def download(self, remote_path: str, local_path: str | Path) -> None:
        with self._ssh.open_sftp() as sftp:
            sftp.get(remote_path, str(local_path))


@contextmanager
def open_node(issue, timeout):
    key = Ed25519PrivateKey.generate()
    public = key.public_key().public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH)
    access = issue(public.decode("ascii"))
    cert = load_ssh_public_identity(access["user_certificate"].encode())
    if (
        not isinstance(cert, SSHCertificate)
        or cert.type != SSHCertificateType.USER
        or cert.public_key().public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH)
        != public
    ):
        raise ValueError("Dorbit returned an invalid or expired SSH user certificate")
    expires_at = datetime.fromisoformat(access["expires_at"])
    now = datetime.now(UTC)
    # A freshly issued certificate can start slightly ahead of the client's clock.
    delay = cert.valid_after - now.timestamp()
    if 0 < delay <= min(5, timeout, (expires_at - now).total_seconds()):
        time.sleep(delay)
        now = datetime.now(UTC)
    if not cert.valid_after <= now.timestamp() < cert.valid_before or expires_at <= now:
        raise ValueError("Dorbit returned an invalid or expired SSH user certificate")
    private_bytes = key.private_bytes(
        Encoding.PEM, PrivateFormat.OpenSSH, NoEncryption()
    )
    identity = paramiko.Ed25519Key.from_private_key(
        io.StringIO(private_bytes.decode("ascii"))
    )
    identity.load_certificate(
        paramiko.Message(
            base64.b64decode(cert.public_bytes().split()[1], validate=True)
        )
    )
    host, port = access["host"], access["port"]
    algorithm, encoded, *_ = access["host_public_key"].split()
    host_key = paramiko.PKey.from_type_string(
        algorithm, base64.b64decode(encoded, validate=True)
    )
    with paramiko.SSHClient() as ssh:
        ssh.get_host_keys().add(
            host if port == 22 else f"[{host}]:{port}", algorithm, host_key
        )
        ssh.connect(
            host,
            port=port,
            username=access["username"],
            pkey=identity,
            allow_agent=False,
            look_for_keys=False,
            timeout=timeout,
            banner_timeout=timeout,
            auth_timeout=timeout,
            channel_timeout=timeout,
        )
        yield Node(ssh)
