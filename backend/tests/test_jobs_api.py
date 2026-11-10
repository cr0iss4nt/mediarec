import httpx
import pytest_asyncio

from app.config import get_settings
from app.db import get_session
from app.enums import JobStatus
from app.jobs.queue import claim_next, enqueue, request_cancel, requeue_interrupted
from app.jobs.runner import process_one
from app.main import create_app
from app.models import IngestJob


@pytest_asyncio.fixture
async def client(sm):
    app = create_app()

    async def override():
        async with sm() as s:
            yield s

    app.dependency_overrides[get_session] = override
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        yield c


AUTH = {"Authorization": "Bearer test-token"}


async def test_health_and_attributions(client):
    assert (await client.get("/api/health")).json() == {"status": "ok"}
    assert len((await client.get("/api/attributions")).json()) >= 5


async def test_admin_requires_token(client):
    assert (await client.get("/admin/jobs")).status_code == 401
    assert (
        await client.get("/admin/jobs", headers={"Authorization": "Bearer x"})
    ).status_code == 401
    assert (await client.get("/admin/jobs", headers=AUTH)).status_code == 200


async def test_job_lifecycle_via_api(client, sm):
    r = await client.post(
        "/admin/jobs",
        headers=AUTH,
        json={"source": "local", "kind": "noop", "params": {"steps": 2}},
    )
    assert r.status_code == 201
    job_id = r.json()["id"]
    assert await process_one(sm, get_settings()) is True
    job = (await client.get("/admin/jobs", headers=AUTH)).json()[0]
    assert job["id"] == job_id and job["status"] == "done" and job["stats"]["steps_done"] == 2
    assert await process_one(sm, get_settings()) is False


async def test_unknown_handler_fails_job(sm):
    async with sm() as s:
        job = await enqueue(s, "igdb", "ingest")
    await process_one(sm, get_settings())
    async with sm() as s:
        row = await s.get(IngestJob, job.id)
    assert row.status == JobStatus.FAILED and "no handler" in row.error


async def test_cancel_pending_and_running(sm):
    async with sm() as s:
        j1 = await enqueue(s, "local", "noop")
        assert (await request_cancel(s, j1.id)).status == JobStatus.CANCELLED
        j2 = await enqueue(s, "local", "noop", {"steps": 50, "delay_s": 0.05})
        claimed = await claim_next(s)
        assert claimed.id == j2.id
        assert (await request_cancel(s, j2.id)).status == JobStatus.CANCEL_REQUESTED
        assert await requeue_interrupted(s) == 1


async def test_cancel_stops_running_handler(sm):
    async with sm() as s:
        j = await enqueue(s, "local", "noop", {"steps": 100, "delay_s": 0.05})

    import asyncio

    task = asyncio.create_task(process_one(sm, get_settings()))
    await asyncio.sleep(0.3)
    async with sm() as s:
        await request_cancel(s, j.id)
    await asyncio.wait_for(task, timeout=5)
    async with sm() as s:
        row = await s.get(IngestJob, j.id)
    assert row.status == JobStatus.CANCELLED and row.stats["steps_done"] < 100


async def test_skip_locked_two_claimers(sm):
    async with sm() as s:
        await enqueue(s, "local", "noop")
        await enqueue(s, "local", "noop")
    async with sm() as a, sm() as b:
        ja = await claim_next(a)
        jb = await claim_next(b)
    assert ja.id != jb.id
