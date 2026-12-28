"""Preview a training directory or submit it with a reusable Run ID."""

import argparse
import json
from pathlib import Path
from uuid import UUID, uuid4

from dorbit import Client


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("project", type=Path, help="Directory containing train.py and its data")
    parser.add_argument("--submit", action="store_true", help="Start a billable GPU job")
    parser.add_argument("--run-id", type=UUID, help="Resume an identical submission")
    args = parser.parse_args(argv)
    if args.run_id and not args.submit:
        parser.error("--run-id requires --submit")

    client = Client.from_env()
    print("Compute API", client.url, flush=True)
    runs = client.runs
    selected = runs.preview_files(args.project)
    if "train.py" not in selected["included"]:
        parser.error("Include train.py in the project root")
    job = dict(
        project=args.project,
        command=["python", "-u", "train.py"],
        image="dorbitai/run-base:pytorch-2.8.0-cu128-r2",
        outputs=["results/"],
        expected_seconds=600,
        timeout_seconds=1800,
        min_disk_gib=96,
        max_hourly_usd="1.50",
        max_total_usd="5.00",
    )
    if not args.submit:
        print(json.dumps(selected, indent=2))
        print(json.dumps(runs.preview(**job), indent=2))
        return
    run_id = args.run_id or uuid4()
    print("Run ID", run_id, flush=True)
    run = runs.submit(run_id=run_id, **job)
    print("Submitted", run.id)


if __name__ == "__main__":
    main()
