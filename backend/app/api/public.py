from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session

router = APIRouter(prefix="/api")

ATTRIBUTIONS = [
    {
        "source": "musicbrainz",
        "text": "Music data from MusicBrainz. Core data CC0; tags and ratings CC BY-NC-SA 3.0.",
    },
    {"source": "openlibrary", "text": "Book data from Open Library."},
    {"source": "wikidata", "text": "Wikidata (CC0)."},
    {"source": "wikipedia", "text": "Wikipedia (CC BY-SA)."},
    {"source": "jikan", "text": "Anime and manga data from MyAnimeList via the Jikan API."},
    {"source": "igdb", "text": "Game data from IGDB."},
]


@router.get("/health")
async def health(session: AsyncSession = Depends(get_session)) -> dict:
    await session.execute(text("SELECT 1"))
    return {"status": "ok"}


@router.get("/attributions")
async def attributions() -> list[dict]:
    return ATTRIBUTIONS
