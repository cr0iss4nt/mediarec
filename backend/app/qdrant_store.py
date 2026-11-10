from qdrant_client import AsyncQdrantClient, models

from app.config import Settings, get_settings


def get_qdrant(settings: Settings | None = None) -> AsyncQdrantClient:
    s = settings or get_settings()
    return AsyncQdrantClient(url=s.qdrant_url)


async def ensure_collection(client: AsyncQdrantClient, settings: Settings | None = None) -> bool:
    s = settings or get_settings()
    if await client.collection_exists(s.qdrant_collection):
        info = await client.get_collection(s.qdrant_collection)
        size = info.config.params.vectors.size  # type: ignore[union-attr]
        if size != s.embed_dim:
            raise RuntimeError(
                f"collection {s.qdrant_collection} has size {size}, EMBED_DIM is {s.embed_dim}"
            )
        return False
    await client.create_collection(
        collection_name=s.qdrant_collection,
        vectors_config=models.VectorParams(size=s.embed_dim, distance=models.Distance.COSINE),
    )
    await client.create_payload_index(
        collection_name=s.qdrant_collection,
        field_name="medium",
        field_schema=models.PayloadSchemaType.KEYWORD,
    )
    return True
