"""Stream an ordered Run manifest without making a local or remote archive."""

import base64
import hashlib
import http.client
import json
import logging
import re
import ssl
import time
from contextlib import closing
from urllib.parse import urlsplit

import httpx

from ._http import DorbitError
from ._project import LocalFile, _MAX_BYTES, _MAX_FILES, safe_path

PART_BYTES = 16 << 20
BLOCK_BYTES = 512 << 10
MANIFEST_BYTES = 768 << 10
LEGACY_BYTES = 320 << 20
RAW_BYTES = 64 << 20


def _blocks(source):
    if isinstance(source, LocalFile):
        yield from source.blocks(BLOCK_BYTES)
    else:
        view = memoryview(source)
        for i in range(0, len(view), BLOCK_BYTES):
            yield view[i : i + BLOCK_BYTES]


def _checksum(digest):
    return base64.b64encode(digest.digest()).decode("ascii")


def describe(files):
    """Calculate both file and packed-part checksums in one pass."""
    if len(files) > _MAX_FILES:
        raise ValueError("Run inputs exceed 4096 files")
    entries, sources, checksums = [], [], []
    total = 0
    part = hashlib.sha256()
    for name, source in sorted(files.items()):
        safe_path(name)
        if not isinstance(source, (bytes, LocalFile)):
            raise TypeError("Pass input files as {relative_path: bytes}")
        size = source.size if isinstance(source, LocalFile) else len(source)
        if total + size > _MAX_BYTES:
            raise ValueError("Run inputs exceed 64 GiB")
        digest = hashlib.sha256()
        for block in _blocks(source):
            digest.update(block)
            view = memoryview(block)
            while view:
                n = min(len(view), PART_BYTES - total % PART_BYTES)
                part.update(view[:n])
                total += n
                view = view[n:]
                if total % PART_BYTES == 0:
                    checksums.append(_checksum(part))
                    part = hashlib.sha256()
        sources.append(source)
        entries.append({"path": name, "size": size, "sha256": digest.hexdigest()})
    if total % PART_BYTES:
        checksums.append(_checksum(part))
    if len(json.dumps(entries, separators=(",", ":"))) > MANIFEST_BYTES:
        raise ValueError("Input manifest exceeds 768 KiB. Shorten file paths.")
    return entries, sources, checksums


def packed(sources, size, *, reuse=False):
    """The synchronous HTTPS sender may borrow a view until the next part."""
    buffer = memoryview(bytearray(size))
    used = 0
    for source in sources:
        for block in _blocks(source):
            view = memoryview(block)
            while view:
                n = min(len(view), size - used)
                buffer[used : used + n] = view[:n]
                used += n
                view = view[n:]
                if used == size:
                    yield buffer if reuse else bytes(buffer)
                    used = 0
    if used:
        yield buffer[:used] if reuse else bytes(buffer[:used])


def _put(url, checksum, data):
    # Isolate the signed URL from client headers, redirects, proxies and HTTP logs.
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.username is not None
        or parsed.fragment
        or parsed.port not in (None, 443)
        or not re.fullmatch(
            r"(?:[a-z0-9.-]+\.)?s3(?:[.-][a-z0-9-]+)?\.amazonaws\.com(?:\.cn)?",
            parsed.hostname or "",
        )
    ):
        raise ValueError("Unexpected input upload destination")
    with closing(http.client.HTTPSConnection(parsed.hostname, timeout=120)) as conn:
        conn.request(
            "PUT",
            parsed.path + "?" + parsed.query,
            body=data,
            headers={"x-amz-checksum-sha256": checksum, "Content-Length": str(len(data))},
        )
        with conn.getresponse() as response:
            if response.status == 200:
                if response.getheader("x-amz-checksum-sha256") != checksum:
                    raise ValueError("Object upload checksum mismatch")
                return
            if response.status in (403, 408, 429, 500, 502, 503, 504):
                raise ConnectionError("Temporary upload failure")
            raise ValueError("Object upload rejected")


def _control(run, suffix, *, method="POST", **kwargs):
    # These operations are idempotent. Keep transient control-plane failures
    # local to one part even near the end of a multi-hour upload.
    for delay in (1, 2, 4, 8, 16, 24, None):
        try:
            return run.client._request(method, run._path + suffix, {200}, **kwargs)
        except DorbitError as exc:
            if (delay is None or exc.status not in (408, 429, 502, 503, 504)
                    or exc.code in ("input_capacity", "run_capacity")):
                raise
        except httpx.TransportError:
            if delay is None:
                raise
        time.sleep(delay)


def _send(run, number, checksum, data):
    for delay in (0.5, 1, 2, None):
        grant = _control(run, f"/input-parts/{number}", body={"sha256": checksum})
        try:
            _put(grant["url"], checksum, data)
            return
        except ssl.SSLCertVerificationError:
            raise ValueError("Unable to verify input storage TLS certificate") from None
        except (OSError, http.client.HTTPException):
            if delay is None:
                raise ConnectionError("Object upload interrupted. Resume this Run ID.") from None
        time.sleep(delay)


def prepare(run, entries, sources, checksums, *, announce=False):
    """Negotiate capabilities, submit metadata, and transfer requested S3 parts."""
    size = sum(e["size"] for e in entries)
    body = {"inputs": entries}
    if size >= (8 << 20) or len(entries) > 128:
        if announce:
            logging.getLogger(__name__).warning(
                "Run ID %s. Save this ID to resume if the upload is interrupted.", run.id
            )
        try:
            limits = _control(run, "/input-limits", method="GET")
        except DorbitError as exc:
            if exc.status != 404:
                raise
            limits = {"max_bytes": LEGACY_BYTES, "max_files": 128, "part_bytes": 0}
        if size > limits["max_bytes"] or len(entries) > limits["max_files"]:
            raise ValueError(
                f"This server accepts up to {limits['max_bytes']} input bytes "
                f"and {limits['max_files']} files per project"
            )
        if size and limits["part_bytes"]:
            if limits["part_bytes"] != PART_BYTES:
                raise ValueError("Unsupported input part size. Update the SDK.")
            body["part_sha256"] = checksums
    if "part_sha256" in body:
        receipt = _control(run, "/prepare", body=body)
    else:
        receipt = run.client._request("POST", run._path + "/prepare", {200}, body=body)
    if "missing_parts" not in receipt:
        return receipt["missing"]
    missing = receipt["missing_parts"]
    if "part_sha256" not in body or not isinstance(missing, list) or any(
        type(n) is not int or not 1 <= n <= len(checksums) for n in missing
    ):
        raise ValueError("Server requested an unknown input part")
    required = set(missing)
    if required:
        for n, (data, checksum) in enumerate(
            zip(packed(sources, PART_BYTES, reuse=True), checksums, strict=True), 1
        ):
            if _checksum(hashlib.sha256(data)) != checksum:
                raise ValueError("Project changed during upload")
            if n in required:
                _send(run, n, checksum, data)
    _control(run, "/seal-inputs")
    return []
