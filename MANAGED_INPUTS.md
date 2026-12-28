# Upload a project and resume an interrupted transfer

Pass a directory to `project`. The SDK reads files in blocks, sends a manifest and uploads the requested data. You can add generated files with `inputs={"params.json": b"{}"}`. Keep large files on disk so your application can avoid allocating their contents as Python bytes.

## Try a training project

Set `DORBIT_API_KEY` and point `DORBIT_COMPUTE_URL` at the Compute API for your deployment. Put `train.py` and your dataset in `./training`. Have the script write at least one file under `results/`. The [example](examples/large_inputs.py) prints the local file selection and obtains a price preview by default. The preview sends filenames, sizes and SHA-256 digests to Dorbit. It omits input contents and credentials.

```bash
python examples/large_inputs.py ./training
```

Check the files, hourly cap and total budget. The following command submits billable work. Save the printed UUID.

```bash
python examples/large_inputs.py ./training --submit
```

After an interruption, retry with the same UUID, account, files and options. The SDK rescans the source files and uploads only the missing S3 parts. Reusing the same UUID prevents a second Run if the submission was already accepted.

```bash
python examples/large_inputs.py ./training --submit --run-id "$RUN_ID"
```

In Python, choose a UUID before submission and persist it outside the project. With automatic IDs the SDK logs the UUID before a large upload. Use `runs.list()` to find abandoned uploads. Cancel them with `runs.get(run_id).cancel()`. If files change, cancel the old Run and submit with a fresh UUID. Never retry uncertain work with a different ID before checking the first Run.

## Use the same inputs in another Run

On an enabled account, submit with `staging=True` and, for example, `staging_retention_seconds=3600`. For a qualifying project, Dorbit can retain the **complete** S3 upload, including code. Files at least 1 MiB each must total at least 32 MiB. Debug sessions skip retention. Keep secrets out of project files.

For another experiment, choose a **new** Run ID. Change the command or hyperparameters while leaving the project and generated inputs identical. The SDK hashes the files again. If Dorbit can still verify the same project's S3 version, the SDK sends no input data. Check `run.status().get("reused_input_bytes", 0)`. A changed file can require a fresh upload. If the files are too large for a GPU volume, the same project can still qualify for S3 reuse. The GPU may still need to fetch the files from S3.

Use `runs.list_staging()["copies"]` to find the `provider="s3"` record and its expiry. A later Run with `staging=False` can read that upload without renewing it. To revoke it and matching GPU volumes, call `runs.delete_staging(staging_id)`. Check the [staging reference](MANAGED_RUNS_REFERENCE.md#provider-staging) for eligibility, deadlines and deletion scope.

## Limits and billing

| Limit | Value |
| --- | --- |
| Total input size on deployments with object storage | 64 GiB per Run, including explicit byte inputs |
| File count | 4,096, subject to a 768 KiB compact manifest limit |
| Path | Up to 256 ASCII letters, digits and `._+/-` characters |
| Temporary S3 input space | 128 GiB per account |
| Retained S3 projects | Up to 64 GiB per account within temporary space, subject to availability |
| Open upload sessions | 4 per account |
| Unsubmitted S3 input | 24 hours. Revoking a retained version limits pending references to 15 more minutes |
| Local fallback project | 320 MiB, one hour to submit |
| Older servers | Up to 128 files and 320 MiB per project |

Use `runs.preview_files(project)` to inspect ignore rules and excluded paths locally before contacting the service. Remove credentials and unrelated files. Exclusions based on filenames cannot identify every sensitive file. Keep paths unique and avoid overlapping files and directories. If the manifest grows too large, shorten paths or reduce the file count.

The preview includes `input_bytes`, `max_input_files`, `max_input_bytes` for the current upload mode, `input_transfer_seconds` and `input_transfer_usd_at_hourly_cap`. The last two estimate transfer time and its compute cost for one lease before billing rounding. Host selection and cache hits affect actual time. Dorbit includes input staging in the lease reservation. The upload itself does not start a GPU. Temporary input storage has no separate user charge. Dorbit incurs object storage, request and network costs.

For inputs of at least 8 MiB the GPU must have space for the data plus 1 GiB of headroom. For multiple independent single-GPU commands, allow for a reusable template and a writable copy. Dorbit reserves space for both. Set `min_disk_gib` high enough for dependencies, temporary files, checkpoints and outputs as well.

## Transfer and trust boundaries

The SDK negotiates storage for projects of at least 8 MiB or more than 128 files. With enough data to require it, a bytes-only submission automatically switches to the project protocol. Smaller byte uploads use the existing 512 KiB request chunks, up to 64 MiB. Zero-length files need no object upload.

On supported deployments, the SDK concatenates the selected files in manifest order into a stream of 16 MiB parts. It sends these directly over HTTPS to private, encrypted S3 storage. Dorbit binds each upload URL to one Run, part, length and SHA-256 checksum. Dorbit verifies the uploaded parts and the completed object's composite checksum, then pins the object version. The selected GPU receives short-lived signed range requests over SSH and verifies each file against the manifest before user setup or commands. An interrupted range can be retried. A lost host may require a fresh transfer under the Run's budget and retry policy.

Each signed grant lasts at most ten minutes. Treat it as a secret until it expires. Cancelling stops new grants. Existing transfers may take time to stop. The SDK and GPU need outbound HTTPS access to S3. They receive no reusable AWS credentials. Dorbit, its storage provider and the selected GPU host must be trusted with your data. The host can read or copy staged files. Optional provider staging has a [separate lifetime and deletion API](MANAGED_RUNS_REFERENCE.md).

Dorbit keeps submitted inputs available through eligible retries. Ordinary uploads enter cleanup at settlement, including cancellation. Retained uploads can survive settlement. Cleanup waits for existing borrowers to release their references. New Runs may reuse a retained version for up to 72 hours from upload creation. An already admitted Run must finish fetching those inputs within six days of the original upload session’s creation, including recovery attempts. Expired uploads release no further grants and cannot be reopened. Storage capacity is released after cleanup checks all versions and incomplete uploads, with a minimum 25-minute grace period for in-flight operations. Cleanup can take longer during outages. Output retention does not extend input storage.

## HTTP clients

For a new or existing UUID, `GET /runs/{run_id}/input-limits` reports `max_bytes`, `max_files` and `part_bytes` (zero for local storage). Send the ordered `inputs` array to `POST /runs/{run_id}/prepare`. For multipart upload include `part_sha256`, an array of base64-encoded binary SHA-256 checksums. Individual file digests remain lowercase hex. Keep the manifest unchanged across all retries.

A retained match can return `missing_parts: []` on a new ID. Skip part uploads and still call `seal-inputs`. For each returned `missing_parts` number, starting at one, call `POST /runs/{run_id}/input-parts/{number}` with `{"sha256": "<base64 checksum>"}`. PUT the raw part to the returned URL with its exact `Content-Length` and `x-amz-checksum-sha256`. Keep the Dorbit bearer key on Dorbit requests only. After all parts succeed, call `POST /runs/{run_id}/seal-inputs`, then `PUT /runs/{run_id}` with `project=true` and the identical file manifest. If prepare returns `missing` instead, follow the legacy file-digest upload protocol. See the [HTTP schema](openapi/gpu-lease.openapi.yaml).
