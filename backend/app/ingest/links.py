from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import JobKind
from app.jobs.runner import JobContext, handler

_LINK_SQL = text(
    """
    UPDATE items i SET adaptation_of = b.id
    FROM item_sources s, items b
    WHERE s.item_id = i.id
      AND s.source = 'wikidata'
      AND jsonb_typeof(s.raw -> 'based_on') = 'array'
      AND b.wikidata_qid IN (SELECT jsonb_array_elements_text(s.raw -> 'based_on'))
      AND b.id <> i.id
      AND i.adaptation_of IS DISTINCT FROM b.id
    """
)


async def link_adaptations(session: AsyncSession) -> int:
    res = await session.execute(_LINK_SQL)
    await session.commit()
    return res.rowcount or 0


@handler(JobKind.LINK)
async def run_link(ctx: JobContext) -> None:
    async with ctx.sm() as session:
        ctx.stats["linked"] = await link_adaptations(session)
