# Dorbit Compute SDK

Use Python 3.11 or newer to manage private inference endpoints, lease GPU nodes through the [Dorbit Compute API](openapi/gpu-lease.openapi.yaml), and connect to leased nodes over SSH.

## Get an API key

1. Sign up at [dorbit.ai](https://dorbit.ai), verify your account, and sign in.
2. Open **API keys** in the account menu and enter a **Key name**.
3. Select **Serving endpoints** to manage inference endpoints, **GPU leases** to lease GPUs, or both. Click **Create key** and copy the key when it appears.
4. Set `DORBIT_API_KEY` in your terminal. Replace `your-copied-key` with the key you copied.

   ```sh
   export DORBIT_API_KEY="your-copied-key"
   ```

## Install the SDK

Install the SDK from this checkout.

```sh
python -m pip install .
```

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

The [GPU example](examples/gpu.py) requests one GPU and runs `nvidia-smi -L`. Review its price limit and lease duration before running `python examples/gpu.py`.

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

By default Dorbit supplies the GPU image. To use your own, pass a Linux/amd64 image that starts the Dorbit SSH service. Dorbit marks the lease ready after it connects over SSH and detects the requested GPUs.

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

## License

[Apache License 2.0](LICENSE)
