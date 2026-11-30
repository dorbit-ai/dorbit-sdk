from subprocess import CalledProcessError, TimeoutExpired
from uuid import uuid4

import asyncssh
import paramiko
import pytest

from dorbit import Client


def ready(api):
    lease = api.client.acquire(uuid4(), max_hourly_usd="0.50", ttl_seconds=300)
    api.on_get = lambda lease: lease.update(state="ready")
    return api.client.get(lease.id)


def test_certified_exec_sftp_and_reconnect(api, ssh_node, tmp_path):
    lease = ready(api)
    api.issue = ssh_node
    with lease.connect() as node:
        assert (
            node.run(["printf", "%s", "certified worker"]).stdout == "certified worker"
        )
        assert node.run(["cat"], input=b"hello\n").stdout == "hello\n"
        result = node.run(["bad", "one argument"], check=False)
        assert (result.returncode, result.stderr) == (23, "bad 'one argument'")
        with pytest.raises(CalledProcessError):
            node.run(["bad"])
        path = tmp_path / "input.bin"
        path.write_bytes(bytes(range(256)) * 10)
        node.upload(path, "/remote file")
        node.download("/remote file", tmp_path / "copy")
        assert (tmp_path / "copy").read_bytes() == path.read_bytes()
    with Client(api.url, api.key).connect(lease.id) as node:
        assert node.run(["printf", "reconnected"]).returncode == 0
    requests = [body for _, _, suffix, body in api.requests if suffix == "access"]
    assert len(requests) == 2
    assert all(
        set(body) == {"public_key"} and body["public_key"].startswith("ssh-ed25519 ")
        for body in requests
    )
    assert requests[0] != requests[1]


def test_waits_for_recently_issued_certificate(api, ssh_node):
    lease = ready(api)
    api.issue = lambda pub: ssh_node(pub, valid_after="+2s")
    with lease.connect() as node:
        assert node.run(["printf", "ready"]).stdout == "ready"
    assert sum(suffix == "access" for _, _, suffix, _ in api.requests) == 1


def test_rejects_certificate_with_distant_validity(api, ssh_node):
    lease = ready(api)
    api.issue = lambda pub: ssh_node(pub, valid_after="+30s")
    with pytest.raises(ValueError, match="certificate"), lease.connect():
        pytest.fail("opened SSH before the start of validity")


def test_wrong_host_key_refused(api, ssh_node):
    lease = ready(api)
    wrong = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode()
    api.issue = lambda pub: dict(ssh_node(pub), host_public_key=wrong)
    with pytest.raises(paramiko.BadHostKeyException), lease.connect():
        pytest.fail("opened SSH with wrong host key")


def test_wrong_user_key_and_expired_grant_refused(api, ssh_node):
    lease = ready(api)
    wrong = asyncssh.generate_private_key("ssh-ed25519").export_public_key().decode()
    api.issue = lambda _: ssh_node(wrong)
    with pytest.raises(ValueError, match="certificate"), lease.connect():
        pytest.fail()
    api.issue = lambda pub: dict(ssh_node(pub), expires_at="2000-01-01T00:00:00Z")
    with pytest.raises(ValueError, match="expired"), lease.connect():
        pytest.fail()


def test_command_drains_both_streams_and_timeouts_leave_session_usable(api, ssh_node):
    lease = ready(api)
    api.issue = ssh_node
    with lease.connect() as node:
        result = node.run(["large-output"], timeout=10)
        assert len(result.stdout) == len(result.stderr) == 3000000
        with pytest.raises(TimeoutExpired):
            node.run(["sleep"], timeout=0.05)
        assert node.run(["printf", "ok"]).stdout == "ok"
