"""Compare two training seeds in a single Dorbit Run. Only submit rents GPUs."""

import argparse
import json
import os
from pathlib import Path
from uuid import UUID

from dorbit import Client

PROJECT = Path(__file__).resolve().with_name("training-project")
MODES = ("shared", "parallel", "dual")


def batch(mode, seeds):
    dual = mode == "dual"
    return {
        "name": f"training-batch-{mode}",
        "project": PROJECT,
        "image": "dorbitai/run-base:pytorch-2.8.0-cu128-r2",
        "setup": [
            "python",
            "-c",
            (
                "from pathlib import Path\n"
                "from uuid import uuid4\n"
                "Path('setup-id.txt').write_text(str(uuid4()))"
            ),
        ],
        "commands": [["python", "-u", "train.py", str(seed)] for seed in seeds],
        "gpu_count": 2 if dual else 1,
        "max_parallel": 2 if mode == "parallel" else 1,
        "outputs": ["setup-id.txt", "result.json", "result-1.json"]
        if dual
        else ["setup-id.txt", "result.json"],
        "expected_seconds": 300,
        "min_disk_gib": 32,
        "clouds": ["vast"],
        "models": ["RTX5090_PCIE_32GB"],
        "max_hourly_usd": "2.80" if dual else "1.50",
        "max_total_usd": "1.00" if dual else "1.50",
    }


def results(run):
    receipt = run.status()
    print("State", receipt["state"], "Cleanup", receipt.get("cleanup"))
    for index, item in enumerate(receipt.get("items", [])):
        print(
            "Job", index, item["state"], "Reused setup", item.get("shared_setup_reused")
        )
        if not item.get("outputs"):
            continue
        files = run.outputs(index)
        if "setup-id.txt" in files:
            print("Setup ID", UUID(files["setup-id.txt"].decode()))
        for filename in ("result.json", "result-1.json"):
            if filename in files:
                print(filename, json.dumps(json.loads(files[filename])))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("preview", "submit"):
        action = actions.add_parser(name)
        action.add_argument("mode", choices=MODES)
        action.add_argument("--seeds", type=int, nargs=2, default=(1, 2))
        if name == "submit":
            action.add_argument("run_id", type=UUID)
    actions.add_parser("results").add_argument("run_id", type=UUID)
    args = parser.parse_args(argv)
    runs = Client(
        "https://dev.dorbit.ai/api/compute/v1", os.environ["DORBIT_API_KEY"]
    ).runs
    if args.action == "results":
        results(runs.get(args.run_id))
        return

    job = batch(args.mode, args.seeds)
    if runs.preview_files(job["project"])["included"] != ["train.py"]:
        raise ValueError("Only train.py should be included in this sample project")
    if args.action == "preview":
        print(json.dumps(runs.preview(**job), indent=2))
    else:
        print("Submitting", args.run_id, flush=True)
        run = runs.submit(run_id=args.run_id, **job)
        print("Check with", "python examples/training_batch.py results", run.id)


if __name__ == "__main__":
    main()
