"""Bounded, verified downloads. Storage never receives the API bearer token."""

import base64
import hashlib
import http.client
import os
import re
import stat
import time
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

_RANGE = 8 * 1024**2


def _validate(url):
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.port not in (443, None)
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or "\\" in url
        or not parsed.query
        or not re.fullmatch(
            r"(?:[a-z0-9-]+\.)*s3(?:[.-][a-z0-9-]+)?\.amazonaws\.com",
            parsed.hostname or "",
        )
    ):
        raise ValueError("Unexpected storage location")
    return parsed


class _RangeReader:
    """Keep one private, same-origin HTTPS connection for one file."""

    def __init__(self):
        self.connection = None
        self.hostname = None

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def blocks(self, url, start, end, size):
        if url.hostname != self.hostname:
            self.close()
        try:
            if self.connection is None:
                self.hostname = url.hostname
                self.connection = http.client.HTTPSConnection(self.hostname, timeout=60)
                # Suppress even a process-wide http.client wire trace of the signed URL.
                self.connection.set_debuglevel(0)
            headers = {"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"}
            self.connection.request("GET", url.path + "?" + url.query, headers=headers)
            with self.connection.getresponse() as response:
                if response.status == 206:
                    if response.getheader("Content-Range") != f"bytes {start}-{end}/{size}":
                        raise ValueError("Unexpected object range")
                    remaining = end + 1 - start
                    while block := response.read(1024**2):
                        remaining -= len(block)
                        if remaining < 0:
                            raise ValueError("Excess data in output response")
                        yield block
                    if not remaining and not response.will_close:
                        return
                elif response.status not in (403, 429, 500, 502, 503, 504):
                    raise ValueError("Unexpected storage response")
        except (OSError, http.client.HTTPException):
            pass
        # A short body, stale grant or lost connection must never be reused.
        self.close()


def fetch(grant, meta, target, identity, *, scratch=None):
    """Refresh expired grants without splicing together two object versions."""
    target = Path(target)
    size = meta["size"]
    if (
        type(size) is not int
        or not 0 <= size <= 64 * 1024**3
        or not re.fullmatch("[a-f0-9]{64}", meta["sha256"])
    ):
        raise ValueError("Invalid output manifest")
    marker = hashlib.sha256((identity + meta["sha256"]).encode()).hexdigest()
    part = (scratch or target.parent) / (".dorbit-" + marker + ".part")
    if part.is_symlink() or target.is_symlink() or part == target:
        raise ValueError("Unsafe local output path")
    flags = (
        os.O_RDWR
        | os.O_CREAT
        | getattr(os, "O_NOFOLLOW", 0)
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NONBLOCK", 0)
    )
    with os.fdopen(os.open(part, flags, 0o600), "r+b") as f, closing(_RangeReader()) as reader:
        info = os.fstat(f.fileno())
        if info.st_nlink != 1 or not stat.S_ISREG(info.st_mode):
            raise ValueError("Unsafe temporary file")
        if info.st_size > size:
            f.truncate(0)
        sha = hashlib.sha256()
        for block in iter(lambda: f.read(1024**2), b""):
            sha.update(block)
        ticket = None
        refresh = 0.0
        version = meta.get("version")
        failures = 0
        while f.tell() < size:
            if not ticket or time.monotonic() >= refresh:
                ticket = grant()
                if ticket.get("size") != size or ticket.get("sha256") != meta["sha256"]:
                    raise ValueError("Object was replaced. Start a fresh download.")
                if "data" in ticket and size <= 4 * 1024**2:
                    data = base64.b64decode(ticket["data"], validate=True)[f.tell() :]
                    f.write(data)
                    sha.update(data)
                    break
                version = version or ticket["version"]
                if not version or ticket["version"] != version:
                    raise ValueError("Object version changed during transfer")
                url = _validate(ticket["url"])
                refresh = time.monotonic() + max(0, min(300, ticket["expires_in"]) - 10)
            start = f.tell()
            end = min(start + _RANGE, size) - 1
            for block in reader.blocks(url, start, end, size):
                f.write(block)
                sha.update(block)
            if f.tell() == end + 1:
                failures = 0
                continue
            ticket = None
            failures += 1
            if failures >= 3:
                raise OSError(
                    "Download interrupted. Retry with the same destination to resume."
                )
            time.sleep(0.25 * failures)
        if f.tell() != size or sha.hexdigest() != meta["sha256"]:
            f.truncate(0)
            raise ValueError("Output checksum mismatch. Retry the download.")
        f.flush()
        os.fsync(f.fileno())
    if scratch is not None:
        return part
    os.replace(part, target)
    return target
