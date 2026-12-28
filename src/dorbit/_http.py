import os
from urllib.parse import urlsplit

import httpx


class DorbitError(Exception):
    """An unsuccessful HTTP response from Dorbit."""

    def __init__(self, status: int, code: str, message: str, param: str | None = None):
        super().__init__(f"{status} {code}: {message}")
        self.status = status
        self.code = code
        self.param = param


class ApiClient:
    _path: str
    _url_env: str

    def __init__(self, url: str, api_key: str, *, timeout: float = 30):
        parts = urlsplit(url)
        if (
            not parts.hostname
            or parts.username is not None
            or parts.password is not None
            or parts.fragment
            or parts.query
            or not api_key.strip()
            or timeout <= 0
            or not (
                parts.scheme == "https"
                or (
                    parts.scheme == "http"
                    and parts.hostname in {"localhost", "127.0.0.1", "::1"}
                )
            )
        ):
            raise ValueError(
                "Set a Dorbit HTTPS URL (or loopback HTTP), API key and positive timeout"
            )
        self.url = url.rstrip("/")
        if not self.url.endswith(self._path):
            self.url += self._path
        self._key = api_key
        self.timeout = timeout

    @classmethod
    def from_env(cls):
        url = os.environ.get(cls._url_env, "https://dorbit.ai/api")
        return cls(url, os.environ["DORBIT_API_KEY"])

    def _request(self, method, path, statuses, *, body=None, retry=True):
        for attempt in range(2):
            try:
                response = getattr(self, "_send", httpx.request)(
                    method,
                    self.url + path,
                    headers={"Authorization": "Bearer " + self._key,
                             **({"X-Dorbit-Artifact-Protocol": "1"} if method in ("POST", "PUT")
                                and path.startswith("/runs/") and path.count("/") == 2 else {})},
                    json=body,
                    timeout=self.timeout,
                    follow_redirects=False,
                )
            except httpx.TransportError:
                if attempt or not retry:
                    raise
                continue
            break
        if response.status_code not in statuses:
            try:
                error = response.json()["error"]
                raise DorbitError(
                    response.status_code,
                    error["code"],
                    error["message"],
                    error.get("param"),
                )
            except (KeyError, TypeError, ValueError):
                raise DorbitError(
                    response.status_code, "http_error", response.reason_phrase
                ) from None
        return response.json()
