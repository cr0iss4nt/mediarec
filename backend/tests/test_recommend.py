import asyncio
import hashlib
import json

import httpx
import numpy as np
import pytest
from pydantic import ValidationError
from qdrant_client import AsyncQdrantClient, models
from sqlalchemy import select, update

from app.api.recommend import get_deps, with_keepalive
from app.config import get_settings
from app.enums import ItemType
from app.ingest.store import ItemRecord, upsert_item
from app.llm.openrouter import OpenRouterClient, OpenRouterUnavailable
from app.main import create_app
from app.models import Item, QueryLog
from app.pipeline.extract import EXTRACTION_SCHEMA, Extraction, extract, inline_refs
from app.pipeline.orchestrator import Deps, run_recommend
from app.pipeline.rerank import validate_results
from app.qdrant_store import ensure_collection

CFG = get_settings().model_copy(update={"min_popularity_pct": 0.0})
DIM = CFG.embed_dim


def vec(seed: str, noise_of: str | None = None) -> list[float]:
    def base(x: str):
        rng = np.random.default_rng(int(hashlib.md5(x.encode()).hexdigest()[:8], 16))
        return rng.normal(size=DIM)

    v = base(seed) if not noise_of else base(noise_of) + 0.05 * base(seed)
    return v.tolist()


class KeepOpen:
    def __init__(self, inner):
        self._i = inner

    def __getattr__(self, n):
        return getattr(self._i, n)

    async def close(self):
        pass


class FakeLocal:
    def __init__(self, extraction=None, fail=False):
        self.extraction, self.fail = extraction, fail

    async def chat_json(self, system, user, schema):
        if self.fail:
            raise RuntimeError("local down")
        return self.extraction

    async def aclose(self):
        pass


class FakeRemote:
    def __init__(self, extraction=None, error=None, bogus=True):
        self.extraction, self.error, self.bogus = extraction, error, bogus
        self.rerank_calls = 0

    async def chat_json(self, system, user):
        if "Extract recommendation request" in system:
            return self.extraction, {"model": "fake"}
        self.rerank_calls += 1
        if self.error:
            raise OpenRouterUnavailable(self.error)
        cands = json.loads(user)["candidates"]
        results = [
            {"id": ids[0]["id"], "reason": f"because {ids[0]['title']}"} for ids in cands.values()
        ]
        if self.bogus:
            results.append({"id": 999999, "reason": "invented"})
        return {"results": results}, {"model": "fake", "usage": {"total_tokens": 10}}

    async def aclose(self):
        pass


def ex(liked, target=None, disliked=(), lang="en"):
    mk = lambda t: {"title": t}  # noqa: E731
    return {
        "liked": [mk(t) for t in liked],
        "disliked": [mk(t) for t in disliked],
        "target_media": target or [],
        "language": lang,
    }


async def seed(sm, qd):
    await ensure_collection(qd, CFG)
    rows = [
        ("b1", ItemType.BOOK, "Flowers for Algernon", None),
        ("m1", ItemType.MOVIE_TV, "Close Match Film", "b1"),
        ("m2", ItemType.MOVIE_TV, "Far Film", None),
        ("m3", ItemType.MOVIE_TV, "Other Film", None),
        ("g1", ItemType.GAME, "Some Game", None),
        ("d1", ItemType.BOOK, "Dune", None),
        ("d2", ItemType.MOVIE_TV, "Dune", None),
    ]
    ids = {}
    async with sm() as s:
        for sid, typ, title, _near in rows:
            rec = ItemRecord(
                "t",
                sid,
                typ,
                title,
                year=2000,
                synopsis="s" * 100,
                creators=["C"],
                popularity_raw=1,
            )
            ids[sid], _ = await upsert_item(s, rec, 80, 3)
        await s.execute(update(Item).values(status="indexed"))
        await s.commit()
    pts = []
    for sid, typ, _title, near in rows:
        medium = {"book": "book", "movie_tv": "screen", "game": "game"}[typ.value]
        pts.append(
            models.PointStruct(id=ids[sid], vector=vec(sid, near), payload={"medium": medium})
        )
    await qd.upsert(CFG.qdrant_collection, pts)
    return ids


@pytest.fixture
async def env(sm):
    qd = KeepOpen(AsyncQdrantClient(":memory:"))
    ids = await seed(sm, qd)
    return sm, qd, ids


def deps(sm, qd, local, remote):
    return Deps(sm=sm, qdrant=qd, local=local, remote=remote, settings=CFG)


async def collect(d, msg="hi", history=None):
    return [e async for e in run_recommend(d, msg, history or [], "trace-1")]


async def test_happy_path(env):
    sm, qd, ids = env
    remote = FakeRemote()
    events = await collect(
        deps(sm, qd, FakeLocal(ex(["Flowers for Algernon"], ["screen"])), remote)
    )
    names = [n for n, _ in events]
    assert names[-1] == "result" and names.count("result") == 1
    codes = [d["code"] for n, d in events if n == "status"]
    assert codes[:3] == ["parsing.extracting", "resolving.titles", "retrieving.medium"]
    items = events[-1][1]["items"]
    assert {i["medium"] for i in items} == {"screen"} and items[0]["id"] == ids["m1"]
    assert items[0]["reason"] == "because Close Match Film"
    assert all(i["id"] != 999999 for i in items) and len(items) == 1
    assert remote.rerank_calls == 1
    async with sm() as s:
        log = (await s.execute(select(QueryLog))).scalars().one()
    assert log.trace_id == "trace-1" and "total" in log.timings and log.parsed["liked"][0]["title"]


async def test_adaptation_excluded(env):
    sm, qd, ids = env
    async with sm() as s:
        await s.execute(update(Item).where(Item.id == ids["m1"]).values(adaptation_of=ids["b1"]))
        await s.commit()
    events = await collect(
        deps(sm, qd, FakeLocal(ex(["Flowers for Algernon"], ["screen"])), FakeRemote())
    )
    assert ids["m1"] not in [i["id"] for i in events[-1][1]["items"]]


async def test_default_targets_include_liked_medium(env):
    sm, qd, _ = env
    events = await collect(deps(sm, qd, FakeLocal(ex(["Flowers for Algernon"])), FakeRemote()))
    assert {i["medium"] for i in events[-1][1]["items"]} == {"book", "screen", "game"}


async def test_llm_fallback_templated_reasons(env):
    sm, qd, _ = env
    events = await collect(
        deps(
            sm,
            qd,
            FakeLocal(ex(["Flowers for Algernon"], ["screen"])),
            FakeRemote(error="rate_limited"),
        )
    )
    fb = [d for n, d in events if n == "status" and d["code"] == "ranking.llm_fallback"]
    assert fb and fb[0]["params"] == {"reason": "rate_limited"}
    items = events[-1][1]["items"]
    assert len(items) == 4 and items[0]["reason"].startswith("Similar to Flowers for Algernon")
    events = await collect(
        deps(
            sm,
            qd,
            FakeLocal(ex(["Flowers for Algernon"], ["screen"], lang="ru")),
            FakeRemote(error="x"),
        )
    )
    assert events[-1][1]["items"][0]["reason"] == "Похоже на: Flowers for Algernon"


async def test_clarification_for_ambiguous_title(env):
    sm, qd, ids = env
    events = await collect(deps(sm, qd, FakeLocal(ex(["Dune"], ["screen"])), FakeRemote()))
    assert (
        events[-1][0] == "clarification"
        and len(events)
        and sum(n == "result" for n, _ in events) == 0
    )
    cands = events[-1][1]["mentions"][0]["candidates"]
    assert {c["id"] for c in cands} == {ids["d1"], ids["d2"]}


async def test_unresolved_and_empty_result(env):
    sm, qd, _ = env
    events = await collect(
        deps(
            sm,
            qd,
            FakeLocal(ex(["Flowers for Algernon", "Zzxq Unknown Work"], ["screen"])),
            FakeRemote(),
        )
    )
    out = events[-1][1]
    assert out["unresolved"] == [
        {"title": "Zzxq Unknown Work", "kind": "liked", "reason": "not_in_catalog"}
    ]
    assert out["items"]
    events = await collect(deps(sm, qd, FakeLocal(ex(["Zzxq Unknown Work"])), FakeRemote()))
    assert events[-1][0] == "result" and events[-1][1]["items"] == []


async def test_not_indexed_item_is_unresolved(env):
    sm, qd, ids = env
    async with sm() as s:
        await s.execute(update(Item).where(Item.id == ids["b1"]).values(status="insufficient_text"))
        await s.commit()
    events = await collect(
        deps(sm, qd, FakeLocal(ex(["Flowers for Algernon"], ["screen"])), FakeRemote())
    )
    assert events[-1][1]["unresolved"][0]["reason"] == "not_indexed"


async def test_no_items_error_and_escalation(env):
    sm, qd, _ = env
    events = await collect(deps(sm, qd, FakeLocal(ex([])), FakeRemote()))
    assert events[-1] == ("error", {"code": "no_items", "trace_id": "trace-1"})
    events = await collect(
        deps(
            sm,
            qd,
            FakeLocal(fail=True),
            FakeRemote(extraction=ex(["Flowers for Algernon"], ["screen"])),
        )
    )
    assert any(d["code"] == "parsing.escalated" for n, d in events if n == "status")
    assert events[-1][0] == "result"
    events = await collect(deps(sm, qd, FakeLocal(fail=True), FakeRemote(extraction=None)))
    assert events[-1][0] == "error"


async def test_disliked_is_negative_example(env):
    sm, qd, ids = env
    events = await collect(
        deps(
            sm,
            qd,
            FakeLocal(ex(["Flowers for Algernon"], ["screen"], disliked=["Far Film"])),
            FakeRemote(),
        )
    )
    assert ids["m2"] not in [i["id"] for i in events[-1][1]["items"]]


@pytest.fixture
async def client(env):
    sm, qd, _ = env
    app = create_app()
    app.dependency_overrides[get_deps] = lambda: deps(
        sm, qd, FakeLocal(ex(["Flowers for Algernon"], ["screen"])), FakeRemote()
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        c.app = app
        yield c


async def test_endpoint_json_and_sse(client):
    r = await client.post(
        "/api/recommend", json={"message": "x"}, headers={"Accept": "application/json"}
    )
    assert r.status_code == 200 and r.json()["event"] == "result"
    r = await client.post("/api/recommend", json={"message": "x"})
    assert r.headers["content-type"].startswith("text/event-stream")
    assert r.headers["x-accel-buffering"] == "no"
    blocks = [b for b in r.text.split("\n\n") if b]
    assert blocks[0].startswith("event: status\ndata: ")
    assert blocks[-1].startswith("event: result\ndata: ")
    payload = json.loads(blocks[-1].split("data: ", 1)[1])
    assert payload["items"] and payload["trace_id"]


async def test_endpoint_validation_and_rate_limit(client):
    assert (await client.post("/api/recommend", json={"message": ""})).status_code == 422
    assert (await client.post("/api/recommend", json={"message": "x" * 4001})).status_code == 422
    from app.config import get_settings as gs

    client.app.dependency_overrides[gs] = lambda: CFG.model_copy(
        update={"rate_limit_per_minute": 1}
    )
    codes = [
        (
            await client.post(
                "/api/recommend", json={"message": "x"}, headers={"Accept": "application/json"}
            )
        ).status_code
        for _ in range(3)
    ]
    assert codes.count(429) >= 2


async def test_keepalive_emitted_while_waiting():
    async def slow():
        await asyncio.sleep(0.25)
        yield "result", {"ok": True}

    out = [chunk async for chunk in with_keepalive(slow(), 0.1)]
    assert out[0] == ": keepalive\n\n" and out[-1].startswith("event: result")


def test_inline_refs_and_extraction_validation():
    assert "$ref" not in json.dumps(EXTRACTION_SCHEMA) and "$defs" not in EXTRACTION_SCHEMA
    e = Extraction.model_validate(
        {
            "liked": [
                {"title": "A", "title_en": "", "medium_hint": "", "year_hint": "", "junk": 1}
            ],
            "language": "ru",
            "extra": 1,
        }
    )
    assert e.liked[0].title_en is None and e.liked[0].medium_hint is None
    with pytest.raises(ValidationError):
        Extraction.model_validate({"liked": [{"title": "A", "medium_hint": "podcast"}]})
    with pytest.raises(ValidationError):
        Extraction.model_validate({"language": "de"})
    assert inline_refs({"a": {"$ref": "#/$defs/X"}, "$defs": {"X": {"type": "string"}}}) == {
        "a": {"type": "string"}
    }


async def test_extract_caps_lists():
    many = ex([f"T{i}" for i in range(20)])
    out, meta = await extract(FakeLocal(many), FakeRemote(), CFG, "m", [])
    assert len(out.liked) == CFG.max_items_per_list and meta["escalated"] is False


def test_validate_results():
    items = {
        1: Item(id=1, medium="screen"),
        2: Item(id=2, medium="screen"),
        3: Item(id=3, medium="game"),
    }
    raw = {
        "results": [
            {"id": 2, "reason": " a "},
            {"id": 2, "reason": "dup"},
            {"id": 9, "reason": "x"},
            {"id": "1", "reason": "x"},
            {"id": 1, "reason": ""},
            {"id": 1, "reason": "b"},
            {"id": 3, "reason": "c"},
            "junk",
        ]
    }
    assert validate_results(raw, items, 5) == {2: "a", 1: "b", 3: "c"}
    assert list(validate_results(raw, items, 1)) == [2, 3]
    assert validate_results({"results": "no"}, items, 5) == {}


def _or_client(handler, **kw):
    s = CFG.model_copy(
        update={"openrouter_api_key": "k", "openrouter_models": ["a:free", "b:free"], **kw}
    )
    http = httpx.AsyncClient(base_url="http://or", transport=httpx.MockTransport(handler))
    return OpenRouterClient(s, http)


async def test_openrouter_fallback_and_errors():
    calls = []

    def h(req):
        model = json.loads(req.content)["model"]
        calls.append(model)
        if model == "a:free":
            return httpx.Response(429)
        body = {
            "model": model,
            "usage": {"total_tokens": 5},
            "choices": [{"message": {"content": '```json\n{"results": []}\n```'}}],
        }
        return httpx.Response(200, json=body)

    data, info = await _or_client(h).chat_json("s", "u")
    assert data == {"results": []} and info["model"] == "b:free" and calls == ["a:free", "b:free"]

    with pytest.raises(OpenRouterUnavailable) as e:
        await _or_client(lambda r: httpx.Response(429)).chat_json("s", "u")
    assert e.value.reason == "rate_limited"

    bad = {"choices": [{"message": {"content": "not json"}}]}
    with pytest.raises(OpenRouterUnavailable) as e:
        await _or_client(lambda r: httpx.Response(200, json=bad)).chat_json("s", "u")
    assert e.value.reason == "invalid_output"

    with pytest.raises(OpenRouterUnavailable) as e:
        await _or_client(h, openrouter_api_key="").chat_json("s", "u")
    assert e.value.reason == "no_api_key"
