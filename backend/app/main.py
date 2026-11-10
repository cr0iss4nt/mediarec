import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import admin, public, recommend
from app.config import get_settings
from app.db import dispose_engine, get_sessionmaker
from app.diagnostics import log_results, run_checks
from app.llm.ollama import OllamaClient
from app.llm.openrouter import OpenRouterClient
from app.logging_config import get_db_handler, request_id_var, setup_logging
from app.pipeline.lookup import LiveLookup
from app.pipeline.orchestrator import Deps
from app.qdrant_store import get_qdrant

log = logging.getLogger("api")
access = logging.getLogger("api.access")


class AccessLogMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        rid = uuid.uuid4().hex[:12]
        scope["request_id"] = rid
        token = request_id_var.set(rid)
        started = time.perf_counter()
        status = [0]

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status[0] = message["status"]
                message = {
                    **message,
                    "headers": [*message.get("headers", []), (b"x-request-id", rid.encode())],
                }
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            status[0] = 500
            raise
        finally:
            code = status[0]
            path = scope["path"]
            level = logging.WARNING if code >= 500 or code == 429 else logging.INFO
            if path == "/api/health" and code == 200:
                level = logging.DEBUG
            client = scope.get("client")
            access.log(
                level,
                "%s %s -> %s %dms client=%s",
                scope["method"],
                path,
                code or "no-response",
                (time.perf_counter() - started) * 1000,
                client[0] if client else "-",
            )
            request_id_var.reset(token)


def _summarize(settings) -> str:
    return (
        f"llm={settings.ollama_llm_model} embed={settings.ollama_embed_model} "
        f"ollama={settings.ollama_base_url} qdrant={settings.qdrant_url}/{settings.qdrant_collection} "
        f"openrouter_key={'set' if settings.openrouter_api_key else 'MISSING'} "
        f"openrouter_models={settings.openrouter_models} strategy={settings.retrieval_strategy} "
        f"min_popularity_pct={settings.min_popularity_pct} profile_enabled={settings.profile_enabled} "
        f"log_level={settings.log_level} log_db_level={settings.log_db_level}"
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    setup_logging(settings, "api")
    log.info("api starting: %s", _summarize(settings))
    local = OllamaClient(settings)
    lookup = LiveLookup(settings, local)
    deps = Deps(
        sm=get_sessionmaker(),
        qdrant=get_qdrant(settings),
        local=local,
        remote=OpenRouterClient(settings),
        settings=settings,
        lookup=lookup,
    )
    app.state.deps = deps

    async def startup_checks():
        try:
            log_results(await asyncio.wait_for(run_checks(deps), timeout=30))
        except Exception:
            log.exception("startup diagnostics failed")

    checks_task = asyncio.create_task(startup_checks())
    yield
    checks_task.cancel()
    log.info("api stopping")
    await lookup.aclose()
    await deps.local.aclose()
    await deps.remote.aclose()
    await deps.qdrant.close()
    handler = get_db_handler()
    if handler:
        handler.flush_pending(3)
    await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Cross-medium recommender", lifespan=lifespan)

    @app.exception_handler(Exception)
    async def unhandled(request: Request, exc: Exception):
        rid = request.scope.get("request_id", "-")
        request_id_var.set(rid)
        log.error("unhandled exception on %s %s", request.method, request.url.path, exc_info=exc)
        return JSONResponse(
            {"detail": "internal error", "request_id": rid},
            status_code=500,
            headers={"x-request-id": rid},
        )

    if settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_methods=["GET", "POST"],
            allow_headers=["*"],
        )
    app.add_middleware(AccessLogMiddleware)
    app.include_router(public.router)
    app.include_router(recommend.router)
    app.include_router(admin.router)
    return app


app = create_app()
