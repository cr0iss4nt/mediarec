import re
from typing import Any

from app.config import Settings
from app.ingest.hits import SourceHit
from app.ingest.http import SourceClient

SOURCE = "musicbrainz"
ATTRIBUTION = "Music data from MusicBrainz (core data CC0, tags CC BY-NC-SA 3.0)"
_QID = re.compile(r"/(Q\d+)$")


def make_client(settings: Settings) -> SourceClient:
    return SourceClient(
        settings.musicbrainz_base_url,
        settings.musicbrainz_rps,
        settings.user_agent,
        name="musicbrainz",
    )


def lucene_phrase(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def artist_query(title: str) -> str:
    return lucene_phrase(title)


def album_query(title: str, creator: str | None = None) -> str:
    q = f"releasegroup:{lucene_phrase(title)} AND primarytype:album"
    if creator:
        q += f" AND artist:{lucene_phrase(creator)}"
    return q


def _tags(entry: dict[str, Any], limit: int = 15) -> list[str]:
    tags = [t for t in entry.get("tags") or [] if isinstance(t, dict) and t.get("name")]
    tags = [t for t in tags if int(t.get("count") or 1) > 0]
    tags.sort(key=lambda t: -int(t.get("count") or 0))
    return list(dict.fromkeys(t["name"] for t in tags))[:limit]


def _year(date: Any) -> int | None:
    return int(date[:4]) if isinstance(date, str) and date[:4].isdigit() else None


def parse_artists(data: dict[str, Any]) -> list[SourceHit]:
    out: list[SourceHit] = []
    for a in data.get("artists") or []:
        if not isinstance(a, dict) or not a.get("id") or not a.get("name"):
            continue
        aliases = [
            x["name"] for x in a.get("aliases") or [] if isinstance(x, dict) and x.get("name")
        ]
        out.append(
            SourceHit(
                key=a["id"],
                title=a["name"],
                names=list(dict.fromkeys([a["name"], *aliases])),
                year=_year((a.get("life-span") or {}).get("begin")),
                tags=_tags(a),
                url=f"https://musicbrainz.org/artist/{a['id']}",
                weight=float(a.get("score") or 0),
            )
        )
    return out


def parse_albums(data: dict[str, Any]) -> list[SourceHit]:
    out: list[SourceHit] = []
    for g in data.get("release-groups") or []:
        if not isinstance(g, dict) or not g.get("id") or not g.get("title"):
            continue
        credits = [
            c.get("name") or (c.get("artist") or {}).get("name")
            for c in g.get("artist-credit") or []
            if isinstance(c, dict)
        ]
        out.append(
            SourceHit(
                key=g["id"],
                title=g["title"],
                names=[g["title"]],
                year=_year(g.get("first-release-date")),
                creators=[c for c in credits if c],
                tags=_tags(g),
                url=f"https://musicbrainz.org/release-group/{g['id']}",
                weight=float(g.get("score") or 0),
            )
        )
    return out


def wikidata_qid(entity: dict[str, Any]) -> str | None:
    for rel in entity.get("relations") or []:
        if not isinstance(rel, dict) or rel.get("type") != "wikidata":
            continue
        m = _QID.search(str((rel.get("url") or {}).get("resource", "")))
        if m:
            return m.group(1)
    return None
