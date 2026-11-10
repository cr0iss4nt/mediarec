import asyncio
import time

import pytest

from app.config import Settings
from app.ratelimit import SlidingWindowLimiter, TokenBucket
from app.text import normalize_title


def test_normalize_title():
    assert normalize_title("  Цветы для Элджернона!  ") == "цветы для элджернона"
    assert normalize_title("Ёлки") == "елки"
    assert normalize_title("Eternal Sunshine of the Spotless Mind") == (
        "eternal sunshine of the spotless mind"
    )


def test_settings_csv_and_think(monkeypatch):
    monkeypatch.setenv("OPENROUTER_MODELS", "a:free, b:free")
    monkeypatch.setenv("CORS_ORIGINS", "")
    monkeypatch.setenv("OLLAMA_THINK", "")
    s = Settings(_env_file=None)
    assert s.openrouter_models == ["a:free", "b:free"]
    assert s.cors_origins == []
    assert s.ollama_think is None


def test_settings_rejects_bad_strategy(monkeypatch):
    monkeypatch.setenv("RETRIEVAL_STRATEGY", "nope")
    with pytest.raises(ValueError):
        Settings(_env_file=None)


async def test_token_bucket_throttles():
    b = TokenBucket(rate_per_s=20, burst=1)
    start = time.monotonic()
    await asyncio.gather(*(b.acquire() for _ in range(4)))
    assert time.monotonic() - start >= 0.1


def test_sliding_window():
    lim = SlidingWindowLimiter(2, window_s=60)
    assert lim.allow("a") and lim.allow("a")
    assert not lim.allow("a")
    assert lim.allow("b")
