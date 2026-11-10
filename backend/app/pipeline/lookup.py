import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from typing import Any
from urllib.parse import quote

from app.config import Settings
from app.enums import ItemType
from app.ingest import igdb, jikan
from app.ingest import musicbrainz as mb
from app.ingest import openlibrary as ol
from app.ingest import wikidata as wd
from app.ingest.hits import SourceHit
from app.ingest.profiles import profile_one, profile_schema
from app.ingest.store import compute_status
from app.llm.ollama import OllamaClient
from app.models import Item, ItemProfile
from app.pipeline.embedtext import build_embed_text
from app.pipeline.resolve import Mention
from app.pipeline.translate import has_cyrillic, pick_translation, same_title
from app.text import normalize_title
from app.vocab import load_vocab

log = logging.getLogger("lookup")

OPENLIBRARY, WIKIDATA, JIKAN, IGDB, MUSICBRAINZ = (
    "openlibrary",
    "wikidata",
    "jikan",
    "igdb",
    "musicbrainz",
)
ALL_SOURCES = [OPENLIBRARY, WIKIDATA, JIKAN, IGDB, MUSICBRAINZ]
HINT_SOURCES = {
    "book": [OPENLIBRARY],
    "screen": [WIKIDATA],
    "anime": [JIKAN],
    "manga": [JIKAN],
    "game": [IGDB],
    "music": [MUSICBRAINZ],
}
SCREEN_CLASSES = {wd.FILM, wd.TV_SERIES}


@dataclass
class Found:
    title: str
    medium: str
    item_type: str
    year: int | None
    source: str
    source_url: str
    attribution: str
    synopsis: str | None
    tags: list[str]
    vector: list[float]


def sources_for(mention: Mention, enabled: set[str] | None = None) -> list[str]:
    hint = mention.medium_hint
    out = ALL_SOURCES if hint is None else HINT_SOURCES.get(hint, [])
    return [x for x in out if enabled is None or x in enabled]


def ratio(a: str, b: str) -> float:
    return SequenceMatcher(None, normalize_title(a), normalize_title(b)).ratio()


def pick_book(docs: list[dict[str, Any]], mention: Mention, min_ratio: float) -> dict | None:
    keys = [k for k in (mention.title, mention.title_en) if k]
    best, best_score = None, 0.0
    for d in docs:
        r = max((ratio(k, d.get("title", "")) for k in keys), default=0.0)
        if r < min_ratio:
            continue
        if mention.creator_hint and any(
            normalize_title(mention.creator_hint) in normalize_title(a)
            for a in d.get("author_name") or []
        ):
            r += 0.1
        score = r + 1e-9 * float(d.get("readinglog_count") or 0)
        if score > best_score:
            best, best_score = d, score
    return best


def pick_hit(hits: list[SourceHit], mention: Mention, min_ratio: float) -> SourceHit | None:
    keys = [k for k in (mention.title, mention.title_en) if k]
    best, best_score = None, 0.0
    for h in hits:
        r = max((ratio(k, n) for k in keys for n in h.names), default=0.0)
        if r < min_ratio:
            continue
        if mention.year_hint and h.year == mention.year_hint:
            r += 0.1
        if mention.creator_hint and any(
            normalize_title(mention.creator_hint) in normalize_title(c) for c in h.creators
        ):
            r += 0.1
        score = r + 1e-9 * h.weight
        if score > best_score:
            best, best_score = h, score
    return best


def entity_classes(entity: dict[str, Any]) -> set[str]:
    out = set()
    for claim in entity.get("claims", {}).get("P31", []):
        try:
            out.add(claim["mainsnak"]["datavalue"]["value"]["id"])
        except (KeyError, TypeError):
            continue
    return out


def pick_screen(entities: dict[str, Any], mention: Mention, min_ratio: float):
    keys = [k for k in (mention.title, mention.title_en) if k]
    best, best_score = None, 0.0
    for ent in entities.values():
        if not entity_classes(ent) & SCREEN_CLASSES:
            continue
        labels = [v["value"] for v in ent.get("labels", {}).values()]
        r = max((ratio(k, lab) for k in keys for lab in labels), default=0.0)
        if r < min_ratio:
            continue
        if mention.year_hint and wd._year(ent.get("claims", {})) == mention.year_hint:
            r += 0.1
        if r > best_score:
            best, best_score = ent, r
    return best


class LiveLookup:
    def __init__(self, settings: Settings, local: OllamaClient):
        self.s = settings
        self.local = local
        self.ol = ol.make_client(settings)
        self.wd_api = wd.make_api_client(settings)
        self.rest = wd.make_rest_client(settings)
        self.jikan = jikan.make_client(settings)
        self.mb = mb.make_client(settings)
        self.igdb = igdb.IgdbClient(settings)
        self.enabled = set(ALL_SOURCES)
        if not self.igdb.configured:
            self.enabled.discard(IGDB)
            log.info("IGDB_CLIENT_ID / IGDB_CLIENT_SECRET not set: game lookup is disabled")
        self._vocab = None

    async def aclose(self) -> None:
        for c in (self.ol, self.wd_api, self.rest, self.jikan, self.mb, self.igdb):
            await c.aclose()

    async def find(self, mention: Mention) -> AsyncIterator[tuple[str, Any]]:
        announced: set[str] = set()
        translated = False
        if not mention.title_en and has_cyrillic(mention.title):
            translated = True
            async for event in self._announce(WIKIDATA, announced):
                yield event
            label = await self._translate(mention)
            if label:
                log.info("translated %r to %r through Wikidata", mention.title, label)
                mention = replace(mention, title_en=label)
        result = None
        async for kind, payload in self._sweep(mention, announced):
            if kind == "searching":
                yield kind, payload
            else:
                result = payload
        if result is None and not translated and has_cyrillic(mention.title):
            async for event in self._announce(WIKIDATA, announced):
                yield event
            label = await self._translate(mention)
            if label and not same_title(label, mention.title_en):
                log.info("retrying %r with the Wikidata title %r", mention.title, label)
                async for kind, payload in self._sweep(replace(mention, title_en=label), announced):
                    if kind == "searching":
                        yield kind, payload
                    else:
                        result = payload
        yield "result", result

    @staticmethod
    async def _announce(source: str, announced: set[str]) -> AsyncIterator[tuple[str, Any]]:
        if source not in announced:
            announced.add(source)
            yield "searching", source

    async def _sweep(self, mention: Mention, announced: set[str]) -> AsyncIterator[tuple[str, Any]]:
        handlers = {
            OPENLIBRARY: self._book,
            WIKIDATA: self._screen,
            JIKAN: self._anime_manga,
            IGDB: self._game,
            MUSICBRAINZ: self._music,
        }
        for source in sources_for(mention, self.enabled):
            async for event in self._announce(source, announced):
                yield event
            try:
                found = await handlers[source](mention)
            except Exception:
                log.exception("lookup failed in %s for %r", source, mention.title)
                found = None
            if found:
                yield "result", found
                return
        yield "result", None

    async def _translate(self, mention: Mention) -> str | None:
        try:
            found = await self.wd_api.get_json(
                "",
                {
                    "action": "wbsearchentities",
                    "search": mention.title,
                    "language": "ru",
                    "type": "item",
                    "limit": 8,
                    "format": "json",
                },
            )
            ids = [r["id"] for r in found.get("search", []) if r.get("id")]
            if not ids:
                return None
            ents = (
                await self.wd_api.get_json(
                    "",
                    {
                        "action": "wbgetentities",
                        "ids": "|".join(ids),
                        "props": "labels|claims",
                        "languages": "en|ru",
                        "format": "json",
                    },
                )
            ).get("entities", {})
            return pick_translation(ents, ids, mention, self.s.lookup_min_ratio)
        except Exception:
            log.warning("wikidata translation failed for %r", mention.title, exc_info=True)
            return None

    async def _book(self, mention: Mention) -> Found | None:
        data = await self.ol.get_json(
            "/search.json",
            {
                "title": mention.title_en or mention.title,
                "limit": 5,
                "fields": "key,title,first_publish_year,author_name,subject,readinglog_count",
            },
        )
        doc = pick_book(data.get("docs") or [], mention, self.s.lookup_min_ratio)
        if not doc or not str(doc.get("key", "")).startswith("/works/"):
            return None
        work_id = doc["key"].removeprefix("/works/")
        work = await self.ol.get_json(f"/works/{work_id}.json")
        synopsis = ol.parse_work_description(work)
        tags = [str(t) for t in (doc.get("subject") or [])[:20]]
        return await self._embed(
            title=doc["title"],
            item_type=ItemType.BOOK,
            year=doc.get("first_publish_year"),
            source=OPENLIBRARY,
            url=f"https://openlibrary.org/works/{work_id}",
            attribution=ol.ATTRIBUTION,
            synopsis=synopsis,
            tags=tags,
        )

    async def _screen(self, mention: Mention) -> Found | None:
        query = mention.title_en or mention.title
        lang = "ru" if any("а" <= ch.lower() <= "я" for ch in query) else "en"
        found = await self.wd_api.get_json(
            "",
            {
                "action": "wbsearchentities",
                "search": query,
                "language": lang,
                "type": "item",
                "limit": 8,
                "format": "json",
            },
        )
        ids = [r["id"] for r in found.get("search", []) if r.get("id")]
        if not ids:
            return None
        ents = (
            await self.wd_api.get_json(
                "",
                {
                    "action": "wbgetentities",
                    "ids": "|".join(ids),
                    "props": "labels|sitelinks|claims",
                    "languages": "en|ru",
                    "sitefilter": "enwiki",
                    "format": "json",
                },
            )
        ).get("entities", {})
        ent = pick_screen(ents, mention, self.s.lookup_min_ratio)
        parsed = wd.parse_entity(ent, 0) if ent else None
        if not parsed:
            return None
        rec, wiki_title = parsed
        synopsis = None
        if wiki_title:
            summary = await self.rest.get_json(
                f"/page/summary/{quote(wiki_title.replace(' ', '_'), safe='')}"
            )
            synopsis, _ = wd.parse_summary(summary)
        return await self._embed(
            title=rec.title,
            item_type=ItemType.MOVIE_TV,
            year=rec.year,
            source=WIKIDATA,
            url=f"https://www.wikidata.org/wiki/{rec.source_id}",
            attribution=wd.ATTRIBUTION,
            synopsis=synopsis,
            tags=[],
        )

    async def _anime_manga(self, mention: Mention) -> Found | None:
        kinds = [mention.medium_hint] if mention.medium_hint in jikan.KINDS else list(jikan.KINDS)
        query = mention.title_en or mention.title
        for kind in kinds:
            try:
                data = await self.jikan.get_json(f"/{kind}", {"q": query, "limit": 5})
            except Exception:
                log.exception("jikan %s search failed for %r", kind, mention.title)
                continue
            hit = pick_hit(jikan.parse_hits(data, kind), mention, self.s.lookup_min_ratio)
            if not hit:
                continue
            found = await self._embed(
                title=hit.title,
                item_type=jikan.KINDS[kind],
                year=hit.year,
                source=JIKAN,
                url=hit.url,
                attribution=jikan.ATTRIBUTION,
                synopsis=hit.synopsis,
                tags=hit.tags,
            )
            if found:
                return found
        return None

    async def _game(self, mention: Mention) -> Found | None:
        hits = await self.igdb.search(mention.title_en or mention.title)
        hit = pick_hit(hits, mention, self.s.lookup_min_ratio)
        if not hit:
            return None
        return await self._embed(
            title=hit.title,
            item_type=ItemType.GAME,
            year=hit.year,
            source=IGDB,
            url=hit.url,
            attribution=igdb.ATTRIBUTION,
            synopsis=hit.synopsis,
            tags=hit.tags,
        )

    async def _music(self, mention: Mention) -> Found | None:
        query = mention.title_en or mention.title
        order = ["album", "artist"] if mention.creator_hint else ["artist", "album"]
        for kind in order:
            try:
                if kind == "artist":
                    data = await self.mb.get_json(
                        "/artist",
                        {"query": mb.artist_query(query), "limit": 5, "fmt": "json"},
                    )
                    hits, item_type, entity = mb.parse_artists(data), ItemType.ARTIST, "artist"
                else:
                    data = await self.mb.get_json(
                        "/release-group",
                        {
                            "query": mb.album_query(query, mention.creator_hint),
                            "limit": 5,
                            "fmt": "json",
                        },
                    )
                    hits, item_type, entity = (
                        mb.parse_albums(data),
                        ItemType.ALBUM,
                        "release-group",
                    )
            except Exception:
                log.exception("musicbrainz %s search failed for %r", kind, mention.title)
                continue
            hit = pick_hit(hits, mention, self.s.lookup_min_ratio)
            if not hit:
                continue
            synopsis = await self._mb_wikipedia(entity, hit.key)
            found = await self._embed(
                title=hit.title,
                item_type=item_type,
                year=hit.year,
                source=MUSICBRAINZ,
                url=hit.url,
                attribution=mb.ATTRIBUTION + (", Wikipedia (CC BY-SA)" if synopsis else ""),
                synopsis=synopsis,
                tags=hit.tags,
            )
            if found:
                return found
        return None

    async def _mb_wikipedia(self, entity: str, mbid: str) -> str | None:
        try:
            rels = await self.mb.get_json(f"/{entity}/{mbid}", {"inc": "url-rels", "fmt": "json"})
            qid = mb.wikidata_qid(rels)
            if not qid:
                return None
            ents = (
                await self.wd_api.get_json(
                    "",
                    {
                        "action": "wbgetentities",
                        "ids": qid,
                        "props": "sitelinks",
                        "sitefilter": "enwiki",
                        "format": "json",
                    },
                )
            ).get("entities", {})
            title = ents.get(qid, {}).get("sitelinks", {}).get("enwiki", {}).get("title")
            if not title:
                return None
            summary = await self.rest.get_json(
                f"/page/summary/{quote(title.replace(' ', '_'), safe='')}"
            )
            return wd.parse_summary(summary)[0]
        except Exception:
            log.warning(
                "wikipedia summary for musicbrainz %s %s failed", entity, mbid, exc_info=True
            )
            return None

    async def _embed(
        self, *, title, item_type, year, source, url, attribution, synopsis, tags
    ) -> Found | None:
        s = self.s
        if compute_status(synopsis, tags, s.min_synopsis_chars, s.min_tags_for_index).value != (
            "pending"
        ):
            return None
        from app.enums import ITEM_TYPE_MEDIUM

        item = Item(title=title, synopsis=synopsis, tags=tags, year=year, creators=[])
        profile = None
        if s.profile_enabled and synopsis:
            try:
                vocab = self._vocab or load_vocab(s)
                self._vocab = vocab
                themes, moods = await profile_one(
                    self.local,
                    s,
                    vocab,
                    profile_schema(vocab, s.profile_max_themes, s.profile_max_moods),
                    title,
                    synopsis,
                )
                profile = ItemProfile(themes=themes, moods=moods)
            except Exception:
                log.warning("on-the-fly profile failed for %r", title)
        vector = (await self.local.embed([build_embed_text(item, profile, s.embed_max_chars)]))[0]
        return Found(
            title=title,
            medium=ITEM_TYPE_MEDIUM[item_type].value,
            item_type=item_type.value,
            year=year,
            source=source,
            source_url=url,
            attribution=attribution,
            synopsis=synopsis,
            tags=tags,
            vector=vector,
        )
