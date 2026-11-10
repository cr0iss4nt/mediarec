import logging
import time
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select, text

from app.models import IngestJob, Item, ItemProfile
from app.vocab import load_vocab

log = logging.getLogger("diagnostics")


@dataclass
class Check:
    name: str
    status: str
    detail: str

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


def model_present(want: str, installed: list[str]) -> bool:
    return want in installed or (":" not in want and f"{want}:latest" in installed)


async def check_postgres(deps) -> list[Check]:
    out = []
    async with deps.sm() as s:
        await s.execute(text("SELECT 1"))
        out.append(Check("postgres", "ok", "connected"))
        trgm = await s.scalar(text("SELECT count(*) FROM pg_extension WHERE extname = 'pg_trgm'"))
        out.append(
            Check(
                "pg_trgm",
                "ok" if trgm else "fail",
                "installed" if trgm else "extension missing, title matching will fail",
            )
        )
        try:
            current = await s.scalar(text("SELECT version_num FROM alembic_version"))
        except Exception:
            await s.rollback()
            current = None
    head = None
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        base = Path(__file__).resolve().parent.parent
        cfg = Config(str(base / "alembic.ini"))
        cfg.set_main_option("script_location", str(base / "alembic"))
        head = ScriptDirectory.from_config(cfg).get_current_head()
    except Exception as exc:
        out.append(Check("migrations", "warn", f"cannot read alembic head: {exc}"))
        return out
    if current is None:
        out.append(
            Check("migrations", "fail", "alembic_version missing, run `alembic upgrade head`")
        )
    elif current != head:
        out.append(
            Check(
                "migrations",
                "fail",
                f"database at {current}, code expects {head}; run `alembic upgrade head`",
            )
        )
    else:
        out.append(Check("migrations", "ok", f"at head {head}"))
    return out


async def check_qdrant(deps) -> list[Check]:
    s = deps.settings
    if not await deps.qdrant.collection_exists(s.qdrant_collection):
        return [
            Check(
                "qdrant",
                "fail",
                f"collection {s.qdrant_collection!r} missing, run `recommender qdrant-init`",
            )
        ]
    info = await deps.qdrant.get_collection(s.qdrant_collection)
    size = info.config.params.vectors.size
    count = (await deps.qdrant.count(s.qdrant_collection)).count
    out = [
        Check(
            "qdrant", "ok", f"collection {s.qdrant_collection!r}: {count} points, dimension {size}"
        )
    ]
    if size != s.embed_dim:
        out.append(
            Check("qdrant dimension", "fail", f"collection has {size}, EMBED_DIM is {s.embed_dim}")
        )
    async with deps.sm() as session:
        indexed = (
            await session.scalar(
                select(func.count()).select_from(Item).where(Item.status == "indexed")
            )
            or 0
        )
    if indexed != count:
        out.append(
            Check(
                "index consistency",
                "warn",
                f"{indexed} items marked indexed in Postgres but {count} points in Qdrant; "
                "run `recommender reindex --params '{\"force\": true}'` if this is unexpected",
            )
        )
    return out


async def check_ollama(deps, deep: bool) -> list[Check]:
    s = deps.settings
    try:
        installed = await deps.local.list_models()
    except Exception as exc:
        return [
            Check(
                "ollama", "fail", f"unreachable at {s.ollama_base_url}: {type(exc).__name__}: {exc}"
            )
        ]
    out = [Check("ollama", "ok", f"reachable, {len(installed)} models installed")]
    for label, want in (
        ("llm model", s.ollama_llm_model),
        ("embedding model", s.ollama_embed_model),
    ):
        ok = model_present(want, installed)
        out.append(
            Check(
                label,
                "ok" if ok else "fail",
                f"{want} installed"
                if ok
                else f"{want} not installed, run `ollama pull {want}` (installed: {', '.join(installed) or 'none'})",
            )
        )
    if deep:
        started = time.perf_counter()
        try:
            vectors = await deps.local.embed(["diagnostics ping"])
            out.append(
                Check(
                    "embedding test",
                    "ok",
                    f"dimension {len(vectors[0])} in {(time.perf_counter() - started) * 1000:.0f} ms",
                )
            )
        except Exception as exc:
            out.append(Check("embedding test", "fail", f"{type(exc).__name__}: {exc}"))
    return out


def check_openrouter(settings) -> list[Check]:
    if not settings.openrouter_api_key:
        return [
            Check(
                "openrouter",
                "warn",
                "OPENROUTER_API_KEY not set: answers use the templated fallback and extraction cannot escalate",
            )
        ]
    return [Check("openrouter", "ok", f"key set, models: {', '.join(settings.openrouter_models)}")]


def check_lookup_sources(settings) -> list[Check]:
    if settings.igdb_client_id and settings.igdb_client_secret:
        return [Check("lookup_igdb", "ok", "Twitch credentials set")]
    return [
        Check(
            "lookup_igdb",
            "warn",
            "IGDB_CLIENT_ID / IGDB_CLIENT_SECRET not set: games missing from the catalog cannot be looked up",
        )
    ]


def check_vocab(settings) -> list[Check]:
    try:
        v = load_vocab(settings)
        return [
            Check("vocabulary", "ok", f"v{v.version}: {len(v.themes)} themes, {len(v.moods)} moods")
        ]
    except Exception as exc:
        return [Check("vocabulary", "fail", f"{type(exc).__name__}: {exc}")]


async def check_catalog(deps) -> list[Check]:
    async with deps.sm() as s:
        rows = (await s.execute(select(Item.status, func.count()).group_by(Item.status))).all()
        profiles = await s.scalar(select(func.count()).select_from(ItemProfile)) or 0
    counts = dict(rows)
    total = sum(counts.values())
    out = [
        Check(
            "catalog",
            "ok" if total else "warn",
            f"{total} items: {counts or 'empty, run an ingest job'}",
        )
    ]
    if total and not counts.get("indexed"):
        out.append(
            Check(
                "catalog index",
                "warn",
                "no indexed items: every recommendation will be empty (run profile and reindex jobs)",
            )
        )
    if counts.get("pending"):
        out.append(
            Check(
                "catalog pending",
                "warn",
                f"{counts['pending']} items waiting to be indexed (run `recommender reindex`)",
            )
        )
    if deps.settings.profile_enabled and counts.get("indexed") and profiles < counts["indexed"]:
        out.append(
            Check(
                "profiles",
                "warn",
                f"{profiles} profiles for {counts['indexed']} indexed items (profile step enabled)",
            )
        )
    return out


async def check_jobs(deps) -> list[Check]:
    now = datetime.now(UTC)
    async with deps.sm() as s:
        failed = (
            (
                await s.execute(
                    select(IngestJob)
                    .where(
                        IngestJob.status == "failed",
                        IngestJob.finished_at > now - timedelta(hours=24),
                    )
                    .order_by(IngestJob.id.desc())
                )
            )
            .scalars()
            .all()
        )
        pending = (
            (await s.execute(select(IngestJob).where(IngestJob.status == "pending")))
            .scalars()
            .all()
        )
        running = (
            (
                await s.execute(
                    select(IngestJob).where(IngestJob.status.in_(["running", "cancel_requested"]))
                )
            )
            .scalars()
            .all()
        )
    out = []
    if failed:
        first_line = (failed[0].error or "").splitlines()[0] if failed[0].error else ""
        out.append(
            Check(
                "jobs failed (24h)",
                "warn",
                f"{len(failed)} failed, latest #{failed[0].id} {failed[0].kind}:{failed[0].source}: {first_line}",
            )
        )
    stale = [j for j in pending if j.created_at < now - timedelta(minutes=2)]
    if stale and not running:
        out.append(
            Check(
                "worker",
                "warn",
                f"{len(stale)} jobs pending for over 2 minutes and none running: the worker may be down",
            )
        )
    long_running = [j for j in running if j.started_at and j.started_at < now - timedelta(hours=2)]
    if long_running:
        out.append(
            Check(
                "long jobs",
                "warn",
                f"jobs running for over 2 hours: {[j.id for j in long_running]}",
            )
        )
    if not out:
        out.append(
            Check(
                "jobs", "ok", f"{len(pending)} pending, {len(running)} running, none failed in 24h"
            )
        )
    return out


async def run_checks(deps, deep: bool = False) -> list[Check]:
    steps = [
        ("postgres", check_postgres(deps)),
        ("qdrant", check_qdrant(deps)),
        ("ollama", check_ollama(deps, deep)),
        ("catalog", check_catalog(deps)),
        ("jobs", check_jobs(deps)),
    ]
    results: list[Check] = []
    for name, coro in steps:
        try:
            results += await coro
        except Exception as exc:
            results.append(Check(name, "fail", f"{type(exc).__name__}: {exc}"))
    results += check_openrouter(deps.settings)
    results += check_lookup_sources(deps.settings)
    results += check_vocab(deps.settings)
    return results


def log_results(results: list[Check]) -> None:
    for c in results:
        level = {"ok": logging.INFO, "warn": logging.WARNING, "fail": logging.ERROR}[c.status]
        log.log(level, "check %s: %s (%s)", c.name, c.status.upper(), c.detail)
