import json
from pathlib import Path

import httpx
import pytest
from streamlit.testing.v1 import AppTest

import api

ROOT = Path(__file__).resolve().parent.parent

JOB = {
    "id": 7,
    "source": "wikidata",
    "kind": "ingest",
    "status": "running",
    "params": {},
    "cursor": None,
    "error": None,
    "created_at": "2026-11-06T10:00:00Z",
    "started_at": None,
    "finished_at": None,
    "stats": {"processed": 50},
}
FAILED = {**JOB, "id": 6, "status": "failed", "error": "RuntimeError: boom"}
LOG = {
    "trace_id": "tr-1",
    "ts": "2026-11-06T10:00:00Z",
    "input": {"message": "I read Dune"},
    "parsed": {"liked": [{"title": "Dune"}]},
    "resolved": {"liked": [{"title": "Dune", "status": "resolved"}], "disliked": []},
    "candidates": {
        "screen": [
            {"id": 5, "title": "Film A", "score": 0.9},
            {"id": 6, "title": "Film B", "score": 0.8},
        ]
    },
    "output": {
        "items": [
            {"id": 5, "medium": "screen", "title": "Film A", "year": 1999, "reason": "because"}
        ],
        "unresolved": [],
        "looked_up": [],
    },
    "timings": {"parsing": 0.1, "total": 0.5},
    "token_usage": {"rerank": {"model": "m"}},
}
ITEM = {
    "id": 3,
    "medium": "book",
    "item_type": "book",
    "title": "Flowers for Algernon",
    "year": 1966,
    "creators": ["Author"],
    "synopsis": "A synopsis.",
    "tags": ["a", "b"],
    "popularity_raw": 5,
    "popularity_pct": 0.5,
    "cover_url": None,
    "wikidata_qid": "Q1",
    "adaptation_of": None,
    "status": "indexed",
    "titles": [{"title": "Flowers for Algernon", "lang": "en", "is_primary": True}],
    "sources": [
        {
            "source": "wikidata",
            "source_id": "Q1",
            "fetched_at": "2026-11-01T00:00:00Z",
            "expires_at": None,
            "license": "CC0",
            "attribution": "Wikidata",
        }
    ],
    "profile": {"themes": ["memory"], "moods": ["warm"], "model": "gemma", "vocab_version": 1},
}


class Fake:
    def __init__(self, status=200):
        self.calls = []
        self.status = status

    def handler(self, req: httpx.Request) -> httpx.Response:
        self.calls.append((req.method, req.url.path, dict(req.url.params), req.content))
        if self.status != 200:
            return httpx.Response(self.status, text="denied")
        p, m = req.url.path, req.method
        if p == "/admin/stats":
            return httpx.Response(
                200,
                json={
                    "items": [{"item_type": "book", "status": "indexed", "count": 4}],
                    "jobs": [],
                    "profiles": 2,
                    "indexed": 4,
                    "query_logs": 1,
                },
            )
        if p == "/admin/jobs" and m == "GET":
            return httpx.Response(200, json=[JOB, FAILED])
        if p == "/admin/jobs" and m == "POST":
            return httpx.Response(201, json={**JOB, "id": 8})
        if p.endswith("/cancel"):
            return httpx.Response(200, json={**JOB, "status": "cancel_requested"})
        if p == "/admin/debug/recommend":
            return httpx.Response(
                200,
                json={
                    "trace_id": "tr-1",
                    "log": LOG,
                    "events": [
                        {
                            "event": "status",
                            "data": {"stage": "parsing", "code": "parsing.extracting"},
                        },
                        {"event": "result", "data": LOG["output"]},
                    ],
                },
            )
        if p == "/admin/query-logs":
            return httpx.Response(200, json=[LOG])
        if p == "/admin/items":
            return httpx.Response(
                200,
                json=[
                    {
                        k: ITEM[k]
                        for k in (
                            "id",
                            "title",
                            "medium",
                            "item_type",
                            "year",
                            "status",
                            "popularity_pct",
                        )
                    }
                ],
            )
        if p == "/admin/items/3":
            return httpx.Response(200, json=ITEM)
        if p == "/admin/diagnostics":
            return httpx.Response(
                200,
                json=[
                    {"name": "postgres", "status": "ok", "detail": "connected"},
                    {
                        "name": "llm model",
                        "status": "fail",
                        "detail": "gemma4:e4b not installed, run `ollama pull gemma4:e4b`",
                    },
                    {"name": "openrouter", "status": "warn", "detail": "key missing"},
                ],
            )
        if p == "/admin/logs":
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 2,
                        "ts": "2026-11-06T10:00:01.123456+00:00",
                        "level": "ERROR",
                        "logger": "pipeline",
                        "message": "pipeline crashed after step x",
                        "trace_id": "tr-1",
                        "job_id": None,
                        "request_id": "r1",
                        "process": "api",
                        "exc_text": "Traceback ... ConnectionError: qdrant down",
                    },
                    {
                        "id": 1,
                        "ts": "2026-11-06T10:00:00.000000+00:00",
                        "level": "WARNING",
                        "logger": "llm.ollama",
                        "message": "ollama output was cut off",
                        "trace_id": "tr-1",
                        "job_id": 7,
                        "request_id": None,
                        "process": "worker",
                        "exc_text": None,
                    },
                ],
            )
        if p == "/admin/profiles":
            return httpx.Response(
                200,
                json={
                    "total": 1,
                    "rows": [
                        {
                            "id": 3,
                            "title": "Flowers for Algernon",
                            "medium": "book",
                            "synopsis": "A synopsis.",
                            "themes": ["memory", "identity"],
                            "moods": ["warm"],
                            "model": "gemma",
                            "vocab_version": 1,
                        }
                    ],
                },
            )
        return httpx.Response(404)


@pytest.fixture
def fake(monkeypatch):
    f = Fake()
    monkeypatch.setattr(
        api,
        "_client",
        lambda: httpx.Client(base_url="http://api", transport=httpx.MockTransport(f.handler)),
    )
    return f


def run(page: str) -> AppTest:
    return AppTest.from_file(str(ROOT / "pages" / page), default_timeout=15).run()


def texts(elements) -> str:
    return " ".join(str(e.value) for e in elements)


def test_jobs_page_renders_and_queues(fake):
    at = run("jobs.py")
    assert not at.exception
    assert [m.value for m in at.metric] == ["4", "2", "1"]
    assert "boom" in texts(at.code)
    at.selectbox(key="job_source").select("wikidata").run()
    at.selectbox(key="job_wikidata_type").select("game")
    at.number_input(key="job_wd_limit").set_value(10)
    [b for b in at.button if b.label == "Queue job"][0].click().run()
    assert not at.exception and "Queued job 8" in texts(at.success)
    method, path, _, body = [c for c in fake.calls if c[0] == "POST"][-1]
    assert path == "/admin/jobs"
    assert json.loads(body) == {
        "source": "wikidata",
        "kind": "ingest",
        "params": {"kind": "game", "limit": 10},
    }


def test_jobs_page_queues_pending_reindex_and_cancels(fake):
    at = run("jobs.py")
    at.selectbox(key="job_kind_local").select("reindex").run()
    assert at.radio(key="job_reindex_action").value == "Pending items"
    [b for b in at.button if b.label == "Queue job"][0].click().run()
    assert not at.exception and "Queued job 8" in texts(at.success)
    post = [c for c in fake.calls if c[0] == "POST"][-1]
    assert post[1] == "/admin/jobs"
    assert json.loads(post[3]) == {"source": "local", "kind": "reindex", "params": {}}
    at.button(key="cancel_btn").click().run()
    assert [c[1] for c in fake.calls if c[0] == "POST"] == [
        "/admin/jobs",
        "/admin/jobs/7/cancel",
    ]


def test_jobs_page_manual_refresh_updates_stats_and_queue(fake):
    at = run("jobs.py")
    assert not at.exception
    assert at.toggle(key="auto_refresh").value is False
    assert at.button(key="refresh_jobs").label == "Refresh now"
    stats_before = sum(c[1] == "/admin/stats" for c in fake.calls)
    jobs_before = sum(c[1] == "/admin/jobs" and c[0] == "GET" for c in fake.calls)

    at.button(key="refresh_jobs").click().run()

    assert not at.exception
    assert sum(c[1] == "/admin/stats" for c in fake.calls) > stats_before
    assert sum(c[1] == "/admin/jobs" and c[0] == "GET" for c in fake.calls) > jobs_before


def test_debugger_runs_query_and_lists_past(fake):
    at = run("debugger.py")
    assert not at.exception and at.selectbox(key="past_pick").value.endswith("I read Dune")
    at.text_area(key="dbg_message").set_value("I read Dune").run()
    at.button(key="dbg_run").click().run()
    assert not at.exception
    post = [c for c in fake.calls if c[0] == "POST"][-1]
    assert json.loads(post[3]) == {"message": "I read Dune", "history": []}
    headers = [h.value for h in at.subheader]
    assert {"Timings (s)", "Events", "Parsed", "Resolution", "Output", "Token usage"} <= set(
        headers
    )


def test_items_page_shows_detail(fake):
    at = run("items.py")
    assert not at.exception
    assert at.header[0].value == "Flowers for Algernon"
    assert "Q1" in texts(at.caption) and "memory" in texts(at.markdown)
    assert [c for c in fake.calls if c[1] == "/admin/items/3"]


def test_profiles_page_shows_synopsis_and_themes(fake):
    at = run("profiles.py")
    assert not at.exception
    body = texts(at.markdown) + texts(at.caption)
    assert "A synopsis." in body and "memory, identity" in body and "1 profiled items" in body


@pytest.mark.parametrize("page", ["jobs.py", "items.py", "profiles.py"])
def test_pages_show_token_error(monkeypatch, page):
    f = Fake(status=401)
    monkeypatch.setattr(
        api,
        "_client",
        lambda: httpx.Client(base_url="http://api", transport=httpx.MockTransport(f.handler)),
    )
    at = run(page)
    assert not at.exception and "admin token" in texts(at.error)


def test_diagnostics_page_lists_failures_first(fake):
    at = run("diagnostics.py")
    assert not at.exception
    assert [m.value for m in at.metric] == ["1", "1", "1"]
    assert "ollama pull gemma4:e4b" in texts(at.error) and "key missing" in texts(at.warning)
    assert "connected" in texts(at.success)
    assert [c for c in fake.calls if c[1] == "/admin/diagnostics"][0][2] == {"deep": "false"}


def test_logs_page_filters_and_shows_tracebacks(fake):
    at = run("logs.py")
    assert not at.exception
    assert len(at.dataframe) == 1 and len(at.expander) >= 1
    assert "qdrant down" in texts(at.code)
    at.text_input(key="log_trace").set_value("tr-1").run()
    at.text_input(key="log_job").set_value("7").run()
    params = [c for c in fake.calls if c[1] == "/admin/logs"][-1][2]
    assert params["trace_id"] == "tr-1" and params["job_id"] == "7" and params["level"] == "WARNING"


def test_debugger_shows_stored_logs_for_trace(fake):
    at = run("debugger.py")
    at.text_area(key="dbg_message").set_value("I read Dune").run()
    at.button(key="dbg_run").click().run()
    assert not at.exception
    log_calls = [c for c in fake.calls if c[1] == "/admin/logs"]
    assert (
        log_calls
        and log_calls[-1][2]["trace_id"] == "tr-1"
        and log_calls[-1][2]["level"] == "DEBUG"
    )
