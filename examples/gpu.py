"""Run with DORBIT_API_KEY set. Requests a real lease."""

import dorbit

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
