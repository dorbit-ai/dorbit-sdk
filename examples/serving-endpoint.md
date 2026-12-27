# Create and stop a serving endpoint

Set up your API key and install the SDK first. [SDK setup](../README.md#production-credentials)

This example requests a one-hour quote for a model or checkpoint available to your account. Run the first two blocks in the same Python session. Choose a source, then review the price before creating a billable endpoint.

```python
import json
from pathlib import Path
from uuid import uuid4

from dorbit import ServingClient

client = ServingClient.from_env()
sources = {
    str(i): item["source"]
    for i, item in enumerate(client.sources()["data"], 1)
    if item["selectable"]
}
if not sources:
    raise SystemExit("No selectable models or checkpoints")
for number, source in sources.items():
    print(number, source)

source = sources.get(input("Source number: ").strip())
if source is None:
    raise SystemExit("Choose a listed source")
duration = 3600
quote = client.options(source=source, requested_duration_seconds=duration)
for option in quote["data"]:
    print(option["id"], option["gpu_type"], option["gpu_count"],
          option["credits_per_hour"], option["maximum_charge_credits"])
if not quote["data"]:
    raise SystemExit(quote["no_options_message"] or "No options available")
```

Choose an option after reviewing the hourly rate and maximum charge in credits. Save the request before creating a billable endpoint. Use a new filename for each new endpoint.

```python
option_id = input("Selected option ID: ").strip()
if option_id not in {option["id"] for option in quote["data"]}:
    raise ValueError("Choose an ID from this quote")

request_file = Path("serving-request.json")
with request_file.open("x") as f:
    json.dump(dict(source=source, requested_duration_seconds=duration,
                   resource_option_id=option_id, idempotency_key=str(uuid4())), f)
```

Run the following block to create the endpoint, wait for readiness, and discover the served models. If the create response is lost, rerun this block with the saved request. Reusing the key with a different request raises `DorbitError` with status 409.

```python
import json
import time
from pathlib import Path

import httpx
from dorbit import ServingClient

client = ServingClient.from_env()
endpoint = client.create(**json.loads(Path("serving-request.json").read_text()))
endpoint_id = endpoint["id"]
print(endpoint_id)
try:
    state = client.status(endpoint_id)
    while state["status"] in {"requested", "provisioning", "starting"}:
        time.sleep(5)
        state = client.status(endpoint_id)
    if state["status"] != "ready":
        raise RuntimeError(state)
    ready = client.get(endpoint_id)
    models = httpx.get(ready["endpoint_url"] + "/models",
                       headers={"Authorization": "Bearer " + ready["endpoint_auth_token"]})
    models.raise_for_status()
    print([model["id"] for model in models.json()["data"]])
finally:
    stopped = client.stop(endpoint_id)
    print(stopped["status"])
```

The example requests shutdown on exit. If `stop` raises an exception, charges may continue. Retry `client.stop(endpoint_id)` using the saved endpoint ID and confirm shutdown with `client.get(endpoint_id)`. If shutdown is pending, call `client.get(endpoint_id)` again to check `status`, `cleanup_pending`, and `billing`.
