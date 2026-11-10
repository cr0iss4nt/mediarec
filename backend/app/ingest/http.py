import logging
import time
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

import httpx
from tenacity import (
    RetryCallState,
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_exponential,
)

from app.logging_config import truncate
from app.ratelimit import TokenBucket

log = logging.getLogger("ingest.http")


def _retryable(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 429 or exc.response.status_code >= 500
    return isinstance(exc, httpx.TransportError)


def _log_retry(state: RetryCallState) -> None:
    client, path, method = state.args[0], state.args[1], state.args[2]
    exc = state.outcome.exception() if state.outcome else None
    log.warning(
        "%s %s %s failed (%s: %s), attempt %d of 5, retrying in %.0fs",
        client.name,
        method,
        path,
        type(exc).__name__,
        truncate(str(exc), 200),
        state.attempt_number,
        state.next_action.sleep if state.next_action else 0,
    )


def _retry_wait(state: RetryCallState) -> float:
    exc = state.outcome.exception() if state.outcome else None
    if isinstance(exc, httpx.HTTPStatusError):
        retry_after = exc.response.headers.get("Retry-After")
        if retry_after:
            try:
                return max(0.0, float(retry_after))
            except ValueError:
                try:
                    retry_at = parsedate_to_datetime(retry_after)
                    if retry_at.tzinfo is None:
                        retry_at = retry_at.replace(tzinfo=UTC)
                    return max(0.0, (retry_at - datetime.now(UTC)).total_seconds())
                except (TypeError, ValueError, OverflowError):
                    pass
    return wait_exponential(multiplier=1, min=1, max=30)(state)


class SourceClient:
    def __init__(
        self,
        base_url: str,
        rps: float,
        user_agent: str,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 60,
        name: str = "http",
    ):
        self.name = name
        self._bucket = TokenBucket(rps, burst=1)
        self._client = httpx.AsyncClient(
            base_url=base_url,
            headers={"User-Agent": user_agent, "Accept": "application/json"},
            transport=transport,
            timeout=timeout,
            follow_redirects=True,
        )
        self.stats = {"requests": 0, "errors": 0, "total_ms": 0}

    async def aclose(self) -> None:
        await self._client.aclose()

    async def get_json(self, path: str, params: dict | None = None) -> Any:
        return await self._call("GET", path, params, None, None)

    async def post_json(
        self,
        path: str,
        params: dict | None = None,
        content: str | None = None,
        headers: dict | None = None,
    ) -> Any:
        return await self._call("POST", path, params, content, headers)

    async def _call(
        self,
        method: str,
        path: str,
        params: dict | None,
        content: str | None,
        headers: dict | None,
    ) -> Any:
        try:
            return await self._attempt(path, method, params, content, headers)
        except httpx.HTTPStatusError as exc:
            log.error(
                "%s %s %s failed after retries: HTTP %s %s",
                self.name,
                method,
                path,
                exc.response.status_code,
                truncate(exc.response.text, 300),
            )
            raise
        except httpx.TransportError as exc:
            log.error(
                "%s %s %s failed after retries: %s: %s",
                self.name,
                method,
                path,
                type(exc).__name__,
                exc,
            )
            raise

    @retry(
        retry=retry_if_exception(_retryable),
        stop=stop_after_attempt(5),
        wait=_retry_wait,
        before_sleep=_log_retry,
        reraise=True,
    )
    async def _attempt(
        self,
        path: str,
        method: str,
        params: dict | None,
        content: str | None,
        headers: dict | None,
    ) -> Any:
        await self._bucket.acquire()
        started = time.perf_counter()
        self.stats["requests"] += 1
        try:
            r = await self._client.request(
                method, path, params=params, content=content, headers=headers
            )
            r.raise_for_status()
        except Exception:
            self.stats["errors"] += 1
            raise
        finally:
            ms = int((time.perf_counter() - started) * 1000)
            self.stats["total_ms"] += ms
        log.debug("%s %s %s -> %s in %dms", self.name, method, path, r.status_code, ms)
        return r.json()
