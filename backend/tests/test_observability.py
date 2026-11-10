import json
import logging

import httpx
import pytest
from fastapi import FastAPI
from qdrant_client import AsyncQdrantClient
from sqlalchemy import select
from tenacity import wait_none
from test_jobs_api import AUTH
from test_recommend import CFG, FakeLocal, FakeRemote, KeepOpen, collect, deps, env, ex  # noqa: F401

from app.config import get_settings
from app.db import get_session
from app.diagnostics import model_present, run_checks
from app.enums import ItemType
from app.ingest.http import SourceClient
from app.ingest.store import ItemRecord, upsert_item
from app.jobs.queue import enqueue
from app.jobs.runner import load_handlers, process_one
from app.llm.ollama import LLMOutputError, OllamaClient
from app.llm.openrouter import OpenRouterClient, OpenRouterUnavailable
from app.logging_config import (
    ContextFilter,
    DbLogHandler,
    JsonFormatter,
    job_id_var,
    setup_logging,
    trace_id_var,
    truncate,
)
from app.main import create_app
from app.models import AppLog, IngestJob, Item
from app.pipeline.orchestrator import Deps


@pytest.fixture
def logs(caplog):
    caplog.set_level(logging.DEBUG)
    caplog.handler.addFilter(ContextFilter())
    return caplog


def messages(caplog, level=None, name=None):
    return [
        r.getMessage()
        for r in caplog.records
        if (level is None or r.levelno >= level) and (name is None or r.name.startswith(name))
    ]


def test_truncate_and_json_formatter():
    assert truncate("x" * 10, 5).startswith("xxxxx...[5 more")
    token = trace_id_var.set("tr-9")
    try:
        record = logging.LogRecord("a.b", logging.ERROR, "f", 1, "bad %s", ("thing",), None)
        ContextFilter().filter(record)
        try:
            raise ValueError("boom")
        except ValueError:
            import sys

            record.exc_info = sys.exc_info()
        out = json.loads(JsonFormatter().format(record))
    finally:
        trace_id_var.reset(token)
    assert (
        out["msg"] == "bad thing" and out["trace_id"] == "tr-9" and "ValueError: boom" in out["exc"]
    )
    assert "job_id" not in out


def test_setup_logging_is_idempotent():
    s = get_settings().model_copy(update={"log_db_level": "NONE"})
    setup_logging(s)
    setup_logging(s)
    assert len(logging.getLogger().handlers) == 1


async def test_db_log_handler_persists_records(sm):
    handler = DbLogHandler(get_settings().database_url, "test", logging.WARNING)
    handler.addFilter(ContextFilter())
    lg = logging.getLogger("obs.test")
    lg.addHandler(handler)
    lg.propagate = False
    tt, jt = trace_id_var.set("tr-db"), job_id_var.set("42")
    try:
        lg.info("ignored below threshold")
        try:
            raise RuntimeError("kaput")
        except RuntimeError:
            lg.error("something failed", exc_info=True)
    finally:
        trace_id_var.reset(tt)
        job_id_var.reset(jt)
    assert handler.flush_pending(10)
    lg.removeHandler(handler)
    handler.close()
    async with sm() as s:
        rows = (await s.execute(select(AppLog))).scalars().all()
    assert len(rows) == 1
    r = rows[0]
    assert (r.level, r.trace_id, r.job_id, r.process) == ("ERROR", "tr-db", 42, "test")
    assert "RuntimeError: kaput" in r.exc_text


async def test_access_log_request_id_and_500_handler(sm, logs):
    app = create_app()

    async def override():
        async with sm() as s:
            yield s

    app.dependency_overrides[get_session] = override

    @app.get("/boom")
    async def boom():
        raise RuntimeError("explode")

    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
        ok = await c.get("/api/attributions")
        bad = await c.get("/boom")
    assert len(ok.headers["x-request-id"]) == 12
    assert bad.status_code == 500 and bad.json()["detail"] == "internal error"
    assert bad.json()["request_id"] == bad.headers["x-request-id"]
    assert any("GET /api/attributions -> 200" in m for m in messages(logs, name="api.access"))
    errs = [
        r
        for r in logs.records
        if r.levelno == logging.ERROR and "unhandled exception" in r.getMessage()
    ]
    assert errs and errs[0].exc_info and errs[0].request_id == bad.headers["x-request-id"]


async def test_pipeline_logs_carry_trace_id_and_steps(env, logs):
    sm, qd, _ = env
    events = await collect(
        deps(sm, qd, FakeLocal(ex(["Flowers for Algernon"], ["screen"])), FakeRemote())
    )
    assert events[-1][0] == "result"
    text = "\n".join(messages(logs, name="pipeline"))
    for expected in (
        "recommend start",
        "extraction ok",
        "resolve liked",
        "retrieve medium=screen",
        "rerank model=fake",
        "recommend done",
        "recommend finished",
    ):
        assert expected in text, expected
    assert {r.trace_id for r in logs.records if r.name.startswith("pipeline")} == {"trace-1"}
    assert any("rerank dropped 1 invalid" in m for m in messages(logs, logging.WARNING))


async def test_pipeline_warns_on_empty_medium_and_fallback(env, logs):
    sm, qd, _ = env
    d = deps(
        sm,
        qd,
        FakeLocal(ex(["Flowers for Algernon"], ["music", "screen"])),
        FakeRemote(error="rate_limited"),
    )
    await collect(d)
    warnings = messages(logs, logging.WARNING)
    assert any("no candidates for medium=music" in m for m in warnings)
    assert any("using the basic ranking" in m for m in warnings)


async def test_pipeline_logs_extraction_failure_with_traceback(env, logs):
    sm, qd, _ = env
    events = await collect(deps(sm, qd, FakeLocal(fail=True), FakeRemote(extraction=None)))
    assert events[-1][1]["code"] == "extraction_failed"
    rec = [r for r in logs.records if "(local model and OpenRouter)" in r.getMessage()]
    assert rec and rec[0].exc_info
    from sqlalchemy import select as sel

    from app.models import QueryLog

    async with sm() as s:
        out = (await s.execute(sel(QueryLog))).scalars().one().output
    assert (
        out["error"] == "extraction_failed" and "OpenRouter" not in out["detail"] or out["detail"]
    )


async def test_pipeline_crash_becomes_error_event(env, logs):
    sm, qd, _ = env

    class BrokenQdrant:
        async def query_points(self, *a, **k):
            raise ConnectionError("qdrant down")

    d = deps(sm, BrokenQdrant(), FakeLocal(ex(["Flowers for Algernon"], ["screen"])), FakeRemote())
    events = await collect(d)
    assert events[-1] == ("error", {"code": "internal_error", "trace_id": "trace-1"})
    crash = [r for r in logs.records if "pipeline crashed" in r.getMessage()]
    assert crash and "retrieving.medium" in crash[0].getMessage() and crash[0].exc_info
    from app.models import QueryLog

    async with sm() as s:
        out = (await s.execute(select(QueryLog))).scalars().one().output
    assert (
        out["error"] == "internal_error"
        and out["step"] == "retrieving.medium"
        and "qdrant down" in out["detail"]
    )


def ollama(handler, **kw):
    s = CFG.model_copy(update=kw)
    return OllamaClient(
        s, httpx.AsyncClient(base_url="http://o", transport=httpx.MockTransport(handler))
    )


async def test_ollama_logs_truncation_empty_and_bad_json(logs):
    def reply(content, done="stop", **extra):
        return lambda req: httpx.Response(
            200,
            json={
                "message": {"content": content, **extra},
                "done_reason": done,
                "eval_count": 5,
                "prompt_eval_count": 7,
            },
        )

    out = await ollama(reply('{"a": 1}')).chat_json("s", "u", {})
    assert out == {"a": 1} and any(
        "ollama chat model=" in m and "output_tokens=5" in m for m in messages(logs)
    )

    with pytest.raises(LLMOutputError) as e:
        await ollama(reply('{"a": ', done="length")).chat_json("s", "u", {})
    assert e.value.raw == '{"a": '
    assert any("cut off at OLLAMA_MAX_OUTPUT_TOKENS" in m for m in messages(logs, logging.WARNING))

    with pytest.raises(LLMOutputError):
        await ollama(reply("", thinking="hmm")).chat_json("s", "u", {})
    assert any(
        "empty content" in m and "OLLAMA_THINK=false" in m for m in messages(logs, logging.WARNING)
    )


async def test_ollama_logs_http_and_connection_errors(logs):
    with pytest.raises(httpx.HTTPStatusError):
        await ollama(lambda r: httpx.Response(404, text='{"error":"model not found"}')).chat_json(
            "s", "u", {}
        )
    assert any("HTTP 404" in m and "model not found" in m for m in messages(logs, logging.ERROR))

    def refuse(req):
        raise httpx.ConnectError("refused")

    with pytest.raises(httpx.ConnectError):
        await ollama(refuse).embed(["x"])
    assert any("unreachable" in m for m in messages(logs, logging.ERROR))


async def test_openrouter_logs_failures_and_detail(logs):
    def client(handler, **kw):
        s = CFG.model_copy(
            update={"openrouter_api_key": "k", "openrouter_models": ["a:free"], **kw}
        )
        return OpenRouterClient(
            s, httpx.AsyncClient(base_url="http://or", transport=httpx.MockTransport(handler))
        )

    with pytest.raises(OpenRouterUnavailable) as e:
        await client(
            lambda r: httpx.Response(
                429, text="free quota exhausted", headers={"retry-after": "30"}
            )
        ).chat_json("s", "u")
    assert e.value.reason == "rate_limited" and "free quota exhausted" in e.value.detail
    warnings = messages(logs, logging.WARNING)
    assert any("retry-after=30" in m for m in warnings)
    assert any("all 1 models failed" in m for m in messages(logs, logging.ERROR))

    with pytest.raises(OpenRouterUnavailable):
        await client(lambda r: httpx.Response(200), openrouter_api_key="").chat_json("s", "u")
    assert any("OPENROUTER_API_KEY is not set" in m for m in messages(logs, logging.WARNING))


async def test_source_client_retries_are_logged_and_counted(logs, monkeypatch):
    monkeypatch.setattr(SourceClient._attempt.retry, "wait", wait_none())
    calls = []

    def handler(req):
        calls.append(1)
        return (
            httpx.Response(500, text="oops")
            if len(calls) < 3
            else httpx.Response(200, json={"ok": True})
        )

    c = SourceClient("http://s", 1000, "ua", transport=httpx.MockTransport(handler), name="testsrc")
    assert await c.get_json("/x") == {"ok": True}
    assert c.stats["requests"] == 3 and c.stats["errors"] == 2
    retry_msgs = [m for m in messages(logs, logging.WARNING) if "retrying in" in m]
    assert len(retry_msgs) == 2 and "testsrc GET /x failed (HTTPStatusError" in retry_msgs[0]

    c2 = SourceClient(
        "http://s",
        1000,
        "ua",
        transport=httpx.MockTransport(lambda r: httpx.Response(404, text="gone")),
        name="src2",
    )
    with pytest.raises(httpx.HTTPStatusError):
        await c2.get_json("/missing")
    assert any(
        "src2 GET /missing failed" in m and "gone" in m for m in messages(logs, logging.ERROR)
    )


async def test_job_logs_have_job_id_and_failure_has_traceback(sm, logs):
    load_handlers()
    async with sm() as s:
        ok = await enqueue(s, "local", "noop", {"steps": 1})
        bad = await enqueue(s, "igdb", "ingest")
    await process_one(sm, get_settings())
    await process_one(sm, get_settings())
    by_job = {}
    for r in logs.records:
        if r.name == "worker":
            by_job.setdefault(r.job_id, []).append(r.getMessage())
    assert any("job started" in m for m in by_job[str(ok.id)]) and any(
        "job finished status=done" in m for m in by_job[str(ok.id)]
    )
    assert any("no handler for ingest:igdb" in m for m in by_job[str(bad.id)])
    async with sm() as s:
        row = await s.get(IngestJob, bad.id)
    assert row.status == "failed"


class FakeOllamaModels:
    def __init__(self, models=None, fail=False):
        self.models, self.fail = models or [], fail

    async def list_models(self):
        if self.fail:
            raise ConnectionError("refused")
        return self.models

    async def embed(self, texts):
        return [[0.0] * 3]


def by_name(checks):
    return {c.name: c for c in checks}


def test_model_present():
    assert model_present("bge-m3", ["bge-m3:latest"]) and not model_present(
        "bge-m3:q4", ["bge-m3:latest"]
    )
    assert model_present("gemma4:e4b", ["gemma4:e4b"]) and not model_present("gemma4:e4b", [])


async def test_diagnostics_reports_what_is_wrong(sm):
    async with sm() as s:
        await upsert_item(s, ItemRecord("t", "a", ItemType.BOOK, "A", synopsis="s" * 100), 80, 3)
        s.add(
            IngestJob(
                source="wikidata",
                kind="ingest",
                status="failed",
                error="RuntimeError: kaput\ntraceback...",
                finished_at=__import__("datetime").datetime.now(__import__("datetime").UTC),
            )
        )
        await s.commit()
    qd = KeepOpen(AsyncQdrantClient(":memory:"))
    d = Deps(
        sm=sm, qdrant=qd, local=FakeOllamaModels(["something:latest"]), remote=None, settings=CFG
    )
    checks = by_name(await run_checks(d))
    assert checks["postgres"].status == "ok" and checks["pg_trgm"].status == "ok"
    assert checks["qdrant"].status == "fail" and "qdrant-init" in checks["qdrant"].detail
    assert (
        checks["llm model"].status == "fail"
        and "ollama pull gemma4:e4b" in checks["llm model"].detail
    )
    assert checks["embedding model"].status == "fail"
    assert checks["catalog pending"].status == "warn" and checks["catalog index"].status == "warn"
    assert (
        checks["jobs failed (24h)"].status == "warn"
        and "RuntimeError: kaput" in checks["jobs failed (24h)"].detail
    )
    assert checks["openrouter"].status in ("ok", "warn") and checks["vocabulary"].status == "ok"

    d.local = FakeOllamaModels(fail=True)
    assert by_name(await run_checks(d))["ollama"].status == "fail"


async def test_diagnostics_flags_stale_pending_and_index_mismatch(sm):
    from datetime import UTC, datetime, timedelta

    from qdrant_client import models

    from app.qdrant_store import ensure_collection

    qd = KeepOpen(AsyncQdrantClient(":memory:"))
    await ensure_collection(qd, CFG)
    await qd.upsert(
        CFG.qdrant_collection, [models.PointStruct(id=1, vector=[0.1] * CFG.embed_dim, payload={})]
    )
    async with sm() as s:
        j = IngestJob(source="local", kind="noop", status="pending")
        s.add(j)
        await s.flush()
        j.created_at = datetime.now(UTC) - timedelta(minutes=10)
        await s.commit()
    d = Deps(
        sm=sm,
        qdrant=qd,
        local=FakeOllamaModels(["gemma4:e4b", "bge-m3:latest"]),
        remote=None,
        settings=CFG,
    )
    checks = by_name(await run_checks(d))
    assert checks["qdrant"].status == "ok" and checks["llm model"].status == "ok"
    assert (
        checks["index consistency"].status == "warn"
        and "0 items marked indexed" in checks["index consistency"].detail
    )
    assert checks["worker"].status == "warn"


async def test_admin_logs_and_diagnostics_endpoints(sm):
    from datetime import UTC, datetime

    async with sm() as s:
        for lvl, msg, trace, job in [
            ("INFO", "info line", None, None),
            ("WARNING", "warn line", "t1", None),
            ("ERROR", "err line", "t2", 5),
        ]:
            s.add(
                AppLog(
                    ts=datetime.now(UTC),
                    level=lvl,
                    logger="pipeline.x",
                    message=msg,
                    trace_id=trace,
                    job_id=job,
                    process="api",
                )
            )
        await s.commit()
    app = create_app()

    async def override():
        async with sm() as s:
            yield s

    app.dependency_overrides[get_session] = override
    from app.api.recommend import get_deps

    app.dependency_overrides[get_deps] = lambda: Deps(
        sm=sm,
        qdrant=KeepOpen(AsyncQdrantClient(":memory:")),
        local=FakeOllamaModels(["gemma4:e4b", "bge-m3"]),
        remote=None,
        settings=CFG,
    )
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        r = await c.get("/admin/logs", headers=AUTH)
        assert [x["message"] for x in r.json()] == ["err line", "warn line"]
        r = await c.get("/admin/logs", params={"level": "INFO", "trace_id": "t1"}, headers=AUTH)
        assert [x["message"] for x in r.json()] == ["warn line"]
        r = await c.get("/admin/logs", params={"job_id": 5}, headers=AUTH)
        assert r.json()[0]["job_id"] == 5
        assert (
            await c.get("/admin/logs", params={"level": "LOUD"}, headers=AUTH)
        ).status_code == 422
        diag = (await c.get("/admin/diagnostics", headers=AUTH)).json()
        assert {"name", "status", "detail"} <= set(diag[0]) and any(
            x["name"] == "postgres" for x in diag
        )
        assert (await c.get("/admin/logs")).status_code == 401
