import logging
from typing import Any

from sqlalchemy import select

from app.config import Settings
from app.db import get_sessionmaker
from app.enums import ItemType, JobKind
from app.ingest.http import SourceClient
from app.ingest.store import ItemRecord, compute_status, recompute_popularity, upsert_item
from app.jobs.runner import JobContext, handler
from app.models import Item, ItemSource

log = logging.getLogger("ingest.openlibrary")

SOURCE = "openlibrary"
SEARCH_FIELDS = (
    "key,title,first_publish_year,author_name,subject,cover_i,"
    "readinglog_count,want_to_read_count,ratings_count"
)
LICENSE = "Open Library record, license not verified"
ATTRIBUTION = "Book data from Open Library"


def make_client(settings: Settings) -> SourceClient:
    return SourceClient(
        settings.openlibrary_base_url, settings.openlibrary_rps, settings.user_agent
    )


def text_of(value: Any) -> str:
    if isinstance(value, dict):
        value = value.get("value", "")
    return value.strip() if isinstance(value, str) else ""


def parse_search_doc(doc: dict[str, Any]) -> ItemRecord | None:
    key = doc.get("key") or ""
    title = (doc.get("title") or "").strip()
    if not key.startswith("/works/") or not title:
        return None
    cover = doc.get("cover_i")
    return ItemRecord(
        source=SOURCE,
        source_id=key.removeprefix("/works/"),
        item_type=ItemType.BOOK,
        title=title,
        year=doc.get("first_publish_year"),
        creators=list(doc.get("author_name") or [])[:5],
        tags=[str(t) for t in (doc.get("subject") or [])[:30]],
        popularity_raw=float(doc.get("readinglog_count") or 0),
        cover_url=f"https://covers.openlibrary.org/b/id/{cover}-L.jpg" if cover else None,
        license=LICENSE,
        attribution=ATTRIBUTION,
        raw={
            k: doc.get(k)
            for k in ("want_to_read_count", "ratings_count", "readinglog_count")
            if doc.get(k) is not None
        },
    )


def parse_work_description(work: dict[str, Any]) -> str | None:
    return text_of(work.get("description")) or text_of(work.get("first_sentence")) or None


@handler(JobKind.INGEST, SOURCE)
async def ingest_openlibrary(ctx: JobContext) -> None:
    s = ctx.settings
    limit = int(ctx.params.get("limit", s.catalog_target_per_type))
    page_size = int(ctx.params.get("page_size", 100))
    sm = get_sessionmaker()
    client = make_client(s)
    try:
        if ctx.cursor.get("phase", "list") == "list":
            await _list_phase(ctx, client, sm, limit, page_size)
        if await ctx.cancelled():
            return
        await _description_phase(ctx, client, sm)
        async with sm() as session:
            await recompute_popularity(session, ItemType.BOOK)
            await session.commit()
    finally:
        ctx.stats["http"] = {client.name: dict(client.stats)}
        await client.aclose()


async def _list_phase(ctx: JobContext, client: SourceClient, sm, limit: int, page_size: int):
    s = ctx.settings
    page = int(ctx.cursor.get("page", 1))
    stored = int(ctx.stats.get("listed", 0))
    last_count = ctx.cursor.get("last_count")
    while stored < limit:
        if await ctx.cancelled():
            return
        data = await client.get_json(
            "/search.json",
            {
                "q": f"readinglog_count:[{s.openlibrary_min_readinglog} TO *]",
                "sort": s.openlibrary_sort,
                "fields": SEARCH_FIELDS,
                "limit": min(page_size, limit - stored),
                "page": page,
            },
        )
        docs = data.get("docs") or []
        if not docs:
            break
        counts = [float(d.get("readinglog_count") or 0) for d in docs]
        if counts != sorted(counts, reverse=True) or (
            last_count is not None and counts[0] > last_count
        ):
            raise RuntimeError(
                "search results are not sorted by readinglog_count descending; "
                "check OPENLIBRARY_SORT"
            )
        last_count = counts[-1]
        async with sm() as session:
            for doc in docs:
                rec = parse_search_doc(doc)
                if rec:
                    await upsert_item(session, rec, s.min_synopsis_chars, s.min_tags_for_index)
                    stored += 1
            await session.commit()
        page += 1
        log.info(
            "list page=%d stored=%d/%d last_readinglog=%s", page - 1, stored, limit, last_count
        )
        await ctx.checkpoint(
            {"phase": "list", "page": page, "last_count": last_count}, listed=stored
        )
    await ctx.checkpoint({"phase": "desc", "last_id": 0}, listed=stored)


async def _description_phase(ctx: JobContext, client: SourceClient, sm) -> None:
    s = ctx.settings
    last_id = int(ctx.cursor.get("last_id", 0)) if ctx.cursor.get("phase") == "desc" else 0
    described = int(ctx.stats.get("described", 0))
    while True:
        if await ctx.cancelled():
            return
        async with sm() as session:
            rows = (
                await session.execute(
                    select(Item.id, ItemSource.source_id)
                    .join(ItemSource, ItemSource.item_id == Item.id)
                    .where(ItemSource.source == SOURCE, Item.id > last_id, Item.synopsis.is_(None))
                    .order_by(Item.id)
                    .limit(20)
                )
            ).all()
        if not rows:
            return
        for item_id, work_id in rows:
            work = await client.get_json(f"/works/{work_id}.json")
            desc = parse_work_description(work)
            if desc:
                async with sm() as session:
                    item = await session.get(Item, item_id)
                    item.synopsis = desc
                    item.status = compute_status(
                        desc, item.tags, s.min_synopsis_chars, s.min_tags_for_index
                    ).value
                    await session.commit()
                described += 1
            last_id = item_id
        log.info("descriptions fetched=%d last_item_id=%d", described, last_id)
        await ctx.checkpoint({"phase": "desc", "last_id": last_id}, described=described)
