import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete

from app.config import Settings
from app.db import get_sessionmaker
from app.models import AppLog, QueryLog

log = logging.getLogger("housekeeping")


async def purge_logs(settings: Settings) -> tuple[int, int]:
    cutoff = datetime.now(UTC) - timedelta(days=settings.log_retention_days)
    async with get_sessionmaker()() as s:
        queries = await s.execute(delete(QueryLog).where(QueryLog.ts < cutoff))
        app_logs = await s.execute(delete(AppLog).where(AppLog.ts < cutoff))
        await s.commit()
    return queries.rowcount, app_logs.rowcount
