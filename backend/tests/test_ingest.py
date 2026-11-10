import httpx
from sqlalchemy import select

from app.config import get_settings
from app.enums import ItemStatus, ItemType, JobStatus
from app.ingest import openlibrary as ol
from app.ingest import wikidata as wd
from app.ingest.http import SourceClient
from app.ingest.store import ItemRecord, compute_status, recompute_popularity, upsert_item
from app.jobs.queue import enqueue
from app.jobs.runner import load_handlers, process_one
from app.models import IngestJob, Item, ItemTitle


def _mock(base, handler):
    s = get_settings()
    return SourceClient(base, 1000, s.user_agent, transport=httpx.MockTransport(handler))


def test_compute_status():
    assert compute_status("x" * 100, [], 80, 3) == ItemStatus.PENDING
    assert compute_status(None, ["a", "b", "c"], 80, 3) == ItemStatus.PENDING
    assert compute_status("short", ["a"], 80, 3) == ItemStatus.INSUFFICIENT_TEXT


def test_ol_parsers():
    rec = ol.parse_search_doc(
        {
            "key": "/works/OL1W",
            "title": "T",
            "first_publish_year": 1966,
            "author_name": ["A"],
            "subject": ["s1", "s2"],
            "cover_i": 7,
            "readinglog_count": 500,
        }
    )
    assert rec.source_id == "OL1W" and rec.popularity_raw == 500 and "7-L.jpg" in rec.cover_url
    assert ol.parse_search_doc({"key": "/books/OL1M", "title": "x"}) is None
    assert ol.parse_work_description({"description": {"type": "/type/text", "value": " d "}}) == "d"
    assert ol.parse_work_description({"first_sentence": "f"}) == "f"
    assert ol.parse_work_description({}) is None


def test_wikidata_parsers():
    sp = {
        "results": {
            "bindings": [
                {"item": {"value": "http://www.wikidata.org/entity/Q42"}, "sl": {"value": "99"}}
            ]
        }
    }
    assert wd.parse_sparql(sp) == [("Q42", 99)]
    ent = {
        "id": "Q42",
        "labels": {"en": {"value": "Film"}, "ru": {"value": "Фильм"}},
        "aliases": {"en": [{"value": "Alt"}]},
        "sitelinks": {"enwiki": {"title": "Film (1999)"}},
        "claims": {
            "P577": [{"mainsnak": {"datavalue": {"value": {"time": "+1999-03-31T00:00:00Z"}}}}]
        },
    }
    rec, wiki = wd.parse_entity(ent, 99)
    assert rec.year == 1999 and wiki == "Film (1999)"
    assert ("Фильм", "ru") in rec.titles and ("Alt", "en") in rec.titles
    assert wd.parse_entity({"id": "Q1", "labels": {}}, 1) is None
    assert wd.parse_summary({"extract": " e ", "thumbnail": {"source": "u"}}) == ("e", "u")


async def test_upsert_idempotent_and_titles(sm):
    rec = ItemRecord(
        "openlibrary",
        "OL1W",
        ItemType.BOOK,
        "Dune",
        year=1965,
        synopsis="x" * 100,
        titles=[("Дюна", "ru"), ("dune", "en")],
        popularity_raw=5,
    )
    async with sm() as s:
        id1, c1 = await upsert_item(s, rec, 80, 3)
        id2, c2 = await upsert_item(s, rec, 80, 3)
        await s.commit()
        titles = (
            (await s.execute(select(ItemTitle).where(ItemTitle.item_id == id1))).scalars().all()
        )
    assert (id1, c1, c2) == (id2, True, False)
    assert sorted(t.title_norm for t in titles) == ["dune", "дюна"]
    assert [t.title for t in titles if t.is_primary] == ["Dune"]


async def test_popularity_percentile(sm):
    async with sm() as s:
        for i, p in enumerate([1, 10, 100]):
            await upsert_item(
                s,
                ItemRecord("openlibrary", f"W{i}", ItemType.BOOK, f"T{i}", popularity_raw=p),
                80,
                3,
            )
        await recompute_popularity(s, ItemType.BOOK)
        await s.commit()
        rows = (
            (await s.execute(select(Item.popularity_pct).order_by(Item.popularity_raw)))
            .scalars()
            .all()
        )
    assert rows == [0.0, 0.5, 1.0]


def _ol_handler(unsorted=False):
    def h(req: httpx.Request):
        p = req.url.path
        if p == "/search.json":
            docs = [
                {
                    "key": f"/works/OL{i}W",
                    "title": f"Book {i}",
                    "readinglog_count": c,
                    "subject": ["a"],
                }
                for i, c in [(1, 300), (2, 200), (3, 100)]
            ]
            if unsorted:
                docs.reverse()
            page = int(req.url.params["page"])
            return httpx.Response(200, json={"docs": docs if page == 1 else []})
        if p == "/works/OL1W.json":
            return httpx.Response(200, json={"description": "d" * 120})
        return httpx.Response(200, json={})

    return h


async def test_openlibrary_job_end_to_end(sm, monkeypatch):
    load_handlers()
    monkeypatch.setattr(ol, "make_client", lambda s: _mock("http://ol", _ol_handler()))
    async with sm() as s:
        job = await enqueue(s, "openlibrary", "ingest", {"limit": 3})
    await process_one(sm, get_settings())
    async with sm() as s:
        row = await s.get(IngestJob, job.id)
        items = (await s.execute(select(Item).order_by(Item.popularity_raw.desc()))).scalars().all()
    assert row.status == JobStatus.DONE, row.error
    assert row.stats["listed"] == 3 and row.stats["described"] == 1
    assert [i.status for i in items] == ["pending", "insufficient_text", "insufficient_text"]
    assert items[0].popularity_pct == 1.0


async def test_openlibrary_rejects_unsorted(sm, monkeypatch):
    load_handlers()
    monkeypatch.setattr(ol, "make_client", lambda s: _mock("http://ol", _ol_handler(True)))
    async with sm() as s:
        job = await enqueue(s, "openlibrary", "ingest", {"limit": 3})
    await process_one(sm, get_settings())
    async with sm() as s:
        row = await s.get(IngestJob, job.id)
    assert row.status == JobStatus.FAILED and "OPENLIBRARY_SORT" in row.error


async def test_wikidata_job_end_to_end(sm, monkeypatch):
    load_handlers()

    def sparql(req):
        return httpx.Response(
            200,
            json={
                "results": {
                    "bindings": [
                        {
                            "item": {"value": "http://www.wikidata.org/entity/Q1"},
                            "sl": {"value": "80"},
                        },
                        {
                            "item": {"value": "http://www.wikidata.org/entity/Q2"},
                            "sl": {"value": "40"},
                        },
                    ]
                }
            },
        )

    def api(req):
        assert req.url.params["action"] == "wbgetentities"
        ents = {
            "Q1": {
                "id": "Q1",
                "labels": {"en": {"value": "Film One"}},
                "sitelinks": {"enwiki": {"title": "Film One"}},
            },
            "Q2": {"id": "Q2", "labels": {"en": {"value": "Film Two"}}},
        }
        return httpx.Response(200, json={"entities": ents})

    def rest(req):
        return httpx.Response(
            200, json={"extract": "e" * 100, "thumbnail": {"source": "http://img"}}
        )

    monkeypatch.setattr(wd, "make_sparql_client", lambda s: _mock("http://q", sparql))
    monkeypatch.setattr(wd, "make_api_client", lambda s: _mock("http://a", api))
    monkeypatch.setattr(wd, "make_rest_client", lambda s: _mock("http://r", rest))
    async with sm() as s:
        job = await enqueue(s, "wikidata", "ingest", {"limit": 10})
    await process_one(sm, get_settings())
    async with sm() as s:
        row = await s.get(IngestJob, job.id)
        items = {i.title: i for i in (await s.execute(select(Item))).scalars()}
    assert row.status == JobStatus.DONE, row.error
    assert items["Film One"].status == "pending" and items["Film One"].cover_url == "http://img"
    assert items["Film Two"].status == "insufficient_text"
    assert items["Film One"].popularity_pct == 1.0 and items["Film One"].medium == "screen"
