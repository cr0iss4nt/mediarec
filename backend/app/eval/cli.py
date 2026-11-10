import asyncio
import json
from pathlib import Path

import typer

from app.config import get_settings
from app.db import dispose_engine, get_sessionmaker

eval_app = typer.Typer(no_args_is_help=True, help="Evaluation suites (specification section 11).")


def _dir() -> Path:
    return Path(get_settings().eval_dir)


def _cases(name: str, override: str | None) -> Path:
    return Path(override) if override else _dir() / name


def _load(path: Path, model):
    from app.eval.cases import load_cases

    try:
        return load_cases(path, model)
    except (OSError, ValueError) as exc:
        typer.echo(f"cannot load cases from {path}: {exc}", err=True)
        raise typer.Exit(2) from exc


def _print(obj) -> None:
    typer.echo(json.dumps(obj, ensure_ascii=False, indent=2, default=str))


async def _save(suite: str, name: str, config: dict, metrics: dict) -> None:
    from app.eval.store import save_run

    async with get_sessionmaker()() as session:
        run_id = await save_run(session, suite, {"name": name, **config}, metrics)
    typer.echo(f"saved run {run_id} as {suite}/{name}")


async def _rows(days: int):
    from app.eval.ops import load_rows

    async with get_sessionmaker()() as session:
        return await load_rows(session, days)


@eval_app.command()
def retrieval(
    name: str = typer.Option(
        ...,
        help="best_score_profiles | average_vector_profiles | best_score_noprofiles | custom",
    ),
    strategy: str = "best_score",
    collection: str = typer.Option("", help="Qdrant collection (default QDRANT_COLLECTION)"),
    min_popularity: float = 0.0,
    cases: str = typer.Option("", help="Cases file (default EVAL_DIR/retrieval_cases.json)"),
    save: bool = True,
) -> None:
    """Hit@10, recall@10 and MRR on hand-labeled cross-medium pairs."""
    from app.eval.cases import RetrievalCase
    from app.eval.retrieval import run_retrieval_eval
    from app.qdrant_store import get_qdrant

    async def go() -> None:
        s = get_settings()
        client = get_qdrant(s)
        try:
            data = _load(_cases("retrieval_cases.json", cases or None), RetrievalCase)
            res = await run_retrieval_eval(
                get_sessionmaker(),
                client,
                s,
                data,
                strategy=strategy,
                collection=collection or None,
                min_popularity=min_popularity,
            )
        finally:
            await client.close()
        _print(res["metrics"])
        if save:
            cfg = {
                "strategy": strategy,
                "collection": collection or s.qdrant_collection,
                "min_popularity": min_popularity,
            }
            await _save("retrieval", name, cfg, res["metrics"])
        await dispose_engine()

    asyncio.run(go())


@eval_app.command()
def extraction(
    mode: str = typer.Option("local", help="local | remote"),
    cases: str = "",
    limit: int = typer.Option(
        0, help="Use only the first N cases (remote calls use the free quota)"
    ),
    save: bool = True,
) -> None:
    """Field-level accuracy of query extraction, local model vs OpenRouter model."""
    from app.eval.cases import ExtractionCase
    from app.eval.extraction import run_extraction_eval
    from app.llm.ollama import OllamaClient
    from app.llm.openrouter import OpenRouterClient

    async def go() -> None:
        s = get_settings()
        data = _load(_cases("extraction_cases.json", cases or None), ExtractionCase)
        if limit:
            data = data[:limit]
        local = OllamaClient(s) if mode == "local" else None
        remote = OpenRouterClient(s) if mode == "remote" else None
        try:
            res = await run_extraction_eval(data, local, remote, s, mode)
        finally:
            if local:
                await local.aclose()
            if remote:
                await remote.aclose()
        _print(res["metrics"])
        failed = [c for c in res["cases"] if c["error"]]
        if failed:
            typer.echo(
                f"{len(failed)} cases raised errors, first: {failed[0]['id']}: {failed[0]['error']}"
            )
        if save:
            model = s.ollama_llm_model if mode == "local" else s.openrouter_models
            await _save("extraction", mode, {"model": model}, res["metrics"])
        await dispose_engine()

    asyncio.run(go())


@eval_app.command("baseline-prepare")
def baseline_prepare(queries: str = "", seed: int = 1, out: str = "") -> None:
    """Run the pipeline and a pure-LLM answer per query; write a blinded sheet, key and template."""
    from app.eval.baseline import blind, dump, judgments_template, pipeline_answer, pure_llm_answer
    from app.eval.cases import BaselineQuery
    from app.llm.ollama import OllamaClient
    from app.llm.openrouter import OpenRouterClient
    from app.pipeline.lookup import LiveLookup
    from app.pipeline.orchestrator import Deps
    from app.qdrant_store import get_qdrant

    async def go() -> None:
        s = get_settings()
        qs = _load(_cases("baseline_queries.json", queries or None), BaselineQuery)
        local, remote, qdrant = OllamaClient(s), OpenRouterClient(s), get_qdrant(s)
        lookup = LiveLookup(s, local)
        deps = Deps(
            sm=get_sessionmaker(),
            qdrant=qdrant,
            local=local,
            remote=remote,
            settings=s,
            lookup=lookup,
        )
        answers = {}
        try:
            for q in qs:
                typer.echo(f"{q.id}: {q.message}")
                answers[q.id] = {
                    "pipeline": await pipeline_answer(deps, q.message),
                    "pure": await pure_llm_answer(remote, q.message),
                }
        finally:
            await lookup.aclose()
            await local.aclose()
            await remote.aclose()
            await qdrant.close()
            await dispose_engine()
        sheet, key = blind(qs, answers, seed)
        target = Path(out) if out else _dir() / "out"
        target.mkdir(parents=True, exist_ok=True)
        (target / "baseline_sheet.json").write_text(dump(sheet), encoding="utf-8")
        (target / "baseline_key.json").write_text(dump(key), encoding="utf-8")
        (target / "baseline_judgments.csv").write_text(judgments_template(sheet), encoding="utf-8")
        typer.echo(
            f"wrote sheet, key and judgments template to {target}; fill the judgments with A, B "
            "or tie per criterion before scoring and do not read the key first"
        )

    asyncio.run(go())


@eval_app.command("baseline-score")
def baseline_score(dir: str = "", save: bool = True) -> None:
    """Score filled judgments (A, B or tie per criterion) against the key."""
    from app.eval.baseline import score_judgments

    target = Path(dir) if dir else _dir() / "out"
    key = json.loads((target / "baseline_key.json").read_text(encoding="utf-8"))
    result = score_judgments((target / "baseline_judgments.csv").read_text(encoding="utf-8"), key)
    _print(result)

    async def go() -> None:
        await _save("baseline", "judged", {}, result)
        await dispose_engine()

    if save:
        asyncio.run(go())


@eval_app.command()
def latency(days: int = 7, save: bool = True) -> None:
    """p50 and p95 per stage, tokens and free-quota use from query_logs."""
    from app.eval.ops import summarize_latency

    async def go() -> None:
        res = summarize_latency(await _rows(days))
        _print(res)
        if save:
            await _save("latency", "live", {"days": days}, res)
        await dispose_engine()

    asyncio.run(go())


@eval_app.command()
def faithfulness(days: int = 7, save: bool = True) -> None:
    """Share of invalid model-returned ids, and ids outside the candidate set after validation."""
    from app.eval.ops import summarize_faithfulness

    async def go() -> None:
        res = summarize_faithfulness(await _rows(days))
        _print(res)
        if save:
            await _save("faithfulness", "live", {"days": days}, res)
        await dispose_engine()

    asyncio.run(go())


@eval_app.command("review-sheet")
def review_sheet(days: int = 7, n: int = 20, out: str = "") -> None:
    """Markdown checklist for manually checking reasons for invented facts."""
    from app.eval.ops import review_sheet as build

    async def go() -> None:
        rows = await _rows(days)
        async with get_sessionmaker()() as session:
            text = await build(session, rows, n)
        target = Path(out) if out else _dir() / "out" / "review_sheet.md"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        typer.echo(f"wrote {target}")
        await dispose_engine()

    asyncio.run(go())


@eval_app.command()
def decide(thresholds: str = "") -> None:
    """Apply the written-down thresholds to the latest saved runs."""
    from app.eval.decide import decide as run
    from app.eval.decide import load_thresholds
    from app.eval.store import latest_runs

    async def go() -> None:
        t = load_thresholds(Path(thresholds) if thresholds else _dir() / "thresholds.json")
        async with get_sessionmaker()() as session:
            runs = [
                {"suite": r.suite, "config": r.config, "metrics": r.metrics}
                for r in await latest_runs(session, None, 200)
            ]
        for v in run(runs, t):
            typer.echo(f"{v['topic']:<22} {v['verdict']:<46} {v['detail']}")
        await dispose_engine()

    asyncio.run(go())


@eval_app.command()
def history(suite: str = "", limit: int = 20) -> None:
    """List saved evaluation runs."""
    from app.eval.store import latest_runs

    async def go() -> None:
        async with get_sessionmaker()() as session:
            for r in await latest_runs(session, suite or None, limit):
                brief = json.dumps(r.metrics, ensure_ascii=False)[:160]
                typer.echo(
                    f"#{r.id} {r.created_at:%Y-%m-%d %H:%M} {r.suite}/{r.config.get('name')}  {brief}"
                )
        await dispose_engine()

    asyncio.run(go())
