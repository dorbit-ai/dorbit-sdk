# Managed Run time limits and checkpoint recovery

A Run can keep working past its estimate. The server reserves extra lease time when the compute budget allows it, without requiring the submitting client to stay online. The provider fixes expiry at admission, so Dorbit funds this extension up front. It cannot renew an expired allocation.

## Set time and spending limits

| Option | What it controls |
| --- | --- |
| `expected_seconds` | Required estimate per command. Shared pools multiply it by the estimated waves. |
| `timeout_seconds` | Optional integer from 1 to 86400. Bounds setup and execution per independent job or the entire shared pool. Initial provisioning and input staging precede this timer. Output collection and cleanup follow it. Restart downtime counts toward the same deadline. |
| `max_hourly_usd` | Maximum price for each lease. A replacement may cost more than the original within this limit. |
| `max_total_usd` | Maximum aggregate compute charges across hosts and attempts. Use a decimal string. |
| `checkpoint` | One periodically sampled, atomically replaced file relative to the working directory. Keep final results in `outputs`. |
| `max_restarts` | Default 0. Set 1 or 2 to opt in to recovery for replay-safe work. |
| `restart_from_scratch` | Default `False`. Set `True` to replay the entire job without a checkpoint. Requires `max_restarts` of 1 or 2. |

**Check the hold before submitting.** Newly accepted jobs, including those from older SDKs, can hold more credit and run longer than before. A stalled command can consume the entire budget. Set an explicit timeout to limit that exposure. The service releases the host when work finishes and refunds unused credit after settlement. Provider cleanup and billing may take longer than the command. A client-side `run.wait(timeout=...)` only stops polling. Use `run.cancel()` to stop the Run.

In `runs.preview()`, check `initial_hold_usd`, `lease_ttl_seconds`, `lease_extension_seconds` and `funded_runtime_seconds`. The funded runtime covers the estimated work plus the extension. When the timeout is shorter, planning uses the shorter estimate. Without a timeout, the extension can add up to 86400 seconds per fresh lease. Spare startup time can also be used for execution. The server limits extensions to an equal budget share per independent command and applies wallet limits. The baseline quote for one fresh lease must fit. Supply, staging delays, shared lease reuse and billing constraints can reduce available time. The supervisor uses actual time remaining on the host and preserves the output transfer window. A timed-out process normally reports exit 124. Saved checkpoints and successfully collected partial outputs remain available under their retention policy.

## Recover one replay-safe job

```python
job = dict(
    command=["python", "train.py"],
    project="training",
    checkpoint="state/step.pt",
    outputs=["results/", "models/"],
    clouds=["vast"],
    expected_seconds=1800,
    timeout_seconds=5400,
    max_restarts=1,
    max_hourly_usd="1.50",
    max_total_usd="3.00",
)
quote = client.runs.preview(**job)
print(quote["initial_hold_usd"], quote["funded_runtime_seconds"])
```

**The next block authorizes up to USD 3.00 of compute.** Review the estimate and project contents first. Keep the ID file outside the submitted project and reuse it only for an identical request. Use a different file for a new experiment.

```python
from pathlib import Path
from uuid import UUID, uuid4

id_file = Path("training-run.id")
if not id_file.exists():
    with id_file.open("x") as f:
        f.write(str(uuid4()))
run = client.runs.submit(run_id=UUID(id_file.read_text().strip()), **job)
print(run.id)
```

Only one command on Vast can request restarts. It may launch multiple GPUs. Submit independent jobs as separate Runs when they each need recovery. Pools, multiple commands and SSH debugging cannot be combined with restarts. For a job that can safely repeat **all** its work, omit `checkpoint` and pass `restart_from_scratch=True` with `max_restarts=1` or `2`. On a replacement Dorbit stages the original inputs and reruns setup and the command. Earlier work can incur charges and may already have changed external data. The same budget, timeout and cleanup checks apply to both modes. A missing snapshot never silently switches a checkpoint job to a full replay.

### Resume from a checkpoint

Keep the checkpoint separate from inputs. Always write to a temporary file in the same directory, close it, then use `os.replace(temp, checkpoint)`. Include all state needed to continue, such as model, optimizer, RNG and data position. The server samples periodically, so the newest local update may be lost.

On a fresh host Dorbit stages the original inputs and restores the last verified checkpoint to the same relative path before rerunning setup and the command. Both processes see `DORBIT_RESTART_COUNT`, starting at `0` for opted-in Runs. A restarted program should refuse to start if its checkpoint is missing or invalid. Setup must preserve it. Only load data you trust. Every selected host can see your code, checkpoint and supplied credentials.

### When a replacement can start

**Your program must tolerate repeating work after the saved step or, for a full replay, from the beginning.** Use idempotent external writes. Dorbit cannot guarantee exactly-once side effects. It starts a replacement only after Compute confirms host loss, cleanup and the prior charges. A disconnected SSH session alone cannot trigger replay. When repeated reconnects fail and Vast also reports the same host offline, the service can confirm host loss even if the lease was released normally. A known command exit, timeout, cancellation, invalid snapshot, inadequate time or insufficient remaining credit prevents recovery. In checkpoint mode a second restart requires a newly saved checkpoint with different contents. No budget is held aside specifically for restarts. A replacement can be refused by new pricing or wallet limits, and each attempt can incur billable time.

Follow the same Run ID with `run.status()`. A recovery may briefly return to `queued`. The server increments `restart_count` when it authorizes a replacement, even if the new host never reaches dispatch. `restart_blocked` can explain why recovery stopped. If the action is `verify_before_retry`, check for prior effects before starting another Run. `lease_charges` includes all settled lease charges.
