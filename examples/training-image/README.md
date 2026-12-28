# Extend a Dorbit GPU image

**Any launch candidate can pull the image and read its contents**, even if it loses. Keep credentials out of image layers. Before including private code or weights, check the [Managed Runs terms](https://dev.dorbit.ai/api/terms/managed-runs#dev) and decide whether you can share them with every candidate. A width of one still permits sequential replacements. Use a temporary, repository-scoped pull-only token. Dorbit and any host selected to stage a project can read its files.


The [public Dorbit bases](https://hub.docker.com/r/dorbitai/run-base/tags) include the job user, SSH startup and the Python environment. They target Linux/amd64. No SSH setup or public key registration is needed.

| If you need | Use this value for `image` |
|---|---|
| PyTorch 2.8.0 and CUDA 12.8 | `dorbitai/run-base:pytorch-2.8.0-cu128-r2` |
| The same stack plus MuJoCo 4.2.0, MuJoCo Warp 4.2.0 and Warp 1.20.1 | `dorbitai/run-base:mujoco-4.2.0-cu128-r2` |

The `r2` bases initialize the optional provider storage mount at startup. Preserve the inherited entrypoint when extending an image.

## Use a base directly

With the SDK installed and your dev API key set, run this from the SDK root. The included [training project](../training-project/train.py) only needs PyTorch. Preview is free. It does not start a GPU.

```python
import os
from dorbit import Client

runs = Client("https://dev.dorbit.ai/api/compute/v1", os.environ["DORBIT_API_KEY"]).runs
job = dict(
    image="dorbitai/run-base:pytorch-2.8.0-cu128-r2",
    project="./examples/training-project",
    command=["python", "-u", "train.py"],
    outputs=["result.json"],
    clouds=["vast"],
    models=["RTX5090_PCIE_32GB"],
    min_disk_gib=32,
    expected_seconds=300,
    max_hourly_usd="1.50",
    max_total_usd="0.80",
)
quote = runs.preview(**job)
print(quote)
```

Review `admission_blocker`, `compatible`, `resolved_image` and the price. The [submission guide](../../MANAGED_RUNS.md#save-an-id-before-paid-submission) shows how to save the ID before submitting and reuse it on retries. Replace the project, command and outputs with your own. Resubmit code changes under a fresh ID without rebuilding the image.

## Compare two seeds in one Run

The [batch example](../training_batch.py) sends one project and two commands. From the SDK root, preview a layout using your dev API key.

```bash
python examples/training_batch.py preview shared --seeds 7 11
python examples/training_batch.py preview parallel --seeds 7 11
python examples/training_batch.py preview dual --seeds 7 11
```

| Layout | Execution | Result files | Total cap |
|---|---|---|---|
| `shared` | Two jobs in sequence. Reuse the GPU and setup if the lease has time left. | Each job has its own `result.json`. | $1.50 |
| `parallel` | Up to two independent jobs at once, subject to budget and supply. | Each job has its own `result.json`. | $1.50 |
| `dual` | One job on two GPUs in one machine, with one setup. | Task 0 writes `result.json`, task 1 writes `result-1.json`. | $1.00 |

Check the preview before spending. To run the dual example, save a fresh UUID once. The `submit` command authorizes a paid Run.

```bash
python - <<'PY'
from uuid import uuid4
with open("dual.id", "x") as f:
    print(uuid4(), file=f)
PY
python examples/training_batch.py submit dual "$(cat dual.id)" --seeds 7 11
```

You can disconnect once submission succeeds. After an interrupted submission, reuse the same ID, arguments and project. To check progress or read saved results, run `python examples/training_batch.py results "$(cat dual.id)"`. Matching setup IDs across two jobs indicate that they used the same prepared project. A replacement GPU needs fresh setup. Other Runs can reuse matching uploaded files from the same account while retained. GPU processes and setup stay within their original Run.

For your own multi-GPU commands, use `DORBIT_TASK_INDEX` to give each task a distinct output path in the shared working directory. The sample does this by default. An explicit `--output` overrides the default, so choose different names per task.

## Add dependencies only when needed

Run the following from this directory. The [Dockerfile](Dockerfile) defaults to the pinned PyTorch base. Add Python packages to [requirements.txt](requirements.txt), for example `einops==0.8.1`. Add OS packages at the marked location in the Dockerfile. Keep the inherited startup user and entrypoint. Your job runs as the unprivileged tenant account.

```bash
BASE=dorbitai/run-base:pytorch-2.8.0-cu128-r2
docker buildx build --platform linux/amd64 --load \
  --build-arg DORBIT_BASE="$BASE" -t training-local:dev .
docker run --rm --platform linux/amd64 --user tenant \
  --entrypoint /opt/conda/bin/python3 training-local:dev \
  -c 'import torch; print(torch.__version__, torch.version.cuda)'
```

For MuJoCo, set `BASE=dorbitai/run-base:mujoco-4.2.0-cu128-r2` before building. A digest from `resolved_image` also works as `BASE`. The local import check overrides the entrypoint for this check only. The final build step verifies library versions.

## Publish your derived image

Create a repository you control. For private images, confirm it is private **before** pushing. Tags in a public repository are public. Authenticate Docker locally. Keep registry credentials out of the Dockerfile, build context and command line.

Replace `your-namespace` below. **This step publishes to your repository.** It records the digest so you can pin the run without copying it manually.

```bash
REPO=docker.io/your-namespace/training
unset REF
mkdir -p results &&
docker buildx build --platform linux/amd64 --build-arg DORBIT_BASE="$BASE" \
  --push --metadata-file results/build.json -t "${REPO}:trial-1" . &&
REF="$REPO@$(python3 -c 'import json; print(json.load(open("results/build.json"))["containerimage.digest"])')" &&
echo "$REF"
```

Save the reference for retries. Run `export REF` before starting a new Python process, or use the printed value directly. In the job above, replace `image=...` with `runtime_image=os.environ["REF"]`. Preview the revised job. Preview does not test registry access or GPU startup.

For example, use `docker.io/your-namespace/training@sha256:<digest>` with your repository name and its 64-character build digest.

For a private image, provide a short-lived read-only token at submission through [registry_auth](../../MANAGED_RUNS.md#credentials). Do not give the GPU write access. Registry credentials disable debug SSH. Saved logs are off by default. Supported servers can retain redacted logs if you opt in. Registry privacy does not hide the workload from the GPU host.
