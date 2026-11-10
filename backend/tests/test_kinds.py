import httpx
from sqlalchemy import select
from test_ingest import _mock

from app.config import get_settings
from app.enums import ItemType, JobStatus
from app.ingest import wikidata as wd
from app.jobs.queue import enqueue
from app.jobs.runner import load_handlers, process_one
from app.models import IngestJob, Item
from app.pipeline.retrieve import related_ids


def claim(prop, qid):
    return {prop: [{"mainsnak": {"datavalue": {"value": {"id": qid}}}}]}


def test_every_item_type_has_a_kind():
    assert {k.item_type for k in wd.KINDS.values()} == set(ItemType)
    for name in wd.KINDS:
        q = wd.build_sparql(10, 5, name)
        assert (
            q.startswith("SELECT ?item ?sl WHERE {") and "LIMIT 5" in q and "FILTER(?sl >= 10)" in q
        )
    assert "UNION" in wd.build_sparql(10, 5, "artist")
    assert "wd:Q7889" in wd.build_sparql(10, 5, "game")


def test_parse_entity_collects_genres_creators_and_based_on():
    ent = {
        "id": "Q9",
        "labels": {"en": {"value": "Game"}},
        "claims": {**claim("P136", "Q100"), **claim("P178", "Q200"), **claim("P144", "Q300")},
    }
    rec, _ = wd.parse_entity(ent, 5, ItemType.GAME, "P178")
    assert rec.raw["genre_ids"] == ["Q100"] and rec.raw["creator_ids"] == ["Q200"]
    assert rec.raw["based_on"] == ["Q300"] and rec.item_type == ItemType.GAME


def test_parse_sparql_dedupes_union_rows():
    row = {"item": {"value": "http://www.wikidata.org/entity/Q1"}, "sl": {"value": "9"}}
    assert wd.parse_sparql({"results": {"bindings": [row, row]}}) == [("Q1", 9)]


ENTITIES = {
    "Q10": {
        "id": "Q10",
        "labels": {"en": {"value": "The Book"}},
        "sitelinks": {"enwiki": {"title": "The Book"}},
    },
    "Q20": {
        "id": "Q20",
        "labels": {"en": {"value": "The Film"}},
        "sitelinks": {"enwiki": {"title": "The Film"}},
        "claims": {**claim("P144", "Q10"), **claim("P136", "Q500"), **claim("P57", "Q600")},
    },
    "Q30": {
        "id": "Q30",
        "labels": {"en": {"value": "The Game"}},
        "sitelinks": {"enwiki": {"title": "The Game"}},
        "claims": {**claim("P144", "Q20")},
    },
    "Q500": {"id": "Q500", "labels": {"en": {"value": "drama"}}},
    "Q600": {"id": "Q600", "labels": {"en": {"value": "Some Director"}}},
}
WD_ITEMS = {"book": ["Q10"], "movie_tv": ["Q20"], "game": ["Q30"]}


def patch_wikidata(monkeypatch, kind_of_query):
    def sparql(req):
        kind = kind_of_query(req.url.params["query"])
        rows = [
            {"item": {"value": f"http://www.wikidata.org/entity/{q}"}, "sl": {"value": "50"}}
            for q in WD_ITEMS[kind]
        ]
        return httpx.Response(200, json={"results": {"bindings": rows}})

    def api(req):
        ids = req.url.params["ids"].split("|")
        return httpx.Response(
            200, json={"entities": {i: ENTITIES[i] for i in ids if i in ENTITIES}}
        )

    def rest(req):
        return httpx.Response(200, json={"extract": "x" * 100})

    monkeypatch.setattr(wd, "make_sparql_client", lambda s: _mock("http://q", sparql))
    monkeypatch.setattr(wd, "make_api_client", lambda s: _mock("http://a", api))
    monkeypatch.setattr(wd, "make_rest_client", lambda s: _mock("http://r", rest))


def kind_from_query(q):
    return "book" if "Q8261" in q else "game" if "Q7889" in q else "movie_tv"


async def test_multi_kind_ingest_labels_and_adaptation_links(sm, monkeypatch):
    load_handlers()
    patch_wikidata(monkeypatch, kind_from_query)
    for kind in ("book", "movie_tv", "game"):
        async with sm() as s:
            await enqueue(
                s, "wikidata", "ingest", {"kind": kind, "limit": 10, "sync_payload": False}
            )
        await process_one(sm, get_settings())
    async with sm() as s:
        jobs = (await s.execute(select(IngestJob).order_by(IngestJob.id))).scalars().all()
        items = {i.title: i for i in (await s.execute(select(Item))).scalars()}
    assert [j.status for j in jobs] == [JobStatus.DONE] * 3, [j.error for j in jobs]
    film = items["The Film"]
    assert film.tags == ["drama"] and film.creators == ["Some Director"]
    assert items["The Book"].medium == "book" and items["The Game"].medium == "game"
    assert film.adaptation_of == items["The Book"].id
    assert items["The Game"].adaptation_of == film.id
    async with sm() as s:
        assert await related_ids(s, [items["The Book"].id]) == {
            items["The Book"].id,
            film.id,
            items["The Game"].id,
        }
        assert await related_ids(s, [items["The Game"].id]) == {
            items["The Book"].id,
            film.id,
            items["The Game"].id,
        }


async def test_link_job_and_unknown_kind(sm, monkeypatch):
    load_handlers()
    patch_wikidata(monkeypatch, kind_from_query)
    async with sm() as s:
        j = await enqueue(s, "wikidata", "ingest", {"kind": "podcast"})
    await process_one(sm, get_settings())
    async with sm() as s:
        row = await s.get(IngestJob, j.id)
        link = await enqueue(s, "local", "link")
    assert row.status == JobStatus.FAILED and "unknown kind" in row.error
    await process_one(sm, get_settings())
    async with sm() as s:
        assert (await s.get(IngestJob, link.id)).status == JobStatus.DONE
