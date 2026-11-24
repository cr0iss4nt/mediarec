from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import JobStatus
from app.models import IngestJob


async def enqueue(
    session: AsyncSession, source: str, kind: str, params: dict[str, Any] | None = None
) -> IngestJob:
    job = IngestJob(source=source, kind=kind, params=params or {}, status=JobStatus.PENDING)
    session.add(job)
    await session.commit()
    await session.refresh(job)
    return job


async def claim_next(session: AsyncSession) -> IngestJob | None:
    stmt = (
        select(IngestJob)
        .where(IngestJob.status == JobStatus.PENDING)
        .order_by(IngestJob.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    job = (await session.execute(stmt)).scalar_one_or_none()
    if job is None:
        await session.rollback()
        return None
    job.status = JobStatus.RUNNING
    job.started_at = datetime.now(UTC)
    await session.commit()
    return job


async def request_cancel(session: AsyncSession, job_id: int) -> IngestJob | None:
    job = await session.get(IngestJob, job_id, with_for_update=True)
    if job is None:
        return None
    if job.status == JobStatus.PENDING:
        job.status = JobStatus.CANCELLED
        job.finished_at = datetime.now(UTC)
    elif job.status == JobStatus.RUNNING:
        job.status = JobStatus.CANCEL_REQUESTED
    await session.commit()
    return job


async def requeue_interrupted(session: AsyncSession) -> int:
    res = await session.execute(
        update(IngestJob)
        .where(IngestJob.status.in_([JobStatus.RUNNING, JobStatus.CANCEL_REQUESTED]))
        .values(status=JobStatus.PENDING)
    )
    await session.commit()
    return res.rowcount or 0


async def enqueue_payload_sync(session: AsyncSession) -> IngestJob | None:
    pending = (
        (
            await session.execute(
                select(IngestJob).where(
                    IngestJob.kind == "reindex", IngestJob.status == JobStatus.PENDING
                )
            )
        )
        .scalars()
        .all()
    )
    if any(
        (j.params or {}).get("payload_only") and (j.params or {}).get("index_pending")
        for j in pending
    ):
        return None
    return await enqueue(
        session, "local", "reindex", {"payload_only": True, "index_pending": True}
    )
