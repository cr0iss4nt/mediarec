import asyncio
import logging
import time
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlencode

import httpx

from app.config import Settings
from app.ingest.hits import SourceHit
from app.ingest.http import SourceClient

log = logging.getLogger("ingest.igdb")

SOURCE = "igdb"
ATTRIBUTION = "Game data from IGDB.com"
FIELDS = (
    "name,alternative_names.name,slug,summary,storyline,first_release_date,"
    "genres.name,themes.name,involved_companies.developer,involved_companies.company.name,"
    "total_rating_count"
)


def apicalypse_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def search_body(title: str, limit: int = 5) -> str:
    return f'search "{apicalypse_string(title)}"; fields {FIELDS}; limit {limit};'


def _names(entries: Any) -> list[str]:
    return [e["name"] for e in entries or [] if isinstance(e, dict) and e.get("name")]


def parse_hits(data: Any) -> list[SourceHit]:
    out: list[SourceHit] = []
    for g in data if isinstance(data, list) else []:
        if not isinstance(g, dict) or not g.get("name") or not g.get("slug"):
            continue
        year = None
        if isinstance(g.get("first_release_date"), int | float):
            year = datetime.fromtimestamp(g["first_release_date"], UTC).year
        developers = [
            ic["company"]["name"]
            for ic in g.get("involved_companies") or []
            if isinstance(ic, dict)
            and ic.get("developer")
            and isinstance(ic.get("company"), dict)
            and ic["company"].get("name")
        ]
        out.append(
            SourceHit(
                key=str(g.get("id", g["slug"])),
                title=g["name"],
                names=[g["name"], *_names(g.get("alternative_names"))],
                year=year,
                creators=developers,
                synopsis=(g.get("summary") or g.get("storyline") or "").strip() or None,
                tags=list(dict.fromkeys(_names(g.get("genres")) + _names(g.get("themes")))),
                url=f"https://www.igdb.com/games/{g['slug']}",
                weight=float(g.get("total_rating_count") or 0),
            )
        )
    return out


class IgdbClient:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None):
        self._id = settings.igdb_client_id
        self._secret = settings.igdb_client_secret
        self.api = SourceClient(
            settings.igdb_base_url,
            settings.igdb_rps,
            settings.user_agent,
            transport=transport,
            name="igdb",
        )
        self._auth = SourceClient(
            settings.twitch_base_url, 1, settings.user_agent, transport=transport, name="twitch"
        )
        self._token: str | None = None
        self._expires = 0.0
        self._lock = asyncio.Lock()

    @property
    def configured(self) -> bool:
        return bool(self._id and self._secret)

    async def aclose(self) -> None:
        await self.api.aclose()
        await self._auth.aclose()

    async def _bearer(self) -> str:
        async with self._lock:
            if self._token is None or time.monotonic() >= self._expires - 60:
                data = await self._auth.post_json(
                    "/oauth2/token",
                    content=urlencode(
                        {
                            "client_id": self._id,
                            "client_secret": self._secret,
                            "grant_type": "client_credentials",
                        }
                    ),
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
                )
                self._token = data["access_token"]
                self._expires = time.monotonic() + float(data.get("expires_in", 0))
                log.info("twitch token obtained, expires in %ss", data.get("expires_in"))
            return self._token

    async def search(self, title: str, limit: int = 5) -> list[SourceHit]:
        for attempt in (1, 2):
            headers = {
                "Client-ID": self._id,
                "Authorization": f"Bearer {await self._bearer()}",
                "Content-Type": "text/plain",
            }
            try:
                data = await self.api.post_json(
                    "/games", content=search_body(title, limit), headers=headers
                )
                return parse_hits(data)
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 401 and attempt == 1:
                    log.warning("igdb rejected the token, requesting a new one")
                    self._token = None
                    continue
                raise
        return []
