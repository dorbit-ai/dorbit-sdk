# Managed Runs API reference

Dorbit Compute SDK 0.2.0a7 · Python 3.11+ · HTTP API 0.7.0 · dev

> **Server compatibility.** Shared queues, GPU groups, 20 commands and four independent leases require a server with queue support. Install this SDK checkout to read logs for task indices 8–19. Check for `command_parallelism` in a standard preview response before using the new options.

Use the Python SDK to submit GPU work to the Dorbit dev service and retrieve it later by UUID. This reference covers `Client.runs`, `Run` and SSH `Node`. Direct leases and inference endpoints have separate APIs.

[Client and authentication](#client) · [Preview and submission](#submit) · [Arguments · preview and submit](#parameters) · [Commands and budget](#job) · [Placement and parallelism](#placement) · [Project, image and setup](#environment) · [Outputs and retention](#artifacts) · [State, cancellation and deletion](#control) · [Logs and live debugging](#logs) · [Files and checkpoints](#files) · [Quote · runs.preview()](#quote) · [Receipt · run.status() and run.wait()](#receipt) · [Recovery and errors](#recovery) · [HTTP endpoints](#http)

<a id="client"></a>

## Client and authentication

The service and selected GPU hosts can read staged files. Use synthetic data on the dev service. Keep keys out of source files, images, commands and logs.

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
    checkpoint_output=None, checkpoint_retention_seconds=None, name=None,
    **options
)
```

**Returns** `dict`

Free. Sends commands, `env` and input names, sizes and SHA-256 hashes. Omits file contents, `secrets` and `registry_auth`. If the budget cannot cover a lease, the call can raise `DorbitError` (400, `no_affordable_plan`). A successful response can still contain an `admission_blocker`. See [arguments](#parameters) and [quote fields](#quote).

<a id="fn-runs-submit"></a>

### `runs.submit`

```text
runs.submit(
    command=None, *, commands=None, inputs=None, run_id=None, project=None,
    image=None, setup=None, requirements=None, env=None, debug_seconds=None,
    checkpoint_output=None, checkpoint_retention_seconds=None, name=None,
    **options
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
| `runs.clear_staging()` | Revokes **all** provider copies for this account. Returns the affected inventory. |

A successful deletion response stops reuse immediately. An active job keeps its current workspace. Remote cleanup waits for the GPU to detach and may take longer during an outage. Poll `list_staging()` until the ID disappears. Retrying a deletion by ID cannot remove a fresh generation of the same dataset. Deletion applies only to provider copies. The ordinary project upload, outputs and checkpoints have independent lifetimes. Retiring a Run leaves its reusable provider copies intact.

**Runtime.** For a writable staging mount, use the `r2` training bases or a derivative that preserves the Dorbit entrypoint. Earlier images may fall back to normal transfer. See the [training image instructions](examples/training-image/README.md) and [runnable staging example](https://github.com/dorbit-ai/dorbit-run-examples/blob/main/STAGING.md).

**Eligibility and placement.** Ask your Dorbit contact to enable provider staging. Each volume belongs to one account and one dataset. On enabled accounts, set `staging=True` for each Run with `project`. Files of at least 1 MiB must together reach 32 MiB. Their relative paths, sizes and SHA-256 values must match within your account. A staging ID covers the matching set of large files across projects. Deleting the ID removes those copies for all projects in the account that share the set. Changes to smaller code files can reuse the same dataset. Debug sessions, secrets and registry credentials disable this optimization. Jobs on eligible Vast machines or RunPod Secure Cloud data centers can prefer an existing copy within price, hardware and location constraints. Another eligible location may retain a new copy after an ordinary transfer. Storage limits, eviction, busy volumes or unavailable capacity may prevent a hit. Use only non-sensitive inputs. Jobs on a mounted volume can read and modify it.

**Lifetime and cost.** The selected copy's clock restarts on a verified write or hit. The new duration can shorten or extend it, even when the job is still running. A preview or a miss leaves other copies unchanged. `expires_at` and `last_used_at` are Unix seconds. Inventory includes `bytes`, `hits`, `in_use`, `storage_gb`, `monthly_usd`, `estimated_elapsed_usd` and `estimated_remaining_usd`. Values can be null during creation and cleanup. `unconfirmed` means the provider has yet to confirm an allocation. The preview's `staging` object estimates one retention period at the maximum allowed rate. A copy can stay attached beyond expiry until the Run finishes. The estimate covers the requested interval only. During this trial, `storage_billing="no_charge"` means storage is free and does not count toward `max_total_usd`. `charged_usd` in the staging object is zero and compute billing is separate.

**If no data is eligible.** The preview can include `staging.ineligible_reason`. Use a project (`project_required`) with enough large files (`below_size_threshold`), request access (`account_not_enabled`), or expect an ordinary transfer during debugging (`debug_session`). A preview omits credentials. Supplying secrets or registry credentials on submission disables staging. `unchecked` can include `image_runtime_compatibility` because resolving an image does not run its entrypoint or verify SSH access.

**Verify a hit.** `preview()["staging"]["available_copies"]` counts idle copies matching the dataset and selected providers. It excludes RunPod when explicit country or region restrictions prevent mounting. The preferred location may have no eligible GPU. Only `items[i]["cache_outcome"] == "hit"` confirms reuse. Other outcomes include `off`, `unavailable`, `seeded`, `seed_failed` and `restore_failed`. Compare `verified_cache_bytes`, `transferred_bytes` and `stage_seconds`. The optional `items[i]["staging"]` holds `staging_id`, `provider`, `expires_at`, `estimated_added_retention_usd` and `charged_usd`. The estimate counts only newly added time for that copy, using a 30-day month. Actual storage may last longer during active use or cleanup.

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

After reviewing the quote, `run = client.runs.submit(**job)` starts paid work. Use `run.logs(0, task=4)` for the fifth command and `run.outputs(0)` for the shared output directory. The 16 MiB output limit applies to the whole shared job. Setup runs once per host attempt. A nonzero exit fails the Run but other commands can still finish. Check `run.status()["items"][0]["tasks"]` and available partial outputs. A cancelled, expired or lost lease may leave commands unstarted or their outcome unknown. Check the receipt before resubmitting. The service does not replay an uncertain dispatch.

<a id="job"></a>

## Commands and budget

| Argument | Type | Default | Behavior and limits |
| --- | --- | --- | --- |
| `command` | `str / list[str] / tuple` | — | One command. Pass literal arguments as a sequence. Only pass trusted strings, which run under `sh -ec`. Choose exactly one of `command` and `commands`. |
| `commands` | `list / tuple` | — | 1–20 commands, each in the form above. Each argv has 1–128 strings of up to 8,192 characters each, without NUL. The executable must be nonempty. |
| `expected_seconds` | `int` | **Required** | 1–86,400 seconds per command. On one shared host, Dorbit multiplies this estimate by `estimated_waves` to reserve work time. Check the quoted lease duration for the time available, including setup. |
| `max_hourly_usd` | `str` | **Required** | Maximum hourly rate for one lease, e.g. `"1.50"`. For a multi-GPU host budget for all GPUs together. |
| `max_total_usd` | `str` | **Required** | Spending limit for the entire Run, including all jobs. Both USD limits take positive decimal strings with at most six integer digits and two decimal places. Allow for the lease reservation. |
| `run_id` | `UUID / str` | `uuid4()` | `submit` only. Save a UUID before sending. Use the same ID and identical inputs and options to retry an interrupted submission. A new ID can start another paid Run. |
| `name` | `str` | `None` | Display label, 1–128 characters. No control characters or blank names. It does not identify retries. |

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
| `clouds` | `list[str]` | `[]` | Up to 3 providers from `vast`, `runpod`, `lambda`. Empty filters leave the choice open within available supply. |
| `models` | `list[str]` | `[]` | Up to 32 distinct canonical GPU keys such as `RTX5090_PCIE_32GB`. |
| `countries` | `list[str]` | `[]` | Up to 64 two-letter uppercase country codes such as `US`. |
| `regions` | `list[str]` | `[]` | Up to 64 provider region names. |
| `min_vram_gib` | `int` | `1` | Minimum memory per GPU, 1–4,096 GiB. |
| `min_disk_gib` | `int` | `0` | Minimum disk space, 0–65,536 GiB. |

<a id="environment"></a>

## Project, image and setup

| Argument | Type | Default | Behavior and limits |
| --- | --- | --- | --- |
| `project` | `str / Path` | `None` | Local project directory. Up to 128 files and 320 MiB including `inputs`. Matching files in the same account may be reused for up to 24 hours from settlement start. Provider storage has a separate lifetime. |
| `staging` | `bool` | `False` | Try to retain verified large project inputs near the GPU for later runs. Requires a supporting deployment and account. |
| `staging_retention_seconds` | `int` | `86400` | 60–604800 seconds after each verified use of that copy. Requires `staging=True`. |
| `inputs` | `dict[str, bytes]` | `None` | Relative paths mapped to bytes. Without `project` the limit is 128 files and 64 MiB. Do not duplicate or overlap project paths. |
| `image` | `str` | `None` | Public Docker Hub or GHCR tag, e.g. `dorbitai/run-base:pytorch-2.8.0-cu128-r2`. Resolved separately at preview and submit. Choose either this or `runtime_image`. |
| `runtime_image` | `str` | `None` | Pin an image with `repository@sha256:` followed by 64 lowercase hex digits. Use a compatible Linux/amd64 image with the Dorbit SSH service. |
| `requirements` | `str` | `None` | Relative file in the uploaded project or inputs. Use `requirements="requirements.txt"`. Remove a leading `./` if you get `Unsafe relative file path`. Missing or excluded files raise `ValueError` locally. Runs `python -m pip install -r FILE`. Choose at most one of `requirements`, `setup` and `setup_command`. |
| `setup` | `str / list[str] / tuple` | `None` | Runs before training as a separate process within the lease. Same syntax as `command`. Use `env` for variables needed by both processes. |
| `setup_command` | `list[str]` | `[]` | Raw setup argv, up to 128 arguments. |
| `env` | `dict[str, str]` | `None` | Up to 32 non-secret pairs sent even on preview. Names match `[A-Za-z_][A-Za-z0-9_]{0,63}`. Avoid `DORBIT_*`, `CUDA_VISIBLE_DEVICES` and credential names or suffixes. Values ≤4,096 UTF-8 bytes without NUL. |
| `secrets` | `dict[str, str]` | `{}` | Up to 16 credentials named `[A-Z][A-Z0-9_]{0,63}_(TOKEN\|SECRET\|PASSWORD\|KEY)`. Values 1–4,096 UTF-8 bytes without NUL. Supplying credentials disables log access and SSH. |
| `registry_auth` | `dict[str, str]` | `None` | Image pull credentials with `username` and `password`. Use a pinned image and short-lived repository-scoped read token. All startup candidates may read the image. Disables logs and SSH. |
| `debug_seconds` | `int` | Off | 1–600. One command on one GPU without credentials. Enables SSH during execution and reserves extra **billable time on failure**. Success releases normally. |

`.gitignore`, `.dorbitignore` and built-in safety rules affect project selection. Use `preview_files` to check the selected files. Only rules in the selected project tree apply. Linked ignore files are rejected. Use portable relative paths up to 256 characters with ASCII letters, digits and `._+/-`. Avoid empty, `.` or `..` components.

<a id="artifacts"></a>

## Outputs and retention

| Argument | Type | Default | Behavior and limits |
| --- | --- | --- | --- |
| `outputs` | `list[str]` | `[]` | Up to 64 relative selectors. End a directory with `/`. Up to 512 ordinary files totaling 16 MiB per job. Keep selectors disjoint. Oversize files are skipped. A missing requested output prevents success even if the process exits 0. Check `items[].missing_outputs`. |
| `checkpoint` | `str` | `None` | Periodic snapshot file up to 4 MiB. Replace it atomically. Sampling is best effort, about every 5 s. Resume explicitly using the saved bytes. |
| `checkpoint_output` | `str` | `None` | One separate final file up to 512 MiB per job, up to four independent jobs. Collected after execution when possible. Keep it outside `outputs`. |
| `checkpoint_retention_seconds` | `int` | `86400` | 86,400–604,800 seconds from the start of settlement. Only for `checkpoint_output`. Ordinary outputs and periodic snapshots retain their 24-hour window. |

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

**Irreversible.** After settlement, removes status and saved outputs and permanently retires the ID. Returns `id` and `state="retired"`. An active Run raises `DorbitError` with code `run_active`. Download required files first.

<a id="logs"></a>

## Logs and live debugging

`index` selects an independent job. `task` selects a command within it. Both start at 0. With two independent jobs use `run.logs(1)` for the second. With two commands sharing one host use `run.logs(0, task=1)`.

<a id="fn-run-logs"></a>

### `run.logs`

```text
run.logs(index=0, *, stream='stdout', task=0)
```

**Returns** `str`

UTF-8 snapshot of `stdout` or `stderr`. Set `task=-1` for setup. Each stream retains its first 256 KiB. Truncation or a missing final snapshot emits a `RuntimeWarning`. With the default warning settings, the method still returns the saved text. Look for `log_tail` in the job receipt. Credentials disable access.

<a id="fn-run-follow_logs"></a>

### `run.follow_logs`

```text
run.follow_logs(index=0, *, stream='stdout', task=0, interval=2, timeout=None)
```

**Returns** `Iterator[str]`

Yields new text chunks from the start, possibly splitting lines, until the stream closes. Same limits as `logs` and polling rules as `wait`. Check settlement separately.

<a id="fn-run-connect"></a>

### `run.connect`

```text
run.connect()
```

**Returns** `ContextManager[Node]`

Use `with run.connect() as node:` during a debug-enabled Run or its failure window. Each connection uses a fresh in-memory key and short-lived certificate. No personal key registration. Closing SSH leaves the Run active.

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

Fetch verified ordinary outputs by relative path. Excludes the large final checkpoint. Missing saved outputs or a checksum mismatch can raise `ValueError`.

<a id="fn-run-download"></a>

### `run.download`

```text
run.download(name, target, *, index=0)
```

**Returns** `Path`

Download one saved relative filename, including a final checkpoint, to a local file. Retry with the same target to resume. After SHA-256 verification the file replaces the target atomically. Use an existing trusted parent directory.

<a id="fn-run-download_outputs"></a>

### `run.download_outputs`

```text
run.download_outputs(target, *, index=0)
```

**Returns** `Path`

Verify ordinary outputs and publish them together under a new directory. The parent must exist. An existing target raises `FileExistsError`.

<a id="fn-run-checkpoint"></a>

### `run.checkpoint`

```text
run.checkpoint(index=0)
```

**Returns** `bytes`

Read the most recent complete periodic snapshot. It may lag training. If none is available, this raises `DorbitError` with code `output_not_found`.

<a id="fn-run-download_checkpoint"></a>

### `run.download_checkpoint`

```text
run.download_checkpoint(target, *, index=0)
```

**Returns** `Path`

Download `checkpoint_output` in verified 4 MiB chunks. The same resume and replacement rules as `download` apply. Missing final metadata raises `ValueError`.

<a id="quote"></a>

## Quote · runs.preview()

| Field | Interpretation |
| --- | --- |
| `quoted_at` `valid_until` `binding` | Unix seconds. Prices are advisory for 30 s. Offers are checked again at acquisition. |
| `compatible` `admission_blocker` `wait_reason` | Check for matching offers and the reason a request might wait or be blocked. No capacity is reserved. |
| `lowest_observed_hourly_usd` | When `wait_reason` is `hourly_cap`, this is the lowest hourly price observed for an offer meeting the other placement criteria. A separate admission blocker takes precedence. Inventory can be partial. Wait or preview again with a higher `max_hourly_usd` if it fits your budget. The service never changes your cap. |
| `inventory_complete` `unchecked` | Coverage and checks still pending. An incomplete search cannot establish that no supply exists. |
| `choices` `resolved_image` | Candidate provider, model, hourly rate, probe, image hint and estimated job cost when known. The resolved image digest can be used to pin a later submission. |
| `estimated_total_usd` `initial_hold_usd` | Estimate based on the leading offer across jobs without reuse, or `None`. For batches, reserved time for the next job increases the hold and lease lifetime. The estimate excludes that idle allowance. The initial hold is the reservation for the first lease. Final charges appear in `charged_usd`. |
| `full_parallel_hold_usd` `all_fresh_hold_usd` | Reservation ceilings for requested concurrency and for every job using a fresh lease, respectively. |
| `command_count` `jobs` `gpu_count` | Commands, independently scheduled jobs and GPUs per host. Multiple commands on a shared multi-GPU host form one job. |
| `command_parallelism` `gpus_per_command` | Planned concurrent commands and GPU group size. `max_parallel` controls independent jobs. GPU groups control concurrency within a shared host. |
| `estimated_waves` `expected_seconds_per_lease` | Number of groups assuming equal lengths, and expected work time used in the first lease quote. On a shared host this is the number of groups times `expected_seconds`. Startup, transfer and output collection are separate. |
| `max_parallel` `budget_parallelism` `budget_limited` | Requested parallelism bounded by job count, affordable fresh leases at once and whether budget restricts parallelism. |
| `launch_width` `lease_ttl_seconds` `reuse_estimate` | Planned launch width for a fresh lease, lease duration in seconds and potential reuse. `possible` depends on prior success and remaining lease time. |
| `retry_scope` `recovery_pricing` `startup_price_basis` | `retry_scope="none"` disables host replacement. With Vast, a failed host can be excluded and the next lowest eligible price can rise. Absolute price limits still apply. |

<a id="receipt"></a>

## Receipt · run.status() and run.wait()

| Field | Interpretation |
| --- | --- |
| `id` `state` `action` `reason` | UUID string, lifecycle state, recommended action and optional reason. See [recovery](#recovery) before repeating a command. |
| `billing` `cleanup` `charged_usd` | Billing can be `not_started`, `potentially_billable` or `settled`. Confirm a terminal state, `cleanup="confirmed"` and `billing="settled"` before reporting a final cost. |
| `items` | Per-job details. Use job `index` starting at 0. One shared multi-GPU job has index 0. Optional fields may arrive later or remain absent. |
| `items[].tasks` | For a shared host, command results in submission order. Each entry includes `index` and `state`. Check `slot` (a zero-based GPU group), `exit_code`, `reason` and `command_duration_seconds` when present. Live samples can lag. If a final receipt is lost, `observed_only: true` marks provisional results and unfinished tasks become `unknown`. Check artifacts before retrying. |
| `items[].choice` `items[].launch_width` `items[].retries` | Selected offer and probe history, startup width (0 for warm reuse) and recovery count. `recent_image_hint` signals past use. Cache hits are unverified. |
| `items[].scheduling` `items[].warm` `items[].shared_setup_reused` | Scheduling decision, lease reuse and actual setup reuse. Inspect each separately. |
| `reused_input_bytes` `items[].stage_seconds` | Bytes skipped between client and Dorbit, and seconds spent preparing data on the GPU host. |
| `items[].ready_seconds` `items[].first_step_upper_seconds` `items[].first_step_done_upper_seconds` | Readiness and optional upper bounds for the first training step to start and finish. Readiness alone does not measure training start. |
| `lease_charges` | Settled compute charges by lease, in acquisition order. Each entry contains `charged_usd` and, when available, `billed_seconds` and `hourly_usd`. Jobs sharing a lease share one charge. Compute time from readiness to cutoff rounds up to full minutes. The charge is rounded to cents and capped by the hold. Use `charged_usd` for the final Run total. |
| `items[].command_seconds` | Seconds from job start until command dispatch. Includes startup. |
| `items[].command_duration_seconds` | Execution time on the GPU host excluding setup and transfer. Reports the longest task for concurrent commands on one host. May be absent before completion. |
| `items[].setup_exit_code` `items[].exit_code` `items[].failure_stage` `items[].missing_outputs` | A setup that ran successfully reports zero. A reused setup does not run again. Check setup and command exit codes, failure stage and uncollected files independently. Failed jobs can have usable files. |
| `logs_enabled` `workdir` `setup_workdir` `debug_until` | Log availability, project paths relative to the SSH home, and the failure inspection deadline in Unix seconds when applicable. |
| `outputs_available` `outputs_expire_at` `checkpoint_output_available` `checkpoint_expires_at` | Check ordinary files and the separate final checkpoint against their own expiry times. Download before expiry or retirement. |

<a id="recovery"></a>

## Recovery and errors

For an HTTP error, catch `dorbit.DorbitError` and inspect `exc.status`, `exc.code`, `exc.param` and `str(exc)`. A failed training command usually appears in a receipt. The client can return normally.

| State or error | Interpretation |
| --- | --- |
| `uploading` `queued` `running` | Resume an interrupted upload by resending the same submission. For queued or running work, monitor the saved ID. |
| `cancelling` `settling` | Keep polling for cleanup and final billing. A stop request alone does not settle charges. |
| `completed` `failed` `cancelled` | All three terminate `wait()`. Check the receipt and retrieve available files before deciding to retry. |
| `outcome_unknown` `verify_before_retry` | When `action` asks for verification, inspect `unknown_indices` and external side effects first. `undispatched_indices` lists jobs confirmed to have missed dispatch. |
| `ValueError` `TypeError` `FileExistsError` | Check arguments, paths and checksums or choose a new output directory. Local errors can occur after a Run was accepted. |
| `TimeoutError` `httpx.TransportError` | Read `runs.get(saved_id).status()`. After a failed submission, retry only with the original UUID and identical content if needed. |
| `400` `no_affordable_plan` `invalid_value` | Check the hourly and total limits, estimated duration and placement filters. For invalid arguments, inspect `exc.param` when present. |
| `401` `403` | Check dev URL, key and `leases` scope. `logs_disabled` and `debug_disabled` describe Run settings. Changing credentials cannot enable those features on an existing Run. |
| `402` `insufficient_credits` | Available balance must cover concurrent Run limits. Wait for settlement or adjust the proposed budget. |
| `404` `run_not_found` `output_not_found` | Verify the account, UUID, job index and file availability. |
| `409` `run_conflict` `inputs_incomplete` `run_expired` | Check for changed settings or missing uploads. An ID retired by `retire()` cannot be reused. |
| `409` `debug_unavailable` `run_active` | Check that the debug window is open. Wait for settlement before retirement. |
| `410` `logs_expired` | Saved logs have expired. Check for diagnostic files you already downloaded. |
| `429` `run_capacity` `503` `runs_unavailable` | Back off before retrying. Verify the deployment supports Managed Runs. Keep the original ID on submission retries. |

<a id="http"></a>

## HTTP endpoints

Base URL is `https://dev.dorbit.ai/api/compute/v1`. Send `Authorization: Bearer <API_KEY>`. For request bodies, query parameters and errors see the [bundled OpenAPI YAML](openapi/gpu-lease.openapi.yaml) · [live dev OpenAPI JSON](https://dev.dorbit.ai/api/compute/v1/openapi.json)

For generated clients, select the bundled YAML or set the full base URL above explicitly.

The SDK converts `command` into `commands`, `setup` or `requirements` into `setup_command`, and local projects into file manifests with `project=true`. At the HTTP layer `inputs` contains `path`, `size` and `sha256`. File bytes are uploaded separately. A 202 response acknowledges a request. Poll the Run to learn the outcome.

| HTTP | Path | operationId | Success |
| --- | --- | --- | --- |
| `GET` | `/runs` | `listManagedRuns` | `200` |
| `GET` | `/runs/staging` | `listManagedStaging` | `200` |
| `DELETE` | `/runs/staging/{staging_id}` | `deleteManagedStaging` | `200` |
| `DELETE` | `/runs/staging` | `clearManagedStaging` | `200` |
| `POST` | `/runs/preview` | `previewManagedRun` | `200` |
| `POST` | `/runs/{run_id}/prepare` | `prepareManagedProject` | `200` |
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
