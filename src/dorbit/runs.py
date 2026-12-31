"""Wire client for managed GPU runs. The client can exit after submit returns."""

import base64
import codecs
import hashlib
import math
import os
import re
import time
import warnings
from collections.abc import Iterator
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from copy import copy
from dataclasses import dataclass
from itertools import chain, islice
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from uuid import UUID, uuid4

import httpx

from . import _inputs, _objects
from ._http import ApiClient, DorbitError
from ._project import safe_path, snapshot
from .ssh import Node, open_node

_PART = 512 * 1024
_LOG_LIMIT = 256 * 1024
_CHECKPOINT_PART = 4 * 1024**2
_UPLOAD_BACKOFF = (0.5, 1, 2)


def _argv(command):
    if isinstance(command, str):
        if not command.strip():
            raise ValueError("Expected a nonempty shell command")
        return ["sh", "-ec", command]
    if (
        not isinstance(command, (list, tuple))
        or not command
        or not all(isinstance(arg, str) for arg in command)
    ):
        raise TypeError("Expected a shell string or a list of arguments")
    return list(command)


def _environment(env, secrets):
    if not isinstance(env, dict) or len(env) > 32:
        raise ValueError("Pass up to 32 environment variables")
    for key, value in env.items():
        if (
            not isinstance(key, str)
            or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", key)
            or key.startswith("DORBIT_")
            or key == "CUDA_VISIBLE_DEVICES"
            or re.search(
                r"(?:^|_)(TOKEN|KEY|PASSWORD|SECRET|PASSWD|APIKEY|CREDENTIALS?)$",
                key,
                re.IGNORECASE,
            )
            or key in secrets
            or not isinstance(value, str)
            or "\0" in value
            or len(value.encode("utf-8")) > 4096
        ):
            raise ValueError("Invalid or reserved environment variable")
    return dict(env)


def _prepare(
    command,
    commands,
    inputs,
    options,
    *,
    clouds,
    project,
    image,
    setup,
    name,
    env,
    requirements,
    debug_seconds,
    checkpoint_output,
    checkpoint_retention_seconds,
    expected_output_bytes=None,
    output_retention_seconds=None,
):
    if not isinstance(clouds, (list, tuple)) or len(clouds) > 3 or any(
        not isinstance(name, str) or name not in ("vast", "runpod", "lambda") for name in clouds
    ):
        raise ValueError("Pass clouds as a list of up to three providers from vast, runpod and lambda")
    if clouds:
        options["clouds"] = list(clouds)
    for key, value, low, high in (
        ("expected_output_bytes", expected_output_bytes, 0, 64 << 30),
        ("output_retention_seconds", output_retention_seconds, 3600, 604800),
    ):
        if value is not None:
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{key} must be an integer between {low} and {high}")
            if not options.get("outputs") or checkpoint_output is not None:
                raise ValueError(
                    "Use outputs without checkpoint_output to select size or retention"
                )
            options[key] = value
    if checkpoint_output is not None:
        options["checkpoint_output"] = safe_path(checkpoint_output)
        for selector in options.get("outputs", ()):
            path = selector.removesuffix("/")
            if (
                path == checkpoint_output
                or path.startswith(checkpoint_output + "/")
                or checkpoint_output.startswith(path + "/")
            ):
                raise ValueError(
                    "Keep the checkpoint separate from ordinary output paths"
                )
    if checkpoint_retention_seconds is not None:
        if (
            checkpoint_output is None
            or type(checkpoint_retention_seconds) is not int
            or not 86400 <= checkpoint_retention_seconds <= 604800
        ):
            raise ValueError(
                "Set checkpoint_output and choose a retention of 86400 to 604800 seconds"
            )
        options["checkpoint_retention_seconds"] = checkpoint_retention_seconds
    if (command is None) == (commands is None):
        raise ValueError("Pass command or commands")
    if command is not None:
        commands = [command]
    if not isinstance(commands, (list, tuple)) or not commands:
        raise TypeError("Pass a nonempty sequence for commands")
    if len(commands) > 20:
        raise ValueError("Use at most 20 commands per Run")
    for key, limit in (("min_cpu_cores", 4096), ("min_ram_gib", 65536)):
        minimum = options.get(key, 0)
        if type(minimum) is not int or not 0 <= minimum <= limit:
            raise ValueError(f"{key} must be an integer from 0 to {limit}")
    timeout = options.get("timeout_seconds")
    if timeout is not None and (type(timeout) is not int or not 1 <= timeout <= 86400):
        raise ValueError("timeout_seconds must be an integer from 1 to 86400")
    restarts = options.get("max_restarts", 0)
    if type(restarts) is not int or not 0 <= restarts <= 2:
        raise ValueError("max_restarts must be 0, 1 or 2")
    scratch = options.get("restart_from_scratch", False)
    checkpoint = options.get("checkpoint")
    if type(scratch) is not bool or (scratch and (not restarts or checkpoint)):
        raise ValueError("restart_from_scratch requires max_restarts and no checkpoint")
    if restarts:
        if (
            len(commands) != 1
            or options.get("clouds") != ["vast"]
            or not (checkpoint or scratch)
            or debug_seconds is not None
        ):
            raise ValueError(
                "Restarts require one replay-safe command, clouds=['vast'], a checkpoint or restart_from_scratch, and no SSH debug"
            )
        if checkpoint and safe_path(checkpoint).startswith((".dorbit-output-", ".dorbit-setup.")):
            raise ValueError("Reserved restart checkpoint path")
    per_command = options.get("gpus_per_command")
    count = options.get("gpu_count", 1)
    if per_command is not None:
        if (
            type(count) is not int
            or type(per_command) is not int
            or not 1 <= per_command <= count <= 8
            or count % per_command
        ):
            raise ValueError("gpus_per_command must divide gpu_count evenly")
    if (
        type(count) is int
        and len(commands) * (per_command or (count if len(commands) == 1 else 1))
        < count
    ):
        raise ValueError(
            "Too few commands to use this host. Reduce gpu_count or specify gpus_per_command"
        )
    if (
        checkpoint_output is not None
        and options.get("gpu_count", 1) == 1
        and len(commands) > 4
    ):
        raise ValueError("checkpoint_output supports at most 4 independent jobs")
    options["commands"] = [_argv(cmd) for cmd in commands]
    if env is not None:
        options["env"] = _environment(env, options.get("secrets") or {})
    credentials = options.get("secrets", {})
    if (
        not isinstance(credentials, dict)
        or len(credentials) > 16
        or any(
            not isinstance(k, str)
            or not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}_(TOKEN|SECRET|PASSWORD|KEY)", k)
            or not isinstance(v, str)
            or not 0 < len(v.encode()) <= 4096
            or "\x00" in v
            for k, v in credentials.items()
        )
    ):
        raise ValueError("Use up to 16 credential variables such as HF_TOKEN")
    auth = options.get("registry_auth")
    if auth is not None and (
        not (image or options.get("runtime_image"))
        or not isinstance(auth, dict)
        or auth.keys() != {"username", "password"}
        or not all(isinstance(v, str) for v in auth.values())
        or not re.fullmatch(r"[^:\x00-\x1f\x7f]{1,512}", auth["username"])
        or not re.fullmatch(r"[^\x00-\x1f\x7f]{1,65536}", auth["password"])
    ):
        raise ValueError("Bind a registry username and password to an image")
    if type(options.get("redacted_logs", False)) is not bool:
        raise ValueError("redacted_logs must be a boolean")
    if options.get("redacted_logs"):
        for credentials in (
            options.get("secrets") or {},
            options.get("registry_auth") or {},
        ):
            if not isinstance(credentials, dict) or any(
                not isinstance(v, str) or not 4 <= len(v.encode()) <= 4096
                for v in credentials.values()
            ):
                raise ValueError(
                    "Redacted logging requires credentials of 4 to 4096 bytes"
                )
    if debug_seconds is not None:
        if type(debug_seconds) is not int or not 1 <= debug_seconds <= 600:
            raise ValueError("debug_seconds must be an integer from 1 to 600")
        if len(commands) != 1 and count == 1:
            raise ValueError("Debug access requires one host")
        if options.get("secrets") or options.get("registry_auth") is not None:
            raise ValueError("Debug access cannot be combined with credentials")
        options["debug_seconds"] = debug_seconds
    if requirements is not None:
        if setup is not None or "setup_command" in options:
            raise ValueError("Pass requirements or a setup command")
        if isinstance(requirements, str) and requirements.startswith("./"):
            raise ValueError(
                "Unsafe relative file path for requirements. "
                "Remove the leading './' and use a project-relative path."
            )
        setup = ["python", "-m", "pip", "install", "-r", safe_path(requirements)]
    if setup is not None:
        if "setup_command" in options:
            raise ValueError("Pass setup or setup_command")
        options["setup_command"] = _argv(setup)
    if image is not None:
        if (
            not isinstance(image, str)
            or not image.strip()
            or options.get("runtime_image")
        ):
            raise ValueError("Pass one image tag or one pinned runtime_image")
        options["image"] = image
    if name is not None:
        if (
            not isinstance(name, str)
            or not name.strip()
            or len(name) > 128
            or any(ord(c) < 32 for c in name)
        ):
            raise ValueError("Use a nonempty run name up to 128 characters")
        options["name"] = name
    if project is not None:
        inputs = snapshot(project, inputs)
        options["project"] = True
    if requirements is not None and requirements not in (inputs or {}):
        raise ValueError(
            f"Missing requirements file {requirements!r}. Include it in project or inputs, "
            "or use setup for a file already in the image."
        )
    if restarts and checkpoint and any(
        name == checkpoint
        or name.startswith(checkpoint + "/")
        or checkpoint.startswith(name + "/")
        for name in inputs or {}
    ):
        raise ValueError("Keep the restart checkpoint separate from inputs")
    entries, sources, checksums = _inputs.describe(inputs or {})
    if len(entries) > 128 or sum(e["size"] for e in entries) > _inputs.RAW_BYTES:
        options["project"] = True
    return {**options, "inputs": entries}, (sources, checksums)


def _upload(client, parts, uploaded=None):
    def send(item):
        path, part = item
        digest = hashlib.sha256(part).hexdigest()
        if uploaded and uploaded.get(path.rsplit("/", 1)[1]) == digest:
            return
        body = {"data": base64.b64encode(part).decode("ascii")}
        # Replaying an identical part is safe. Other requests keep their own policy.
        for delay in (*_UPLOAD_BACKOFF, None):
            try:
                saved = client._request("PUT", path, {200}, body=body)
                break
            except DorbitError as exc:
                if delay is None or exc.status not in (408, 429, 502, 503, 504):
                    raise
            time.sleep(delay)
        if saved["sha256"] != digest:
            raise ValueError("Upload checksum mismatch")

    parts = iter(parts)
    first = list(islice(parts, 4))
    if len(first) > 2:
        # Allow one batch of read-ahead without queuing the entire project.
        client = copy(client)
        with httpx.Client() as session:
            client._send = session.request
            pool = ThreadPoolExecutor(max_workers=4)
            try:
                pending = set()
                for item in chain(first, parts):
                    if len(pending) >= 8:
                        done, pending = wait(pending, return_when=FIRST_COMPLETED)
                        for future in done:
                            future.result()
                    pending.add(pool.submit(send, item))
                for future in pending:
                    future.result()
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
    else:
        for item in first:
            send(item)


def _parts(path, sources):
    for number, data in enumerate(_inputs.packed(sources, _PART)):
        yield f"{path}/parts/{number}", data


def _upload_project(run, manifest, sources, checksums, *, announce):
    missing = _inputs.prepare(run, manifest, sources, checksums, announce=announce)
    blobs = {entry["sha256"]: source for entry, source in zip(manifest, sources)}
    if not isinstance(missing, list) or any(
        not isinstance(digest, str) or digest not in blobs for digest in missing
    ):
        raise ValueError("Server requested an unknown project file")
    _upload(
        run.client,
        (
            part
            for digest in dict.fromkeys(missing)
            for part in _parts(f"{run._path}/files/{digest}", [blobs[digest]])
        ),
    )


@dataclass(frozen=True)
class Run:
    """A reference to work owned by your account, with no local work directory."""

    client: ApiClient
    id: UUID

    @property
    def _path(self):
        return f"/runs/{self.id}"

    def _checked(self, response):
        if UUID(response["id"]) != self.id:
            raise ValueError("Unexpected Run ID")
        return response

    def status(self):
        return self._checked(self.client._request("GET", self._path, {200}))

    def cancel(self):
        """Request a stop. Check status for final cleanup and billing."""
        return self._checked(
            self.client._request("POST", self._path + "/cancel", {202})
        )

    def retire(self):
        """Permanently remove a settled run's outputs and status. Its ID stays retired."""
        return self._checked(
            self.client._request("DELETE", self._path, {200}, retry=False)
        )

    def checkpoint(self, index=0):
        """Get the most recent complete checkpoint saved by the service."""
        if type(index) is not int or index < 0:
            raise ValueError("Expected a zero-based job index")
        row = self.client._request("GET", f"{self._path}/checkpoints/{index}", {200})
        data = base64.b64decode(row["data"], validate=True)
        if (
            len(data) != row["size"]
            or hashlib.sha256(data).hexdigest() != row["sha256"]
        ):
            raise ValueError("Checkpoint checksum mismatch")
        return data

    def _poll(self, request, timeout, interval, *, immediate=None):
        if not math.isfinite(interval) or interval <= 0:
            raise ValueError("Use a positive polling interval")
        if timeout is not None and (not math.isfinite(timeout) or timeout < 0):
            raise ValueError("Use a nonnegative timeout")
        deadline = None if timeout is None else time.monotonic() + timeout
        note = f"Run ID {self.id}. Work may still be running. Check status before submitting again."
        failures = 0
        while True:
            try:
                poll = self
                if timeout and isinstance(self.client, ApiClient):
                    # A poll has up to two transport attempts. Keep other calls independent.
                    client = copy(self.client)
                    client.timeout = min(
                        client.timeout, max(0.001, (deadline - time.monotonic()) / 2)
                    )
                    poll = Run(client, self.id)
                receipt = request(poll)
            except (DorbitError, httpx.TransportError) as exc:
                failures += 1
                if (
                    isinstance(exc, DorbitError)
                    and exc.status not in (408, 429, 500, 502, 503, 504)
                ) or (deadline is None and failures >= 5):
                    exc.add_note(note)
                    raise
            else:
                failures = 0
                yield receipt
                if (
                    immediate
                    and immediate(receipt)
                    and (deadline is None or time.monotonic() < deadline)
                ):
                    continue
            if deadline is None:
                time.sleep(interval)
            else:
                left = deadline - time.monotonic()
                if left > 0:
                    time.sleep(min(left, interval))
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Stopped waiting. {note}")

    def wait(self, *, timeout=None, interval=3):
        """Wait locally. Stopping this poll has no effect on the GPU job."""
        for receipt in self._poll(Run.status, timeout, interval):
            if receipt["state"] in ("completed", "failed", "cancelled"):
                return receipt

    def log_page(
        self, index=0, *, stream="stdout", task=0, offset=0, cursor=None, attempt=None
    ):
        """Read up to 256 KiB of bytes. Save cursor and next_offset to resume this dispatch."""
        return self._log_page(index, stream, task, offset, cursor, attempt)

    def _log_page(self, index, stream, task, offset, cursor, attempt):
        if type(index) is not int or index < 0:
            raise ValueError("Expected a zero-based job index")
        if stream not in ("stdout", "stderr"):
            raise ValueError("Choose stdout or stderr")
        if type(task) is not int or not -1 <= task <= 19:
            raise ValueError("Choose -1 for setup or a zero-based task index")
        query = {"stream": stream, "task": task}
        for key, value in (("offset", offset), ("attempt", attempt)):
            if value is not None:
                if type(value) is not int or value < 0:
                    raise ValueError(f"Expected a nonnegative log {key}")
                query[key] = value
        if cursor is not None:
            if not isinstance(cursor, str) or not re.fullmatch(r"[a-f0-9]{64}", cursor):
                raise ValueError("Invalid log cursor")
            query["cursor"] = cursor
        row = self.client._request(
            "GET", f"{self._path}/logs/{index}?{urlencode(query)}", {200}
        )
        data = base64.b64decode(row["data"], validate=True)
        if (
            type(row["size"]) is not int
            or row["size"] != len(data)
            or len(data) > _LOG_LIMIT
            or type(row["truncated"]) is not bool
            or type(row["complete"]) is not bool
        ):
            raise ValueError("Invalid log snapshot")
        if "cursor" in row:
            if (
                not isinstance(row["cursor"], str)
                or not re.fullmatch(r"[a-f0-9]{64}", row["cursor"])
                or cursor is not None
                and cursor != row["cursor"]
                or any(
                    type(row.get(k)) is not int or row[k] < 0
                    for k in ("offset", "next_offset", "end_offset", "attempt")
                )
                or attempt is not None
                and attempt != row["attempt"]
                or row["offset"] < (offset or 0)
                or row["offset"] + len(data) != row["next_offset"]
                or row["next_offset"] > row["end_offset"]
                or not data
                and row["next_offset"] < row["end_offset"]
            ):
                raise ValueError("Invalid log cursor response")
            # The legacy endpoint signals that a single snapshot cannot fit.
            # For paged readers, only an actual gap counts as truncation.
            row = dict(row, truncated=row["offset"] != (offset or 0))
        elif offset is not None or cursor is not None or attempt is not None:
            raise ValueError("This server does not support log cursors")
        if (
            row["complete"]
            and row.get("final_snapshot") is False
            and row.get("next_offset") == row.get("end_offset")
        ):
            warnings.warn(
                "Final log snapshot unavailable. The saved stream may be incomplete.",
                RuntimeWarning,
                stacklevel=3,
            )
        return dict(row, data=data)

    def logs(self, index=0, *, stream="stdout", task=0, attempt=None) -> str:
        """Read the retained UTF-8 snapshot. Use task=-1 for setup."""
        page = self._log_page(index, stream, task, None, None, attempt)
        end = page.get("end_offset", 0)
        data = bytearray()
        while True:
            if page["truncated"]:
                warnings.warn(
                    "Log truncated. Some older bytes are unavailable.",
                    RuntimeWarning,
                    stacklevel=2,
                )
            if "cursor" not in page:
                return page["data"].decode("utf-8", errors="replace")
            data.extend(page["data"][: max(0, end - page["offset"])])
            if page["next_offset"] >= end:
                return data.decode("utf-8", errors="replace")
            page = self.log_page(
                index,
                stream=stream,
                task=task,
                offset=page["next_offset"],
                cursor=page["cursor"],
                attempt=page["attempt"],
            )

    def follow_logs(
        self,
        index=0,
        *,
        stream="stdout",
        task=0,
        interval=2,
        timeout=None,
        offset=0,
        cursor=None,
    ) -> Iterator[str]:
        """Stream new text, retry transient disconnects, and announce replacement hosts."""
        if type(offset) is not int or offset < 0:
            raise ValueError("Expected a nonnegative log offset")
        previous = b""
        attempt = None
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

        def read(run):
            try:
                return run._log_page(
                    index,
                    stream,
                    task,
                    offset if offset or cursor else None,
                    cursor,
                    None,
                )
            except DorbitError as exc:
                if exc.status != 409 or exc.code != "log_reset" or attempt is None:
                    raise
                page = run.log_page(index, stream=stream, task=task)
                if page["attempt"] <= attempt:
                    raise
                return page

        def pending(page):
            return page.get("next_offset", 0) < page.get("end_offset", 0)

        warned = False
        for page in self._poll(read, timeout, interval, immediate=pending):
            data = page["data"]
            if "cursor" in page:
                if attempt is not None and page["attempt"] != attempt:
                    warnings.warn(
                        "Run resumed on a new attempt. Following from its start.",
                        RuntimeWarning,
                        stacklevel=2,
                    )
                    decoder.reset()
                cursor, offset, attempt = (
                    page["cursor"],
                    page["next_offset"],
                    page["attempt"],
                )
            else:
                if not data.startswith(previous):
                    raise ValueError(
                        f"Log prefix changed for run {self.id}. Read a fresh snapshot."
                    )
                previous, data = data, data[len(previous) :]
            if page["truncated"] and ("cursor" in page or not warned):
                warnings.warn(
                    "Log truncated. Some older bytes are unavailable.",
                    RuntimeWarning,
                    stacklevel=2,
                )
                if "cursor" in page:
                    decoder.reset()
                warned = True
            complete = page["complete"] and not pending(page)
            text = decoder.decode(data, final=complete)
            if text:
                yield text
            if complete:
                return

    @contextmanager
    def connect(self) -> Iterator[Node]:
        """Open SSH during an enabled debug window. The node allows unrestricted commands."""

        def issue(public_key):
            return self.client._request(
                "POST",
                self._path + "/access",
                {200},
                body={"public_key": public_key},
                retry=False,
            )

        with open_node(issue, self.client.timeout) as node:
            yield node

    def _item(self, index):
        if type(index) is not int or index < 0:
            raise ValueError("Expected a zero-based job index")
        receipt = self.status()
        items = receipt.get("items") or []
        state = receipt.get("state")
        if index >= len(items):
            raise self._unavailable(f"No job record at index {index}", state)
        return items[index], state

    def _unavailable(self, reason, state):
        if state in ("completed", "failed", "cancelled"):
            hint = "The run has ended. Inspect run.status() for errors and saved files."
        else:
            hint = "Call run.wait(), then try again."
        return ValueError(f"{reason} (run {self.id}, state: {state}). {hint}")

    def outputs(self, index=0):
        """Return verified bytes. No remote filename is written to local disk."""
        item, state = self._item(index)
        manifest = item.get("outputs")
        if not manifest:
            raise self._unavailable(f"No saved outputs for job {index}", state)
        if sum(meta["size"] for meta in manifest.values()) > 16 * 1024**2:
            raise ValueError("Use download_outputs() to stream more than 16 MiB")
        data = self.client._request("GET", f"{self._path}/outputs/{index}", {200})[
            "files"
        ]
        if set(manifest) != set(data):
            raise ValueError("Output manifest mismatch")
        files = {}
        for name, meta in manifest.items():
            decoded = base64.b64decode(data[name]["data"], validate=True)
            if (
                len(decoded) != meta["size"]
                or hashlib.sha256(decoded).hexdigest() != meta["sha256"]
            ):
                raise ValueError("Output checksum mismatch")
            files[name] = decoded
        return files

    def download(self, name, target, *, index=0):
        """Resume an interrupted file into a caller-selected path, then atomically publish it."""
        item, state = self._item(index)
        checkpoint = item.get("checkpoint_output")
        if checkpoint and name == checkpoint["path"]:
            return self._download_checkpoint(checkpoint, target, index)
        meta = (item.get("outputs") or {}).get(name)
        if not meta:
            raise self._unavailable(
                f"No saved output named {name!r} for job {index}", state
            )
        if meta.get("storage") == "s3":
            return self._fetch(name, target, meta, index)
        return self._download(name, target, meta, index, _PART)

    def _fetch(self, name, target, meta, index, *, scratch=None):
        query = urlencode({"file": name, "direct": "true"})

        def grant():
            return self.client._request(
                "GET", f"{self._path}/outputs/{index}?{query}", {200}
            )

        return _objects.fetch(
            grant, meta, target, f"{self.id}.{index}.{name}", scratch=scratch
        )

    def download_snapshot(self, target, *, index=0):
        """Download the latest verified periodic checkpoint, including during training."""
        if type(index) is not int or index < 0:
            raise ValueError("Expected a zero-based job index")
        endpoint = f"{self._path}/checkpoints/{index}?direct=true"
        first = self.client._request("GET", endpoint, {200})

        def grant():
            version = urlencode({"version": first["version"]})
            return self.client._request("GET", endpoint + "&" + version, {200})

        once = [first]
        return _objects.fetch(
            lambda: once.pop() if once else grant(),
            first,
            target,
            f"snapshot.{self.id}.{index}",
        )

    def download_checkpoint(self, target, *, index=0):
        """Resume and verify the separate final checkpoint without loading it into RAM."""
        item, state = self._item(index)
        meta = item.get("checkpoint_output")
        if not meta:
            raise self._unavailable(f"No saved final checkpoint for job {index}", state)
        return self._download_checkpoint(meta, target, index)

    def _download_checkpoint(self, meta, target, index):
        if (
            meta["part_bytes"] != _CHECKPOINT_PART
            or type(meta["size"]) is not int
            or not 0 < meta["size"] <= 512 * 1024**2
            or not re.fullmatch("[0-9a-f]{64}", meta["sha256"])
        ):
            raise ValueError("Invalid final checkpoint manifest")
        return self._download(
            safe_path(meta["path"]), target, meta, index, _CHECKPOINT_PART
        )

    def _download(self, name, target, meta, index, part_bytes):
        target = Path(target)
        marker = self.id.hex
        if part_bytes == _CHECKPOINT_PART:
            marker += f".{index}.{meta['sha256'][:12]}"
        part = target.with_name(target.name + "." + marker + ".part")
        if part.is_symlink():
            raise ValueError("Unsafe temporary path")
        flags = (
            os.O_RDWR
            | os.O_CREAT
            | getattr(os, "O_NOFOLLOW", 0)
            | getattr(os, "O_BINARY", 0)
        )
        with os.fdopen(os.open(part, flags, 0o600), "r+b") as f:
            info = os.fstat(f.fileno())
            if info.st_nlink != 1:
                raise ValueError("Unsafe temporary path")
            if part_bytes == _CHECKPOINT_PART and info.st_size != meta["size"]:
                # An interrupted local write can leave a fraction of the last block.
                f.truncate(min(info.st_size, meta["size"]) // part_bytes * part_bytes)
            sha = hashlib.sha256()
            for block in iter(lambda: f.read(_PART), b""):
                sha.update(block)
            while f.tell() < meta["size"]:
                offset = f.tell()
                query = urlencode({"file": name, "offset": offset})
                receipt = self.client._request(
                    "GET", f"{self._path}/outputs/{index}?{query}", {200}
                )
                data = base64.b64decode(receipt["data"], validate=True)
                if (
                    receipt["offset"] != offset
                    or len(data) != min(part_bytes, meta["size"] - offset)
                    or hashlib.sha256(data).hexdigest() != receipt["sha256"]
                ):
                    raise ValueError("Invalid output part")
                f.write(data)
                sha.update(data)
            if f.tell() != meta["size"] or sha.hexdigest() != meta["sha256"]:
                f.truncate(0)
                raise ValueError("Output checksum mismatch. Retry the download.")
            f.flush()
            os.fsync(f.fileno())
        os.replace(part, target)
        return target

    def download_outputs(self, target, *, index=0):
        """Verify all saved files and publish them under a new local directory."""
        target = Path(target)
        if target.exists() or target.is_symlink():
            raise FileExistsError(target)
        item, state = self._item(index)
        manifest = item.get("outputs") or {}
        if manifest and (
            item.get("missing_outputs")
            or state not in ("completed", "failed", "cancelled")
        ):
            warnings.warn(
                "Only currently available outputs will be downloaded.",
                RuntimeWarning,
                stacklevel=2,
            )
        if any(meta.get("storage") == "s3" for meta in manifest.values()):
            for name in manifest:
                safe_path(name)
            with TemporaryDirectory(dir=target.parent) as directory:
                verified = []
                for name, meta in manifest.items():
                    path = Path(directory) / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    if path.exists():
                        raise ValueError("Conflicting output paths")
                    part = self._fetch(name, path, meta, index, scratch=target.parent)
                    verified.append((part, path, part.lstat()))
                for part, path, original in verified:
                    info = part.lstat()
                    if (
                        path.exists()
                        or part.is_symlink()
                        or info.st_nlink != 1
                        or not os.path.samestat(original, info)
                        or info.st_size != original.st_size
                        or info.st_ctime_ns != original.st_ctime_ns
                    ):
                        raise ValueError("Conflicting output paths")
                    os.replace(part, path)
                if target.exists() or target.is_symlink():
                    raise FileExistsError(target)
                os.rename(directory, target)
            return target
        files = self.outputs(index)
        for name in files:
            safe_path(name)
        with TemporaryDirectory(dir=target.parent) as directory:
            for name, data in files.items():
                path = Path(directory) / name
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as stream:
                    stream.write(data)
            if target.exists() or target.is_symlink():
                raise FileExistsError(target)
            os.rename(directory, target)
        return target


class Runs:
    def __init__(self, client):
        self._client = client

    def get(self, run_id):
        return Run(self._client, UUID(str(run_id)))

    def list(self):
        return self._client._request("GET", "/runs", {200})["runs"]

    def list_staging(self):
        """List retained S3 projects, GPU volumes and storage estimates for this account."""
        return self._client._request("GET", "/runs/staging", {200})

    def delete_staging(self, staging_id):
        """Revoke one staged dataset at all locations. Deletion is asynchronous."""
        key = UUID(str(staging_id))
        return self._client._request("DELETE", f"/runs/staging/{key}", {200})

    def clear_staging(self):
        """Revoke this account's retained S3 projects and GPU volumes. Physical deletion is asynchronous."""
        # A transport retry could revoke copies created after the first request.
        return self._client._request("DELETE", "/runs/staging", {200}, retry=False)

    def preview_files(self, project, *, inputs=None):
        """Inspect a project locally. Excluded directories are listed without traversal."""
        excluded = []
        files = snapshot(project, inputs, excluded=excluded)
        return {"included": sorted(files), "excluded": sorted(excluded)}

    def preview(
        self,
        command=None,
        *,
        commands=None,
        inputs=None,
        project=None,
        image=None,
        setup=None,
        requirements=None,
        env=None,
        debug_seconds=None,
        checkpoint_output=None,
        checkpoint_retention_seconds=None,
        output_retention_seconds=None,
        expected_output_bytes=None,
        name=None,
        clouds=(),
        **options,
    ):
        """Preview without credentials or files. Use clouds=[name] for one provider."""
        body, _ = _prepare(
            command,
            commands,
            inputs,
            options,
            clouds=clouds,
            project=project,
            image=image,
            setup=setup,
            name=name,
            requirements=requirements,
            env=env,
            debug_seconds=debug_seconds,
            checkpoint_output=checkpoint_output,
            checkpoint_retention_seconds=checkpoint_retention_seconds,
            output_retention_seconds=output_retention_seconds,
            expected_output_bytes=expected_output_bytes,
        )
        if body.pop("secrets", None):
            body["has_secrets"] = True
        if body.pop("registry_auth", None) is not None:
            body["has_registry_auth"] = True
        return self._client._request("POST", "/runs/preview", {200}, body=body)

    def submit(
        self,
        command=None,
        *,
        commands=None,
        inputs=None,
        run_id=None,
        project=None,
        image=None,
        setup=None,
        requirements=None,
        env=None,
        debug_seconds=None,
        checkpoint_output=None,
        checkpoint_retention_seconds=None,
        output_retention_seconds=None,
        expected_output_bytes=None,
        name=None,
        clouds=(),
        **options,
    ):
        """Restrict providers with clouds. Reuse the same UUID and job on retry."""
        run = self.get(uuid4() if run_id is None else run_id)
        try:
            body, chunks = _prepare(
                command,
                commands,
                inputs,
                options,
                clouds=clouds,
                project=project,
                image=image,
                setup=setup,
                name=name,
                requirements=requirements,
                env=env,
                debug_seconds=debug_seconds,
                checkpoint_output=checkpoint_output,
                checkpoint_retention_seconds=checkpoint_retention_seconds,
                output_retention_seconds=output_retention_seconds,
                expected_output_bytes=expected_output_bytes,
            )
            if body.get("project"):
                _upload_project(run, body["inputs"], *chunks, announce=run_id is None)
            else:
                payload = chunks[0] if any(e["size"] for e in body["inputs"]) else []
                uploaded = {}
                if run_id is not None and payload:
                    try:
                        receipt = run.status()
                    except DorbitError as error:
                        if error.status != 404 or error.code != "run_not_found":
                            raise
                    else:
                        uploaded = receipt.get("uploaded_parts", {})
                        if receipt["state"] != "uploading":
                            payload = []
                _upload(self._client, _parts(run._path, payload), uploaded)
            run._checked(self._client._request("PUT", run._path, {202}, body=body))
        except BaseException as exc:
            exc.add_note(
                f"Run ID {run.id}. Retry with identical inputs and this ID, or cancel it before submitting new work."
            )
            raise
        return run
