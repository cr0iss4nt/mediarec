import hashlib

import numpy as np
from qdrant_client import AsyncQdrantClient
from sqlalchemy import select

from app.config import get_settings
from app.enums import ItemType, JobStatus
from app.ingest import indexing, profiles
from app.ingest.store import ItemRecord, upsert_item
from app.jobs.queue import enqueue
from app.jobs.runner import load_handlers, process_one
from app.models import IngestJob, Item, ItemProfile
from app.pipeline.embedtext import build_embed_text
from app.pipeline.mmr import mmr_select
from app.pipeline.resolve import Candidate, Mention, decide, resolve
from app.pipeline.retrieve import related_ids, retrieve_medium
from app.vocab import load_vocab

DIM = get_settings().embed_dim


def _vec(seed: str) -> list[float]:
    rng = np.random.default_rng(int(hashlib.md5(seed.encode()).hexdigest()[:8], 16))
    return rng.normal(size=DIM).tolist()


class FakeOllama:
    def __init__(self, fail=False):
        self.fail = fail

    async def embed(self, texts):
        return [_vec(t) for t in texts]

    async def chat_json(self, system, user, schema):
        if self.fail:
            raise RuntimeError("ollama down")
        return {"themes": ["identity", "not in vocab", "memory"], "moods": ["melancholic"]}

    async def aclose(self):
        pass


class KeepOpen:
    def __init__(self, inner):
        self._inner = inner

    def __getattr__(self, name):
        return getattr(self._inner, name)

    async def close(self):
        pass


def test_vocab_loads():
    v = load_vocab(get_settings())
    assert v.version == 1 and len(v.themes) >= 20 and len(set(v.themes)) == len(v.themes)


def test_embed_text_excludes_raw_metadata():
    item = Item(title="T", year=1999, creators=["Author"], synopsis="Plot.", tags=["a", "b"])
    prof = ItemProfile(themes=["memory"], moods=["warm"])
    out = build_embed_text(item, prof, 6000)
    assert "Plot." in out and "Tags: a, b" in out and "Themes: memory" in out
    assert (
        "Author" not in out
        and "1999" not in out
        and "Themes" not in build_embed_text(item, None, 6000)
    )


def test_clean_profile_filters_and_caps():
    v = load_vocab(get_settings())
    t, m = profiles.clean_profile(
        {"themes": ["identity", "bogus", "identity", "memory"], "moods": ["warm", "dark"]}, v, 2, 1
    )
    assert t == ["identity", "memory"] and m == ["warm"]


def test_mmr_prefers_diversity():
    vecs = np.array([[1, 0], [0.99, 0.01], [0, 1.0]])
    rel = np.array([1.0, 0.95, 0.6])
    assert mmr_select(vecs, rel, 2, 1.0) == [0, 1]
    assert mmr_select(vecs, rel, 2, 0.5) == [0, 2]
    assert mmr_select(vecs, rel, 0, 0.5) == []


def test_decide():
    s = get_settings()

    def c(i, sim, score):
        return Candidate(i, "t", "book", "book", None, [], sim, score)

    assert decide([], s).status == "not_found"
    assert decide([c(1, 0.2, 0.2)], s).status == "not_found"
    assert decide([c(1, 1.0, 1.0), c(2, 0.6, 0.6)], s).status == "resolved"
    r = decide([c(1, 1.0, 1.0), c(2, 1.0, 0.98), c(3, 0.5, 0.5)], s)
    assert r.status == "ambiguous" and [x.item_id for x in r.candidates] == [1, 2]


async def _seed(sm):
    async with sm() as s:
        ids = {}
        for sid, typ, title, year, syn, ru, pop in [
            (
                "b1",
                ItemType.BOOK,
                "Flowers for Algernon",
                1966,
                "x" * 100,
                "Цветы для Элджернона",
                5,
            ),
            ("m1", ItemType.MOVIE_TV, "Dune", 2021, "y" * 100, None, 9),
            ("b2", ItemType.BOOK, "Dune", 1965, "z" * 100, "Дюна", 8),
            ("g1", ItemType.GAME, "Dune II", 1992, "w" * 100, None, 1),
        ]:
            rec = ItemRecord(
                "t",
                sid,
                typ,
                title,
                year=year,
                synopsis=syn,
                popularity_raw=pop,
                titles=[(ru, "ru")] if ru else [],
                creators=["Frank Herbert"] if sid == "b2" else [],
            )
            ids[sid], _ = await upsert_item(s, rec, 80, 3)
        await s.commit()
    return ids


async def test_resolution_trigram_hints_and_russian(sm):
    ids = await _seed(sm)
    cfg = get_settings()
    async with sm() as s:
        r = await resolve(s, Mention("Flowers for Algernon"), cfg)
        assert (r.status, r.item_id) == ("resolved", ids["b1"])
        r = await resolve(s, Mention("цветы для элджернона"), cfg)
        assert r.item_id == ids["b1"]
        r = await resolve(s, Mention("Flowrs for Algernon"), cfg)
        assert r.item_id == ids["b1"]
        r = await resolve(s, Mention("Dune"), cfg)
        assert r.status == "ambiguous" and {c.item_id for c in r.candidates} == {
            ids["m1"],
            ids["b2"],
        }
        r = await resolve(s, Mention("Dune", medium_hint="book"), cfg)
        assert (r.status, r.item_id) == ("resolved", ids["b2"])
        r = await resolve(s, Mention("Dune", creator_hint="Herbert"), cfg)
        assert r.item_id == ids["b2"]
        r = await resolve(s, Mention("Дюна", title_en="Dune", year_hint=1965), cfg)
        assert r.item_id == ids["b2"]
        assert (await resolve(s, Mention("Completely Unknown Title"), cfg)).status == "not_found"


async def test_related_ids(sm):
    ids = await _seed(sm)
    async with sm() as s:
        movie = await s.get(Item, ids["m1"])
        movie.adaptation_of = ids["b2"]
        await s.commit()
        assert await related_ids(s, [ids["b2"]]) == {ids["b2"], ids["m1"]}
        assert await related_ids(s, [ids["m1"]]) == {ids["m1"], ids["b2"]}
        assert await related_ids(s, []) == set()


async def test_profile_reindex_and_retrieve(sm, monkeypatch):
    load_handlers()
    ids = await _seed(sm)
    qd = KeepOpen(AsyncQdrantClient(":memory:"))
    monkeypatch.setattr(profiles, "make_ollama", lambda s: FakeOllama())
    monkeypatch.setattr(indexing, "make_ollama", lambda s: FakeOllama())
    monkeypatch.setattr(indexing, "make_qdrant", lambda s: qd)
    cfg = get_settings()

    async with sm() as s:
        j = await enqueue(s, "local", "profile")
    await process_one(sm, cfg)
    async with sm() as s:
        row = await s.get(IngestJob, j.id)
        profs = (await s.execute(select(ItemProfile))).scalars().all()
    assert row.status == JobStatus.DONE and row.stats["profiled"] == 4
    assert all(p.themes == ["identity", "memory"] for p in profs)

    async with sm() as s:
        await enqueue(s, "local", "profile")
    await process_one(sm, cfg)
    async with sm() as s:
        assert (
            await s.execute(select(IngestJob).order_by(IngestJob.id.desc()))
        ).scalars().first().stats == {}

    async with sm() as s:
        j = await enqueue(s, "local", "reindex")
    await process_one(sm, cfg)
    async with sm() as s:
        row = await s.get(IngestJob, j.id)
        statuses = {i.status for i in (await s.execute(select(Item))).scalars()}
    assert row.status == JobStatus.DONE and row.stats["indexed"] == 4 and statuses == {"indexed"}
    assert (await qd.count(cfg.qdrant_collection)).count == 4

    hits = await retrieve_medium(
        qd, cfg, "book", [ids["m1"]], [], await related_ids_stub(ids["m1"])
    )
    assert {h.item_id for h in hits} == {ids["b1"], ids["b2"]} and len(hits[0].vector) == DIM
    hits = await retrieve_medium(qd, cfg, "book", [ids["m1"]], [ids["g1"]], {ids["m1"], ids["b1"]})
    assert [h.item_id for h in hits] == [ids["b2"]]
    hits = await retrieve_medium(qd, cfg, "book", [_vec("raw example")], [], set())
    assert len(hits) == 2

    async with sm() as s:
        item = await s.get(Item, ids["b1"])
        item.popularity_pct = 0.0
        await s.commit()
        j = await enqueue(s, "local", "reindex", {"payload_only": True})
    await process_one(sm, cfg)
    point = (await qd.retrieve(cfg.qdrant_collection, [ids["b1"]], with_payload=True))[0]
    assert point.payload["popularity_pct"] == 0.0

    async with sm() as s:
        pending = await s.get(Item, ids["g1"])
        pending.status = "pending"
        item = await s.get(Item, ids["b1"])
        item.popularity_pct = 0.5
        await s.commit()
        j = await enqueue(s, "local", "reindex", {"payload_only": True, "index_pending": True})
    await process_one(sm, cfg)
    async with sm() as s:
        row = await s.get(IngestJob, j.id)
        pending = await s.get(Item, ids["g1"])
    point = (await qd.retrieve(cfg.qdrant_collection, [ids["b1"]], with_payload=True))[0]
    assert row.status == JobStatus.DONE and row.stats["indexed"] == 1
    assert row.stats["payload_synced"] == 3 and pending.status == "indexed"
    assert point.payload["popularity_pct"] == 0.5


async def related_ids_stub(i):
    return {i}


async def test_profile_job_aborts_after_repeated_failures(sm, monkeypatch):
    load_handlers()
    await _seed(sm)
    monkeypatch.setattr(profiles, "make_ollama", lambda s: FakeOllama(fail=True))
    async with sm() as s:
        j = await enqueue(s, "local", "profile")
    await process_one(sm, get_settings())
    async with sm() as s:
        row = await s.get(IngestJob, j.id)
    assert row.status == JobStatus.DONE and row.stats["failed"] == 4 and row.stats["profiled"] == 0
