from dataclasses import dataclass

from qdrant_client import AsyncQdrantClient, models
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings


@dataclass
class Hit:
    item_id: int
    score: float
    vector: list[float]
    payload: dict


async def related_ids(session: AsyncSession, ids: list[int]) -> set[int]:
    if not ids:
        return set()
    rows = await session.execute(
        text(
            """
            WITH RECURSIVE comp(id) AS (
                SELECT unnest(CAST(:ids AS bigint[]))
                UNION
                SELECT CASE WHEN i.id = comp.id THEN i.adaptation_of ELSE i.id END
                FROM comp JOIN items i
                  ON (i.id = comp.id AND i.adaptation_of IS NOT NULL)
                  OR i.adaptation_of = comp.id
            )
            SELECT id FROM comp
            """
        ),
        {"ids": ids},
    )
    return {r[0] for r in rows}


def build_filter(medium: str, exclude: set[int], min_pct: float) -> models.Filter:
    must: list = [models.FieldCondition(key="medium", match=models.MatchValue(value=medium))]
    if min_pct > 0:
        must.append(
            models.Filter(
                should=[
                    models.FieldCondition(key="popularity_pct", range=models.Range(gte=min_pct)),
                    models.IsEmptyCondition(is_empty=models.PayloadField(key="popularity_pct")),
                ]
            )
        )
    must_not = [models.HasIdCondition(has_id=sorted(exclude))] if exclude else None
    return models.Filter(must=must, must_not=must_not)


async def retrieve_medium(
    client: AsyncQdrantClient,
    settings: Settings,
    medium: str,
    positives: list[int | list[float]],
    negatives: list[int | list[float]],
    exclude: set[int],
) -> list[Hit]:
    res = await client.query_points(
        settings.qdrant_collection,
        query=models.RecommendQuery(
            recommend=models.RecommendInput(
                positive=positives,
                negative=negatives or None,
                strategy=models.RecommendStrategy(settings.retrieval_strategy),
            )
        ),
        query_filter=build_filter(medium, exclude, settings.min_popularity_pct),
        limit=settings.candidates_per_medium,
        with_payload=True,
        with_vectors=True,
    )
    return [Hit(int(p.id), p.score, list(p.vector), dict(p.payload or {})) for p in res.points]
