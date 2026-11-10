import httpx
from test_recommend import CFG, FakeLocal, FakeRemote, KeepOpen, collect, deps, env, ex, vec  # noqa: F401

from app.api.recommend import get_deps
from app.ingest import openlibrary as ol
from app.ingest import wikidata as wd
from app.ingest.http import SourceClient
from app.main import create_app
from app.pipeline.lookup import Found, LiveLookup, pick_book, pick_screen, sources_for
from app.pipeline.resolve import Mention


def test_sources_for_hints():
    assert sources_for(Mention("x")) == ["openlibrary", "wikidata", "jikan", "igdb", "musicbrainz"]
    assert sources_for(Mention("x"), {"openlibrary", "jikan"}) == ["openlibrary", "jikan"]
    assert sources_for(Mention("x", medium_hint="book")) == ["openlibrary"]
    assert sources_for(Mention("x", medium_hint="screen")) == ["wikidata"]
    assert sources_for(Mention("x", medium_hint="anime")) == ["jikan"]
    assert sources_for(Mention("x", medium_hint="manga")) == ["jikan"]
    assert sources_for(Mention("x", medium_hint="game")) == ["igdb"]
    assert sources_for(Mention("x", medium_hint="music")) == ["musicbrainz"]
    assert sources_for(Mention("x", medium_hint="game"), {"jikan"}) == []


def test_pick_book_threshold_creator_and_popularity():
    docs = [
        {"title": "The Hobbit", "author_name": ["A"], "readinglog_count": 5},
        {"title": "The Hobbit", "author_name": ["J. R. R. Tolkien"], "readinglog_count": 1},
        {"title": "Unrelated", "readinglog_count": 999},
    ]
    assert pick_book(docs, Mention("the hobbit"), 0.85)["readinglog_count"] == 5
    assert pick_book(docs, Mention("The Hobbit", creator_hint="Tolkien"), 0.85)["author_name"] == [
        "J. R. R. Tolkien"
    ]
    assert pick_book(docs, Mention("Totally different"), 0.85) is None


def test_pick_screen_requires_film_class():
    def ent(qid, label, cls):
        return {
            "id": qid,
            "labels": {"en": {"value": label}},
            "claims": {"P31": [{"mainsnak": {"datavalue": {"value": {"id": cls}}}}]},
        }

    ents = {"Q1": ent("Q1", "Dune", "Q7725634"), "Q2": ent("Q2", "Dune", wd.FILM)}
    assert pick_screen(ents, Mention("Dune"), 0.85)["id"] == "Q2"
    assert pick_screen({"Q1": ents["Q1"]}, Mention("Dune"), 0.85) is None


class LocalForLookup:
    async def embed(self, texts):
        return [vec(t) for t in texts]

    async def chat_json(self, system, user, schema):
        return {"themes": ["identity"], "moods": ["warm"]}

    async def aclose(self):
        pass


def mock(base, handler):
    return SourceClient(base, 1000, "t", transport=httpx.MockTransport(handler))


def make_lookup(monkeypatch, ol_handler=None, wd_handler=None, rest_handler=None):
    nf = lambda r: httpx.Response(200, json={})  # noqa: E731
    monkeypatch.setattr(ol, "make_client", lambda s: mock("http://ol", ol_handler or nf))
    monkeypatch.setattr(wd, "make_api_client", lambda s: mock("http://wd", wd_handler or nf))
    monkeypatch.setattr(wd, "make_rest_client", lambda s: mock("http://r", rest_handler or nf))
    return LiveLookup(CFG, LocalForLookup())


async def run_find(lookup, mention):
    return [e async for e in lookup.find(mention)]


def ol_handler(req):
    if req.url.path == "/search.json":
        return httpx.Response(
            200,
            json={
                "docs": [
                    {
                        "key": "/works/OL9W",
                        "title": "The Hobbit",
                        "first_publish_year": 1937,
                        "subject": ["a", "b", "c"],
                    }
                ]
            },
        )
    return httpx.Response(200, json={"description": "d" * 120})


async def test_live_lookup_book(monkeypatch):
    lk = make_lookup(monkeypatch, ol_handler=ol_handler)
    events = await run_find(lk, Mention("The Hobbit", medium_hint="book"))
    assert events[0] == ("searching", "openlibrary")
    found = events[-1][1]
    assert found.medium == "book" and found.source_url.endswith("/works/OL9W")
    assert len(found.vector) == CFG.embed_dim and found.year == 1937


async def test_live_lookup_book_without_text_is_not_found(monkeypatch):
    def h(req):
        if req.url.path == "/search.json":
            return httpx.Response(
                200, json={"docs": [{"key": "/works/OL9W", "title": "The Hobbit"}]}
            )
        return httpx.Response(200, json={})

    events = await run_find(
        make_lookup(monkeypatch, ol_handler=h), Mention("The Hobbit", medium_hint="book")
    )
    assert events == [("searching", "openlibrary"), ("result", None)]


async def test_live_lookup_screen_after_book_miss(monkeypatch):
    def wdh(req):
        action = req.url.params["action"]
        if action == "wbsearchentities":
            return httpx.Response(200, json={"search": [{"id": "Q5"}]})
        ent = {
            "id": "Q5",
            "labels": {"en": {"value": "Some Film"}},
            "sitelinks": {"enwiki": {"title": "Some Film"}},
            "claims": {"P31": [{"mainsnak": {"datavalue": {"value": {"id": wd.FILM}}}}]},
        }
        return httpx.Response(200, json={"entities": {"Q5": ent}})

    def rest(req):
        return httpx.Response(200, json={"extract": "e" * 120})

    lk = make_lookup(monkeypatch, wd_handler=wdh, rest_handler=rest)
    events = await run_find(lk, Mention("Some Film"))
    assert [e for e in events if e[0] == "searching"][:2] == [
        ("searching", "openlibrary"),
        ("searching", "wikidata"),
    ]
    found = events[-1][1]
    assert (
        found.medium == "screen" and found.source == "wikidata" and found.source_url.endswith("/Q5")
    )


async def test_live_lookup_unsupported_medium_makes_no_search(monkeypatch):
    events = await run_find(make_lookup(monkeypatch), Mention("X", medium_hint="game"))
    assert events == [("result", None)]


async def test_source_failure_is_not_found(monkeypatch):
    lk = make_lookup(monkeypatch, ol_handler=lambda r: httpx.Response(400))
    events = await run_find(lk, Mention("The Hobbit", medium_hint="book"))
    assert events[-1] == ("result", None)


class FakeLookup:
    def __init__(self, found=None, sources=("openlibrary",)):
        self.found, self.sources, self.calls = found, sources, []

    async def find(self, mention):
        self.calls.append(mention.title)
        for s in self.sources:
            yield "searching", s
        yield "result", self.found


def found_near(seed_of: str) -> Found:
    return Found(
        "Unlisted Book",
        "book",
        "book",
        2001,
        "openlibrary",
        "http://ol/w",
        "OL attribution",
        "syn",
        [],
        vec("lookup", seed_of),
    )


async def test_lookup_vector_drives_retrieval(env):
    sm, qd, ids = env
    d = deps(sm, qd, FakeLocal(ex(["Unlisted Book"], ["screen"])), FakeRemote())
    d.lookup = FakeLookup(found_near("m2"))
    events = await collect(d)
    codes = [x["code"] for n, x in events if n == "status"]
    assert "lookup.searching" in codes and "lookup.found" in codes
    out = events[-1][1]
    assert out["items"][0]["id"] == ids["m2"]
    assert out["looked_up"][0]["source_url"] == "http://ol/w" and out["unresolved"] == []


async def test_lookup_mixed_with_catalog_item_and_not_found(env):
    sm, qd, ids = env
    d = deps(
        sm,
        qd,
        FakeLocal(ex(["Flowers for Algernon", "Nothing Like This"], ["screen"])),
        FakeRemote(),
    )
    d.lookup = FakeLookup(None, sources=("openlibrary", "wikidata"))
    events = await collect(d)
    nf = [x for n, x in events if n == "status" and x["code"] == "lookup.not_found"]
    assert nf[0]["params"] == {"title": "Nothing Like This", "sources": ["openlibrary", "wikidata"]}
    out = events[-1][1]
    assert out["items"] and out["unresolved"][0]["reason"] == "not_in_catalog"

    d.lookup = FakeLookup(None, sources=())
    events = await collect(d)
    assert not [x for n, x in events if n == "status" and x["code"] == "lookup.not_found"]


async def test_lookup_cap(env):
    sm, qd, _ = env
    names = ["Alpha Zzq", "Beta Zzq", "Gamma Zzq", "Delta Zzq"]
    d = deps(sm, qd, FakeLocal(ex(names + ["Flowers for Algernon"], ["screen"])), FakeRemote())
    d.lookup = FakeLookup(None)
    events = await collect(d)
    assert len(d.lookup.calls) == CFG.max_lookups_per_request
    reasons = {u["title"]: u["reason"] for u in events[-1][1]["unresolved"]}
    assert reasons["Delta Zzq"] == "lookup_limit"


async def test_admin_debug_endpoint(env):
    sm, qd, _ = env
    app = create_app()
    app.dependency_overrides[get_deps] = lambda: deps(
        sm, qd, FakeLocal(ex(["Flowers for Algernon"], ["screen"])), FakeRemote()
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        assert (await c.post("/admin/debug/recommend", json={"message": "x"})).status_code == 401
        r = await c.post(
            "/admin/debug/recommend",
            json={"message": "x"},
            headers={"Authorization": "Bearer test-token"},
        )
    body = r.json()
    assert body["events"][-1]["event"] == "result"
    assert (
        body["log"]["trace_id"] == body["trace_id"]
        and body["log"]["candidates"]["screen"][0]["title"]
    )
