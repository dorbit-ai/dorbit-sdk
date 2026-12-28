# Inspect a Managed Run

The SDK reads a separate stdout and stderr stream for setup and each command.
Use the Run ID to reconnect from another process with the same account and
the `leases` scope. Stopping a reader leaves the job running.

```python
import os
from dorbit import Client

runs = Client("https://dev.dorbit.ai/api/compute/v1", os.environ["DORBIT_API_KEY"]).runs
run = runs.get(os.environ["RUN_ID"])

print(run.logs(task=-1, stream="stderr"))  # setup
for text in run.follow_logs(task=1, stream="stderr", timeout=600):
    print(text, end="", flush=True)
```

On one shared host, job 0 contains all commands in submission order.
Use `task=1` for the second command. For independent jobs use
`index=1, task=0` for the second job. A single launcher across multiple GPUs
still has only task 0. The command controls its own buffering.

## Resume reading

The service samples the node about every five seconds when the connection is
healthy. Each stream retains a rolling window of up to 2 MiB. Older bytes can
be evicted while the command runs. A slow reader, a disconnected host, abrupt
termination or a full disk can cause gaps. Use an explicit diagnostic output
file for a durable transcript. Log reads expire 24 hours after settlement starts. Check `ancillary_expires_at` when present. Retiring
a settled Run also removes its log files.

- `run.logs()` returns the retained snapshot decoded as UTF-8.
- `run.follow_logs(interval=2, timeout=None, offset=0, cursor=None)` retries
  transient connection errors. It warns on gaps and resets the decoder on
  recovery to a newer attempt. Save the Run ID before disconnecting.
- `run.log_page(offset=0, cursor=None, attempt=None)` returns up to 256 KiB of
  bytes. Save the page's `cursor`, `attempt` and `next_offset` after processing it.
  Use the same job, task and stream on resume. Byte offsets allow a character
  to span pages, so decode after joining or use an incremental decoder.

```python
import time

# Restore these values from your own reader state to reconnect.
position = {"offset": 0}
while True:
    page = run.log_page(index=0, task=1, stream="stderr", **position)
    if page["truncated"]:
        print("Older bytes unavailable. Resuming at", page["offset"])
    # Replace this print with a binary sink and persist its position together.
    print(page["data"])
    position = dict(offset=page["next_offset"], cursor=page["cursor"], attempt=page["attempt"])
    if position["offset"] < page["end_offset"]:
        continue
    if page["complete"]:
        if not page["final_snapshot"]:
            print("Capture ended without a confirmed final snapshot.")
        break
    time.sleep(2)
```

This reader stays on one attempt. Omit `attempt` for the current attempt.
A mismatched cursor or an offset past the end returns HTTP 409 with
`log_reset`. Inspect the current attempt before resetting the reader.
The raw HTTP endpoint uses base64 for `data`. Omitting `offset` requests a
legacy single page and sets `truncated` if more bytes exist.

## Protect credentials and private inputs

Set `redacted_logs=True` only for code and dependencies you trust. Runs using
`secrets` or `registry_auth` disable both log streams by default. They always
disable SSH and omit raw log tails from status. Use a temporary token that can
only pull from the required repository. An image digest pins the image but
cannot reduce the scope of a token you supply.

```python
private_job = dict(
    command=["python3", "-u", "train.py"],
    project="./training",
    image="team/training:release",
    secrets={"HF_TOKEN": os.environ["HF_TOKEN"]},
    registry_auth={"username": os.environ["REGISTRY_USER"], "password": os.environ["PULL_TOKEN"]},
    redacted_logs=True,
    staging=True,
    staging_retention_seconds=3600,
    expected_seconds=600,
    max_hourly_usd="1.50",
    max_total_usd="1.00",
)
quote = runs.preview(**private_job)
print(quote["logs_enabled"], quote["debug_allowed"], quote["staging"], quote["unchecked"])
```

Preview sends only the credential-presence flags `has_secrets` and
`has_registry_auth`. It still sends the command, non-sensitive environment,
image reference and file manifest. It skips private tag resolution, so the
image, credentials and provider-specific compatibility remain unchecked.
The service resolves the tag on submission. Set `runtime_image` to an
already pinned digest instead of `image` to preview a specific image.

With redacted logging, each secret, registry username and password must be
4–4096 UTF-8 bytes. A short username such as `AWS` cannot use this option.
The GPU supervisor encrypts log segments with a per-dispatch AES-GCM key.
The service decrypts them in memory and masks literal matches with asterisks
before saving the stream. It can also mask a partial match at a lost boundary.
Before setup, the helper looks for working AES-GCM support in isolated Python
3.9 or newer. It tries `python3` on PATH, `/usr/bin/python3` and
`/opt/conda/bin/python3`. Install `cryptography` in at least one of these
interpreters. This check does not switch the Python used by your training
command. If encryption is unavailable the job can run without logs and the
final log snapshot is unconfirmed.

Literal filtering cannot prevent deliberate exfiltration. Encoded credentials,
values split across streams, derived tokens, filenames, arguments, network
traffic, artifacts and checkpoints are outside this filter. Never print
credentials or put them in inputs, images, commands or output files.

On eligible accounts, staging can retain a complete project in S3, including source files. Keep credentials outside the project. A new Run may reuse the same upload even with provider staging off.

Provider staging remains opt-in and account-dependent. Only eligible,
digest-verified project inputs enter the cache before setup. The GPU encrypts
chunks with AES-GCM, with a separate key per owner, manifest and volume.
The service releases the key over the winning attempt's SSH connection.
It verifies ownership, current borrowing, expiry and revocation first.
Unavailable encryption, failed verification and cache misses use the original
authorized Run upload. A purge revokes future use of the cache. It does not
cancel a Run, invalidate a key already released or erase a mounted copy
immediately. Use `runs.delete_staging(staging_id)` to revoke that dataset and
`run.cancel()` to stop an active Run. Deletion follows provider cleanup.

## Understand the trust boundary

Submit a Run only if you agree to the [Dorbit terms for Managed Runs](https://dev.dorbit.ai/api/terms/managed-runs#dev) and any provider terms that apply to you. Review [provider terms and access information](https://dev.dorbit.ai/api/terms/cloud-providers#providers) for all services involved. You decide whether dev meets your confidentiality requirements for private code, weights and other data. A private registry cannot prevent a privileged host administrator from reading a pulled image.

Use `clouds` to limit which GPU providers Dorbit can try, including replacements.
The setting does not restrict storage services used for uploads, staging, results
or backups. Review [Dorbit’s access commitments](https://dev.dorbit.ai/api/terms/managed-runs#access) before sharing your project.

Dorbit's service and the chosen GPU host can read your project, environment,
models and outputs. A privileged provider or a compromised image can read
process memory and files. Cache encryption protects copies at rest. It cannot guarantee physical
erasure of data, image layers, temporary files or provider backups.

With `registry_auth`, the server limits startup to one simultaneous candidate
**per lease**, even if you request a wider race. Failed and replacement hosts
can still receive an image and pull credentials. Parallel jobs can use multiple
leases. The pull login is never injected as a task environment variable.
A regular launch race can expose the image to every candidate. Keep secrets
out of layers. Only the selected host receives input plaintext, task secrets
and cache keys. A new attempt can have a different selected host.

## Debug a shared GPU host

```python
for item in run.status().get("items", []):
    for task in item.get("tasks", []):
        print(task["index"], task["state"], task.get("slot"),
              task.get("cuda_visible_devices"), task.get("exit_code"))
```

The command sees `DORBIT_TASK_INDEX` and the assigned `CUDA_VISIBLE_DEVICES`.
Slots can be reused. Live observations are advisory. A task can be marked
`observed_only` if a host is lost before the final receipt arrives.

For one host, add `debug_seconds=120` **before** preview and submission.
This enables SSH during execution and reserves a billable inspection period
of up to 120 seconds after failure. The allowed range is 1–600 seconds.
SSH is incompatible with credential fields, multiple independent jobs and
automatic restarts. Debug runs skip provider staging. Successful jobs release normally.

```python
status = run.status()
if status.get("workdir"):
    with run.connect() as node:
        print(node.run(["nvidia-smi", "-L"], timeout=10).stdout)
        print(node.run(["ls", "-la", "--", status["workdir"]], timeout=10).stdout)
```

The shell has unrestricted job-user access across all tasks on this host.
GPU assignment and output directories do not isolate processes. An SSH user
can read, change or remove shared files. The SDK pins the host key and uses
a fresh Ed25519 key for a short-lived certificate. The gateway checks the Run,
owner, selected lease and attempt on login and about once a second thereafter.
Cancellation and loss of authorization can take several seconds to disconnect
an active session. A known deadline also sets a connection timer. Revoking
an API token prevents new grants through that token. Existing sessions are
bound to the Run and lease, so cancel the Run to stop them.


## Distinguish a lost connection from a failed command

Check `items[].infrastructure_reason`, `exit_code`, `missing_outputs` and the Run’s `action` together. With `container_exited`, Vast reported that the assigned container exited. The physical machine may still be healthy. With `node_lost`, the assigned instance became unavailable. An observation does not establish when or why an instance stopped. If the command returned zero and a file is missing, retrieve any available files before deciding whether to repeat work. If the outcome is unknown, check for external effects first.

For support, provide the Run ID and affected command index. Dorbit can correlate lease observations with connection retries, transfer counts and optional resource samples. Sampling can miss short jobs or abrupt exits. Diagnostic records exclude project contents, console text, file names and credentials. Do not include keys, source files or signed URLs in a support request.
