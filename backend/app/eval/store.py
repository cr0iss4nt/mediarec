from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import EvalRun


async def save_run(
    session: AsyncSession, suite: str, config: dict[str, Any], metrics: dict[str, Any]
) -> int:
    run = EvalRun(suite=suite, config=config, metrics=metrics)
    session.add(run)
    await session.commit()
    return run.id


async def latest_runs(session: AsyncSession, suite: str | None = None, limit: int = 50):
    stmt = select(EvalRun).order_by(EvalRun.id.desc()).limit(limit)
    if suite:
        stmt = stmt.where(EvalRun.suite == suite)
    return list((await session.execute(stmt)).scalars())
