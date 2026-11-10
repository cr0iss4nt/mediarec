import json
from urllib.parse import parse_qs

import httpx
from test_lookup import make_lookup, mock, run_find  # noqa: F401
from test_recommend import CFG

from app.ingest import igdb, jikan
from app.ingest import musicbrainz as mb
from app.ingest.http import SourceClient
from app.pipeline.lookup import LiveLookup, pick_hit
from app.pipeline.resolve import Mention

LONG = "x" * 120


def install(monkeypatch, jikan_h=None, mb_h=None, wd_h=None, rest_h=None, igdb_h=None):
    from test_lookup import LocalForLookup

    from app.ingest import wikidata as wd

    nf = lambda r: httpx.Response(200, json={})  # noqa: E731
    monkeypatch.setattr(jikan, "make_client", lambda s: mock("http://j", jikan_h or nf))
    monkeypatch.setattr(mb, "make_client", lambda s: mock("http://mb", mb_h or nf))
    monkeypatch.setattr(wd, "make_api_client", lambda s: mock("http://wd", wd_h or nf))
    monkeypatch.setattr(wd, "make_rest_client", lambda s: mock("http://r", rest_h or nf))
    cfg = CFG.model_copy(update={"igdb_client_id": "cid", "igdb_client_secret": "sec"})
    if igdb_h is None:
        cfg = CFG
    lk = LiveLookup(cfg, LocalForLookup())
    if igdb_h:
        lk.igdb = igdb.IgdbClient(cfg, transport=httpx.MockTransport(igdb_h))
    return lk


def jikan_entry(**kw):
    base = {
        "mal_id": 1,
        "url": "https://myanimelist.net/anime/1/Cowboy_Bebop",
        "title": "Cowboy Bebop",
        "title_english": "Cowboy Bebop",
        "title_synonyms": [],
        "synopsis": LONG + " [Written by MAL Rewrite]",
        "year": 1998,
        "members": 100,
        "genres": [{"name": "Sci-Fi"}],
        "themes": [{"name": "Space"}],
    }
    base.update(kw)
    return base


def test_jikan_parse_cleans_synopsis_and_tags():
    hit = jikan.parse_hits({"data": [jikan_entry()]}, "anime")[0]
    assert hit.synopsis == LONG and hit.tags == ["Sci-Fi", "Space"] and hit.year == 1998
    manga = {
        "mal_id": 2,
        "title": "Berserk",
        "published": {"prop": {"from": {"year": 1989}}},
        "authors": [{"name": "Miura, Kentarou"}],
    }
    h = jikan.parse_hits({"data": [manga]}, "manga")[0]
    assert h.year == 1989 and h.creators == ["Miura, Kentarou"]
    assert h.url.endswith("/manga/2")


def test_pick_hit_uses_aliases_creator_and_weight():
    hits = jikan.parse_hits(
        {
            "data": [
                jikan_entry(
                    mal_id=1,
                    title="Other",
                    title_english=None,
                    title_synonyms=["Shingeki no Kyojin"],
                    members=1,
                ),
                jikan_entry(mal_id=2, title="Shingeki no Kyojin", members=50),
            ]
        },
        "anime",
    )
    assert pick_hit(hits, Mention("shingeki no kyojin"), 0.85).key == "2"
    assert pick_hit(hits, Mention("Unrelated thing"), 0.85) is None


async def test_lookup_anime(monkeypatch):
    seen = []

    def h(req):
        seen.append(req.url.path)
        return httpx.Response(200, json={"data": [jikan_entry()]})

    events = await run_find(
        install(monkeypatch, jikan_h=h), Mention("Cowboy Bebop", medium_hint="anime")
    )
    found = events[-1][1]
    assert seen == ["/anime"] and events[0] == ("searching", "jikan")
    assert found.item_type == "anime" and found.medium == "anime" and found.source == "jikan"
    assert found.source_url.endswith("/Cowboy_Bebop") and len(found.vector) == CFG.embed_dim


async def test_lookup_manga_after_anime_miss_without_hint(monkeypatch):
    def h(req):
        if req.url.path == "/anime":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(
            200, json={"data": [jikan_entry(title="Berserk", title_english=None)]}
        )

    events = await run_find(install(monkeypatch, jikan_h=h), Mention("Berserk", medium_hint=None))
    found = events[-1][1]
    assert found.item_type == "manga" and found.medium == "manga"


async def test_jikan_anime_failure_still_tries_manga(monkeypatch):
    def h(req):
        if req.url.path == "/anime":
            return httpx.Response(400)
        return httpx.Response(
            200, json={"data": [jikan_entry(title="Berserk", title_english=None)]}
        )

    events = await run_find(install(monkeypatch, jikan_h=h), Mention("Berserk"))
    assert events[-1][1].item_type == "manga"


def test_igdb_parse_and_body():
    data = [
        {
            "id": 7,
            "name": "Hades",
            "slug": "hades",
            "first_release_date": 1600000000,
            "summary": LONG,
            "genres": [{"name": "Roguelike"}],
            "themes": [{"name": "Mythology"}],
            "involved_companies": [
                {"developer": True, "company": {"name": "Supergiant"}},
                {"developer": False, "company": {"name": "Pub"}},
            ],
        }
    ]
    hit = igdb.parse_hits(data)[0]
    assert hit.year == 2020 and hit.creators == ["Supergiant"] and hit.url.endswith("/games/hades")
    assert igdb.search_body('a "b" \\c').startswith('search "a \\"b\\" \\\\c";')


async def test_lookup_game_token_flow_and_refresh(monkeypatch):
    calls = {"token": 0, "games": 0}

    def h(req):
        if req.url.path == "/oauth2/token":
            calls["token"] += 1
            form = parse_qs(req.content.decode())
            assert form["grant_type"] == ["client_credentials"] and "client_secret" not in str(
                req.url
            )
            return httpx.Response(
                200, json={"access_token": f"t{calls['token']}", "expires_in": 5000}
            )
        calls["games"] += 1
        assert req.headers["Client-ID"] == "cid" and req.headers["Authorization"].startswith(
            "Bearer "
        )
        if calls["games"] == 1:
            return httpx.Response(401, json={})
        return httpx.Response(
            200,
            json=[
                {
                    "id": 7,
                    "name": "Hades",
                    "slug": "hades",
                    "summary": LONG,
                    "genres": [{"name": "a"}],
                }
            ],
        )

    lk = install(monkeypatch, igdb_h=h)
    events = await run_find(lk, Mention("Hades", medium_hint="game"))
    found = events[-1][1]
    assert found.item_type == "game" and found.medium == "game" and found.source == "igdb"
    assert calls == {"token": 2, "games": 2}


async def test_game_lookup_disabled_without_credentials(monkeypatch):
    events = await run_find(install(monkeypatch), Mention("Hades", medium_hint="game"))
    assert events == [("result", None)]


def test_musicbrainz_parse_and_queries():
    artists = {
        "artists": [
            {
                "id": "a1",
                "name": "Radiohead",
                "score": 100,
                "aliases": [{"name": "radio head"}],
                "tags": [
                    {"count": 1, "name": "rock"},
                    {"count": 9, "name": "alt"},
                    {"count": -1, "name": "bad"},
                ],
            }
        ]
    }
    a = mb.parse_artists(artists)[0]
    assert a.tags == ["alt", "rock"] and "radio head" in a.names
    groups = {
        "release-groups": [
            {
                "id": "g1",
                "title": "OK Computer",
                "first-release-date": "1997-05-21",
                "artist-credit": [{"name": "Radiohead"}],
            }
        ]
    }
    g = mb.parse_albums(groups)[0]
    assert g.year == 1997 and g.creators == ["Radiohead"]
    assert (
        mb.album_query('A "B"', "X")
        == 'releasegroup:"A \\"B\\"" AND primarytype:album AND artist:"X"'
    )
    rels = {
        "relations": [
            {"type": "official homepage", "url": {"resource": "http://x"}},
            {"type": "wikidata", "url": {"resource": "https://www.wikidata.org/wiki/Q44190"}},
        ]
    }
    assert mb.wikidata_qid(rels) == "Q44190" and mb.wikidata_qid({}) is None


async def test_lookup_music_artist_with_wikipedia_summary(monkeypatch):
    def mbh(req):
        if req.url.path == "/artist":
            return httpx.Response(
                200, json={"artists": [{"id": "a1", "name": "Radiohead", "score": 100}]}
            )
        return httpx.Response(
            200,
            json={
                "relations": [
                    {
                        "type": "wikidata",
                        "url": {"resource": "https://www.wikidata.org/wiki/Q44190"},
                    }
                ]
            },
        )

    def wdh(req):
        return httpx.Response(
            200, json={"entities": {"Q44190": {"sitelinks": {"enwiki": {"title": "Radiohead"}}}}}
        )

    events = await run_find(
        install(
            monkeypatch,
            mb_h=mbh,
            wd_h=wdh,
            rest_h=lambda r: httpx.Response(200, json={"extract": LONG}),
        ),
        Mention("Radiohead", medium_hint="music"),
    )
    found = events[-1][1]
    assert found.item_type == "artist" and found.medium == "music" and found.source == "musicbrainz"
    assert found.source_url.endswith("/artist/a1") and "Wikipedia" in found.attribution


async def test_lookup_music_album_tags_only_and_insufficient(monkeypatch):
    def mbh(req):
        if req.url.path == "/release-group":
            tags = [{"count": 3, "name": n} for n in ("rock", "alt", "brit")]
            return httpx.Response(
                200, json={"release-groups": [{"id": "g1", "title": "OK Computer", "tags": tags}]}
            )
        return httpx.Response(200, json={"artists": []})

    lk = install(monkeypatch, mb_h=mbh)
    found = (await run_find(lk, Mention("OK Computer", medium_hint="music")))[-1][1]
    assert (
        found.item_type == "album"
        and found.synopsis is None
        and found.tags == ["rock", "alt", "brit"]
    )

    def thin(req):
        return httpx.Response(
            200, json={"release-groups": [{"id": "g1", "title": "OK Computer", "tags": []}]}
        )

    events = await run_find(
        install(monkeypatch, mb_h=thin), Mention("OK Computer", medium_hint="music")
    )
    assert events[-1] == ("result", None)


async def test_source_client_post_json_logs_no_secret():
    c = SourceClient(
        "http://t",
        1000,
        "ua",
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"body": r.content.decode(), "m": r.method})
        ),
    )
    out = await c.post_json("/x", content="a=1")
    assert out == {"body": "a=1", "m": "POST"}
    json.dumps(out)
