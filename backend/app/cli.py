import asyncio
import json

import typer
from pydantic import ValidationError

from app.config import get_settings
from app.db import dispose_engine, get_sessionmaker
from app.enums import JobKind
from app.eval.cli import eval_app
from app.jobs.queue import enqueue
from app.logging_config import setup_logging

app = typer.Typer(no_args_is_help=True)
app.add_typer(eval_app, name="eval")


@app.callback()
def _setup() -> None:
    try:
        settings = get_settings()
    except ValidationError:
        return
    setup_logging(settings, "cli")


def _enqueue(source: str, kind: JobKind, params: str) -> None:
    async def go() -> None:
        async with get_sessionmaker()() as s:
            job = await enqueue(s, source, kind.value, json.loads(params))
        await dispose_engine()
        typer.echo(f"queued job {job.id}: {kind.value} {source}")

    asyncio.run(go())


@app.command()
def ingest(source: str, params: str = typer.Option("{}", help="JSON job params")) -> None:
    _enqueue(source, JobKind.INGEST, params)


@app.command()
def profile(params: str = "{}") -> None:
    _enqueue("local", JobKind.PROFILE, params)


@app.command()
def reindex(params: str = "{}") -> None:
    _enqueue("local", JobKind.REINDEX, params)


@app.command()
def refresh(source: str, params: str = "{}") -> None:
    _enqueue(source, JobKind.REFRESH, params)


@app.command()
def link(params: str = "{}") -> None:
    _enqueue("local", JobKind.LINK, params)


@app.command()
def worker() -> None:
    from app.jobs.runner import run_worker

    setup_logging(get_settings(), "worker")
    asyncio.run(run_worker())


@app.command("qdrant-init")
def qdrant_init() -> None:
    from app.qdrant_store import ensure_collection, get_qdrant

    async def go() -> None:
        client = get_qdrant()
        created = await ensure_collection(client)
        await client.close()
        typer.echo("collection created" if created else "collection already exists")

    asyncio.run(go())


@app.command("purge-logs")
def purge_logs() -> None:
    from app.housekeeping import purge_logs as purge

    async def go() -> None:
        queries, app_logs = await purge(get_settings())
        await dispose_engine()
        typer.echo(f"deleted {queries} query logs and {app_logs} app logs")

    asyncio.run(go())


@app.command()
def doctor(deep: bool = typer.Option(False, help="Also run a real embedding call")) -> None:
    """Check Postgres, Qdrant, Ollama, OpenRouter, vocabulary, catalog and jobs."""
    from app.diagnostics import run_checks
    from app.llm.ollama import OllamaClient
    from app.pipeline.orchestrator import Deps
    from app.qdrant_store import get_qdrant

    async def go() -> int:
        s = get_settings()
        deps = Deps(
            sm=get_sessionmaker(),
            qdrant=get_qdrant(s),
            local=OllamaClient(s),
            remote=None,
            settings=s,
        )
        results = await run_checks(deps, deep)
        await deps.qdrant.close()
        await deps.local.aclose()
        await dispose_engine()
        marks = {"ok": "OK  ", "warn": "WARN", "fail": "FAIL"}
        for c in results:
            typer.echo(f"{marks[c.status]}  {c.name}: {c.detail}")
        return 1 if any(c.status == "fail" for c in results) else 0

    raise typer.Exit(asyncio.run(go()))
