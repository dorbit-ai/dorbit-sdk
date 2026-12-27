"""Inspect a direct GPU lease example. Only --submit rents a GPU."""

import argparse
import os

import dorbit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--submit", action="store_true", help="Start a paid lease")
    args = parser.parse_args()
    url = os.environ.get("DORBIT_COMPUTE_URL", "")
    print("Compute service", url or "(unset)")
    print("One GPU, USD 0.50/hour maximum, 1800 seconds maximum")
    if not args.submit:
        return
    if not url or not os.environ.get("DORBIT_API_KEY"):
        parser.error("Set DORBIT_COMPUTE_URL and a matching DORBIT_API_KEY")
    with (
        dorbit.Client.from_env().lease(
            gpu_count=1,
            min_vram_gib_per_gpu=24,
            max_hourly_usd="0.50",
            ttl_seconds=1800,
        ) as lease,
        lease.connect() as node,
    ):
        print(node.run(["nvidia-smi", "-L"]).stdout, end="")


if __name__ == "__main__":
    main()
