import logging
import re
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlsplit

from app.config import Settings
from app.db import get_sessionmaker
from app.enums import ItemType, JobKind
from app.ingest.http import SourceClient
from app.ingest.links import link_adaptations
from app.ingest.store import ItemRecord, recompute_popularity, upsert_item
from app.jobs.runner import JobContext, handler

log = logging.getLogger("ingest.wikidata")

SOURCE = "wikidata"
FILM, TV_SERIES = "Q11424", "Q5398426"
LICENSE = "Wikidata CC0, Wikipedia CC BY-SA"
ATTRIBUTION = "Wikidata (CC0), Wikipedia (CC BY-SA)"
_QID = re.compile(r"Q\d+$")
GENRE_PROP, BASED_ON_PROP = "P136", "P144"


@dataclass(frozen=True)
class Kind:
    item_type: ItemType
    where: str
    creator_prop: str | None = None


def _values(*qids: str) -> str:
    return "VALUES ?type { " + " ".join(f"wd:{q}" for q in qids) + " } ?item wdt:P31 ?type ."


KINDS: dict[str, Kind] = {
    "movie_tv": Kind(ItemType.MOVIE_TV, _values(FILM, TV_SERIES), "P57"),
    "book": Kind(ItemType.BOOK, _values("Q8261", "Q7725634", "Q571", "Q49084"), "P50"),
    "game": Kind(ItemType.GAME, _values("Q7889"), "P178"),
    "album": Kind(ItemType.ALBUM, _values("Q482994"), "P175"),
    "manga": Kind(ItemType.MANGA, _values("Q21198342", "Q8274"), "P50"),
    "anime": Kind(
        ItemType.ANIME,
        "?item wdt:P31 ?type . ?type wdt:P279* wd:Q1107 .",
        "P57",
    ),
    "artist": Kind(
        ItemType.ARTIST,
        "{ ?item wdt:P31 wd:Q215380 } UNION "
        "{ ?item wdt:P31 wd:Q5 ; wdt:P106 ?occupation . "
        "VALUES ?occupation { wd:Q177220 wd:Q639669 } }",
    ),
}


def make_sparql_client(s: Settings) -> SourceClient:
    endpoint = urlsplit(s.wikidata_sparql_url)
    return SourceClient(
        f"{endpoint.scheme}://{endpoint.netloc}",
        s.wikidata_rps,
        s.user_agent,
        timeout=120,
        name="wikidata-sparql",
    )


def sparql_path(s: Settings) -> str:
    return urlsplit(s.wikidata_sparql_url).path.rstrip("/") or "/sparql"


def make_api_client(s: Settings) -> SourceClient:
    return SourceClient(s.wikidata_api_url, s.wikidata_api_rps, s.user_agent, name="wikidata-api")


def make_rest_client(s: Settings) -> SourceClient:
    return SourceClient(
        s.wikipedia_rest_url, s.wikidata_wikipedia_rps, s.user_agent, name="wikipedia"
    )


def build_sparql(min_sitelinks: int, limit: int, kind: str = "movie_tv") -> str:
    return (
        f"SELECT ?item ?sl WHERE {{ {KINDS[kind].where} "
        f"?item wikibase:sitelinks ?sl . FILTER(?sl >= {int(min_sitelinks)}) }} "
        f"ORDER BY DESC(?sl) LIMIT {int(limit)}"
    )


def parse_sparql(data: dict[str, Any]) -> list[tuple[str, int]]:
    seen: dict[str, int] = {}
    for row in data.get("results", {}).get("bindings", []):
        qid = row["item"]["value"].rsplit("/", 1)[-1]
        if _QID.match(qid) and qid not in seen:
            seen[qid] = int(float(row["sl"]["value"]))
    return list(seen.items())


def _year(claims: dict[str, Any]) -> int | None:
    for prop in ("P577", "P571", "P580"):
        for claim in claims.get(prop, []):
            try:
                return int(claim["mainsnak"]["datavalue"]["value"]["time"][1:5])
            except (KeyError, ValueError, TypeError):
                continue
    return None


def claim_ids(claims: dict[str, Any], prop: str | None) -> list[str]:
    out: list[str] = []
    for claim in claims.get(prop, []) if prop else []:
        try:
            qid = claim["mainsnak"]["datavalue"]["value"]["id"]
        except (KeyError, TypeError):
            continue
        if qid not in out:
            out.append(qid)
    return out


def parse_entity(
    entity: dict[str, Any],
    sitelinks: int,
    item_type: ItemType = ItemType.MOVIE_TV,
    creator_prop: str | None = None,
) -> tuple[ItemRecord, str | None] | None:
    labels = entity.get("labels", {})
    en = labels.get("en", {}).get("value")
    if not en:
        return None
    titles: list[tuple[str, str | None]] = []
    if ru := labels.get("ru", {}).get("value"):
        titles.append((ru, "ru"))
    for lang, vals in entity.get("aliases", {}).items():
        titles += [(v["value"], lang) for v in vals]
    wiki_title = entity.get("sitelinks", {}).get("enwiki", {}).get("title")
    claims = entity.get("claims", {})
    qid = entity["id"]
    rec = ItemRecord(
        source=SOURCE,
        source_id=qid,
        item_type=item_type,
        title=en,
        year=_year(claims),
        popularity_raw=float(sitelinks),
        wikidata_qid=qid,
        titles=titles,
        license=LICENSE,
        attribution=ATTRIBUTION,
        raw={
            "sitelinks": sitelinks,
            "enwiki": wiki_title,
            "genre_ids": claim_ids(claims, GENRE_PROP),
            "creator_ids": claim_ids(claims, creator_prop),
            "based_on": claim_ids(claims, BASED_ON_PROP),
        },
    )
    return rec, wiki_title


def parse_summary(data: dict[str, Any]) -> tuple[str | None, str | None]:
    extract = (data.get("extract") or "").strip() or None
    thumb = (data.get("thumbnail") or {}).get("source")
    return extract, thumb


async def resolve_labels(api: SourceClient, ids: list[str], cache: dict[str, str]) -> None:
    todo = [i for i in dict.fromkeys(ids) if i not in cache]
    for start in range(0, len(todo), 50):
        chunk = todo[start : start + 50]
        data = await api.get_json(
            "",
            {
                "action": "wbgetentities",
                "ids": "|".join(chunk),
                "props": "labels",
                "languages": "en",
                "format": "json",
            },
        )
        entities = data.get("entities", {})
        for qid in chunk:
            cache[qid] = entities.get(qid, {}).get("labels", {}).get("en", {}).get("value", "")


@handler(JobKind.INGEST, SOURCE)
async def ingest_wikidata(ctx: JobContext) -> None:
    s = ctx.settings
    kind_name = str(ctx.params.get("kind", "movie_tv"))
    if kind_name not in KINDS:
        raise ValueError(f"unknown kind {kind_name!r}, expected one of {sorted(KINDS)}")
    kind = KINDS[kind_name]
    limit = int(ctx.params.get("limit", s.catalog_target_per_type))
    min_sl = int(ctx.params.get("min_sitelinks", s.wikidata_min_sitelinks))
    sm = get_sessionmaker()
    sparql, api, rest = make_sparql_client(s), make_api_client(s), make_rest_client(s)
    labels: dict[str, str] = {}
    try:
        ranked = parse_sparql(
            await sparql.get_json(
                sparql_path(s),
                {"query": build_sparql(min_sl, limit, kind_name), "format": "json"},
            )
        )
        log.info(
            "kind=%s sparql returned %d items (limit=%d min_sitelinks=%d)",
            kind_name,
            len(ranked),
            limit,
            min_sl,
        )
        if not ranked:
            log.warning(
                "SPARQL returned no rows for kind=%s; lower min_sitelinks or check the class IDs",
                kind_name,
            )
        offset = int(ctx.cursor.get("offset", 0))
        for i in range(offset, len(ranked), 50):
            if await ctx.cancelled():
                return
            batch = ranked[i : i + 50]
            data = await api.get_json(
                "",
                {
                    "action": "wbgetentities",
                    "ids": "|".join(q for q, _ in batch),
                    "props": "labels|aliases|sitelinks|claims",
                    "languages": "en|ru",
                    "sitefilter": "enwiki",
                    "format": "json",
                },
            )
            entities = data.get("entities", {})
            parsed = []
            for qid, sl in batch:
                p = parse_entity(
                    entities.get(qid, {"id": qid}), sl, kind.item_type, kind.creator_prop
                )
                if p:
                    parsed.append(p)
            await resolve_labels(
                api,
                [x for rec, _ in parsed for x in rec.raw["genre_ids"] + rec.raw["creator_ids"]],
                labels,
            )
            async with sm() as session:
                for rec, wiki_title in parsed:
                    rec.tags = [t for t in (labels.get(g) for g in rec.raw["genre_ids"]) if t]
                    rec.creators = [
                        c for c in (labels.get(x) for x in rec.raw["creator_ids"]) if c
                    ][:5]
                    if wiki_title:
                        try:
                            summary = await rest.get_json(
                                f"/page/summary/{quote(wiki_title.replace(' ', '_'), safe='')}"
                            )
                            rec.synopsis, rec.cover_url = parse_summary(summary)
                        except Exception as exc:
                            log.warning("summary failed for %s: %s", rec.source_id, exc)
                    await upsert_item(session, rec, s.min_synopsis_chars, s.min_tags_for_index)
                await session.commit()
            log.info("kind=%s processed %d/%d", kind_name, i + len(batch), len(ranked))
            await ctx.checkpoint({"offset": i + len(batch)}, processed=i + len(batch))
        async with sm() as session:
            await recompute_popularity(session, kind.item_type)
            await session.commit()
        async with sm() as session:
            ctx.stats["linked"] = await link_adaptations(session)
        await ctx.checkpoint({"offset": len(ranked)})
    finally:
        ctx.stats["http"] = {c.name: dict(c.stats) for c in (sparql, api, rest)}
        for c in (sparql, api, rest):
            await c.aclose()
