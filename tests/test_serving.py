import httpx
import pytest

from dorbit import DorbitError, ServingClient


def test_serving_url_and_credentials(monkeypatch):
    monkeypatch.setenv("DORBIT_API_KEY", "serving-key")
    monkeypatch.setenv("DORBIT_COMPUTE_URL", "https://compute.example.test")
    monkeypatch.delenv("DORBIT_SERVING_URL", raising=False)
    assert ServingClient.from_env().url == "https://dorbit.ai/api/serving/v1"
    monkeypatch.setenv("DORBIT_SERVING_URL", "http://localhost:8000/serving/v1/")
    assert ServingClient.from_env().url == "http://localhost:8000/serving/v1"
    with pytest.raises(ValueError):
        ServingClient("http://remote.example", "serving-key")


def test_serving_management_wire_requests(monkeypatch):
    requests = []

    def request(method, url, *, headers, json, timeout, follow_redirects):
        assert headers == {"Authorization": "Bearer management-key"}
        assert not follow_redirects
        path = url.removeprefix("https://dorbit.example/api/serving/v1")
        requests.append((method, path, json))
        if (method, path) == ("POST", "/endpoints") and len(requests) == 3:
            raise httpx.ReadError("lost create response")
        return httpx.Response(200, json={"id": "se-demo"})

    monkeypatch.setattr(httpx, "request", request)
    api = ServingClient("https://dorbit.example/api", "management-key")
    selection = {"source": {"type": "catalog_model", "model_id": "org/model"},
                 "requested_duration_seconds": 3600}
    create = {**selection, "resource_option_id": "pubserve_selected", "idempotency_key": "one-attempt",
              "notify_on_startup_email": False}
    api.sources()
    api.options(**selection, resource_policy="cheapest")
    endpoint = api.create(**create)
    api.status(endpoint["id"])
    api.get(endpoint["id"])
    api.stop(endpoint["id"])
    assert requests == [
        ("GET", "/sources", None),
        ("POST", "/options", {**selection, "resource_policy": "cheapest"}),
        ("POST", "/endpoints", create),
        ("POST", "/endpoints", create),
        ("GET", "/endpoints/se-demo/status", None),
        ("GET", "/endpoints/se-demo", None),
        ("POST", "/endpoints/se-demo/stop", None),
    ]


def test_serving_permission_error(monkeypatch):
    def denied(*args, **kwargs):
        return httpx.Response(403, json={"error": {"code": "insufficient_scope", "message": "Serving required"}})

    monkeypatch.setattr(httpx, "request", denied)
    api = ServingClient("https://dorbit.example/api", "batch-key")
    with pytest.raises(DorbitError) as exc:
        api.sources()
    assert (exc.value.status, exc.value.code) == (403, "insufficient_scope")
    with pytest.raises(ValueError):
        api.get("../sources")
