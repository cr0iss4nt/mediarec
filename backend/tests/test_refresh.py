from datetime import UTC, datetime, timedelta

import httpx
from sqlalchemy import select, update
from test_ingest import _mock

from app.config import get_settings
from app.enums import ItemType, JobStatus
from app.ingest import openlibrary as ol
from app.ingest import wikidata as wd
from app.ingest.store import ItemRecord, upsert_item
from app.jobs.queue import enqueue
from app.jobs.runner import load_handlers, process_one
from app.models import IngestJob, Item, ItemProfile, ItemSource

OLD = datetime.now(UTC) - timedelta(days=90)


async def seed(sm, source, item_type, specs):
    cfg = get_settings()
    out = {}
    async with sm() as s:
        for sid, title, synopsis, _age in specs:
            rec = ItemRecord(
                source=source,
                source_id=sid,
                item_type=item_type,
                title=title,
                synopsis=synopsis,
                popularity_raw=5.0,
                raw={"sitelinks": 5},
            )
            item_id, _ = await upsert_item(s, rec, cfg.min_synopsis_chars, cfg.min_tags_for_index)
            item = await s.get(Item, item_id)
            item.status = "indexed"
            s.add(
                ItemProfile(item_id=item_id, themes=["a"], moods=["b"], model="m", vocab_version=1)
            )
            out[sid] = item_id
        await s.flush()
        for sid, _, _, age in specs:
            await s.execute(
                update(ItemSource)
                .where(ItemSource.source == source, ItemSource.source_id == sid)
                .values(fetched_at=age)
            )
        await s.commit()
    return out


async def test_wikidata_refresh(sm, monkeypatch):
    load_handlers()
    a, b = "a" * 100, "b" * 100
    ids = await seed(
        sm,
        "wikidata",
        ItemType.MOVIE_TV,
        [
            ("Q1", "Film One", a, OLD),
            ("Q2", "Film Two", a, OLD),
            ("Q3", "Film Three", a, OLD),
            ("Q4", "Film Four", a, datetime.now(UTC)),
            ("Q5", "Film E", a, OLD),
        ],
    )
    requested = []

    def api(req):
        if req.url.params["props"] == "labels":
            return httpx.Response(200, json={"entities": {}})
        requested.extend(req.url.params["ids"].split("|"))
        ents = {
            q: {
                "id": q,
                "labels": {"en": {"value": t}},
                "sitelinks": {"enwiki": {"title": t}},
            }
            for q, t in {"Q1": "Film One", "Q2": "Film Two", "Q5": "Film E"}.items()
        }
        ents["Q3"] = {"id": "Q3", "missing": ""}
        return httpx.Response(200, json={"entities": ents})

    def rest(req):
        if "Film_E" in req.url.path:
            return httpx.Response(404, json={})
        text = b if "Film_Two" in req.url.path else a
        return httpx.Response(200, json={"extract": text})

    monkeypatch.setattr(wd, "make_api_client", lambda s: _mock("http://a", api))
    monkeypatch.setattr(wd, "make_rest_client", lambda s: _mock("http://r", rest))
    async with sm() as s:
        job = await enqueue(s, "wikidata", "refresh", {"older_than_days": 30})
    await process_one(sm, get_settings())

    async with sm() as s:
        row = await s.get(IngestJob, job.id)
        items = {i.id: i for i in (await s.execute(select(Item))).scalars()}
        profiles = {p.item_id for p in (await s.execute(select(ItemProfile))).scalars()}
        fetched = {
            r.source_id: r.fetched_at for r in (await s.execute(select(ItemSource))).scalars()
        }
    assert row.status == JobStatus.DONE, row.error
    assert sorted(requested) == ["Q1", "Q2", "Q3", "Q5"]
    assert row.stats["checked"] == 4 and row.stats["changed"] == 1
    assert row.stats["missing"] == 1 and row.stats["failed"] == 1
    assert items[ids["Q1"]].status == "indexed" and ids["Q1"] in profiles
    assert items[ids["Q2"]].status == "pending" and items[ids["Q2"]].synopsis == b
    assert ids["Q2"] not in profiles
    assert items[ids["Q3"]].synopsis == a and items[ids["Q5"]].synopsis == a
    assert all(fetched[q] > OLD + timedelta(days=1) for q in ("Q1", "Q2", "Q3", "Q5"))
    assert items[ids["Q4"]].popularity_raw == 5.0


async def test_wikidata_refresh_kind_filter_and_validation(sm, monkeypatch):
    load_handlers()
    await seed(sm, "wikidata", ItemType.MOVIE_TV, [("Q1", "Film One", "a" * 100, OLD)])
    monkeypatch.setattr(
        wd, "make_api_client", lambda s: _mock("http://a", lambda r: httpx.Response(200, json={}))
    )
    monkeypatch.setattr(
        wd, "make_rest_client", lambda s: _mock("http://r", lambda r: httpx.Response(200, json={}))
    )
    async with sm() as s:
        bad = await enqueue(s, "wikidata", "refresh", {"kind": "nope"})
        game = await enqueue(s, "wikidata", "refresh", {"kind": "game"})
    await process_one(sm, get_settings())
    await process_one(sm, get_settings())
    async with sm() as s:
        assert (await s.get(IngestJob, bad.id)).status == JobStatus.FAILED
        done = await s.get(IngestJob, game.id)
    assert done.status == JobStatus.DONE and done.stats.get("checked", 0) == 0


async def test_openlibrary_refresh_updates_changed_description(sm, monkeypatch):
    load_handlers()
    ids = await seed(
        sm,
        "openlibrary",
        ItemType.BOOK,
        [("OL1W", "Book One", "a" * 100, OLD), ("OL2W", "Book Two", "a" * 100, OLD)],
    )

    def h(req):
        if "OL1W" in req.url.path:
            return httpx.Response(200, json={"description": "n" * 100})
        return httpx.Response(200, json={})

    monkeypatch.setattr(ol, "make_client", lambda s: _mock("http://ol", h))
    async with sm() as s:
        job = await enqueue(s, "openlibrary", "refresh")
    await process_one(sm, get_settings())
    async with sm() as s:
        row = await s.get(IngestJob, job.id)
        one, two = await s.get(Item, ids["OL1W"]), await s.get(Item, ids["OL2W"])
        profiles = {p.item_id for p in (await s.execute(select(ItemProfile))).scalars()}
    assert row.status == JobStatus.DONE and row.stats["checked"] == 2 and row.stats["changed"] == 1
    assert one.synopsis == "n" * 100 and one.status == "pending" and ids["OL1W"] not in profiles
    assert two.synopsis == "a" * 100 and two.status == "indexed" and ids["OL2W"] in profiles


async def test_ingest_and_refresh_queue_one_payload_sync(sm, monkeypatch):
    load_handlers()
    await seed(sm, "wikidata", ItemType.MOVIE_TV, [("Q1", "Film One", "a" * 100, OLD)])
    monkeypatch.setattr(
        wd, "make_api_client", lambda s: _mock("http://a", lambda r: httpx.Response(200, json={}))
    )
    monkeypatch.setattr(
        wd, "make_rest_client", lambda s: _mock("http://r", lambda r: httpx.Response(200, json={}))
    )
    async with sm() as s:
        await enqueue(s, "wikidata", "refresh", {"kind": "game"})
        await enqueue(s, "wikidata", "refresh", {"kind": "game"})
        await enqueue(s, "wikidata", "refresh", {"kind": "nope"})
        await enqueue(s, "wikidata", "refresh", {"kind": "game", "sync_payload": False})
    for _ in range(4):
        await process_one(sm, get_settings())
    async with sm() as s:
        jobs = (await s.execute(select(IngestJob).order_by(IngestJob.id))).scalars().all()
    syncs = [j for j in jobs if j.kind == "reindex"]
    assert len(syncs) == 1 and syncs[0].params == {
        "payload_only": True,
        "index_pending": True,
    }
    assert [j.status for j in jobs[:4]] == ["done", "done", "failed", "done"]
