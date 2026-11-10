import os
from typing import Any

import httpx

BASE_URL = os.environ.get("ADMIN_API_URL", "http://localhost:8000")
TOKEN = os.environ.get("ADMIN_TOKEN", "")
TIMEOUT_S = float(os.environ.get("ADMIN_TIMEOUT_S", "300"))


class ApiError(Exception):
    pass


def _client() -> httpx.Client:
    return httpx.Client(
        base_url=BASE_URL, headers={"Authorization": f"Bearer {TOKEN}"}, timeout=TIMEOUT_S
    )


def call(method: str, path: str, *, params: dict | None = None, json: Any = None) -> Any:
    try:
        with _client() as client:
            r = client.request(method, path, params=params, json=json)
    except httpx.HTTPError as exc:
        raise ApiError(f"cannot reach the API at {BASE_URL}: {exc}") from exc
    if r.status_code == 401:
        raise ApiError("the API rejected the admin token (check ADMIN_TOKEN)")
    if r.status_code >= 400:
        raise ApiError(f"{r.status_code}: {r.text[:300]}")
    return r.json()
