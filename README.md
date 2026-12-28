# Dorbit Compute SDK for Python

Submit GPU jobs, lease a GPU directly or manage an inference endpoint with one Python package. **Managed Runs is in preview on Dorbit dev.** You can install the SDK, read the examples and run the local tests without an account.

| Task | Python API | Who manages the GPU |
| --- | --- | --- |
| [Run a training project](MANAGED_RUNS.md) | `client.runs.preview()` and `client.runs.submit()` | Dorbit manages placement, execution, recovery before dispatch and cleanup. You can disconnect after acceptance. |
| [Lease a GPU](#lease-a-gpu-node) | `client.lease()` or `client.acquire()` | You run commands and manage the lease lifetime. |
| [Serve a model](#manage-a-serving-endpoint) | `ServingClient` | You choose a model and explicitly start and stop an endpoint. |

[Managed Runs API reference](MANAGED_RUNS_REFERENCE.md) · [Reuse project data](MANAGED_RUNS_REFERENCE.md#provider-staging) · [HTTP API](openapi/gpu-lease.openapi.yaml)

## Install the SDK

Use Python 3.11 or newer. In the repository directory run `bash` first, including on macOS with zsh. Wait for the Bash prompt, then use that session for the following shell commands. Start in a fresh virtual environment. Installing from this checkout gives you `dorbit==0.2.0a11`. If you are upgrading from 0.1.0, this release adds `Client.runs` alongside the existing Lease and Serving APIs.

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

**Managed Runs uses the development service.** Each developer needs a separate dev account, its own credit balance and a dev key with **GPU leases** access. Request access from your Dorbit contact. Do not share an account, key or working directory between developers. Keys for one account can access that account’s Runs and results.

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

The following direct Lease and Serving examples use a separate production account. Open a new terminal, run `bash`, activate the environment and clear any development variables. For production, sign in at [dorbit.ai](https://dorbit.ai), accept the terms, check your balance under **Credits** and create a key under **API keys** with the required **GPU leases** or **Serving endpoints** permission. Use your secret manager to set `DORBIT_API_KEY` for that environment.

```bash
unset DORBIT_COMPUTE_URL DORBIT_SERVING_URL DORBIT_API_KEY
export DORBIT_COMPUTE_URL=https://dorbit.ai/api
```

Set the production key **after** running the block. Starting a lease or endpoint incurs charges.

## Manage a serving endpoint

Accept the current terms on dorbit.ai and fund your balance under **Credits**. Create a client with `client = ServingClient.from_env()` after importing `ServingClient` from `dorbit`. It uses `DORBIT_API_KEY` and connects to `https://dorbit.ai/api/serving/v1` by default. Set `DORBIT_SERVING_URL` to use another server.

1. Use `client.sources()` to list models and checkpoints available to your account. Choose a selectable `source` and pass it to `client.options()` with the duration you need.
2. Review the hourly price and maximum charge. Save the selected option ID, source, duration, and a new idempotency key before calling `client.create()`. If the reply is lost, repeat the same request with the saved key.
3. Wait for `client.status(endpoint_id)` to report `ready`. Use `client.get(endpoint_id)` to obtain the `endpoint_url` and its `endpoint_auth_token` for inference.
4. Call `client.stop(endpoint_id)` when you finish. Use `client.get(endpoint_id)` to check shutdown and billing.

[Python example with price selection and shutdown](examples/serving-endpoint.md)

## Lease a GPU node

Import `Client` from `dorbit` and create a client with `client = Client.from_env()`. It connects to `https://dorbit.ai/api/compute/v1` by default. To use another Dorbit server, set `DORBIT_COMPUTE_URL`.

Accept the current terms on dorbit.ai and fund your balance under **Credits** before requesting a GPU. Set `max_hourly_usd` to the most you will pay per hour for the entire node and `ttl_seconds` to the maximum lease duration. The duration includes time spent waiting for the GPU. Dorbit reserves credits based on these limits.

Use `with client.lease(...) as lease` to wait for a ready GPU and request release on exit, including when your code raises an exception. Inside that block, `with lease.connect() as node` opens an SSH connection. Run commands with `node.run(argv)` and transfer files with `node.upload(local_path, remote_path)` or `node.download(remote_path, local_path)`. The SDK handles SSH authentication and verifies the host key.

`node.run(argv)` takes a list of command arguments and returns stdout, stderr and the exit code. It raises `CalledProcessError` on a nonzero exit. Use `check=False` to inspect an unsuccessful command. Set `timeout` in seconds to limit how long you wait.

If release cannot be confirmed, check the original lease ID in the exception notes. Use `client.get(lease_id)` to check its state and `client.release(lease_id)` to retry release. Billing may continue while the lease remains active.

The [GPU example](examples/gpu.py) requests one GPU and runs `nvidia-smi -L`. Review its price limit and lease duration before running `python examples/gpu.py --submit`. Without `--submit` the example only prints the settings.

## Resume a workflow attempt

Save a lease ID (a UUID) and your lease requirements before calling `client.acquire()`. After a restart, pass the same ID and requirements to recover the lease. Use a new ID when you want a new node.

```python
import dorbit

client = dorbit.Client.from_env()

def submit(attempt_id, *, max_hourly_usd, ttl_seconds, **gpu_requirements):
    return client.acquire(
        attempt_id,
        max_hourly_usd=max_hourly_usd,
        ttl_seconds=ttl_seconds,
        **gpu_requirements,
    )

def poll(attempt_id):
    return client.get(attempt_id)

def cancel(attempt_id):
    return client.release(attempt_id)
```

Optional lease requirements include `models` and `min_disk_gib`. Changing the requirements for an existing ID raises `DorbitError` with HTTP status 409. Inspect its `code` and `param` for the reason. Use `client.connect(attempt_id)` when the lease state is `ready`. You can reconnect after a process restart.

### Use your own GPU image

Dorbit provides [ready-to-use base images](examples/training-image/README.md). They include the SSH service. The steps below apply when starting from an unrelated image. To use your own, pass a Linux/amd64 image that starts the Dorbit SSH service. Dorbit marks the lease ready after it connects over SSH and detects the requested GPUs.

If your image already includes the SSH service, use its published digest. To add the service to an Ubuntu-based GPU image, build from the [SDK Dockerfile](examples/ssh-image/Dockerfile). Set `BASE_IMAGE` to your existing image and `IMAGE_TAG` to a repository and tag you can push to.

```sh
docker buildx build --platform linux/amd64 --build-arg BASE_IMAGE="$BASE_IMAGE" \
  --tag "$IMAGE_TAG" --push examples/ssh-image
docker buildx imagetools inspect "$IMAGE_TAG"
```

Set `GPU_IMAGE` to the repository address followed by `@sha256:` and the digest from the inspect output.

For a public image, `runtime_image` is the only extra argument. For a private image, also pass a registry username and a pull token. Dorbit uses these credentials for that image on Vast, RunPod, or Lambda. Retrying the same lease keeps the original credentials. To use a new token after a failed pull, start a new lease.

```python
import os
import dorbit

with dorbit.Client.from_env().lease(
    max_hourly_usd="0.50",
    ttl_seconds=900,
    runtime_image=os.environ["GPU_IMAGE"],
    registry_auth=dorbit.RegistryAuth(
        username=os.environ["REGISTRY_USER"],
        password=os.environ["REGISTRY_PULL_TOKEN"],
    ),
) as lease:
    with lease.connect() as node:
        print(node.run(["nvidia-smi", "-L"]).stdout)
```

If release returns `releasing` or `cleanup_blocked`, Dorbit continues trying to release the GPU after your program exits. Use `client.get(attempt_id)` to check for `released` or `failed` and inspect `cleanup` and `reason`.

To check the final charge and refund, fetch the lease again with the same ID. Settlement can finish after release. The receipt reports 100 units per credit. `lease.billing` is `None` if the lease has no receipt.

```python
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
