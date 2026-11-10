import atexit
import json
import logging
import queue
import sys
import threading
from contextvars import ContextVar
from datetime import UTC, datetime

from app.config import Settings

trace_id_var: ContextVar[str] = ContextVar("trace_id", default="-")
job_id_var: ContextVar[str] = ContextVar("job_id", default="-")
request_id_var: ContextVar[str] = ContextVar("request_id", default="-")

TEXT_FORMAT = (
    "%(asctime)s %(levelname)-7s %(name)s [trace=%(trace_id)s job=%(job_id)s "
    "req=%(request_id)s] %(message)s"
)
LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
_SKIP_DB = ("sqlalchemy", "asyncpg", "app.logging_config")


class ContextFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.trace_id = trace_id_var.get()
        record.job_id = job_id_var.get()
        record.request_id = request_id_var.get()
        return True


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        out = {
            "ts": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": record.getMessage(),
        }
        for key in ("trace_id", "job_id", "request_id"):
            value = getattr(record, key, "-")
            if value != "-":
                out[key] = value
        if record.exc_info:
            out["exc"] = self.formatException(record.exc_info)
        return json.dumps(out, ensure_ascii=False)


def truncate(value: object, limit: int) -> str:
    text = value if isinstance(value, str) else repr(value)
    return text if len(text) <= limit else f"{text[:limit]}...[{len(text) - limit} more chars]"


class DbLogHandler(logging.Handler):
    """Writes records to app_logs from a background thread so logging never blocks the event loop."""

    def __init__(self, database_url: str, process: str, level: int):
        super().__init__(level)
        self.database_url = database_url
        self.process = process
        self.queue: queue.Queue = queue.Queue(maxsize=2000)
        self.dropped = 0
        self._guard = threading.local()
        self._thread = threading.Thread(target=self._run, name="db-log-writer", daemon=True)
        self._thread.start()

    def emit(self, record: logging.LogRecord) -> None:
        if record.name.startswith(_SKIP_DB) or getattr(self._guard, "busy", False):
            return
        try:
            exc = None
            if record.exc_info:
                exc = truncate(logging.Formatter().formatException(record.exc_info), 6000)
            row = {
                "ts": datetime.fromtimestamp(record.created, UTC),
                "level": record.levelname,
                "logger": record.name[:100],
                "message": truncate(record.getMessage(), 4000),
                "trace_id": _none_if_dash(getattr(record, "trace_id", "-")),
                "job_id": _int_or_none(getattr(record, "job_id", "-")),
                "request_id": _none_if_dash(getattr(record, "request_id", "-")),
                "process": self.process,
                "exc_text": exc,
            }
            self.queue.put_nowait(row)
        except queue.Full:
            self.dropped += 1
        except Exception:
            self.handleError(record)

    def flush_pending(self, timeout: float = 5.0) -> bool:
        done = threading.Event()
        threading.Thread(target=lambda: (self.queue.join(), done.set()), daemon=True).start()
        return done.wait(timeout)

    def _run(self) -> None:
        import asyncio

        from sqlalchemy import insert
        from sqlalchemy.ext.asyncio import create_async_engine

        from app.models import AppLog

        loop = asyncio.new_event_loop()
        engine = create_async_engine(self.database_url, pool_size=1, max_overflow=0)

        async def write(rows: list[dict]) -> None:
            async with engine.begin() as conn:
                await conn.execute(insert(AppLog), rows)

        try:
            while True:
                batch = [self.queue.get()]
                while len(batch) < 100:
                    try:
                        batch.append(self.queue.get_nowait())
                    except queue.Empty:
                        break
                rows = [r for r in batch if r is not None]
                self._guard.busy = True
                try:
                    if rows:
                        loop.run_until_complete(write(rows))
                except Exception as exc:
                    print(f"[db-log-writer] dropping {len(rows)} records: {exc}", file=sys.stderr)
                finally:
                    self._guard.busy = False
                    for _ in batch:
                        self.queue.task_done()
                if None in batch:
                    break
        finally:
            try:
                loop.run_until_complete(engine.dispose())
            finally:
                loop.close()

    def close(self) -> None:
        try:
            self.queue.put_nowait(None)
            self._thread.join(timeout=5)
        except Exception:
            pass
        super().close()


def _none_if_dash(v: str) -> str | None:
    return None if v in ("-", "", None) else v


def _int_or_none(v: str) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


_db_handler: DbLogHandler | None = None


def setup_logging(settings: Settings, process: str = "api") -> None:
    global _db_handler
    level = LEVELS.get(settings.log_level.upper(), logging.INFO)
    stream = logging.StreamHandler(sys.stderr)
    stream.addFilter(ContextFilter())
    stream.setFormatter(
        JsonFormatter() if settings.log_format.lower() == "json" else logging.Formatter(TEXT_FORMAT)
    )
    root = logging.getLogger()
    for h in list(root.handlers):
        root.removeHandler(h)
        if isinstance(h, DbLogHandler):
            h.close()
    root.addHandler(stream)
    root.setLevel(level)

    quiet = logging.WARNING if level > logging.DEBUG else logging.INFO
    for noisy in ("httpx", "httpcore", "sqlalchemy.engine", "asyncio", "multipart", "alembic"):
        logging.getLogger(noisy).setLevel(quiet)

    _db_handler = None
    db_level = settings.log_db_level.upper()
    if db_level in LEVELS:
        handler = DbLogHandler(settings.database_url, process, LEVELS[db_level])
        handler.addFilter(ContextFilter())
        root.addHandler(handler)
        _db_handler = handler
        atexit.register(handler.flush_pending, 2.0)


def get_db_handler() -> DbLogHandler | None:
    return _db_handler
