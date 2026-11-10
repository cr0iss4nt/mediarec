import json
import logging
import re
import time
from typing import Any

import httpx

from app.config import Settings, get_settings
from app.logging_config import truncate

log = logging.getLogger("llm.openrouter")


class OpenRouterUnavailable(Exception):
    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def parse_json_content(text: Any) -> dict[str, Any]:
    if text is None:
        raise ValueError("assistant message has null content; expected a JSON text response")
    if not isinstance(text, str):
        if isinstance(text, list):
            part_types = {
                str(part.get("type", "unknown"))
                if isinstance(part, dict)
                else type(part).__name__
                for part in text
            }
            parts = sorted(part_types)
            description = f"list of content parts ({', '.join(parts) or 'empty'})"
        elif isinstance(text, dict):
            description = f"object with fields {sorted(text)}"
        else:
            description = type(text).__name__
        raise ValueError(f"assistant message content is {description}; expected JSON text")
    text = _FENCE.sub("", text.strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        raise ValueError("no JSON object in model output")
    value = json.loads(text[start : end + 1])
    if not isinstance(value, dict):
        raise ValueError("model output is not a JSON object")
    return value


class OpenRouterClient:
    def __init__(self, settings: Settings | None = None, client: httpx.AsyncClient | None = None):
        self.s = settings or get_settings()
        self._client = client or httpx.AsyncClient(base_url=self.s.openrouter_base_url, timeout=90)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def chat_json(self, system: str, user: str) -> tuple[dict[str, Any], dict[str, Any]]:
        if not self.s.openrouter_api_key:
            log.warning("OPENROUTER_API_KEY is not set, skipping the OpenRouter call")
            raise OpenRouterUnavailable("no_api_key")
        reason, detail = "unavailable", ""
        limit = self.s.log_payload_chars
        for model in self.s.openrouter_models:
            started = time.perf_counter()
            try:
                r = await self._client.post(
                    "/chat/completions",
                    headers={"Authorization": f"Bearer {self.s.openrouter_api_key}"},
                    json={
                        "model": model,
                        "temperature": 0,
                        "max_tokens": self.s.openrouter_max_output_tokens,
                        "messages": [
                            {"role": "system", "content": system},
                            {"role": "user", "content": user},
                        ],
                    },
                )
                ms = int((time.perf_counter() - started) * 1000)
                r.raise_for_status()
                body = r.json()
                if not isinstance(body, dict):
                    raise ValueError("OpenRouter response is not a JSON object")
                choices = body.get("choices")
                if not isinstance(choices, list) or not choices:
                    upstream_error = body.get("error")
                    if isinstance(upstream_error, dict):
                        upstream_error = upstream_error.get("message") or upstream_error
                    error_detail = (
                        f"; error={truncate(upstream_error, 200)}" if upstream_error else ""
                    )
                    raise ValueError(
                        f"OpenRouter response has no choices (keys={sorted(body)}{error_detail})"
                    )
                message = choices[0].get("message")
                if not isinstance(message, dict):
                    raise ValueError("first choice has no assistant message object")
                content = message.get("content")
                if content is None:
                    details = []
                    tool_calls = message.get("tool_calls")
                    if isinstance(tool_calls, list) and tool_calls:
                        names = [
                            call.get("function", {}).get("name")
                            for call in tool_calls
                            if isinstance(call, dict)
                            and isinstance(call.get("function"), dict)
                        ]
                        details.append(f"tool_calls={names or len(tool_calls)}")
                    if message.get("refusal"):
                        details.append("refusal is present")
                    suffix = f" ({'; '.join(details)})" if details else ""
                    raise ValueError(f"assistant message has null content{suffix}")
                log.debug("openrouter model=%s response=%s", model, truncate(content, limit))
                data = parse_json_content(content)
                usage = body.get("usage", {})
                log.info(
                    "openrouter ok model=%s served_by=%s ms=%d tokens=%s",
                    model,
                    body.get("model", model),
                    ms,
                    usage.get("total_tokens"),
                )
                return data, {"model": body.get("model", model), "usage": usage}
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code
                reason = "rate_limited" if code == 429 else "unavailable"
                detail = f"HTTP {code} from {model}: {truncate(exc.response.text, 300)}"
                log.warning(
                    "openrouter model=%s failed: %s (retry-after=%s)",
                    model,
                    detail,
                    exc.response.headers.get("retry-after"),
                )
            except httpx.TransportError as exc:
                reason, detail = "unavailable", f"{type(exc).__name__} from {model}: {exc}"
                log.warning("openrouter model=%s transport error: %s", model, detail)
            except (ValueError, KeyError, IndexError, TypeError) as exc:
                reason, detail = "invalid_output", f"{type(exc).__name__} from {model}: {exc}"
                log.warning("openrouter model=%s gave unusable output: %s", model, detail)
        log.error(
            "openrouter: all %d models failed, last reason=%s (%s)",
            len(self.s.openrouter_models),
            reason,
            detail,
        )
        raise OpenRouterUnavailable(reason, detail)
