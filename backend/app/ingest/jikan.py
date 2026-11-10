import re
from typing import Any

from app.config import Settings
from app.enums import ItemType
from app.ingest.hits import SourceHit
from app.ingest.http import SourceClient

SOURCE = "jikan"
ATTRIBUTION = "Anime and manga data from MyAnimeList via the Jikan API"
KINDS = {"anime": ItemType.ANIME, "manga": ItemType.MANGA}

_NOISE = re.compile(r"\[Written by[^\]]*\]|\(Source:[^)]*\)", re.IGNORECASE)


def make_client(settings: Settings) -> SourceClient:
    return SourceClient(
        settings.jikan_base_url, settings.jikan_rps, settings.user_agent, name="jikan"
    )


def clean_synopsis(text: Any) -> str | None:
    if not isinstance(text, str):
        return None
    return _NOISE.sub("", text).strip() or None


def _names(entries: Any) -> list[str]:
    return [e["name"] for e in entries or [] if isinstance(e, dict) and e.get("name")]


def _year(entry: dict[str, Any]) -> int | None:
    if isinstance(entry.get("year"), int):
        return entry["year"]
    for key in ("aired", "published"):
        try:
            year = entry[key]["prop"]["from"]["year"]
        except (KeyError, TypeError):
            continue
        if isinstance(year, int):
            return year
    return None


def parse_hits(data: dict[str, Any], kind: str) -> list[SourceHit]:
    out: list[SourceHit] = []
    for e in data.get("data") or []:
        if not isinstance(e, dict) or not e.get("mal_id") or not e.get("title"):
            continue
        names = [e["title"], e.get("title_english"), e.get("title_japanese")]
        names += e.get("title_synonyms") or []
        names += [t.get("title") for t in e.get("titles") or [] if isinstance(t, dict)]
        tags: list[str] = []
        for group in ("genres", "explicit_genres", "themes", "demographics"):
            tags += _names(e.get(group))
        out.append(
            SourceHit(
                key=str(e["mal_id"]),
                title=e.get("title_english") or e["title"],
                names=[n for n in dict.fromkeys(names) if isinstance(n, str) and n],
                year=_year(e),
                creators=_names(e.get("authors") if kind == "manga" else e.get("studios")),
                synopsis=clean_synopsis(e.get("synopsis")),
                tags=list(dict.fromkeys(tags)),
                url=e.get("url") or f"https://myanimelist.net/{kind}/{e['mal_id']}",
                weight=float(e.get("members") or 0),
            )
        )
    return out
