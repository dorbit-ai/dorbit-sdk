#!/usr/bin/python3
"""Start the tenant sshd and keep its outbound gateway registration connected."""

import base64
import json
import os
import pwd
import signal
import subprocess
import sys
import time
from pathlib import Path

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def write_key(path, encoded):
    key = Ed25519PrivateKey.from_private_bytes(base64.b64decode(encoded, validate=True))
    path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    ))


def prepare_input_volume():
    # A provider can attach an empty, root-owned volume. Only change the root
    # of the dedicated mount. Never follow files placed by a previous job.
    mount = "/dorbitcache"
    if not os.path.ismount(mount) or os.path.realpath(mount) != mount:
        return
    try:
        fd = os.open(mount, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            tenant = pwd.getpwnam("tenant")
            os.fchown(fd, tenant.pw_uid, tenant.pw_gid)
        finally:
            os.close(fd)
    except (OSError, KeyError):
        # A read-only or root-squashed mount must not break ordinary staging.
        pass


def main():
    prepare_input_volume()
    config = json.loads(base64.b64decode(os.environ.pop("DORBIT_COMPUTE_BOOTSTRAP"), validate=True))
    os.umask(0o077)
    root = Path("/run/dorbit-compute")
    root.mkdir(mode=0o700, exist_ok=True)
    write_key(root / "host", config["runtime_host_key"])
    write_key(root / "registration", config["registration_key"])
    authorized = Path("/etc/ssh/dorbit_tenant.pub")
    authorized.write_text(config["tenant_login_key"] + "\n")
    authorized.chmod(0o644)
    known_hosts = root / "known_hosts"
    known_hosts.write_text("dorbit-gateway " + config["gateway_host_key"] + "\n")

    clean_env = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"}
    daemon = subprocess.Popen(
        ["setpriv", "--no-new-privs", "/usr/sbin/sshd", "-D", "-e", "-f", "/etc/ssh/dorbit_sshd_config"],
        env=clean_env,
    )
    command = [
        "ssh", "-F", "/dev/null", "-NT", "-o", "BatchMode=yes", "-o", "IdentitiesOnly=yes",
        "-o", "StrictHostKeyChecking=yes", "-o", "HostKeyAlias=dorbit-gateway",
        "-o", "GlobalKnownHostsFile=/dev/null", "-o", f"UserKnownHostsFile={known_hosts}",
        "-o", "ExitOnForwardFailure=yes", "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=3",
        "-o", "ConnectTimeout=5", "-i", str(root / "registration"),
        "-R", "127.0.0.1:2222:127.0.0.1:2222", "-p", str(config["port"]),
        "-l", config["username"], "--", config["host"],
    ]
    # Container PID 1 must handle SIGTERM explicitly.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    tunnel = None
    try:
        while daemon.poll() is None:
            tunnel = subprocess.Popen(command, env=clean_env)
            while tunnel.poll() is None and daemon.poll() is None:
                time.sleep(0.5)
            if daemon.poll() is None:
                time.sleep(2)
        raise SystemExit(daemon.returncode or 1)
    finally:
        for process in (tunnel, daemon):
            if process and process.poll() is None:
                process.terminate()
                process.wait(timeout=5)


if __name__ == "__main__":
    main()
