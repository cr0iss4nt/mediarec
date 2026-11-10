import asyncio
import logging
import time
import traceback
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings, get_settings
from app.db import get_sessionmaker
from app.enums import JobKind, JobStatus
from app.jobs.queue import claim_next, enqueue_payload_sync, requeue_interrupted
from app.logging_config import job_id_var, truncate
from app.models import IngestJob

log = logging.getLogger("worker")


class JobContext:
    def __init__(
        self,
        job_id: int,
        params: dict[str, Any],
        cursor: dict[str, Any] | None,
        sm: async_sessionmaker[AsyncSession],
        settings: Settings,
    ):
        self.job_id = job_id
        self.params = params
        self.cursor = cursor or {}
        self.stats: dict[str, Any] = {}
        self.sm = sm
        self.settings = settings

    async def checkpoint(self, cursor: dict[str, Any], **stats: Any) -> None:
        self.cursor = cursor
        self.stats.update(stats)
        log.debug("job %s checkpoint cursor=%s stats=%s", self.job_id, cursor, self.stats)
        async with self.sm() as s:
            job = await s.get(IngestJob, self.job_id)
            job.cursor = cursor
            job.stats = dict(self.stats)
            await s.commit()

    async def cancelled(self) -> bool:
        async with self.sm() as s:
            job = await s.get(IngestJob, self.job_id)
            return job.status == JobStatus.CANCEL_REQUESTED


Handler = Callable[[JobContext], Awaitable[None]]
HANDLERS: dict[tuple[str, str], Handler] = {}


def handler(kind: JobKind, source: str = "*") -> Callable[[Handler], Handler]:
    def deco(fn: Handler) -> Handler:
        HANDLERS[(kind.value, source)] = fn
        return fn

    return deco


def find_handler(kind: str, source: str) -> Handler | None:
    return HANDLERS.get((kind, source)) or HANDLERS.get((kind, "*"))


@handler(JobKind.NOOP)
async def noop(ctx: JobContext) -> None:
    steps = int(ctx.params.get("steps", 3))
    delay = float(ctx.params.get("delay_s", 0.0))
    for i in range(int(ctx.cursor.get("step", 0)), steps):
        if await ctx.cancelled():
            return
        await asyncio.sleep(delay)
        await ctx.checkpoint({"step": i + 1}, steps_done=i + 1)


def load_handlers() -> None:
    import app.ingest.indexing  # noqa: F401
    import app.ingest.links  # noqa: F401
    import app.ingest.openlibrary  # noqa: F401
    import app.ingest.profiles  # noqa: F401
    import app.ingest.refresh  # noqa: F401
    import app.ingest.wikidata  # noqa: F401


async def process_one(sm: async_sessionmaker[AsyncSession], settings: Settings) -> bool:
    async with sm() as s:
        job = await claim_next(s)
    if job is None:
        return False
    token = job_id_var.set(str(job.id))
    started = time.perf_counter()
    try:
        ctx = JobContext(job.id, job.params, job.cursor, sm, settings)
        ctx.stats = dict(job.stats or {})
        log.info(
            "job started kind=%s source=%s params=%s resume_cursor=%s",
            job.kind,
            job.source,
            truncate(job.params, 300),
            job.cursor,
        )
        error: str | None = None
        fn = find_handler(job.kind, job.source)
        if fn is None:
            error = f"no handler for {job.kind}:{job.source}"
            log.error("%s (registered: %s)", error, sorted(HANDLERS))
        else:
            try:
                await fn(ctx)
            except Exception as exc:
                log.exception("job failed in handler %s:%s", job.kind, job.source)
                tb = truncate(traceback.format_exc()[-3000:], 3000)
                error = f"{type(exc).__name__}: {exc}\n{tb}"
        async with sm() as s:
            row = await s.get(IngestJob, job.id)
            if error:
                row.status = JobStatus.FAILED
                row.error = error
            elif row.status == JobStatus.CANCEL_REQUESTED:
                row.status = JobStatus.CANCELLED
            else:
                row.status = JobStatus.DONE
            row.stats = dict(ctx.stats)
            row.finished_at = datetime.now(UTC)
            final = row.status
            await s.commit()
        log.log(
            logging.ERROR if error else logging.INFO,
            "job finished status=%s duration=%.1fs stats=%s",
            final,
            time.perf_counter() - started,
            truncate(ctx.stats, 500),
        )
        if (
            final == JobStatus.DONE
            and job.kind in (JobKind.INGEST, JobKind.REFRESH)
            and settings.sync_payload_after_ingest
            and job.params.get("sync_payload", True)
        ):
            try:
                async with sm() as s:
                    queued = await enqueue_payload_sync(s)
                if queued:
                    log.info("queued payload sync job %d after %s", queued.id, job.kind)
            except Exception:
                log.exception("could not queue the payload sync job")
        return True
    finally:
        job_id_var.reset(token)


async def run_worker(stop: asyncio.Event | None = None) -> None:
    load_handlers()
    settings = get_settings()
    sm = get_sessionmaker()
    stop = stop or asyncio.Event()
    log.info(
        "worker started handlers=%s poll=%.1fs",
        sorted(f"{k}:{s}" for k, s in HANDLERS),
        settings.worker_poll_interval_s,
    )
    async with sm() as s:
        n = await requeue_interrupted(s)
    if n:
        log.warning("requeued %d interrupted jobs from a previous worker run", n)
    last_beat = time.monotonic()
    last_housekeeping = float("-inf")
    while not stop.is_set():
        if time.monotonic() - last_housekeeping >= settings.housekeeping_interval_s:
            last_housekeeping = time.monotonic()
            try:
                from app.housekeeping import purge_logs

                queries, app_logs = await purge_logs(settings)
                if queries or app_logs:
                    log.info("purged %d query logs and %d app logs", queries, app_logs)
            except Exception:
                log.exception("log purge failed, retrying at the next interval")
        try:
            worked = await process_one(sm, settings)
        except Exception:
            log.exception("worker loop error, retrying in 5s")
            worked = False
            await asyncio.sleep(5)
        if time.monotonic() - last_beat > 60:
            last_beat = time.monotonic()
            log.info("worker alive, idle=%s", not worked)
        if not worked:
            try:
                await asyncio.wait_for(stop.wait(), timeout=settings.worker_poll_interval_s)
            except TimeoutError:
                pass
