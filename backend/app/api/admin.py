from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.recommend import RecommendRequest, get_deps
from app.db import get_session
from app.diagnostics import run_checks
from app.jobs.queue import enqueue, request_cancel
from app.logging_config import LEVELS
from app.models import AppLog, IngestJob, Item, ItemProfile, ItemTitle, QueryLog
from app.pipeline.orchestrator import Deps, new_trace_id, run_recommend
from app.schemas import (
    ItemBrief,
    ItemOut,
    JobCreate,
    JobOut,
    ProfilePage,
    ProfileRow,
    QueryLogOut,
    StatsOut,
)
from app.security import require_admin
from app.text import normalize_title

router = APIRouter(prefix="/admin", dependencies=[Depends(require_admin)])


@router.get("/jobs", response_model=list[JobOut])
async def list_jobs(
    limit: int = Query(50, le=200), session: AsyncSession = Depends(get_session)
) -> list[IngestJob]:
    rows = await session.execute(select(IngestJob).order_by(IngestJob.id.desc()).limit(limit))
    return list(rows.scalars())


@router.post("/jobs", response_model=JobOut, status_code=201)
async def create_job(body: JobCreate, session: AsyncSession = Depends(get_session)) -> IngestJob:
    return await enqueue(session, body.source, body.kind.value, body.params)


@router.post("/jobs/{job_id}/cancel", response_model=JobOut)
async def cancel_job(job_id: int, session: AsyncSession = Depends(get_session)) -> IngestJob:
    job = await request_cancel(session, job_id)
    if job is None:
        raise HTTPException(404, "job not found")
    return job


@router.get("/items", response_model=list[ItemBrief])
async def search_items(
    q: str = Query("", max_length=200),
    medium: str | None = None,
    limit: int = Query(25, le=100),
    session: AsyncSession = Depends(get_session),
) -> list[Item]:
    stmt = select(Item).order_by(Item.popularity_pct.desc().nulls_last(), Item.id).limit(limit)
    q = q.strip()
    if q.isdigit():
        stmt = select(Item).where(Item.id == int(q))
    elif q:
        norm = normalize_title(q)
        ids = select(ItemTitle.item_id).where(ItemTitle.title_norm.like(f"%{norm}%"))
        stmt = stmt.where(Item.id.in_(ids))
    if medium:
        stmt = stmt.where(Item.medium == medium)
    return list((await session.execute(stmt)).scalars())


@router.get("/stats", response_model=StatsOut)
async def stats(session: AsyncSession = Depends(get_session)) -> dict:
    items = await session.execute(
        select(Item.item_type, Item.status, func.count()).group_by(Item.item_type, Item.status)
    )
    jobs = await session.execute(select(IngestJob.status, func.count()).group_by(IngestJob.status))
    return {
        "items": [{"item_type": t, "status": st, "count": c} for t, st, c in items],
        "jobs": [{"status": st, "count": c} for st, c in jobs],
        "profiles": await session.scalar(select(func.count()).select_from(ItemProfile)) or 0,
        "indexed": await session.scalar(
            select(func.count()).select_from(Item).where(Item.status == "indexed")
        )
        or 0,
        "query_logs": await session.scalar(select(func.count()).select_from(QueryLog)) or 0,
    }


@router.get("/profiles", response_model=ProfilePage)
async def profiles(
    medium: str | None = None,
    offset: int = Query(0, ge=0),
    limit: int = Query(20, le=100),
    session: AsyncSession = Depends(get_session),
) -> dict:
    base = select(Item, ItemProfile).join(ItemProfile, ItemProfile.item_id == Item.id)
    if medium:
        base = base.where(Item.medium == medium)
    total = await session.scalar(select(func.count()).select_from(base.subquery())) or 0
    rows = (await session.execute(base.order_by(Item.id).offset(offset).limit(limit))).all()
    return {
        "total": total,
        "rows": [
            ProfileRow(
                id=i.id,
                title=i.title,
                medium=i.medium,
                synopsis=i.synopsis,
                themes=list(p.themes),
                moods=list(p.moods),
                model=p.model,
                vocab_version=p.vocab_version,
            )
            for i, p in rows
        ],
    }


@router.get("/items/{item_id}", response_model=ItemOut)
async def get_item(item_id: int, session: AsyncSession = Depends(get_session)) -> Item:
    stmt = (
        select(Item)
        .where(Item.id == item_id)
        .options(selectinload(Item.titles), selectinload(Item.sources), selectinload(Item.profile))
    )
    item = (await session.execute(stmt)).scalar_one_or_none()
    if item is None:
        raise HTTPException(404, "item not found")
    return item


@router.get("/query-logs", response_model=list[QueryLogOut])
async def query_logs(
    limit: int = Query(50, le=200), session: AsyncSession = Depends(get_session)
) -> list[QueryLog]:
    rows = await session.execute(select(QueryLog).order_by(QueryLog.ts.desc()).limit(limit))
    return list(rows.scalars())


@router.post("/debug/recommend")
async def debug_recommend(
    body: RecommendRequest,
    deps: Annotated[Deps, Depends(get_deps)],
    session: AsyncSession = Depends(get_session),
) -> dict:
    trace_id = new_trace_id()
    history = [h.model_dump() for h in body.history[-deps.settings.max_history_messages :]]
    events = [
        {"event": name, "data": data}
        async for name, data in run_recommend(
            deps, body.message, history, trace_id, clarification_round=body.clarification_round
        )
    ]
    log = await session.get(QueryLog, trace_id)
    return {
        "trace_id": trace_id,
        "events": events,
        "log": QueryLogOut.model_validate(log).model_dump(mode="json") if log else None,
    }


@router.get("/diagnostics")
async def diagnostics(deps: Annotated[Deps, Depends(get_deps)], deep: bool = False) -> list[dict]:
    return [c.as_dict() for c in await run_checks(deps, deep)]


@router.get("/logs")
async def app_logs(
    level: str = "WARNING",
    trace_id: str | None = None,
    job_id: int | None = None,
    logger: str | None = None,
    process: str | None = None,
    limit: int = Query(200, le=1000),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    minimum = LEVELS.get(level.upper())
    if minimum is None:
        raise HTTPException(422, f"unknown level {level!r}")
    stmt = select(AppLog).where(AppLog.level.in_([n for n, v in LEVELS.items() if v >= minimum]))
    if trace_id:
        stmt = stmt.where(AppLog.trace_id == trace_id)
    if job_id is not None:
        stmt = stmt.where(AppLog.job_id == job_id)
    if logger:
        stmt = stmt.where(AppLog.logger.like(f"{logger}%"))
    if process:
        stmt = stmt.where(AppLog.process == process)
    rows = (await session.execute(stmt.order_by(AppLog.id.desc()).limit(limit))).scalars().all()
    return [
        {
            "id": r.id,
            "ts": r.ts.isoformat(),
            "level": r.level,
            "logger": r.logger,
            "message": r.message,
            "trace_id": r.trace_id,
            "job_id": r.job_id,
            "request_id": r.request_id,
            "process": r.process,
            "exc_text": r.exc_text,
        }
        for r in rows
    ]
