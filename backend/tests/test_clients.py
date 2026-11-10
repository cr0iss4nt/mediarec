import json

import httpx
import pytest
from qdrant_client import AsyncQdrantClient

from app.config import get_settings
from app.llm.ollama import OllamaClient
from app.qdrant_store import ensure_collection


def _client(handler):
    s = get_settings()
    return OllamaClient(
        s, httpx.AsyncClient(base_url="http://o", transport=httpx.MockTransport(handler))
    )


async def test_embed_checks_dimension():
    dim = get_settings().embed_dim

    def ok(req):
        body = json.loads(req.content)
        return httpx.Response(200, json={"embeddings": [[0.0] * dim for _ in body["input"]]})

    assert len(await _client(ok).embed(["a", "b"])) == 2

    def bad(req):
        return httpx.Response(200, json={"embeddings": [[0.0] * 3]})

    with pytest.raises(ValueError):
        await _client(bad).embed(["a"])


async def test_chat_json_body_and_think():
    seen = {}

    def h(req):
        seen.update(json.loads(req.content))
        return httpx.Response(200, json={"message": {"content": '{"liked": []}'}})

    out = await _client(h).chat_json("sys", "usr", {"type": "object"})
    assert out == {"liked": []}
    assert seen["options"]["temperature"] == 0 and seen["options"]["num_ctx"] > 0
    assert seen["format"] == {"type": "object"} and "think" not in seen


async def test_ensure_collection_idempotent():
    client = AsyncQdrantClient(":memory:")
    assert await ensure_collection(client) is True
    assert await ensure_collection(client) is False
