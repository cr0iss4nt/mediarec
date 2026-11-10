from typing import Any

from qdrant_client import AsyncQdrantClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import Settings
from app.eval.cases import ItemRef, RetrievalCase
from app.eval.metrics import hit_at_k, mean, recall_at_k, reciprocal_rank
from app.models import Item
from app.pipeline.resolve import Mention, resolve
from app.pipeline.retrieve import related_ids, retrieve_medium


async def resolve_ref(
    session: AsyncSession, ref: ItemRef, settings: Settings
) -> tuple[int | None, str]:
    if ref.id is not None:
        found = await session.get(Item, ref.id)
        return (ref.id, "ok") if found else (None, "id not found")
    if ref.qid:
        row = (await session.execute(select(Item.id).where(Item.wikidata_qid == ref.qid))).first()
        return (row[0], "ok") if row else (None, f"qid {ref.qid} not in catalog")
    res = await resolve(
        session,
        Mention(
            title=ref.title or "",
            medium_hint=ref.medium,
            year_hint=ref.year,
            creator_hint=ref.creator,
        ),
        settings,
    )
    if res.status == "resolved":
        return res.item_id, "ok"
    return None, f"{ref.title!r} {res.status}"


async def _resolve_all(
    session: AsyncSession, refs: list[ItemRef], settings: Settings, label: str, notes: list[str]
) -> list[int]:
    ids = []
    for ref in refs:
        item_id, why = await resolve_ref(session, ref, settings)
        if item_id is None:
            notes.append(f"{label}: {why}")
        else:
            ids.append(item_id)
    return ids


async def run_case(
    session: AsyncSession,
    qdrant: AsyncQdrantClient,
    settings: Settings,
    case: RetrievalCase,
    k: int,
) -> dict[str, Any]:
    notes: list[str] = []
    liked = await _resolve_all(session, case.liked, settings, "liked", notes)
    if not liked:
        return {"id": case.id, "status": "skipped", "reason": "; ".join(notes)}
    disliked = await _resolve_all(session, case.disliked, settings, "disliked", notes)
    expected = await _resolve_all(session, case.expected, settings, "expected", notes)
    if not expected:
        return {"id": case.id, "status": "skipped", "reason": "; ".join(notes)}

    exclude = await related_ids(session, liked)
    hits = await retrieve_medium(
        qdrant, settings, case.target_medium.value, liked, disliked, exclude
    )
    ranked = [h.item_id for h in hits]
    return {
        "id": case.id,
        "status": "ok",
        "target_medium": case.target_medium.value,
        "ranked": ranked[:k],
        "expected": expected,
        "hit": hit_at_k(ranked, expected, k),
        "recall": recall_at_k(ranked, expected, k),
        "rr": reciprocal_rank(ranked, expected),
        "notes": notes,
    }


def aggregate(results: list[dict[str, Any]], k: int) -> dict[str, Any]:
    ok = [r for r in results if r["status"] == "ok"]
    by_medium: dict[str, list[dict[str, Any]]] = {}
    for r in ok:
        by_medium.setdefault(r["target_medium"], []).append(r)
    return {
        "k": k,
        "cases": len(results),
        "evaluated": len(ok),
        "skipped": len(results) - len(ok),
        f"hit_at_{k}": mean(1.0 if r["hit"] else 0.0 for r in ok),
        f"recall_at_{k}": mean(r["recall"] for r in ok),
        "mrr": mean(r["rr"] for r in ok),
        "by_medium": {
            m: {"n": len(rs), f"hit_at_{k}": mean(1.0 if r["hit"] else 0.0 for r in rs)}
            for m, rs in by_medium.items()
        },
        "skipped_reasons": {r["id"]: r["reason"] for r in results if r["status"] == "skipped"},
    }


async def run_retrieval_eval(
    sm: async_sessionmaker[AsyncSession],
    qdrant: AsyncQdrantClient,
    settings: Settings,
    cases: list[RetrievalCase],
    *,
    strategy: str,
    collection: str | None = None,
    min_popularity: float = 0.0,
    k: int = 10,
) -> dict[str, Any]:
    cfg = settings.model_copy(
        update={
            "retrieval_strategy": strategy,
            "qdrant_collection": collection or settings.qdrant_collection,
            "min_popularity_pct": min_popularity,
            "candidates_per_medium": max(k, 10),
        }
    )
    results = []
    async with sm() as session:
        for case in cases:
            results.append(await run_case(session, qdrant, cfg, case, k))
    return {"metrics": aggregate(results, k), "cases": results}
