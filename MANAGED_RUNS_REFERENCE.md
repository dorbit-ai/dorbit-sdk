# Managed Runs API reference

Dorbit Compute SDK 0.2.0a12 · Python 3.11+ · HTTP API 0.9.0 · dev

> **Server compatibility.** Shared queues, GPU groups, 20 commands and four independent leases require a server with queue support. Install this SDK checkout to read logs for task indices 8–19. Check for `command_parallelism` in a standard preview response before using the new options.

Use the Python SDK to submit GPU work to the Dorbit dev service and retrieve it later by UUID. This reference covers `Client.runs`, `Run` and SSH `Node`. Direct leases and inference endpoints have separate APIs.

[Client and authentication](#client) · [Preview and submission](#submit) · [Arguments · preview and submit](#parameters) · [Commands and budget](#job) · [Placement and parallelism](#placement) · [Project, image and setup](#environment) · [Outputs and retention](#artifacts) · [State, cancellation and deletion](#control) · [Logs and live debugging](#logs) · [Files and checkpoints](#files) · [Quote · runs.preview()](#quote) · [Receipt · run.status() and run.wait()](#receipt) · [Recovery and errors](#recovery) · [HTTP endpoints](#http)

<a id="client"></a>

## Client and authentication

Submit a Run only if you agree to the [Dorbit terms for Managed Runs](https://dev.dorbit.ai/api/terms/managed-runs#dev) and any provider terms that apply to you. Review [provider terms and access information](https://dev.dorbit.ai/api/terms/cloud-providers#providers) for all services involved. You decide whether dev meets your confidentiality requirements for private code, weights and other data.

Any launch candidate can read your container image, even if another host runs the job. Dorbit and selected GPU hosts can read staged files. Keep keys out of source files, images, commands and logs.

```python
import os
from dorbit import Client

client = Client("https://dev.dorbit.ai/api", os.environ["DORBIT_API_KEY"])
runs = client.runs
```

<a id="fn-client"></a>

### `Client`

```text
Client(url: str, api_key: str, *, timeout: float = 30)
```

**Returns** `Client`

Use `https://dev.dorbit.ai/api` and an API key with the `leases` scope. The SDK appends `/compute/v1` if missing. `timeout` is a positive HTTP timeout in seconds. `client.runs` exposes a `Runs` instance.

<a id="fn-client-from_env"></a>

### `Client.from_env`

```text
Client.from_env()
```

**Returns** `Client`

Reads `DORBIT_API_KEY` (required) and `DORBIT_COMPUTE_URL`. The URL defaults to `https://dorbit.ai/api`. **Set the dev URL explicitly for Managed Runs.** A missing key raises `KeyError`.

<a id="submit"></a>

## Preview and submission

The following call obtains an estimate only. The three budget and runtime arguments are required even though Python groups them under `**options`.

```python
quote = runs.preview(
    command=["python", "-m", "torch.utils.collect_env"],
    image="dorbitai/run-base:pytorch-2.8.0-cu128-r2",
    expected_seconds=300,
    max_hourly_usd="1.50",
    max_total_usd="0.80",
)
```

<a id="fn-runs-preview_files"></a>

### `runs.preview_files`

```text
runs.preview_files(project, *, inputs=None)
```

**Returns** `dict`

Local only. Returns sorted `included` and `excluded` paths after ignore and safety rules. Excluded directories appear once. Inspect the list before uploading. Symlink project roots and duplicate paths raise `ValueError`.

<a id="fn-runs-preview"></a>

### `runs.preview`

```text
runs.preview(
    command=None, *, commands=None, inputs=None, project=None, image=None,
    setup=None, requirements=None, env=None, debug_seconds=None,
    checkpoint_output=None, checkpoint_retention_seconds=None,
    output_retention_seconds=None, expected_output_bytes=None, name=None,
    clouds=(), **options
)
```

**Returns** `dict`

Free. Sends commands, `env` and input names, sizes and SHA-256 hashes. Omits file contents, `secrets` and `registry_auth`. For credentials, only presence flags (`has_secrets` and `has_registry_auth`) are sent to preview. These are preview-only fields. Private tags resolve at submission. If the budget cannot cover a lease, the call can raise `DorbitError` (400, `no_affordable_plan`). A successful response can still contain an `admission_blocker`. See [arguments](#parameters) and [quote fields](#quote).

<a id="fn-runs-submit"></a>

### `runs.submit`

```text
runs.submit(
    command=None, *, commands=None, inputs=None, run_id=None, project=None,
    image=None, setup=None, requirements=None, env=None, debug_seconds=None,
    checkpoint_output=None, checkpoint_retention_seconds=None,
    output_retention_seconds=None, expected_output_bytes=None, name=None,
    clouds=(), **options
)
```

**Returns** `Run`

**Authorizes spending.** Uploads inputs and returns a handle after acceptance (HTTP 202). The server continues if the client exits. Save `run.id`. On a connection error, [check the original ID](#recovery) before retrying. See [arguments](#parameters).

<a id="fn-runs-get"></a>

### `runs.get`

```text
runs.get(run_id)
```

**Returns** `Run`

Builds a local handle from a UUID or its string form. Invalid UUIDs raise `ValueError`. Call `run.status()` to check existence and ownership.

<a id="fn-runs-list"></a>

### `runs.list`

```text
runs.list()
```

**Returns** `list[dict]`

Returns this account’s Runs, newest first by creation time. Summaries omit job details (`items=[]`). Use `runs.get(row["id"]).status()` for details.

### Provider staging

```python
copies = runs.list_staging()["copies"]
for copy in copies:
    print(copy["staging_id"], copy["provider"], copy["expires_at"], copy["state"])
```

| Method | Effect |
| --- | --- |
| `runs.list_staging()` | Returns a dictionary with `copies` and `charged_usd` for this account. Several copies can share a `staging_id`. |
| `runs.delete_staging(staging_id)` | Revokes that dataset at every location. Accepts a UUID or UUID string. Returns only matching copies. Unknown, already removed and inaccessible IDs return an empty list of copies. |
| `runs.clear_staging()` | Revokes **all** retained S3 projects and provider copies for this account. Returns the affected inventory. |

A successful deletion response blocks new reuse of that generation. A Run that already reserved the inputs can finish. Physical cleanup waits for active references, in-flight transfers and GPU detachment. Poll `list_staging()` until the ID disappears. Retrying deletion by ID cannot remove a fresh generation. Outputs and checkpoints have independent lifetimes.

#### Two transfers, one flag

On enabled accounts, `staging=True` allows Dorbit to keep two kinds of copies. Both are optional. Use `runs.list_staging()["copies"]` to see which ones exist.

| Inventory provider | What Dorbit can reuse | How to confirm it |
| --- | --- | --- |
| `s3` | The **entire uploaded project**, including small source files. A new Run on the same account must match every relative path, size, file digest and packed part checksum. | Run-level `reused_input_bytes` counts data the SDK skipped uploading. |
| `vast` or `runpod` | Verified large files near an eligible GPU. The smaller source files may change. | A job reports `cache_outcome="hit"` and `verified_cache_bytes`. |

With `staging=False`, Dorbit skips GPU volumes and creates no new retained S3 copy. An identical submission can still read an existing S3 copy. The SDK reads local files to check their contents on each submission. A different project triggers a new multipart upload, even if the large files still match a GPU volume. For an independent transfer test, use a new dataset or delete its staging ID first.

**S3 lifetime.** A new retained project's clock starts at submission. Reusing the upload does not reset it. The earlier of the requested deadline and 72 hours from the start of the upload applies. Check `input_expires_at` on the original submitted Run or `expires_at` in the inventory. Preview can report `staging.s3_max_retention_seconds` as an upper bound. Retention is subject to available capacity. Retiring the original Run stops new reuse of its upload. Use `delete_staging` to revoke all matching S3 projects and provider copies together. See [upload lifetime and limits](MANAGED_INPUTS.md).

**Runtime.** For a writable staging mount, use the `r2` training bases or a derivative that preserves the Dorbit entrypoint. Earlier images may fall back to normal transfer. See the [training image instructions](examples/training-image/README.md) and [runnable staging example](https://github.com/dorbit-ai/dorbit-run-examples/blob/main/STAGING.md).

**Eligibility and placement.** Ask your Dorbit contact to enable provider staging. Each volume belongs to one account and one dataset. On enabled accounts, set `staging=True` for each Run with `project`. Files of at least 1 MiB must together reach 32 MiB. Their relative paths, sizes and SHA-256 values must match within your account. A staging ID covers the matching set of large files across projects. Deleting the ID removes those copies for all projects in the account that share the set. Changes to smaller code files can reuse the same dataset. Debug sessions skip this optimization. Credentialed Runs are eligible under the same account and dataset checks. Jobs on eligible Vast machines or RunPod Secure Cloud data centers can prefer an existing copy within price, hardware and location constraints. Another eligible location may retain a new copy after an ordinary transfer. Storage limits, eviction, busy volumes or unavailable capacity may prevent a hit. The cache stores AES-GCM encrypted chunks of verified project inputs. Only the selected host receives decryption keys. The service checks expiry, revocation, owner, borrower and volume identity before key release. A compromised host can modify the volume or copy plaintext during use. See the [trust boundary](MANAGED_DEBUG.md#understand-the-trust-boundary).

**Provider volume lifetime and cost.** The selected copy's clock restarts on a verified write or hit. The new duration can shorten or extend it, even when the job is still running. A preview or a miss leaves other copies unchanged. `expires_at` and `last_used_at` are Unix seconds. Inventory includes `bytes`, `hits`, `in_use`, `storage_gb`, `monthly_usd`, `estimated_elapsed_usd` and `estimated_remaining_usd`. Values can be null during creation and cleanup. `unconfirmed` means the provider has yet to confirm an allocation. The preview's `staging` object estimates one retention period at the maximum allowed rate. A copy can stay attached beyond expiry until the Run finishes. The estimate covers the requested interval only. During this trial, `storage_billing="no_charge"` means storage is free and does not count toward `max_total_usd`. `charged_usd` in the staging object is zero and compute billing is separate.

**If no data is eligible.** The preview can include `staging.ineligible_reason`. If the dataset exceeds provider volume capacity (`provider_volume_capacity`), S3 reuse can still work. Use a project (`project_required`) with enough large files (`below_size_threshold`), request access (`account_not_enabled`), or expect an ordinary transfer during debugging (`debug_session`). Preview omits credentials and cannot verify GPU Python dependencies. Staging requires working AES-GCM support from `cryptography` before setup. The helper checks `python3`, `/usr/bin/python3` and `/opt/conda/bin/python3` in isolated mode (Python 3.9 or newer). Missing encryption support or an invalid copy causes an ordinary transfer to the GPU. `unchecked` can include `image_runtime_compatibility` because resolving an image does not run its entrypoint or verify SSH access.

**Scheduling.** A multi-host launch can favor an eligible stable Vast machine with a matching provider copy. This respects device, location, probe and budget constraints. For a single launch, predicted startup and input preparation contribute to ranking. Among ready candidates, Dorbit can favor a shorter remaining transfer or restore. It does not wait solely for a cached machine. A different host may win.

In `choices[]` and `items[].choice`, optional `input_seconds` and `ranking_seconds` predict input preparation and total startup through input preparation, excluding your setup command. `transfer_basis` distinguishes S3 transfer (`s3_history`, `s3_probe`, `s3_estimate`) from local restore (`restore_history`, `restore_estimate`). `local_input_bytes` is the amount potentially available. `saved_candidate` indicates eligibility for priority. These are pre-launch estimates. To confirm reuse, inspect the actual transfer result.

**Verify a hit.** `preview()["staging"]["available_copies"]` counts idle provider volumes matching the dataset and selected providers. S3 uploads are excluded. It excludes RunPod when explicit country or region restrictions prevent mounting. The preferred location may have no eligible GPU. Only `items[i]["cache_outcome"] == "hit"` confirms reuse. Other outcomes include `off`, `unavailable`, `seeded`, `seed_failed` and `restore_failed`. Compare `verified_cache_bytes`, `transferred_bytes` and `stage_seconds`. The optional `items[i]["staging"]` holds `staging_id`, `provider`, `expires_at`, `estimated_added_retention_usd` and `charged_usd`. The estimate counts only newly added time for that copy, using a 30-day month. Actual storage may last longer during active use or cleanup.

<a id="parameters"></a>

## Arguments · preview and submit

Choose `command` or `commands` and supply `expected_seconds`, `max_hourly_usd` and `max_total_usd`. Only `command` can be positional. Pass options directly as keywords, e.g. `max_parallel=1`. `run_id` belongs only to `submit`. Defaults below include server defaults.

**Two independent controls.** With `max_parallel=1, max_launch_width=3` only one independent job runs at a time. Dorbit may try up to three Vast hosts concurrently for its lease. Only the selected host runs that job.

### Queue five experiments on two GPUs

```python
job = dict(
    project="./training",
    commands=[["python", "train.py", "--seed", str(i)] for i in range(5)],
    setup="python -m pip install -r requirements.txt",
    outputs=["results/"],
    gpu_count=2,
    expected_seconds=300,
    max_hourly_usd="3.00",
    max_total_usd="5.00",
)
plan = client.runs.preview(**job)
print(plan["command_parallelism"], plan["estimated_waves"])  # 2 3
```

One setup prepares the shared directory. Save each command's results under a distinct path such as `results/<seed>/`. Dorbit gives each command its original zero-based `DORBIT_TASK_INDEX`. The first two commands start on separate GPUs. Whichever GPU becomes free first takes command 2. Each command sees only its assigned GPU group through `CUDA_VISIBLE_DEVICES`. With four GPUs and `gpus_per_command=2`, each of the two workers can launch a two-GPU program.

After reviewing the quote, `run = client.runs.submit(**job)` starts paid work. Use `run.logs(0, task=4)` for the fifth command and `run.download_outputs("saved", index=0)` for the shared results. The pool shares one job’s output limits. This example collects `results/` after all commands finish. To [save each command’s files as it finishes](MANAGED_OUTPUTS.md#save-results-during-a-gpu-pool-run), select `outputs=["tasks/{task}/"]` and write to `DORBIT_OUTPUT_DIR`. Setup runs once per host attempt. A nonzero exit fails the Run but other commands can still finish. Check `run.status()["items"][0]["tasks"]` and available partial outputs. A cancelled, expired or lost lease may leave commands unstarted or their outcome unknown. Check the receipt before resubmitting. The service does not replay an uncertain dispatch.

<a id="job"></a>

## Commands and budget

| Argument | Type | Default | Behavior and limits |
| --- | --- | --- | --- |
| `command` | `str / list[str] / tuple` | — | One command. Pass literal arguments as a sequence. Only pass trusted strings, which run under `sh -ec`. Choose exactly one of `command` and `commands`. |
| `commands` | `list / tuple` | — | 1–20 commands, each in the form above. Each argv has 1–128 strings of up to 8,192 characters each, without NUL. The executable must be nonempty. |
| `expected_seconds` | `int` | **Required** | 1–86,400 seconds per command. On a shared host, Dorbit multiplies the estimate by `estimated_waves`. Work can continue beyond the estimate. |
| `timeout_seconds` | `int` | `None` | 1–86,400 seconds from setup through execution per independent job or entire shared pool. Restart downtime counts against the original deadline. Initial provisioning, input staging, output transfer and cleanup are separate. |
| `max_restarts` | `int` | `0` | Set 1 or 2 for [automatic recovery](MANAGED_RECOVERY.md). Requires one replay-safe command, `clouds=["vast"]`, no SSH debugging and either a periodic `checkpoint` or `restart_from_scratch=True`. A single command may use multiple GPUs. |
| `restart_from_scratch` | `bool` | `False` | Allow replay of setup and the entire command from the original inputs. Requires `max_restarts` of 1 or 2. Omit `checkpoint` when using this option. |
| `max_hourly_usd` | `str` | **Required** | Maximum hourly rate for one lease, e.g. `"1.50"`. For a multi-GPU host budget for all GPUs together. |
| `max_total_usd` | `str` | **Required** | Aggregate compute spending limit across all jobs and replacement attempts. Both USD limits take positive decimal strings with at most six integer digits and two decimal places. Allow for the lease reservation. |
| `run_id` | `UUID / str` | `uuid4()` | `submit` only. Save a UUID before sending. Use the same ID and identical inputs and options to retry an interrupted submission. A new ID can start another paid Run. |
| `name` | `str` | `None` | Display label, 1–128 characters. No control characters or blank names. It does not identify retries. |

**Automatic extension can increase your initial hold.** Dorbit reserves additional lease time up front within the compute budget, including for new requests from older clients. Without an explicit timeout the extension can add up to 86,400 seconds per fresh lease. A stalled job can spend the full budget. Check the preview, and set `timeout_seconds` if you need an earlier cutoff. Actual lease expiry, staging delays and the output transfer window can shorten the available time. Early release refunds unused credit after settlement. See [time limits and recovery](MANAGED_RECOVERY.md).

<a id="placement"></a>

## Placement and parallelism

| Argument | Type | Default | Behavior and limits |
| --- | --- | --- | --- |
| `max_parallel` | `int` | `3` | 1–4 independent jobs at once in this Run. The budget may reduce actual concurrency. Use 1 to allow serial reuse of a compatible lease and setup. A separate Run ID cannot inherit that live environment. |
| `max_launch_width` | `int` | `None` | 1–3 simultaneous Vast startup candidates per new lease, capped by the server. Omit to use the server limit. A width of 1 still permits sequential replacements. |
| `gpu_count` | `int` | `1` | 1–8 GPUs on one machine. With 1, each command is an independent job. With N > 1, one launcher can use all GPUs. Multiple commands share one setup, directory and lease. Each free GPU group takes the next queued command. Use distinct output paths. |
| `gpus_per_command` | `int` | Automatic | GPUs per command on a shared host. Defaults to 1 for multiple commands. Must evenly divide `gpu_count`. Supply at least one command per GPU group to avoid paying for unused GPUs. A single launcher always gets all GPUs. |
| `startup_premium_pct` | `int / "fastest"` | Automatic | 0–1,000% premium over the lowest eligible job estimate to favor faster startup. Default 70 for up to 300 seconds of estimated work per lease, otherwise 5. On a shared host this includes all estimated waves. `"fastest"` removes this relative limit. Absolute caps remain in force. |
| `require_full_probe` | `bool / "consecutive"` | Automatic | Require a passing full host probe, or consecutive passes with `"consecutive"`. Defaults to `True` for `clouds=["vast"]` alone, otherwise `False`. |
| `clouds` | `list[str] / tuple` | `()` | Up to 3 providers from `vast`, `runpod`, `lambda`. An empty list or tuple uses the server defaults. |
| `models` | `list[str]` | `[]` | Up to 32 distinct canonical GPU keys such as `RTX5090_PCIE_32GB`. |
| `countries` | `list[str]` | `[]` | Up to 64 two-letter uppercase country codes such as `US`. |
| `regions` | `list[str]` | `[]` | Up to 64 provider region names. |
| `min_cpu_cores` | `int` | `0` | Minimum allocated virtual CPUs per host, 0–4,096. This does not guarantee dedicated physical cores or CPU speed. |
| `min_ram_gib` | `int` | `0` | Minimum allocated system RAM per host in GiB, 0–65,536. Distinct from GPU memory. |
| `min_vram_gib` | `int` | `1` | Minimum memory per GPU, 1–4,096 GiB. |
| `min_disk_gib` | `int` | `0` | Minimum disk space, 0–65,536 GiB. If the inputs or `expected_output_bytes` reach 8 MiB, Dorbit also requires the combined input and estimated output size rounded up to GiB plus 1 GiB. Multiple independent single-GPU commands count two input copies. Allow extra space for dependencies, snapshots and scratch files. |

### Choose a cloud

Set `clouds=["vast"]` to request only Vast. With several names, Dorbit can choose any eligible provider on the list. Order gives no priority. Use a separate preview per provider to compare offers for the same command.

```python
from dorbit import DorbitError

job = dict(
    command=["nvidia-smi", "-L"],
    image="dorbitai/run-base:pytorch-2.8.0-cu128-r2",
    expected_seconds=30,
    timeout_seconds=60,
    max_hourly_usd="1.50",
    max_total_usd="1.00",
)
for provider in ("vast", "runpod"):
    try:
        quote = runs.preview(**job, clouds=[provider])
    except DorbitError as exc:
        print(provider, exc.status, exc.code)
        continue
    print(provider, quote["compatible"], quote["wait_reason"], quote["choices"])
# After checking a matching quote, submit one paid Run explicitly.
# run = runs.submit(**job, clouds=["vast"])
```

On dev, the default pool is Vast and RunPod. Lambda requires a deployment that enables it. Managed Runs and direct leases accept the same provider names. An unsupported name invalidates the entire request, even when other names are valid. A valid provider can still have no eligible offers. Check `admission_blocker`, the GPU model and the credit hold before submitting. The selected provider appears in `items[].choice.provider` when available.

Review all eligible providers, including possible replacements. The `clouds` filter applies to GPU placement. Storage for uploads, staging and backups can involve other services. Automatic restart from checkpoints requires Vast. Provider-local input volumes are available only on eligible Vast and RunPod hosts. See [input reuse](#parameters) for the separate S3 upload cache.

### Choose a host for a longer batch

```python
job = dict(
    command=["python", "train.py"],
    project="training",
    clouds=["vast"],
    models=["RTX5090_PCIE_32GB"],
    min_cpu_cores=8,
    min_ram_gib=32,
    expected_seconds=10800,
    startup_premium_pct=5,
    max_hourly_usd="0.60",
    max_total_usd="2.50",
)
quote = client.runs.preview(**job)
print(quote["host_rejections"])
for offer in quote["choices"]:
    print(offer.get("cpu_cores"), offer.get("ram_gib"), offer["hourly_usd"])
# Submit separately after checking availability and the credit hold.
# run = client.runs.submit(**job)
```

Both minimums apply to each allocated host. Commands on the same host share its capacity. Zero disables a minimum. A positive minimum excludes offers with unknown capacity. RunPod offers without per-Pod CPU or RAM values cannot satisfy the corresponding minimum. Dorbit checks visible CPU and memory limits again before dispatch. If capacity cannot be verified or is too low, Dorbit does not start your command on that allocation. A host rented for this check can still incur compute charges. In `choices[]` and `items[].choice`, `cpu_cores` and `ram_gib` are whole units rounded down from the offer and omitted if unknown. `host_rejections` counts exclusions by the first failing requirement. Its optional keys are `cpu_unknown`, `cpu_insufficient`, `ram_unknown` and `ram_insufficient`. Other filters may also eliminate offers.

The price cap in this example can leave no eligible offers. For a three-hour estimate the default startup premium is 5%. Set it to 0 to favor the lowest eligible cost estimate. A new search after a failed launch can have a different price floor. The hourly cap still applies.

<a id="environment"></a>

## Project, image and setup

| Argument | Type | Default | Behavior and limits |
| --- | --- | --- | --- |
| `project` | `str / Path` | `None` | Local directory. Up to 4,096 files, a 768 KiB compact manifest and 64 GiB total with object storage, including `inputs`. The local storage fallback accepts 320 MiB. See [input limits and retries](MANAGED_INPUTS.md). |
| `staging` | `bool` | `False` | Allow retention of the full S3 upload and verified large files near the GPU for later Runs. Requires a supporting deployment and account. |
| `staging_retention_seconds` | `int` | `86400` | 60–604800 seconds. Fixed S3 deadline, capped by input lifetime. Each verified GPU volume use resets that volume’s deadline. Requires `staging=True`. |
| `inputs` | `dict[str, bytes]` | `None` | Relative paths mapped to in-memory bytes. The SDK automatically uses the project protocol above 64 MiB or 128 files. The same overall project limits apply. Use unique paths that do not overlap. |
| `image` | `str` | `None` | Public Docker Hub or GHCR tag, e.g. `dorbitai/run-base:pytorch-2.8.0-cu128-r2`. Resolved separately at preview and submit. Choose either this or `runtime_image`. |
| `runtime_image` | `str` | `None` | Pin an image with `repository@sha256:` followed by 64 lowercase hex digits. Use a compatible Linux/amd64 image with the Dorbit SSH service. |
| `requirements` | `str` | `None` | Relative file in the uploaded project or inputs. Use `requirements="requirements.txt"`. Remove a leading `./` if you get `Unsafe relative file path`. Missing or excluded files raise `ValueError` locally. Runs `python -m pip install -r FILE`. Choose at most one of `requirements`, `setup` and `setup_command`. |
| `setup` | `str / list[str] / tuple` | `None` | Runs before training as a separate process within the lease. Same syntax as `command`. Use `env` for variables needed by both processes. |
| `setup_command` | `list[str]` | `[]` | Raw setup argv, up to 128 arguments. |
| `env` | `dict[str, str]` | `None` | Up to 32 non-secret pairs sent even on preview. Names match `[A-Za-z_][A-Za-z0-9_]{0,63}`. Avoid `DORBIT_*`, `CUDA_VISIBLE_DEVICES` and credential names or suffixes. Values ≤4,096 UTF-8 bytes without NUL. |
| `secrets` | `dict[str, str]` | `{}` | Up to 16 credentials named `[A-Z][A-Z0-9_]{0,63}_(TOKEN\|SECRET\|PASSWORD\|KEY)`. Values 1–4,096 UTF-8 bytes without NUL. Credentials disable SSH and suppress logs by default. |
| `registry_auth` | `dict[str, str]` | `None` | Image pull credentials with `username` and `password`. Use a pinned image and short-lived repository-scoped read token. Caps simultaneous launch width at one per lease. Sequential hosts can still read the image and pull token. SSH is disabled. Logs require explicit opt-in. Keep credentials out of image layers. See [host access](MANAGED_DEBUG.md#understand-the-trust-boundary). |
| `redacted_logs` | `bool` | `False` | Enable literal credential filtering and encrypted GPU capture for trusted credentialed jobs. All credentials, including registry username, must be 4–4096 UTF-8 bytes. See [limitations](MANAGED_DEBUG.md#protect-credentials-and-private-inputs). |
| `debug_seconds` | `int` | Off | 1–600. One host, including multi-GPU pools, without credentials or automatic restarts. Enables SSH during execution and reserves extra **billable time on failure**. Success releases normally. |

`.gitignore`, `.dorbitignore` and built-in safety rules affect project selection. Use `preview_files` to check the selected files. Only rules in the selected project tree apply. Linked ignore files are rejected. Use portable relative paths up to 256 characters with ASCII letters, digits and `._+/-`. Avoid empty, `.` or `..` components.

For large projects, keep the files on disk. The SDK streams the selected files and resumes verified multipart uploads with the same UUID. A pending S3 upload expires after 24 hours. See the [input limits](MANAGED_INPUTS.md) for the effect of revoking a retained upload. Local uploads expire after one hour. Ordinary S3 inputs enter cleanup at settlement. With staging enabled, a retained S3 upload and a GPU volume can have different deadlines. See [large project uploads](MANAGED_INPUTS.md) and the [runnable example](examples/large_inputs.py).

<a id="artifacts"></a>

## Outputs and retention

| Argument | Type | Default | Behavior and limits |
| --- | --- | --- | --- |
| `outputs` | `list[str]` | `[]` | Up to 64 disjoint relative paths. End a directory with `/`. Include final models and checkpoints here. Up to 512 regular files per job. The literal `tasks/{task}/` enables early collection in a multi-GPU pool with at least two commands. |
| `output_retention_seconds` | `int` | `None` | 3,600–604,800 seconds for all `outputs`, starting when settlement begins. Omit for 86,400 seconds. Setting this explicitly reserves at least 600 seconds for transfer, even at the default retention. |
| `expected_output_bytes` | `int` | `None` | Estimated total bytes per independent job, from 0 through `max_output_bytes_per_job`. Use the combined estimate for a shared pool. A positive estimate reserves extra time for hashing and transfer. |
| `checkpoint` | `str` | `None` | Periodically save one file for recovery. Replace it atomically. S3 snapshots require a filesystem that supports hard links. The latest verified snapshot expires 24 hours after settlement starts. |
| `checkpoint_output` | `str` | `None` | Legacy final file, up to 512 MiB per job, up to four independent jobs. Keep its path separate from `outputs`. Use `run.download_checkpoint()`. |
| `checkpoint_retention_seconds` | `int` | `None` | 86,400–604,800 seconds from the start of settlement, only for `checkpoint_output`. Omit for 86,400 seconds. |

Both `output_retention_seconds` and `expected_output_bytes` require nonempty `outputs` and an S3-enabled server. Either conflicts with `checkpoint_output`. You can continue using `checkpoint_output` alongside disjoint output paths if you omit both new options.

Check `output_backend` in preview. With `"s3"`, **each job** can save up to the smaller of 64 GiB and 128 GiB divided by `jobs`. A periodic snapshot can use the smaller of 8 GiB and 32 GiB divided by `jobs`. With `"inline"`, the caps are 16 MiB for the job’s outputs and 4 MiB for a snapshot. A missing requested output prevents success even after exit 0. Check `items[].missing_outputs` and download available files before expiry, including during settlement. See [capacity, transfer time and migration](MANAGED_OUTPUTS.md).

<a id="control"></a>

## State, cancellation and deletion

<a id="fn-run-status"></a>

### `run.status`

```text
run.status()
```

**Returns** `dict`

Fetches one [receipt](#receipt) for `run.id` (UUID). Fields depend on progress. A missing Run raises `DorbitError` with code `run_not_found`.

<a id="fn-run-wait"></a>

### `run.wait`

```text
run.wait(*, timeout=None, interval=3)
```

**Returns** `dict`

Polls until `completed`, `failed` or `cancelled`. Check `state` even when this returns normally. Positive `interval` and optional nonnegative `timeout` are in seconds. `TimeoutError` stops local polling only. Without a timeout, five consecutive transient polling failures raise the last `DorbitError` or `httpx.TransportError`. With a timeout, polling retries transient failures until the deadline. Other HTTP errors raise immediately.

<a id="fn-run-cancel"></a>

### `run.cancel`

```text
run.cancel()
```

**Returns** `dict`

Requests a stop (HTTP 202). File collection can be interrupted. Wait for a terminal state and check `cleanup` and `billing` before treating charges as final.

<a id="fn-run-retire"></a>

### `run.retire`

```text
run.retire()
```

**Returns** `dict`

**Irreversible.** After settlement, removes access to status and saved files and permanently retires the ID. S3 deletion runs asynchronously. A previously issued URL can remain usable until it expires or the object is deleted. Returns `id` and `state="retired"`. An active Run raises `DorbitError` with code `run_active`. Download required files first.

<a id="logs"></a>

## Logs and live debugging

`index` selects an independent job. `task` selects a command within it. Both start at 0. With two independent jobs use `run.logs(1)` for the second. With two commands sharing one host use `run.logs(0, task=1)`.

<a id="fn-run-logs"></a>

### `run.logs`

```text
run.logs(index=0, *, stream='stdout', task=0, attempt=None)
```

**Returns** `str`

UTF-8 snapshot of `stdout` or `stderr`. Set `task=-1` for setup. Each stream retains a rolling window of up to 2 MiB. Use a zero-based `attempt` to read a previous dispatch. The default selects the current attempt. Truncation or a missing final snapshot emits a `RuntimeWarning`. Logs expire 24 hours after settlement starts or at early retirement. Credentialed Runs require `redacted_logs=True` and never include `log_tail`.

<a id="fn-run-follow_logs"></a>

### `run.follow_logs`

```text
run.follow_logs(index=0, *, stream='stdout', task=0, interval=2, timeout=None, offset=0, cursor=None)
```

**Returns** `Iterator[str]`

Yields new text chunks, possibly splitting lines, until the stream closes. Polling retries transient disconnects. Use the byte offset and cursor from `log_page` to reconnect to the same dispatch. During live following an automatic restart issues a warning and tracking resumes at the start of the newer attempt. Check settlement separately.

<a id="fn-run-log_page"></a>

### `run.log_page`

```text
run.log_page(index=0, *, stream='stdout', task=0, offset=0, cursor=None, attempt=None)
```

**Returns** `dict`

Read up to 256 KiB of `data` as bytes. HTTP uses base64. The response includes `size`, `offset`, `next_offset`, `end_offset`, `attempt`, `cursor`, `truncated`, `complete` and `final_snapshot`. Persist `next_offset` and `cursor` after processing each page. The cursor identifies one Run, attempt, job, task and stream. A mismatched cursor or offset past the end returns HTTP 409 (`log_reset`). An evicted prefix sets `truncated` and advances `offset` to the earliest retained byte. Drain through `end_offset` even when `complete` is true. A false `final_snapshot` at completion means the tail may be missing. See [reader example](MANAGED_DEBUG.md#resume-reading).

<a id="fn-run-connect"></a>

### `run.connect`

```text
run.connect()
```

**Returns** `ContextManager[Node]`

Use `with run.connect() as node:` during a debug-enabled Run or its failure window. Each connection uses a fresh in-memory key and short-lived certificate. The gateway rechecks the Run, lease and deadline while connected. Each SSH user has unrestricted access to every command on the host. Closing SSH leaves the Run active.

<a id="fn-node-run"></a>

### `node.run`

```text
node.run(
    argv: Sequence[str], *, input: bytes = b'', check: bool = True, timeout:
    float | None = None
)
```

**Returns** `CompletedProcess[str]`

Execute an argv sequence over SSH. Read `stdout`, `stderr` and `returncode`. A nonzero exit with `check=True` raises `CalledProcessError`. A command timeout can raise `TimeoutExpired`.

<a id="fn-node-shell"></a>

### `node.shell`

```text
node.shell()
```

**Returns** `int`

Open an interactive shell in a POSIX terminal and return the exit code. Use `node.run` in notebooks.

<a id="fn-node-upload"></a>

### `node.upload`

```text
node.upload(local_path: str | Path, remote_path: str)
```

**Returns** `None`

Copy a local file to a remote path over the open SSH connection.

<a id="fn-node-download"></a>

### `node.download`

```text
node.download(remote_path: str, local_path: str | Path)
```

**Returns** `None`

Copy a remote file to a local path while connected. Managed outputs remain accessible separately after disconnection.

<a id="files"></a>

## Files and checkpoints

<a id="fn-run-outputs"></a>

### `run.outputs`

```text
run.outputs(index=0)
```

**Returns** `dict[str, bytes]`

Read up to 16 MiB of verified files from `outputs` in memory, keyed by relative path. Includes final checkpoints selected through `outputs`. Excludes the separate legacy `checkpoint_output`. An empty manifest, a total above 16 MiB or a checksum mismatch can raise `ValueError`. For larger sets, use `download_outputs`.

<a id="fn-run-download"></a>

### `run.download`

```text
run.download(name, target, *, index=0)
```

**Returns** `Path`

Download one saved relative path, including a legacy final checkpoint. Use an existing trusted parent directory. Retry with the same target to resume. For S3 files the SDK reads byte ranges directly over HTTPS and refreshes short-lived signed URLs. After SHA-256 verification the file replaces the target atomically.

<a id="fn-run-download_outputs"></a>

### `run.download_outputs`

```text
run.download_outputs(target, *, index=0)
```

**Returns** `Path`

Download files in the current `outputs` manifest, preserving relative paths. Excludes `checkpoint_output`. The SDK warns if the Run is still active or reports missing files. An existing target raises `FileExistsError`. Use a trusted existing parent. For S3 downloads the SDK can reuse partial files and verified siblings on retry. It publishes the new directory only after all files in that manifest verify. See [interrupted downloads](MANAGED_OUTPUTS.md#resume-a-download).

<a id="fn-run-checkpoint"></a>

### `run.checkpoint`

```text
run.checkpoint(index=0)
```

**Returns** `bytes`

Read the most recent complete periodic snapshot into memory. It may lag training. If none is available, this raises `DorbitError` with code `output_not_found`. Snapshots over 4 MiB return HTTP 413 (`snapshot_too_large`).

<a id="fn-run-download_snapshot"></a>

### `run.download_snapshot`

```text
run.download_snapshot(target, *, index=0)
```

**Returns** `Path`

Save the latest verified periodic `checkpoint`, even during training. The SDK refreshes signed URLs for the same S3 version while available, verifies the SHA-256 digest and replaces the local file atomically. A previous version can stay pinned for up to 900 seconds. See [snapshot rotation](MANAGED_OUTPUTS.md#save-training-progress).

<a id="fn-run-download_checkpoint"></a>

### `run.download_checkpoint`

```text
run.download_checkpoint(target, *, index=0)
```

**Returns** `Path`

Download the legacy `checkpoint_output` in verified 4 MiB chunks. The same resume and replacement rules as `download` apply. Missing final metadata raises `ValueError`.

<a id="quote"></a>

## Quote · runs.preview()

| Field | Interpretation |
| --- | --- |
| `quoted_at` `valid_until` `binding` | Unix seconds. Prices are advisory for 30 s. Offers are checked again at acquisition. |
| `compatible` `admission_blocker` `wait_reason` | Check for matching offers and the reason a request might wait or be blocked. No capacity is reserved. |
| `lowest_observed_hourly_usd` | When `wait_reason` is `hourly_cap`, this is the lowest hourly price observed for an offer meeting the other placement criteria. A separate admission blocker takes precedence. Inventory can be partial. Wait or preview again with a higher `max_hourly_usd` if it fits your budget. The service never changes your cap. |
| `logs_enabled` `debug_allowed` | Whether the current options permit log capture and whether the job supports SSH. SSH still requires `debug_seconds` at submission. For credentialed Runs check `unchecked` for missing credential, image or GPU encryption checks. |
| `inventory_complete` `unchecked` | Coverage and checks still pending. An incomplete search cannot establish that no supply exists. |
| `choices` `resolved_image` | Candidate provider, model, hourly rate, probe, image hint and estimated job cost when known. The resolved image digest can be used to pin a later submission. |
| `estimated_total_usd` `initial_hold_usd` | Estimate based on the leading offer across jobs without reuse, or `None`. For batches, reserved time for the next job increases the hold and lease lifetime. The estimate excludes that idle allowance. The initial hold is the reservation for the first lease. Final charges appear in `charged_usd`. |
| `full_parallel_hold_usd` `all_fresh_hold_usd` | Reservation ceilings for requested concurrency and for every job using a fresh lease, respectively. |
| `input_bytes` `max_input_bytes` `max_input_files` | Total selected bytes, upload mode limit and maximum file count. |
| `input_transfer_seconds` `input_transfer_usd_at_hourly_cap` | Estimated transfer time and equivalent compute cost for one lease at the hourly cap, before billing rounding. |
| `output_backend` `max_output_bytes_per_job` `max_checkpoint_bytes` | `s3` or `inline` and the separate size limits for final outputs and each periodic snapshot. |
| `reserved_output_bytes` | Estimated S3 space to reserve across all jobs, including temporary and recovery snapshots. Independent of the transfer estimate. |
| `output_timeout_seconds` `estimated_transfer_capacity_bytes` `output_size_advisory` | Per-job transfer window, estimated bytes that fit and an optional reminder to set `expected_output_bytes`. S3 planning assumes 12 MiB/s including hashing. Actual throughput varies. |
| `output_retention_seconds` `max_checkpoint_output_bytes` `checkpoint_retention_seconds` | Retention of `outputs`, then the size limit and retention of the legacy final checkpoint. |
| `command_count` `jobs` `gpu_count` | Commands, independently scheduled jobs and GPUs per host. Multiple commands on a shared multi-GPU host form one job. |
| `command_parallelism` `gpus_per_command` | Planned concurrent commands and GPU group size. `max_parallel` controls independent jobs. GPU groups control concurrency within a shared host. |
| `estimated_waves` `expected_seconds_per_lease` | Number of groups assuming equal lengths, and expected work time used in the first lease quote. On a shared host this is the number of groups times `expected_seconds`, capped at the requested timeout. Startup, transfer and output collection are separate. |
| `lease_extension_seconds` `funded_runtime_seconds` | Extra time funded beyond the estimate and total planned work time including that extension. Unused startup time can provide additional slack within the requested timeout. |
| `max_parallel` `budget_parallelism` `budget_limited` | Requested parallelism bounded by job count, affordable fresh leases at once and whether budget restricts parallelism. |
| `launch_width` `lease_ttl_seconds` `reuse_estimate` | Planned launch width for a fresh lease, lease duration in seconds and potential reuse. `possible` depends on prior success and remaining lease time. |
| `retry_scope` `recovery_pricing` `startup_price_basis` | `retry_scope="none"` disables host replacement. With Vast, a failed host can be excluded and the next lowest eligible price can rise. Absolute price limits still apply. |

<a id="receipt"></a>

## Run queue

`runs.preview()` and queued `run.status()` receipts include `concurrency` on servers supporting queue reporting. Each count measures Runs, independently of GPUs, commands and launch width. Older servers may omit these fields.

| Fields in `concurrency` | Meaning |
| --- | --- |
| `user_running`, `user_limit` | Runs executing under your account and its simultaneous limit (default 4). |
| `environment_running`, `environment_limit` | All executing Runs and shared simultaneous limit (default 4). Both limits apply. |
| `user_admitted`, `user_admission_limit` | Your queued, running and cancelling Runs and admission limit (8). |
| `environment_admitted`, `environment_admission_limit` | The same counts across accounts and admission limit (32). |

Queued receipts report a one-based `queue_position` across all accounts. It is a snapshot. A user already at capacity may be skipped. `wait_reason` can be `user_concurrency_limit`, `environment_concurrency_limit` or `waiting_for_worker`. Preview can also report `user_admission_limit` or `environment_admission_limit`. At the admission limit the API returns HTTP 429 with `run_capacity`. Retry the same ID and unchanged request when capacity becomes available.

## Receipt · run.status() and run.wait()

| Field | Interpretation |
| --- | --- |
| `id` `state` `action` `reason` | UUID string, lifecycle state, recommended action and optional reason. See [recovery](#recovery) before repeating a command. |
| `billing` `cleanup` `charged_usd` | Billing can be `not_started`, `potentially_billable` or `settled`. Confirm a terminal state, `cleanup="confirmed"` and `billing="settled"` before reporting a final cost. |
| `items` | Per-job details. Use job `index` starting at 0. One shared multi-GPU job has index 0. Optional fields may arrive later or remain absent. |
| `items[].tasks` | For a shared host, command results in submission order. Each entry includes `index` and `state`. Check `slot` (a zero-based GPU group), `cuda_visible_devices` (a list of device identifiers), `exit_code`, `reason` and `command_duration_seconds` when present. Live samples can lag. If a final receipt is lost, `observed_only: true` marks provisional results and unfinished tasks become `unknown`. Check artifacts before retrying. |
| `items[].choice` `items[].launch_width` `items[].retries` | Selected offer and probe history, startup width (0 for warm reuse) and recovery count. `recent_image_hint` signals past use. Cache hits are unverified. |
| `items[].scheduling` `items[].warm` `items[].shared_setup_reused` | Scheduling decision, lease reuse and actual setup reuse. Inspect each separately. |
| `input_expires_at` | Unix deadline for a pending input session or the reuse deadline of a submitted, retained S3 upload. |
| `reused_input_bytes` `items[].stage_seconds` | Bytes skipped by S3 project or local file reuse when available, and seconds spent preparing data on the GPU host. |
| `items[].ready_seconds` `items[].first_step_upper_seconds` `items[].first_step_done_upper_seconds` | Readiness and optional upper bounds for the first training step to start and finish. Readiness alone does not measure training start. |
| `lease_charges` | Settled compute charges by lease, in acquisition order. Each entry contains `charged_usd` and, when available, `billed_seconds` and `hourly_usd`. Jobs sharing a lease share one charge. Compute time from readiness to cutoff rounds up to full minutes. The charge is rounded to cents and capped by the hold. Use `charged_usd` for the final Run total. |
| `items[].command_seconds` `items[].command_limit_seconds` | Seconds from job start until dispatch, and the planned supervisor limit including setup. On recovery the original deadline can further shorten execution. |
| `items[].command_duration_seconds` | Execution time on the GPU host excluding setup and transfer. Reports the longest task for concurrent commands on one host. May be absent before completion. |
| `items[].infrastructure_reason` | Optional observation from the assigned runtime for an unknown command outcome or an incomplete output transfer. `container_exited` means Vast reported the container had exited. `node_lost` means the assigned instance was no longer usable. Neither identifies who caused the failure. |
| `items[].setup_exit_code` `items[].exit_code` `items[].failure_stage` `items[].missing_outputs` | A setup that ran successfully reports zero. A reused setup does not run again. Check setup and command exit codes, failure stage and uncollected files independently. Failed jobs can have usable files. |
| `logs_enabled` `workdir` `setup_workdir` `debug_until` | Log availability, project paths relative to the SSH home, and the failure inspection deadline in Unix seconds when applicable. |
| `items[].outputs` | Available relative paths mapped to `size` in bytes, `sha256` and, for S3 files, `storage="s3"`. A file can appear before the job or Run finishes. |
| `items[].tasks[].outputs_state` | For `tasks/{task}/`, `pending` during collection, `available` once the task’s files verify, or `incomplete` if collection cannot finish. Check the command exit separately. |
| `outputs_available` `outputs_expire_at` `outputs_expired` | Whether any selected files are available, their expiry in Unix seconds and whether the window closed. Retention can end before `wait()` returns. |
| `items[].checkpoint_at` `ancillary_expires_at` | Latest saved snapshot time when available, and expiry for periodic snapshots and logs, in Unix seconds. |
| `checkpoint_output_available` `checkpoint_expires_at` | Availability and expiry of the separate legacy final checkpoint. |

The underlying Lease may still report `node_lost` for either case. The provider observation can arrive after an earlier transfer or connection failure. Check for side effects before retrying an unknown outcome. Exit code 0 means the command reported success. It does not confirm output delivery. Inspect `missing_outputs` separately. See [checkpoint recovery](MANAGED_RECOVERY.md) for opt-in retries.

<a id="recovery"></a>

## Recovery and errors

After dispatch, automatic recovery requires explicit opt-in with `max_restarts`. Dorbit waits for confirmed host loss, cleanup and settlement before acquiring another machine. With `restart_from_scratch=True`, setup and the command run again from the original inputs. With `checkpoint`, Dorbit first restores the last verified snapshot to the same relative path. Both modes increment `DORBIT_RESTART_COUNT`. Setup must preserve the file. Your program must safely repeat work since the saved step. In checkpoint mode a second restart requires a new snapshot with different contents. A lost client connection or missing SSH reply alone cannot authorize a replay. An item can report `infrastructure_reason="host_offline"` when the provider also observed an outage and SSH reconnection repeatedly failed. Its command outcome can still be unknown.

Follow the same Run ID. Status can briefly return to `queued`. The service increments `restart_count` when it authorizes a replacement, even if dispatch fails. Check `restart_blocked` for a reason when recovery is refused. `recovery_not_dispatched` means an earlier attempt already reached dispatch. Verify external effects before retrying. See [recovery requirements and billing](MANAGED_RECOVERY.md).

For an HTTP error, catch `dorbit.DorbitError` and inspect `exc.status`, `exc.code`, `exc.param` and `str(exc)`. A failed training command usually appears in a receipt. The client can return normally.

| State or error | Interpretation |
| --- | --- |
| `uploading` `queued` `running` | Resume an interrupted upload by resending the same submission. For queued or running work, monitor the saved ID. |
| `cancelling` `settling` | Keep polling for cleanup and final billing. A stop request alone does not settle charges. |
| `completed` `failed` `cancelled` | All three terminate `wait()`. Check the receipt and retrieve available files before deciding to retry. |
| `outcome_unknown` `verify_before_retry` | When `action` asks for verification, inspect `unknown_indices` and external side effects first. `undispatched_indices` lists jobs confirmed to have missed dispatch. |
| `ValueError` `TypeError` `FileExistsError` | Check arguments, paths and checksums or choose a new output directory. Local errors can occur after a Run was accepted. |
| `ConnectionError` `TimeoutError` `httpx.TransportError` | Read `runs.get(saved_id).status()`. After a failed submission, retry only with the original UUID and identical content if needed. |
| `400` `no_affordable_plan` `invalid_value` | Check the hourly and total limits, estimated duration and placement filters. For invalid arguments, inspect `exc.param` when present. |
| `401` `403` | Check dev URL, key and `leases` scope. `logs_disabled` and `debug_disabled` describe Run settings. Changing credentials cannot enable those features on an existing Run. |
| `402` `insufficient_credits` | Available balance must cover concurrent Run limits. Wait for settlement or adjust the proposed budget. |
| `404` `run_not_found` `output_not_found` | Verify the account, UUID, job index and file availability. An expired file generally returns `output_not_found`. Check `outputs_expired` in the Run status. |
| `409` `run_conflict` `inputs_incomplete` `run_expired` | Check for changed settings or missing uploads. An ID retired by `retire()` cannot be reused. |
| `409` `output_storage_unavailable` | This request needs S3 output storage. Check the deployment before submitting. |
| `409` `snapshot_in_use` | A download still pins an older snapshot. Retry later. |
| `410` `snapshot_replaced` `outputs_expired` | Restart a replaced snapshot download from the latest version if available. A direct download grant may return `outputs_expired` when the retention window closes during signing. Expired files cannot be recovered via the API. |
| `413` `outputs_too_large` `snapshot_too_large` | Use `download_outputs()` or `download_snapshot()` to stream files. |
| `429` `output_capacity` | Wait for cleanup or retire settled Runs after saving their files. |
| `409` `debug_unavailable` `run_active` | Check that the debug window is open. Wait for settlement before retirement. |
| `410` `run_expired` | The input upload window closed. Check status before choosing a new UUID. |
| `429` `input_capacity` | Complete or cancel unused uploads. Releasing capacity can take at least 25 minutes for S3 cleanup. Retry with the original ID before its deadline. |
| `503` `inputs_unavailable` | Wait for input storage to recover, then retry the same UUID. |
| `410` `logs_expired` | Saved logs have expired. Check for diagnostic files you already downloaded. |
| `429` `run_capacity` `503` `runs_unavailable` | Back off before retrying. Verify the deployment supports Managed Runs. Keep the original ID on submission retries. |

<a id="http"></a>

## HTTP endpoints

Base URL is `https://dev.dorbit.ai/api/compute/v1`. Send `Authorization: Bearer <API_KEY>`. For request bodies, query parameters and errors see the [bundled OpenAPI YAML](openapi/gpu-lease.openapi.yaml) · [live dev OpenAPI JSON](https://dev.dorbit.ai/api/compute/v1/openapi.json)

For generated clients, select the bundled YAML or set the full base URL above explicitly.

The SDK converts `command` into `commands`, `setup` or `requirements` into `setup_command`, and local projects into file manifests with `project=true`. At the HTTP layer `inputs` contains `path`, `size` and `sha256`. The SDK transfers file bytes separately. See the [multipart input protocol](MANAGED_INPUTS.md#http-clients) and [direct output downloads](MANAGED_OUTPUTS.md#http-clients). A 202 response acknowledges a request. Poll the Run to learn the outcome.

| HTTP | Path | operationId | Success |
| --- | --- | --- | --- |
| `GET` | `/runs` | `listManagedRuns` | `200` |
| `GET` | `/runs/staging` | `listManagedStaging` | `200` |
| `DELETE` | `/runs/staging/{staging_id}` | `deleteManagedStaging` | `200` |
| `DELETE` | `/runs/staging` | `clearManagedStaging` | `200` |
| `POST` | `/runs/preview` | `previewManagedRun` | `200` |
| `GET` | `/runs/{run_id}/input-limits` | `getManagedInputLimits` | `200` |
| `POST` | `/runs/{run_id}/prepare` | `prepareManagedProject` | `200` |
| `POST` | `/runs/{run_id}/input-parts/{number}` | `signManagedInputPart` | `200` |
| `POST` | `/runs/{run_id}/seal-inputs` | `sealManagedInputs` | `200` |
| `PUT` | `/runs/{run_id}/files/{sha256}/parts/{index}` | `uploadManagedFile` | `200` |
| `PUT` | `/runs/{run_id}/parts/{index}` | `uploadManagedInput` | `200` |
| `PUT` | `/runs/{run_id}` | `submitManagedRun` | `202` |
| `GET` | `/runs/{run_id}` | `getManagedRun` | `200` |
| `DELETE` | `/runs/{run_id}` | `retireManagedRun` | `200` |
| `POST` | `/runs/{run_id}/cancel` | `cancelManagedRun` | `202` |
| `GET` | `/runs/{run_id}/checkpoints/{index}` | `getManagedCheckpoint` | `200` |
| `GET` | `/runs/{run_id}/outputs/{index}` | `getManagedOutputs` | `200` |
| `GET` | `/runs/{run_id}/logs/{index}` | `getManagedLogs` | `200` |
| `POST` | `/runs/{run_id}/access` | `issueManagedAccess` | `200` |
