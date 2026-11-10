import logging
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from app.db import get_sessionmaker
from app.enums import ItemStatus, JobKind
from app.ingest import openlibrary as ol
from app.ingest import wikidata as wd
from app.ingest.links import link_adaptations
from app.ingest.store import compute_status, upsert_item
from app.jobs.runner import JobContext, handler
from app.models import Item, ItemSource

log = logging.getLogger("ingest.refresh")

BATCH = 50


async def _due(sm, ctx: JobContext, source: str, item_type: str | None, last_id: int, limit: int):
    cutoff = datetime.now(UTC) - timedelta(
        days=float(ctx.params.get("older_than_days", ctx.settings.refresh_after_days))
    )
    stmt = (
        select(ItemSource.id, ItemSource.source_id, ItemSource.raw, Item)
        .join(Item, Item.id == ItemSource.item_id)
        .where(
            ItemSource.source == source,
            ItemSource.id > last_id,
            or_(
                ItemSource.fetched_at < cutoff,
                ItemSource.expires_at < datetime.now(UTC),
            ),
        )
        .order_by(ItemSource.id)
        .limit(limit)
    )
    if item_type:
        stmt = stmt.where(Item.item_type == item_type)
    async with sm() as session:
        return (await session.execute(stmt)).all()


async def _reset_stale_profile(item: Item, synopsis_changed: bool, session) -> None:
    if synopsis_changed and item.profile is not None:
        await session.delete(item.profile)


@handler(JobKind.REFRESH, wd.SOURCE)
async def refresh_wikidata(ctx: JobContext) -> None:
    s = ctx.settings
    kind_name = ctx.params.get("kind")
    if kind_name is not None and kind_name not in wd.KINDS:
        raise ValueError(f"unknown kind {kind_name!r}, expected one of {sorted(wd.KINDS)}")
    kinds = {k.item_type.value: k for k in wd.KINDS.values()}
    item_type = wd.KINDS[kind_name].item_type.value if kind_name else None
    cap = int(ctx.params.get("limit", 0)) or None
    sm = get_sessionmaker()
    api, rest = wd.make_api_client(s), wd.make_rest_client(s)
    labels: dict[str, str] = {}
    last_id = int(ctx.cursor.get("last_id", 0))
    done = int(ctx.stats.get("checked", 0))
    try:
        while cap is None or done < cap:
            if await ctx.cancelled():
                return
            take = BATCH if cap is None else min(BATCH, cap - done)
            rows = await _due(sm, ctx, wd.SOURCE, item_type, last_id, take)
            if not rows:
                break
            data = await api.get_json(
                "",
                {
                    "action": "wbgetentities",
                    "ids": "|".join(r.source_id for r in rows),
                    "props": "labels|aliases|sitelinks|claims",
                    "languages": "en|ru",
                    "sitefilter": "enwiki",
                    "format": "json",
                },
            )
            entities = data.get("entities", {})
            parsed = []
            for r in rows:
                item = r.Item
                kind = kinds[item.item_type]
                p = wd.parse_entity(
                    entities.get(r.source_id, {"id": r.source_id}),
                    int((r.raw or {}).get("sitelinks", 0)),
                    kind.item_type,
                    kind.creator_prop,
                )
                parsed.append((r, p))
            await wd.resolve_labels(
                api,
                [
                    x
                    for _, p in parsed
                    if p
                    for x in p[0].raw["genre_ids"] + p[0].raw["creator_ids"]
                ],
                labels,
            )
            async with sm() as session:
                for r, p in parsed:
                    if p is None:
                        ctx.stats["missing"] = ctx.stats.get("missing", 0) + 1
                        src = (
                            await session.execute(select(ItemSource).where(ItemSource.id == r.id))
                        ).scalar_one()
                        src.fetched_at = datetime.now(UTC)
                        continue
                    item = await session.get(Item, r.Item.id, options=[selectinload(Item.profile)])
                    rec, wiki_title = p
                    rec.tags = [t for t in (labels.get(g) for g in rec.raw["genre_ids"]) if t]
                    rec.creators = [
                        c for c in (labels.get(x) for x in rec.raw["creator_ids"]) if c
                    ][:5]
                    rec.synopsis, rec.cover_url = None, None
                    if wiki_title:
                        try:
                            summary = await rest.get_json(
                                f"/page/summary/{quote(wiki_title.replace(' ', '_'), safe='')}"
                            )
                            rec.synopsis, rec.cover_url = wd.parse_summary(summary)
                        except Exception as exc:
                            log.warning(
                                "summary failed for %s, keeping the stored text: %s",
                                rec.source_id,
                                exc,
                            )
                            rec.synopsis, rec.cover_url = item.synopsis, item.cover_url
                            ctx.stats["failed"] = ctx.stats.get("failed", 0) + 1
                    changed = await _apply(session, item, rec, s)
                    ctx.stats["changed"] = ctx.stats.get("changed", 0) + int(changed)
                await session.commit()
            last_id = rows[-1].id
            done += len(rows)
            log.info("wikidata refresh checked=%d last_source_row=%d", done, last_id)
            await ctx.checkpoint({"last_id": last_id}, checked=done)
        async with sm() as session:
            ctx.stats["linked"] = await link_adaptations(session)
        await ctx.checkpoint({"last_id": last_id})
    finally:
        ctx.stats["http"] = {c.name: dict(c.stats) for c in (api, rest)}
        for c in (api, rest):
            await c.aclose()


async def _apply(session, item: Item, rec, s) -> bool:
    before = (item.synopsis, list(item.tags or []), item.year, item.status)
    await upsert_item(session, rec, s.min_synopsis_chars, s.min_tags_for_index)
    synopsis_changed = before[0] != item.synopsis
    embed_changed = synopsis_changed or before[1] != list(item.tags or []) or before[2] != item.year
    if (
        before[3] == ItemStatus.INDEXED.value
        and item.status == ItemStatus.PENDING.value
        and not embed_changed
    ):
        item.status = ItemStatus.INDEXED.value
    await _reset_stale_profile(item, synopsis_changed, session)
    return embed_changed


@handler(JobKind.REFRESH, ol.SOURCE)
async def refresh_openlibrary(ctx: JobContext) -> None:
    s = ctx.settings
    cap = int(ctx.params.get("limit", 0)) or None
    sm = get_sessionmaker()
    client = ol.make_client(s)
    last_id = int(ctx.cursor.get("last_id", 0))
    done = int(ctx.stats.get("checked", 0))
    try:
        while cap is None or done < cap:
            if await ctx.cancelled():
                return
            take = 20 if cap is None else min(20, cap - done)
            rows = await _due(sm, ctx, ol.SOURCE, None, last_id, take)
            if not rows:
                break
            for r in rows:
                desc = None
                try:
                    desc = ol.parse_work_description(
                        await client.get_json(f"/works/{r.source_id}.json")
                    )
                except Exception as exc:
                    log.warning("work %s failed, keeping the stored text: %s", r.source_id, exc)
                    ctx.stats["failed"] = ctx.stats.get("failed", 0) + 1
                async with sm() as session:
                    item = await session.get(Item, r.Item.id, options=[selectinload(Item.profile)])
                    src = (
                        await session.execute(select(ItemSource).where(ItemSource.id == r.id))
                    ).scalar_one()
                    src.fetched_at = datetime.now(UTC)
                    if desc and desc != item.synopsis:
                        item.synopsis = desc
                        item.status = compute_status(
                            desc, item.tags or [], s.min_synopsis_chars, s.min_tags_for_index
                        ).value
                        await _reset_stale_profile(item, True, session)
                        ctx.stats["changed"] = ctx.stats.get("changed", 0) + 1
                    await session.commit()
                last_id = r.id
            done += len(rows)
            log.info("openlibrary refresh checked=%d last_source_row=%d", done, last_id)
            await ctx.checkpoint({"last_id": last_id}, checked=done)
    finally:
        ctx.stats["http"] = {client.name: dict(client.stats)}
        await client.aclose()
