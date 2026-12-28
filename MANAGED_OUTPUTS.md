# Save and retrieve Managed Run outputs

Use `outputs` for everything you want to keep at the end of training, including final checkpoints. Use `checkpoint` separately for a single file that lets training resume after an interruption. Dorbit chooses how to transfer the files. You do not need AWS credentials or your own bucket.

## Plan a large transfer

Start with the [dev client](MANAGED_RUNS_REFERENCE.md#client). This example assumes your training program writes at least one file in each requested directory and produces about 12 GiB of results.

```python
job = dict(
    project="./training",
    command=["python", "-u", "train.py"],
    outputs=["results/", "models/", "checkpoints/"],
    output_retention_seconds=86400,
    expected_output_bytes=12 * 1024**3,
    checkpoint="state/latest.bin",
    min_disk_gib=64,
    expected_seconds=3600,
    max_hourly_usd="1.50",
    max_total_usd="4.00",
)
plan = client.runs.preview(**job)
for key in (
    "output_backend", "max_output_bytes_per_job", "max_checkpoint_bytes",
    "reserved_output_bytes", "output_timeout_seconds",
    "estimated_transfer_capacity_bytes", "initial_hold_usd", "lease_ttl_seconds",
):
    print(key, plan[key])
```

Check the quote before [authorizing a paid Run](MANAGED_RUNS.md#save-an-id-before-paid-submission). Save the Run ID so you can reconnect. Allow enough GPU disk space for the project, dependencies, temporary files, snapshots and final results.

- Select up to 64 disjoint paths relative to the working directory. A trailing `/` selects a directory recursively. Use regular files and portable paths up to 256 characters. Avoid symlinks and deeply nested trees. A scan visits up to 1,024 entries including directories.
- Count jobs using `plan["jobs"]`. With one GPU per host, each independent command has its own allowance, even if two commands reuse a lease. A multi-GPU host has one allowance across all commands.
- Set `expected_output_bytes` to the estimated total **per job**. For uneven jobs, use the largest estimate. The server rejects estimates above the job limit. Underestimating can leave too little time to finish, although Dorbit can still save more than the estimate within the available time and storage.

| Limit | S3 | Inline fallback |
| --- | --- | --- |
| Files in `outputs` | 512 per job | 512 per job |
| Combined final output size per job | Smaller of 64 GiB and 128 GiB divided by job count | 16 MiB |
| One periodic snapshot per job | Smaller of 8 GiB and 32 GiB divided by job count | 4 MiB |
| In-memory `run.outputs()` / `run.checkpoint()` | 16 MiB / 4 MiB | 16 MiB / 4 MiB |

The SDK negotiates S3 storage with the server. Check `output_backend` for `"s3"` or `"inline"`. The choice is fixed when the Run is accepted. Explicit `expected_output_bytes`, `output_retention_seconds` or `tasks/{task}/` require S3 support. Without it, the server rejects these requests before launch.

**GPU time remains billable during transfer.** The ordinary transfer window is 180 seconds. Setting `output_retention_seconds`, a positive `expected_output_bytes` or the legacy `checkpoint_output` raises it to at least 600 seconds. For large estimates Dorbit allows 180 seconds plus the estimated bytes divided by 12 MiB/s, rounding up to whole seconds. This rate includes hashing. For example, 12 GiB gives a 1,204-second window. For S3, the preview multiplies the window minus 30 seconds by 12 MiB/s and caps the result at the storage limit. Load, network speed and remaining lease time can reduce actual capacity. Check `output_size_advisory` and leave room in your compute budget.

The dev service charges no separate storage fee for these outputs. It reserves capacity at admission using the job limits and space for periodic snapshots, including temporary versions. The estimate of transfer size does not reduce that reservation. S3 reservations are limited to 1 TiB per account. After settlement and cleanup the service reconciles reserved space with stored bytes. If you receive HTTP 429 (`output_capacity`), wait for cleanup or retire older settled Runs after saving their results.

## Resume a download

Use the original account and Run ID. Check the manifest even if training failed, the Run was cancelled or billing is still settling.

```python
from pathlib import Path

run = client.runs.get(saved_id)
receipt = run.status()
print(receipt["state"], receipt.get("outputs_expire_at"))
for index, item in enumerate(receipt.get("items", [])):
    print(index, item.get("missing_outputs", {}))
    for name, meta in item.get("outputs", {}).items():
        print(name, meta["size"], meta["sha256"])
    if item.get("outputs"):
        target = Path(f"saved-{run.id}-{index}")
        if not target.exists():
            run.download_outputs(target, index=index)
```

- `run.download_outputs(target, index=0)` saves the files available at the start of that call. Use a **new directory name** under an existing trusted parent. The SDK preserves relative paths and publishes the directory after every file in that manifest verifies. A warning indicates that more files may follow or some were missing. For a later, more complete manifest, use another new directory.
- `run.download("models/best.pt", "best.pt", index=0)` saves one file and atomically replaces the local target after verification. For small sets, `run.outputs(0)` returns a dictionary of bytes.
- If a transfer stops, repeat the same call. S3 downloads use byte ranges and refresh signed URLs. Hidden `.dorbit-<hash>.part` files in the target’s parent preserve partial transfers and already verified siblings. Keep that directory private. Avoid concurrent downloads of the same file into the same parent. When abandoning a download, remove its temporary files yourself.

The GPU sends S3 uploads directly in parts of up to 32 MiB. Dorbit can reuse matching parts during retries. The service checks part checksums, object size and version before publishing each file. The SDK verifies the full SHA-256 digest before installing the local copy. A verified checksum confirms the transferred bytes. Only load models from sources you trust.

A missing file, an unreadable or empty directory, a size limit or a timeout can leave `items[].missing_outputs` and a Run reason of `outputs_incomplete`. Cancellation, an uncertain outcome or a command failure can take precedence. Verified files remain available until expiry or retirement. Files still on a lost host can be unrecoverable. Dorbit does not rerun a command to recover a missing output.

## Save results during a GPU pool run

For multiple commands on one multi-GPU host, select the literal `"tasks/{task}/"`. Dorbit creates a directory per command and sets `DORBIT_OUTPUT_DIR` to its path. The index follows submission order regardless of the GPU that runs the command. Reserve `tasks/` for Dorbit and keep it out of your project inputs and setup.

```python
pool = dict(
    project="./experiments",
    commands=[["python", "train.py", "--seed", str(i)] for i in range(5)],
    gpu_count=2,
    outputs=["tasks/{task}/"],
    expected_output_bytes=5 * 1024**3,
    expected_seconds=600,
    max_hourly_usd="3.00",
    max_total_usd="6.00",
)
print(client.runs.preview(**pool))
```

Each command can use the same filename. For example, put this in `train.py` after computing `metrics`.

```python
import json
import os
from pathlib import Path

out = Path(os.environ["DORBIT_OUTPUT_DIR"])
(out / "metrics.json").write_text(json.dumps(metrics), encoding="utf-8")
```

Once a command exits and cleanup is confirmed, Dorbit can collect its results in the background while other commands run. Never edit another command’s files or change a finished directory. Commands share a host and can see each other’s files. Early collection is best effort. A host loss before upload finishes can still lose results.

After submitting the pool, use its `run` handle. Poll `run.status()["items"][0]` once the job record appears. Each task’s `outputs_state` starts as `pending` and becomes `available` after its files verify, or `incomplete` if collection cannot finish. Download any file listed in the job’s `outputs` immediately, even while its task is pending.

```python
items = run.status().get("items", [])
if items and "tasks/2/metrics.json" in items[0].get("outputs", {}):
    run.download("tasks/2/metrics.json", "seed-2.json", index=0)
```

Plain `"tasks/"` and other ordinary selectors are collected at job end. You can combine `"tasks/{task}/"` with disjoint selectors such as `"summary.json"`. All files share the same job limits.

## Save training progress

Set `checkpoint="state/latest.bin"` for one periodically updated file. Keep it separate from the final files. Write a temporary file in the same directory, close it and use `os.replace(temp, checkpoint)`. S3 collection requires hard-link support to keep the selected file stable during upload. Never modify that file in place.

Dorbit starts periodic S3 snapshots at most once every 30 seconds. A busy uploader can skip a sample. Only a verified replacement supersedes the last saved snapshot. When final outputs are also requested, the last snapshot attempt shares their transfer deadline and gets up to 10 seconds. Save large snapshots well before exit. To retain the final model, select its path in `outputs`.

Check `items[index].get("checkpoint_at")` and call `run.download_snapshot("resume.bin", index=index)`. A snapshot may lag training or be absent. Use `run.checkpoint(index)` for up to 4 MiB in memory. To let Dorbit resume eligible work automatically, review [checkpoint recovery](MANAGED_RECOVERY.md).

Starting a download can keep one previous S3 snapshot version available for up to 900 seconds. While an older version is pinned, starting another download may return HTTP 409 (`snapshot_in_use`). Retry later. If the version expires during a transfer, HTTP 410 (`snapshot_replaced`) means you should start a fresh download of the latest snapshot. The SDK checks the version before combining byte ranges.

## Retention and access

Retention starts at the **start of settlement**, including failure and cancellation. `output_retention_seconds` defaults to 86,400 seconds and accepts 3,600–604,800 seconds. Check `outputs_expire_at` in Unix seconds. Results can expire while `run.wait()` is still polling. Logs and periodic snapshots have their own 24-hour window. Keep a backup.

Once settled, `run.retire()` permanently retires the ID, revokes new downloads and queues deletion of stored versions and incomplete uploads. Physical cleanup can take longer. Previously signed URLs may work until expiry or deletion. Retiring the Run that created a retained S3 upload stops new reuse of that upload. Existing borrowers can finish. GPU volumes and local downloads survive retirement. Revoke [staged copies](MANAGED_RUNS_REFERENCE.md#provider-staging) separately.

S3 objects use private, versioned storage with server-side encryption. Dorbit checks Run ownership before issuing grants. The GPU receives short-lived permission for specific upload parts. The SDK gets signed HTTPS URLs for exact versions and keeps the Dorbit API key out of S3 requests. Anyone holding a signed URL can use its permissions while valid. Keep URLs out of logs. The service, storage provider and selected GPU host must be trusted. Output files and snapshots do not receive log redaction.

## Migrate a legacy final checkpoint

Existing submissions using `checkpoint_output="weights/latest.pt"` can keep calling `run.download_checkpoint("latest.pt")`. When the job also uses S3 outputs, Dorbit collects the legacy file first at job end. Dorbit stores it separately in encrypted local storage. It stays outside `run.outputs()` and `run.download_outputs()`. Its limit is 512 MiB per independent job, up to four jobs and 2 GiB per account. `checkpoint_retention_seconds` applies only to this file and allows one to seven days from settlement start. The default is one day.

For a new Run, remove both legacy arguments, add `"weights/latest.pt"` or `"weights/"` to `outputs` and use `run.download("weights/latest.pt", "latest.pt")` or `run.download_outputs("saved")`. Set `expected_output_bytes` and `output_retention_seconds` as needed. Both conflict with `checkpoint_output`. Periodic `checkpoint` is independent of this migration.

## HTTP clients

Send `X-Dorbit-Artifact-Protocol: 1` with preview and submission to negotiate S3 support. The SDK does this automatically. Clients that omit the header and all new options retain the inline limits. Explicit size, retention or task selectors request S3. A positive `max_restarts` also uses S3 when available. For direct downloads use the [Managed Runs endpoints](MANAGED_RUNS_REFERENCE.md#http).

- Request `GET /runs/{run_id}/outputs/{index}?file=PATH&direct=true` with a URL-encoded path from the S3 manifest. For a periodic snapshot use `GET /runs/{run_id}/checkpoints/{index}?direct=true`. For an S3 snapshot, refresh with `&version=VERSION` using the opaque version from the first response.
- An S3 grant includes `url`, `expires_in`, `size`, `sha256` and `version`. Request byte ranges directly over HTTPS without forwarding the Dorbit bearer token. Reject redirects and verify the size, version and full SHA-256 digest. Download grants last at most 300 seconds and can expire sooner.
- The bounded all-files endpoint returns HTTP 413 above 16 MiB. Inline snapshot reads return HTTP 413 above 4 MiB. Existing file and offset reads remain available. A local snapshot can return base64 `data` directly.
