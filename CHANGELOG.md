# Changelog

## Unreleased

- Read per-account and shared Run limits from preview. Queued receipts include the current position and wait reason on updated servers.
- For one replay-safe Vast command, opt into restarting from the beginning with `restart_from_scratch=True` and `max_restarts`. Checkpoint recovery remains available.

## 0.2.0a12

- Pause direct GPU rentals and new direct SSH credentials. The SDK rejects direct acquisition and connection attempts locally with `direct_leases_disabled`. Use the original ID to [check or return an existing lease](README.md#existing-leases).
- The bundled Compute schema now lists Managed Runs only. Managed Runs debugging and Serving are unchanged.

## 0.2.0a11

- Remove Hyperstack and SaladCloud from Managed Runs. Direct leases continue to accept only Vast, RunPod and Lambda. Preview and submit now reject unsupported names before sending a request, even if the list includes another valid provider. Existing Runs remain readable by ID.

## 0.2.0a10

- Expose the existing `clouds` option directly on Managed Runs preview and submission. The bundled schema includes Hyperstack and SaladCloud for deployments and accounts that enable them. Direct leases are unchanged.

## 0.2.0a9

- Explain how to distinguish a provider-reported container exit from command failure and incomplete output delivery.

- Filter Managed Runs by host CPU and RAM, inspect eligible offers, and identify provider-reported node loss separately from command and output state.

- Document account-scoped S3 input reuse across Managed Runs, its fixed expiry and the shared deletion API for uploads and provider volumes. Existing multipart clients can reuse matching uploads on supported servers.
- Show how to interpret estimated input preparation, launch priority and verified GPU cache hits separately.

## 0.2.0a8

- Save final models and results together with `outputs`. On S3-enabled servers, stream verified downloads, choose retention, retrieve completed GPU pool tasks early and save larger periodic snapshots. Review the [transfer budget and migration guide](MANAGED_OUTPUTS.md) before submitting. Legacy `checkpoint_output` remains available.
- Managed Runs can now continue beyond the work estimate. Newly accepted Runs, including requests from older clients, may hold more credit and incur longer charges within the compute cap. Set `timeout_seconds` and check the preview before submission. See [time limits and checkpoint recovery](MANAGED_RECOVERY.md) for `max_restarts`, the optional Vast host-loss recovery policy.

## 0.2.0a7

- Queue up to 20 commands on one multi-GPU host. Use `gpus_per_command` to group GPUs and check command concurrency and duration in preview. Requires server support.
- Read logs for tasks 0–19 and inspect individual command results. Independent jobs can request up to four concurrent leases.

## 0.2.0a6

- Explain blocked offers with the lowest observed hourly price when other placement constraints match. Preview never raises an hourly limit.
- Show how to fix a leading `./` in a requirements path before uploading files.
- Update the bundled OpenAPI schema for the optional price diagnostic.

## 0.2.0a5

- Retry transient errors on identical upload parts and explain unavailable job outputs. An account-wide staging delete is never replayed automatically.
- Check that the requirements file is included before submitting a job. Use `setup` to install dependencies already in an image.
- Fix Git-style re-inclusion of nested files. A linked ignore file now stops the upload. Review `runs.preview_files(project)` before sending a project.
- Document batch estimates, per-lease charges, command durations and staging eligibility in the API reference.

## 0.2.0a4

- Request temporary storage near the GPU with `staging=True` and choose its retention period. Inspect verified reuse and estimated storage cost on supported accounts.
- List provider copies, delete one dataset across locations, or clear the account's copies. Compute billing stays separate.
- Update the training bases and SSH image example to initialize the optional storage mount. Existing images remain available.

## 0.2.0a3

- The Managed Runs guide and API reference now ship in English only. The Python and HTTP APIs are unchanged.

## 0.2.0a2

- Submit a GPU job or a group of commands through `Client.runs`. Managed Runs is available to invited users on the development API.
- Inspect project files locally, preview an estimate, upload inputs and reconnect with the same Run ID. Use the original ID and unchanged inputs for transport retries.
- Retrieve logs, verified outputs and checkpoints. Request an optional SSH debug window before submission.
- Added the direct lease example, withdrawn in 0.2.0a12.
- Existing direct Lease and Serving clients keep their APIs and default service URLs. Managed Runs examples select dev explicitly.
- The direct lease context retries a temporary HTTP error on release once. An unconfirmed release includes the lease ID in the exception notes.
- The package adds `pathspec` for project file selection. Use Python 3.11 or newer.

## 0.1.0

Initial Python client for GPU leases, SSH and Serving.
