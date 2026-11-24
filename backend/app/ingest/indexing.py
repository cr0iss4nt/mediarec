import logging

from qdrant_client import AsyncQdrantClient, models
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.db import get_sessionmaker
from app.enums import ItemStatus, JobKind
from app.jobs.runner import JobContext, handler
from app.llm.ollama import OllamaClient
from app.models import Item
from app.pipeline.embedtext import build_embed_text
from app.qdrant_store import ensure_collection, get_qdrant

log = logging.getLogger("indexing")


def make_ollama(s: Settings) -> OllamaClient:
    return OllamaClient(s)


def make_qdrant(s: Settings) -> AsyncQdrantClient:
    return get_qdrant(s)


def payload_of(item: Item) -> dict:
    p: dict = {"medium": item.medium}
    if item.year is not None:
        p["year"] = item.year
    if item.popularity_pct is not None:
        p["popularity_pct"] = item.popularity_pct
    return p


async def prune_unindexable(qdrant: AsyncQdrantClient, s: Settings, ctx: JobContext) -> int:
    sm = get_sessionmaker()
    last_id, removed = 0, 0
    while not await ctx.cancelled():
        async with sm() as session:
            ids = (
                (
                    await session.execute(
                        select(Item.id)
                        .where(Item.id > last_id, Item.status == ItemStatus.INSUFFICIENT_TEXT.value)
                        .order_by(Item.id)
                        .limit(s.embed_batch_size * 10)
                    )
                )
                .scalars()
                .all()
            )
        if not ids:
            break
        await qdrant.delete(
            s.qdrant_collection, points_selector=models.PointIdsList(points=list(ids))
        )
        last_id = ids[-1]
        removed += len(ids)
    return removed


@handler(JobKind.REINDEX)
async def run_reindex(ctx: JobContext) -> None:
    s = ctx.settings
    force = bool(ctx.params.get("force", False))
    payload_only = bool(ctx.params.get("payload_only", False))
    index_pending = bool(ctx.params.get("index_pending", False))
    statuses = [ItemStatus.PENDING.value, ItemStatus.INDEXED.value]
    if payload_only:
        statuses = [ItemStatus.INDEXED.value]
        if index_pending:
            statuses.append(ItemStatus.PENDING.value)
    elif not force:
        statuses = [ItemStatus.PENDING.value]
    sm = get_sessionmaker()
    qdrant = make_qdrant(s)
    llm = None if payload_only and not index_pending else make_ollama(s)
    last_id = int(ctx.cursor.get("last_id", 0))
    total = int(ctx.stats.get("indexed", 0))
    payload_synced = int(ctx.stats.get("payload_synced", 0))
    try:
        await ensure_collection(qdrant, s)
        while True:
            if await ctx.cancelled():
                return
            async with sm() as session:
                items = (
                    (
                        await session.execute(
                            select(Item)
                            .where(Item.id > last_id, Item.status.in_(statuses))
                            .options(selectinload(Item.profile))
                            .order_by(Item.id)
                            .limit(s.embed_batch_size)
                        )
                    )
                    .scalars()
                    .all()
                )
                if not items:
                    break
                if payload_only and index_pending:
                    existing = [i for i in items if i.status == ItemStatus.INDEXED.value]
                    pending = [i for i in items if i.status == ItemStatus.PENDING.value]
                    if existing:
                        await qdrant.batch_update_points(
                            s.qdrant_collection,
                            [
                                models.SetPayloadOperation(
                                    set_payload=models.SetPayload(
                                        payload=payload_of(i), points=[i.id]
                                    )
                                )
                                for i in existing
                            ],
                        )
                        payload_synced += len(existing)
                    if pending:
                        texts = [
                            build_embed_text(
                                i,
                                i.profile if s.profile_enabled else None,
                                s.embed_max_chars,
                            )
                            for i in pending
                        ]
                        vectors = await llm.embed(texts)
                        await qdrant.upsert(
                            s.qdrant_collection,
                            [
                                models.PointStruct(id=i.id, vector=v, payload=payload_of(i))
                                for i, v in zip(pending, vectors, strict=True)
                            ],
                        )
                        for item in pending:
                            item.status = ItemStatus.INDEXED.value
                        await session.commit()
                elif payload_only:
                    await qdrant.batch_update_points(
                        s.qdrant_collection,
                        [
                            models.SetPayloadOperation(
                                set_payload=models.SetPayload(payload=payload_of(i), points=[i.id])
                            )
                            for i in items
                        ],
                    )
                    payload_synced += len(items)
                else:
                    use_profile = s.profile_enabled
                    texts = [
                        build_embed_text(i, i.profile if use_profile else None, s.embed_max_chars)
                        for i in items
                    ]
                    vectors = await llm.embed(texts)
                    await qdrant.upsert(
                        s.qdrant_collection,
                        [
                            models.PointStruct(id=i.id, vector=v, payload=payload_of(i))
                            for i, v in zip(items, vectors, strict=True)
                        ],
                    )
                    for i in items:
                        i.status = ItemStatus.INDEXED.value
                    await session.commit()
                last_id = items[-1].id
                if payload_only and index_pending:
                    total += len(pending)
                elif not payload_only:
                    total += len(items)
            log.info(
                "%s batch done last_id=%d total=%d payload_synced=%d",
                (
                    "index and payload"
                    if payload_only and index_pending
                    else "payload" if payload_only else "index"
                ),
                last_id,
                total,
                payload_synced,
            )
            await ctx.checkpoint(
                {"last_id": last_id}, indexed=total, payload_synced=payload_synced
            )
        if not payload_only or index_pending:
            pruned = await prune_unindexable(qdrant, s, ctx)
            log.info("pruned %d points of items without enough text", pruned)
            await ctx.checkpoint({"last_id": last_id}, indexed=total, pruned=pruned)
    finally:
        await qdrant.close()
        if llm:
            await llm.aclose()
