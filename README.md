# Dorbit Compute SDK for Python

Submit GPU jobs or manage an inference endpoint with one Python package. **Managed Runs is in preview on Dorbit dev.** You can install the SDK, read the examples and run the local tests without an account.

| Task | Python API | Who manages the GPU |
| --- | --- | --- |
| [Run a training project](MANAGED_RUNS.md) | `client.runs.preview()` and `client.runs.submit()` | Dorbit manages placement, execution, recovery before dispatch and cleanup. You can disconnect after acceptance. |
| [Serve a model](#manage-a-serving-endpoint) | `ServingClient` | You choose a model and explicitly start and stop an endpoint. |

[Managed Runs API reference](MANAGED_RUNS_REFERENCE.md) · [Reuse project data](MANAGED_RUNS_REFERENCE.md#provider-staging) · [HTTP API](openapi/gpu-lease.openapi.yaml)

## Install the SDK

Use Python 3.11 or newer. In the repository directory run `bash` first, including on macOS with zsh. Wait for the Bash prompt, then use that session for the following shell commands. Start in a fresh virtual environment. Installing from this checkout gives you `dorbit==0.2.0a12`. Direct GPU rentals are paused. You can still [check or return an existing lease](#existing-leases).

```bash
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,11) else "Python 3.11+ required")' &&
python3 -m venv .venv &&
source .venv/bin/activate &&
python -m pip install .
```

Check the installation without connecting to Dorbit. This example reads filenames on your computer and prints the files that would be included in a submission.

```bash
python - <<'PY'
from dorbit import Client

local = Client("http://127.0.0.1", "offline").runs
print(local.preview_files("examples/training-project")["included"])
PY
```

Expect `['train.py']`. See the [changelog](CHANGELOG.md) for release details.

## Get an API key

**Managed Runs uses the development service.** Each developer needs a separate dev account, its own credit balance and a dev key with **Managed Runs** access (the `leases` scope). Request access from your Dorbit contact. Do not share an account, key or working directory between developers. Keys for one account can access that account’s Runs and results.

Configure only your dev key in this shell. Use your secret manager or enter it at the hidden Bash prompt. Run this line by itself.

```bash
IFS= read -rs -p 'Dorbit dev API key > ' DORBIT_API_KEY
```

After entering your key, run the following block. Explicitly set the Compute URL because `Client.from_env()` defaults to production.

```bash
echo
export DORBIT_API_KEY
export DORBIT_COMPUTE_URL=https://dev.dorbit.ai/api
```

Submit a Run only if you agree to the [Dorbit terms for Managed Runs](https://dev.dorbit.ai/api/terms/managed-runs#dev) and any provider terms that apply to you. Review [provider terms and access information](https://dev.dorbit.ai/api/terms/cloud-providers#providers) for all services involved. You decide whether dev meets your confidentiality requirements for private code, weights and other data.

Any launch candidate can read your container image, even if another host runs the job. Dorbit and the selected GPU host can read your project. Review the local file list and the free preview before any paid submission. Never put credentials in image layers, file names, arguments or logs.

## Run a training project

Start with a public Dorbit PyTorch image and the included training project. No Dockerfile is required. See [choose or extend a base](examples/training-image/README.md) for MuJoCo or custom dependencies. The preview sends a file manifest and requirements without uploading file contents or renting a GPU.

```python
import os
from dorbit import Client

runs = Client("https://dev.dorbit.ai/api/compute/v1", os.environ["DORBIT_API_KEY"]).runs
print(runs.preview_files("./examples/training-project"))  # local inspection only
```

Review the included and excluded paths, then request a quote.

```python
quote = runs.preview(
    name="training-smoke",
    project="./examples/training-project",
    image="dorbitai/run-base:pytorch-2.8.0-cu128-r2",
    command=["python", "-u", "train.py"],
    min_disk_gib=32,
    clouds=["vast"],
    models=["RTX5090_PCIE_32GB"],
    outputs=["result.json"],
    expected_seconds=300,
    max_hourly_usd="1.50",
    max_total_usd="0.80",
)
print(quote)
```

[Follow the managed runs guide](MANAGED_RUNS.md) to check the quote, save an ID, submit a paid job, follow stdout and stderr, enable optional SSH debugging and download verified output files.

### Scheduling options

Use `clouds=["vast"]` to restrict a Managed Run to Vast, or `clouds=["vast", "runpod"]` to let Dorbit select between them. To [compare clouds](MANAGED_RUNS_REFERENCE.md#choose-a-cloud), preview the job separately for each provider and submit with the same filter.

For a batch, `max_parallel` limits how many independent jobs can run together. Separately, `max_launch_width` limits simultaneous Vast startup candidates for **one** new lease. Setting it to 1 still allows a replacement after a failed launch. See [placement options](MANAGED_RUNS_REFERENCE.md#placement) and the [two-seed example](examples/training_batch.py).

## Production credentials

The following Serving example uses a separate production account. Open a new terminal, run `bash`, activate the environment and clear any development variables. For production, sign in at [dorbit.ai](https://dorbit.ai), accept the terms, check your balance under **Credits** and create a key under **API keys** with **Serving endpoints** permission. Use your secret manager to set `DORBIT_API_KEY` for that environment.

```bash
unset DORBIT_COMPUTE_URL DORBIT_SERVING_URL DORBIT_API_KEY
export DORBIT_COMPUTE_URL=https://dorbit.ai/api
```

Set the production key **after** running the block. Starting an endpoint incurs charges.

## Manage a serving endpoint

Accept the current terms on dorbit.ai and fund your balance under **Credits**. Create a client with `client = ServingClient.from_env()` after importing `ServingClient` from `dorbit`. It uses `DORBIT_API_KEY` and connects to `https://dorbit.ai/api/serving/v1` by default. Set `DORBIT_SERVING_URL` to use another server.

1. Use `client.sources()` to list models and checkpoints available to your account. Choose a selectable `source` and pass it to `client.options()` with the duration you need.
2. Review the hourly price and maximum charge. Save the selected option ID, source, duration, and a new idempotency key before calling `client.create()`. If the reply is lost, repeat the same request with the saved key.
3. Wait for `client.status(endpoint_id)` to report `ready`. Use `client.get(endpoint_id)` to obtain the `endpoint_url` and its `endpoint_auth_token` for inference.
4. Call `client.stop(endpoint_id)` when you finish. Use `client.get(endpoint_id)` to check shutdown and billing.

[Python example with price selection and shutdown](examples/serving-endpoint.md)

## Existing leases

Direct GPU rentals and new direct SSH credentials are temporarily unavailable. Managed Runs debugging still uses the Run’s own access settings. The SDK returns `DorbitError` with code `direct_leases_disabled` for direct acquisition and connection attempts.

Use the same service and account as the original lease. Set `DORBIT_COMPUTE_URL` and `DORBIT_API_KEY` for that account, using a key with the `leases` scope. On production the key permission is **Existing leases**. Use the original lease ID even if you lost the initial response.

- Read status and charges with `client = dorbit.Client.from_env()` and `client.get(attempt_id)`.
- Save your files before closing a live session. To stop billing and return the GPU, call `client.release(attempt_id)`. This can end running commands. You can repeat a release safely.

If release returns `releasing` or `cleanup_blocked`, Dorbit continues trying to release the GPU after your program exits. Use `client.get(attempt_id)` to check for `released` or `failed` and inspect `cleanup` and `reason`.

To check the final charge and refund, fetch the lease again with the same ID. Settlement can finish after release. The receipt reports 100 units per credit. `lease.billing` is `None` if the lease has no receipt.

```python
import dorbit

lease = dorbit.Client.from_env().get(attempt_id)
receipt = lease.billing
if receipt is not None and receipt.status == "settled":
    print("Charged units:", receipt.charged_credit_units)
    print("Refunded units:", receipt.refunded_credit_units)
    print("Billed seconds:", receipt.billed_seconds)
```

## Run local tests

```sh
python -m pip install -e '.[test]'
python -m pytest -q
```

The tests run locally without a cloud account or GPU.

[Contributing](CONTRIBUTING.md) · [Report a vulnerability privately](SECURITY.md)

## License

[Apache License 2.0](LICENSE)
