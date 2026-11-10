from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.enums import ITEM_TYPE_MEDIUM, ItemStatus, ItemType
from app.models import Item, ItemSource, ItemTitle
from app.text import normalize_title


@dataclass
class ItemRecord:
    source: str
    source_id: str
    item_type: ItemType
    title: str
    year: int | None = None
    creators: list[Any] = field(default_factory=list)
    synopsis: str | None = None
    tags: list[str] = field(default_factory=list)
    popularity_raw: float | None = None
    cover_url: str | None = None
    wikidata_qid: str | None = None
    titles: list[tuple[str, str | None]] = field(default_factory=list)
    license: str | None = None
    attribution: str | None = None
    raw: dict[str, Any] | None = None
    expires_at: datetime | None = None


def compute_status(
    synopsis: str | None, tags: list[str], min_synopsis_chars: int, min_tags: int
) -> ItemStatus:
    if synopsis and len(synopsis.strip()) >= min_synopsis_chars:
        return ItemStatus.PENDING
    if len(tags) >= min_tags:
        return ItemStatus.PENDING
    return ItemStatus.INSUFFICIENT_TEXT


async def upsert_item(
    session: AsyncSession, rec: ItemRecord, min_synopsis_chars: int, min_tags: int
) -> tuple[int, bool]:
    src = (
        await session.execute(
            select(ItemSource).where(
                ItemSource.source == rec.source, ItemSource.source_id == rec.source_id
            )
        )
    ).scalar_one_or_none()

    created = src is None
    if created:
        item = Item(
            medium=ITEM_TYPE_MEDIUM[rec.item_type].value,
            item_type=rec.item_type.value,
            title=rec.title,
        )
        session.add(item)
        await session.flush()
        src = ItemSource(item_id=item.id, source=rec.source, source_id=rec.source_id)
        session.add(src)
    else:
        item = await session.get(Item, src.item_id)

    item.title = rec.title
    item.year = rec.year
    item.creators = rec.creators
    item.synopsis = rec.synopsis
    item.tags = rec.tags
    item.popularity_raw = rec.popularity_raw
    item.cover_url = rec.cover_url
    if rec.wikidata_qid:
        item.wikidata_qid = rec.wikidata_qid
    item.status = compute_status(rec.synopsis, rec.tags, min_synopsis_chars, min_tags).value

    src.license = rec.license
    src.attribution = rec.attribution
    src.raw = rec.raw
    src.expires_at = rec.expires_at
    src.fetched_at = datetime.now(UTC)

    await session.execute(delete(ItemTitle).where(ItemTitle.item_id == item.id))
    seen: set[str] = set()
    for i, (title, lang) in enumerate([(rec.title, "en"), *rec.titles]):
        norm = normalize_title(title)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        session.add(
            ItemTitle(item_id=item.id, title=title, title_norm=norm, lang=lang, is_primary=(i == 0))
        )
    await session.flush()
    return item.id, created


async def recompute_popularity(session: AsyncSession, item_type: ItemType) -> None:
    await session.execute(
        text(
            """
            UPDATE items SET popularity_pct = r.pct
            FROM (
                SELECT id, percent_rank() OVER (ORDER BY popularity_raw) AS pct
                FROM items
                WHERE item_type = :t AND popularity_raw IS NOT NULL
            ) r
            WHERE items.id = r.id
            """
        ),
        {"t": item_type.value},
    )
