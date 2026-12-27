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


@pytest.fixture
def local_terminal(monkeypatch):
    import os
    from types import SimpleNamespace

    from dorbit import ssh

    if os.name != "posix":
        pytest.skip("POSIX terminal needed")
    import termios

    master, slave = os.openpty()
    try:
        termios.tcsetwinsize(slave, (31, 89))
        stream = SimpleNamespace(
            isatty=lambda: True, fileno=lambda: slave, flush=lambda: None
        )
        monkeypatch.setattr(ssh, "sys", SimpleNamespace(stdin=stream, stdout=stream))
        monkeypatch.setenv("TERM", "xterm")
        yield master, slave
    finally:
        os.close(master)
        os.close(slave)


def test_shell_requests_pty_and_preserves_the_connected_node(
    local_terminal, monkeypatch, ssh_node
):
    import os
    import select
    import termios
    import time
    from types import SimpleNamespace

    from dorbit import ssh

    master, slave = local_terminal
    original = termios.tcgetattr(slave)
    calls = []

    def wire(self, method, path, statuses, *, body, retry):
        assert not retry and path.endswith("/access")
        calls.append(path)
        return ssh_node(body["public_key"])

    monkeypatch.setattr(Client, "_request", wire)
    run = Client("https://example.invalid", "test").runs.get(uuid4())
    with run.connect() as node:
        deadline = time.monotonic() + 5

        def poll(readers, writes, errors, timeout):
            nonlocal sent
            assert time.monotonic() < deadline
            if not sent:
                assert not termios.tcgetattr(slave)[3] & termios.ICANON
                os.write(master, b"exit\r")
                sent = True
            return select.select(readers, writes, errors, timeout)

        sent = False
        monkeypatch.setattr(ssh, "select", SimpleNamespace(select=poll))
        assert node.shell() == 7
        assert termios.tcgetattr(slave) == original
        assert node.run(["printf", "still connected"]).stdout == "still connected"
    assert len(calls) == 1
    output = b""
    while select.select([master], [], [], 0.05)[0]:
        output += os.read(master, 8192)
    assert b"connected xterm 89x31" in output and b"goodbye" in output


def test_shell_resize_and_restore_on_disconnect(local_terminal, monkeypatch):
    import termios
    from contextlib import nullcontext
    from types import SimpleNamespace

    from dorbit import ssh

    _, slave = local_terminal
    original = termios.tcgetattr(slave)
    sizes = []
    channel = SimpleNamespace(
        set_combine_stderr=lambda value: None,
        get_pty=lambda **kwargs: None,
        invoke_shell=lambda: None,
        resize_pty=lambda **kwargs: sizes.append(kwargs),
        closed=False,
    )
    transport = SimpleNamespace(open_session=lambda: nullcontext(channel))
    node = ssh.Node(SimpleNamespace(get_transport=lambda: transport))

    def poll(*args):
        if sizes:
            raise OSError("disconnect")
        termios.tcsetwinsize(slave, (36, 104))
        return [], [], []

    monkeypatch.setattr(ssh, "select", SimpleNamespace(select=poll))
    with pytest.raises(OSError, match="disconnect"):
        node.shell()
    assert sizes == [{"width": 104, "height": 36}]
    assert termios.tcgetattr(slave) == original


@pytest.mark.parametrize("stdin, stdout", [(True, False), (False, True)])
def test_shell_rejects_redirected_streams(monkeypatch, stdin, stdout):
    from types import SimpleNamespace

    from dorbit import ssh

    monkeypatch.setattr(
        ssh,
        "sys",
        SimpleNamespace(
            stdin=SimpleNamespace(isatty=lambda: stdin),
            stdout=SimpleNamespace(isatty=lambda: stdout),
        ),
    )
    with pytest.raises(RuntimeError, match="terminal"):
        ssh.Node(None).shell()
