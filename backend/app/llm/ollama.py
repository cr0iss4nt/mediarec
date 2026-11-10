import json
import logging
import time
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.logging_config import truncate

log = logging.getLogger("llm.ollama")


class LLMOutputError(ValueError):
    def __init__(self, message: str, raw: str):
        super().__init__(message)
        self.raw = raw


class OllamaClient:
    def __init__(self, settings: Settings | None = None, client: httpx.AsyncClient | None = None):
        self.s = settings or get_settings()
        self._client = client or httpx.AsyncClient(
            base_url=self.s.ollama_base_url, timeout=self.s.ollama_timeout_s
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _post(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        started = time.perf_counter()
        try:
            r = await self._client.post(path, json=body)
            r.raise_for_status()
        except httpx.HTTPStatusError as exc:
            log.error(
                "ollama %s returned HTTP %s for model=%s: %s",
                path,
                exc.response.status_code,
                body.get("model"),
                truncate(exc.response.text, 500),
            )
            raise
        except httpx.TransportError as exc:
            log.error(
                "ollama unreachable at %s (%s after %.1fs): %s",
                self.s.ollama_base_url,
                type(exc).__name__,
                time.perf_counter() - started,
                exc,
            )
            raise
        data = r.json()
        data["_ms"] = int((time.perf_counter() - started) * 1000)
        return data

    async def list_models(self) -> list[str]:
        r = await self._client.get("/api/tags")
        r.raise_for_status()
        return [m["name"] for m in r.json().get("models", [])]

    async def embed(self, texts: list[str]) -> list[list[float]]:
        data = await self._post(
            "/api/embed",
            {
                "model": self.s.ollama_embed_model,
                "input": texts,
                "options": {"num_ctx": self.s.ollama_num_ctx},
            },
        )
        vectors = data["embeddings"]
        log.info(
            "ollama embed model=%s inputs=%d ms=%d prompt_tokens=%s",
            self.s.ollama_embed_model,
            len(texts),
            data["_ms"],
            data.get("prompt_eval_count"),
        )
        if vectors and len(vectors[0]) != self.s.embed_dim:
            log.error(
                "embedding dimension %d does not match EMBED_DIM=%d",
                len(vectors[0]),
                self.s.embed_dim,
            )
            raise ValueError(
                f"embedding dimension {len(vectors[0])} does not match EMBED_DIM={self.s.embed_dim}"
            )
        return vectors

    async def chat_json(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        body: dict[str, Any] = {
            "model": self.s.ollama_llm_model,
            "stream": False,
            "format": schema,
            "options": {
                "temperature": 0,
                "num_ctx": self.s.ollama_num_ctx,
                "num_predict": self.s.ollama_max_output_tokens,
            },
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if self.s.ollama_think is not None:
            body["think"] = self.s.ollama_think
        data = await self._post("/api/chat", body)
        message = data.get("message", {})
        content = message.get("content") or ""
        done = data.get("done_reason")
        log.info(
            "ollama chat model=%s ms=%d prompt_tokens=%s output_tokens=%s done=%s",
            self.s.ollama_llm_model,
            data["_ms"],
            data.get("prompt_eval_count"),
            data.get("eval_count"),
            done,
        )
        limit = self.s.log_payload_chars
        log.debug(
            "ollama prompt=%s response=%s",
            truncate(user, limit),
            truncate(content, limit),
        )
        if done == "length":
            log.warning(
                "ollama output was cut off at OLLAMA_MAX_OUTPUT_TOKENS=%d, raw=%s",
                self.s.ollama_max_output_tokens,
                truncate(content, limit),
            )
        if not content.strip():
            thinking = bool(message.get("thinking"))
            log.warning(
                "ollama returned empty content (thinking field present: %s, done=%s); "
                "a thinking model may have used the token budget, try OLLAMA_THINK=false",
                thinking,
                done,
            )
            raise LLMOutputError("ollama returned empty content", content)
        try:
            return json.loads(content)
        except json.JSONDecodeError as exc:
            raise LLMOutputError(f"invalid JSON from ollama: {exc.msg}", content) from exc
