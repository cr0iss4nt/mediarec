import httpx
import pytest_asyncio
from test_jobs_api import AUTH

from app.db import get_session
from app.enums import ItemType
from app.ingest.store import ItemRecord, upsert_item
from app.main import create_app
from app.models import ItemProfile


@pytest_asyncio.fixture
async def client(sm):
    app = create_app()

    async def override():
        async with sm() as s:
            yield s

    app.dependency_overrides[get_session] = override
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        yield c


async def seed(sm):
    async with sm() as s:
        ids = []
        for sid, typ, title, pop in [
            ("a", ItemType.BOOK, "Flowers for Algernon", 3),
            ("b", ItemType.MOVIE_TV, "Dune", 9),
            ("c", ItemType.BOOK, "Dune", 5),
        ]:
            i, _ = await upsert_item(
                s, ItemRecord("t", sid, typ, title, synopsis="s" * 100, popularity_raw=pop), 80, 3
            )
            ids.append(i)
        s.add(
            ItemProfile(
                item_id=ids[0], themes=["memory"], moods=["warm"], model="m", vocab_version=1
            )
        )
        await s.commit()
    return ids


async def test_search_items(client, sm):
    ids = await seed(sm)
    r = await client.get("/admin/items", params={"q": "dune"}, headers=AUTH)
    assert {i["id"] for i in r.json()} == {ids[1], ids[2]}
    r = await client.get("/admin/items", params={"q": "dune", "medium": "book"}, headers=AUTH)
    assert [i["id"] for i in r.json()] == [ids[2]]
    r = await client.get("/admin/items", params={"q": str(ids[0])}, headers=AUTH)
    assert [i["title"] for i in r.json()] == ["Flowers for Algernon"]
    assert len((await client.get("/admin/items", headers=AUTH)).json()) == 3
    assert (await client.get("/admin/items")).status_code == 401


async def test_stats_and_profiles(client, sm):
    ids = await seed(sm)
    st = (await client.get("/admin/stats", headers=AUTH)).json()
    assert st["profiles"] == 1 and st["indexed"] == 0
    assert {"item_type": "book", "status": "pending", "count": 2} in st["items"]
    page = (await client.get("/admin/profiles", headers=AUTH)).json()
    assert page["total"] == 1 and page["rows"][0]["themes"] == ["memory"]
    assert page["rows"][0]["id"] == ids[0] and page["rows"][0]["synopsis"]
    empty = (await client.get("/admin/profiles", params={"medium": "game"}, headers=AUTH)).json()
    assert empty == {"total": 0, "rows": []}
