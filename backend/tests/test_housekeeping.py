from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from qdrant_client import AsyncQdrantClient
from sqlalchemy import func, select
from test_pipeline import FakeOllama, KeepOpen, _seed

from app.api.recommend import client_ip
from app.config import get_settings
from app.housekeeping import purge_logs
from app.ingest import indexing
from app.jobs.queue import enqueue
from app.jobs.runner import load_handlers, process_one
from app.models import AppLog, Item, QueryLog


def req(headers, host="10.0.0.5"):
    return SimpleNamespace(headers=headers, client=SimpleNamespace(host=host))


def test_client_ip_trusts_forwarded_for_only_when_enabled():
    off = get_settings().model_copy(update={"trust_forwarded_for": False})
    on = get_settings().model_copy(update={"trust_forwarded_for": True})
    r = req({"x-forwarded-for": "9.9.9.9, 1.2.3.4"})
    assert client_ip(r, off) == "10.0.0.5"
    assert client_ip(r, on) == "1.2.3.4"
    assert client_ip(req({}), on) == "10.0.0.5"


async def test_purge_logs_removes_only_expired_rows(sm):
    cfg = get_settings()
    old = datetime.now(UTC) - timedelta(days=cfg.log_retention_days + 1)
    now = datetime.now(UTC)
    async with sm() as s:
        s.add_all(
            [
                QueryLog(trace_id="a" * 36, ts=old, input={}),
                QueryLog(trace_id="b" * 36, ts=now, input={}),
                AppLog(ts=old, level="INFO", logger="x", message="old", process="api"),
                AppLog(ts=now, level="INFO", logger="x", message="new", process="api"),
            ]
        )
        await s.commit()
    assert await purge_logs(cfg) == (1, 1)
    async with sm() as s:
        assert (await s.execute(select(func.count()).select_from(QueryLog))).scalar() == 1
        assert (await s.execute(select(AppLog.message))).scalars().all() == ["new"]


async def test_reindex_prunes_points_of_items_that_lost_their_text(sm, monkeypatch):
    load_handlers()
    ids = await _seed(sm)
    qd = KeepOpen(AsyncQdrantClient(":memory:"))
    monkeypatch.setattr(indexing, "make_ollama", lambda s: FakeOllama())
    monkeypatch.setattr(indexing, "make_qdrant", lambda s: qd)
    cfg = get_settings()
    async with sm() as s:
        await enqueue(s, "local", "reindex")
    await process_one(sm, cfg)
    assert (await qd.count(cfg.qdrant_collection)).count == 4

    async with sm() as s:
        item = await s.get(Item, ids["b1"])
        item.status = "insufficient_text"
        await s.commit()
        j = await enqueue(s, "local", "reindex")
    await process_one(sm, cfg)
    assert (await qd.count(cfg.qdrant_collection)).count == 3
    assert not await qd.retrieve(cfg.qdrant_collection, [ids["b1"]])
    async with sm() as s:
        from app.models import IngestJob

        assert (await s.get(IngestJob, j.id)).stats["pruned"] == 1
