import asyncio
import json
import logging
from collections.abc import AsyncIterator
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.config import Settings, get_settings
from app.pipeline.orchestrator import Deps, new_trace_id, run_recommend
from app.ratelimit import SlidingWindowLimiter

router = APIRouter(prefix="/api")
log = logging.getLogger("api.recommend")

_limiter: SlidingWindowLimiter | None = None
TERMINAL = {"clarification", "result", "error"}


class HistoryMessage(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=4000)


class RecommendRequest(BaseModel):
    message: str = Field(min_length=1, max_length=4000)
    history: list[HistoryMessage] = []
    clarification_round: int = Field(default=0, ge=0, le=100)


def get_deps(request: Request) -> Deps:
    return request.app.state.deps


def client_ip(request: Request, settings: Settings) -> str:
    if settings.trust_forwarded_for:
        forwarded = request.headers.get("x-forwarded-for", "")
        last = forwarded.split(",")[-1].strip()
        if last:
            return last
    return request.client.host if request.client else "unknown"


def rate_limit(request: Request, settings: Settings = Depends(get_settings)) -> None:
    global _limiter
    if _limiter is None or _limiter.limit != settings.rate_limit_per_minute:
        _limiter = SlidingWindowLimiter(settings.rate_limit_per_minute)
    if not _limiter.allow(client_ip(request, settings)):
        raise HTTPException(429, "rate limit exceeded")


def sse(event: str, data: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


async def with_keepalive(
    events: AsyncIterator[tuple[str, dict[str, Any]]], interval: float
) -> AsyncIterator[str]:
    queue: asyncio.Queue = asyncio.Queue()

    async def pump() -> None:
        try:
            async for name, data in events:
                await queue.put((name, data))
        except Exception:
            log.exception("event stream failed")
            await queue.put(("error", {"code": "internal_error"}))
        finally:
            await queue.put(None)

    task = asyncio.create_task(pump())
    try:
        while True:
            try:
                item = await asyncio.wait_for(queue.get(), timeout=interval)
            except TimeoutError:
                yield ": keepalive\n\n"
                continue
            if item is None:
                return
            yield sse(*item)
    finally:
        if not task.done():
            log.info("client disconnected before the stream finished, cancelling the pipeline")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@router.post("/recommend", dependencies=[Depends(rate_limit)])
async def recommend(
    body: RecommendRequest,
    request: Request,
    deps: Annotated[Deps, Depends(get_deps)],
):
    s = deps.settings
    if len(body.message) > s.max_message_chars:
        raise HTTPException(422, "message too long")
    history = [h.model_dump() for h in body.history[-s.max_history_messages :]]
    trace_id = new_trace_id()
    events = run_recommend(
        deps,
        body.message,
        history,
        trace_id,
        request.is_disconnected,
        body.clarification_round,
    )

    accept = request.headers.get("accept", "")
    if "application/json" in accept and "text/event-stream" not in accept:
        last: tuple[str, dict[str, Any]] = (
            "error",
            {"code": "internal_error", "trace_id": trace_id},
        )
        async for name, data in events:
            if name in TERMINAL:
                last = (name, data)
        return JSONResponse({"event": last[0], "data": last[1]})

    return StreamingResponse(
        with_keepalive(events, s.sse_keepalive_s),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
