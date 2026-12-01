import copy
import logging
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.config import Settings
from app.enums import Medium
from app.llm.ollama import LLMOutputError, OllamaClient
from app.llm.openrouter import OpenRouterClient, OpenRouterUnavailable
from app.logging_config import truncate
from app.pipeline.media_words import ground_targets

log = logging.getLogger("pipeline.extract")


class ExtractedItem(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str = Field(min_length=1, max_length=200)
    title_en: str | None = Field(None, max_length=200)
    medium_hint: Medium | None = None
    creator_hint: str | None = Field(None, max_length=120)
    year_hint: int | None = Field(None, ge=0, le=2100)

    @field_validator("title_en", "medium_hint", "creator_hint", "year_hint", mode="before")
    @classmethod
    def _blank_to_none(cls, v):
        return None if v in ("", "null", "none") else v


class Extraction(BaseModel):
    model_config = ConfigDict(extra="ignore")

    liked: list[ExtractedItem] = []
    disliked: list[ExtractedItem] = []
    target_media: list[Medium] = []
    genres: list[str] = Field(default_factory=list)
    tropes: list[str] = Field(default_factory=list)
    moods: list[str] = Field(default_factory=list)
    language: Literal["en", "ru"] = "en"


def inline_refs(schema: dict[str, Any]) -> dict[str, Any]:
    defs = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, dict):
            if "$ref" in node:
                return walk(copy.deepcopy(defs[node["$ref"].rsplit("/", 1)[-1]]))
            return {k: walk(v) for k, v in node.items() if k != "$defs"}
        if isinstance(node, list):
            return [walk(v) for v in node]
        return node

    return walk(schema)


EXTRACTION_SCHEMA = inline_refs(Extraction.model_json_schema())

SYSTEM = """Extract recommendation request details from the user's message as JSON.
- Use the recent conversation as context when the current message is a follow-up that depends on it (for example, "What about movies?" after asking for manga like Tokyo Ghoul). In that case carry forward the relevant seed works and explicit preferences from the user's earlier messages so the follow-up can be answered. Treat a work the user asked for recommendations similar to as a liked seed. Prefer the most recent relevant request; do not combine unrelated older requests.
- Do not treat works listed in an assistant recommendation summary as works the user liked or as seed works unless the user explicitly says they liked or chose them.
- liked: works the user says they consumed or enjoyed, plus relevant seed works carried forward from the user's earlier messages as described above. disliked: works they say they did not like.
- title: exactly as the user wrote it. title_en: the original or best-known English title of the work whenever the title is not already in English (for example a Russian translation or a transliteration of a title). Use null only if the title is already English or you do not know the English title; never guess.
- medium_hint: one of book, screen, anime, manga, music, game, only if the user states or clearly implies it, otherwise null. Films and TV series are screen. Artists and albums are music.
- creator_hint and year_hint: only if the user gave them, otherwise null.
- genres: genre preferences the user explicitly requests (for example science fiction, mystery, romance). Preserve the user's wording; do not infer from liked works. Carry forward relevant explicit preferences for dependent follow-ups.
- tropes: story tropes the user explicitly requests (for example found family, enemies to lovers, time loop). Preserve the user's wording; do not infer from liked works. Carry forward relevant explicit preferences for dependent follow-ups.
- moods: moods or tone the user explicitly requests (for example cozy, dark, hopeful, funny). Preserve the user's wording; do not infer from liked works. Carry forward relevant explicit preferences for dependent follow-ups.
- Extract only requested preferences, not incidental words or genres/tropes/moods inferred from titles. Use [] for any category with no explicit preference. Do not invent a work title when the user asks by genre/trope/mood alone.
- target_media: only the media the user explicitly asks to be recommended in, taken from the current message alone: books/novels -> book, movies/films/TV series -> screen, anime -> anime, manga -> manga, music/albums/bands -> music, games -> game. Do not infer it from the liked works or from earlier messages, never add media the user did not ask for, and use [] when the user names no medium.
- language: ru if the user writes in Russian, otherwise en.
Never add works the user did not mention.

Example message: "I read Flowers for Algernon and hated Twilight, recommend movies"
Example output: {"liked":[{"title":"Flowers for Algernon","title_en":null,"medium_hint":"book","creator_hint":null,"year_hint":null}],"disliked":[{"title":"Twilight","title_en":null,"medium_hint":null,"creator_hint":null,"year_hint":null}],"target_media":["screen"],"language":"en"}

Example message: "I enjoyed Hades, which books do you recommend?"
Example output: {"liked":[{"title":"Hades","title_en":null,"medium_hint":"game","creator_hint":null,"year_hint":null}],"disliked":[],"target_media":["book"],"language":"en"}

Example message: "Мне понравилась «Атака титанов», посоветуй игры"
Example output: {"liked":[{"title":"Атака титанов","title_en":"Attack on Titan","medium_hint":"anime","creator_hint":null,"year_hint":null}],"disliked":[],"target_media":["game"],"language":"ru"}

Example message: "Recommend cozy fantasy books with found family"
Example output: {"liked":[],"disliked":[],"genres":["fantasy"],"tropes":["found family"],"moods":["cozy"],"target_media":["book"],"language":"en"}"""


def build_user_prompt(message: str, history: list[dict[str, str]]) -> str:
    if not history:
        return message
    prior = "\n".join(f"{h['role']}: {h['content']}" for h in history)
    return (
        f"Previous messages:\n{prior}\n\n"
        f"Current message (take target_media from this message only): {message}"
    )


def finalize(ex: Extraction, settings: Settings, message: str | None = None) -> Extraction:
    cap = settings.max_items_per_list
    ex.liked = ex.liked[:cap]
    ex.disliked = ex.disliked[:cap]
    ex.target_media = list(dict.fromkeys(ex.target_media))
    for field in ("genres", "tropes", "moods"):
        values = getattr(ex, field)
        setattr(ex, field, list(dict.fromkeys(v.strip() for v in values if v.strip()))[:8])
    if message is not None:
        try:
            ex.target_media = ground_targets(
                message,
                [t for i in (*ex.liked, *ex.disliked) for t in (i.title, i.title_en) if t],
                ex.target_media,
                {i.medium_hint for i in ex.liked if i.medium_hint},
            )
        except Exception:
            log.exception("target media check failed, keeping the model's target_media")
    return ex


def _finish(raw: Any, settings: Settings, message: str, meta: dict[str, Any]) -> Extraction:
    parsed = Extraction.model_validate(raw)
    before = [m.value for m in parsed.target_media]
    ex = finalize(parsed, settings, message)
    after = [m.value for m in ex.target_media]
    if before != after:
        meta["target_guard"] = {"model": before, "final": after}
        log.info("target media corrected from the message text: %s -> %s", before, after)
    return ex


def _has_recommendation_context(ex: Extraction) -> bool:
    return bool(ex.liked or ex.disliked or ex.genres or ex.tropes or ex.moods)


async def _carry_forward_seed(
    local: OllamaClient,
    settings: Settings,
    message: str,
    history: list[dict[str, str]],
    ex: Extraction,
    meta: dict[str, Any],
) -> Extraction:
    if _has_recommendation_context(ex):
        return ex
    previous_user = next(
        (h["content"] for h in reversed(history) if h.get("role") == "user" and h.get("content", "").strip()),
        None,
    )
    if previous_user is None:
        return ex
    try:
        raw = await local.chat_json(SYSTEM, previous_user, EXTRACTION_SCHEMA)
        previous = _finish(raw, settings, previous_user, {})
    except Exception as exc:
        log.warning("could not recover follow-up seed from previous user request: %s", exc)
        return ex
    if not _has_recommendation_context(previous):
        return ex

    ex.liked = previous.liked
    ex.disliked = previous.disliked
    ex.genres = previous.genres
    ex.tropes = previous.tropes
    ex.moods = previous.moods
    ex = finalize(ex, settings, message)
    meta["context_carried_from"] = "previous_user_request"
    log.info("carried recommendation context from the previous user request")
    return ex


async def extract(
    local: OllamaClient,
    remote: OpenRouterClient,
    settings: Settings,
    message: str,
    history: list[dict[str, str]],
) -> tuple[Extraction, dict[str, Any]]:
    user = build_user_prompt(message, history)
    meta: dict[str, Any] = {"escalated": False}
    try:
        raw = await local.chat_json(SYSTEM, user, EXTRACTION_SCHEMA)
        ex = _finish(raw, settings, message, meta)
        ex = await _carry_forward_seed(local, settings, message, history, ex, meta)
        return ex, meta
    except Exception as exc:
        meta["local_error"] = f"{type(exc).__name__}: {truncate(str(exc), 300)}"
        extra = ""
        if isinstance(exc, LLMOutputError):
            extra = f" raw_output={truncate(exc.raw, settings.log_payload_chars)}"
        elif isinstance(exc, ValidationError):
            extra = f" validation_errors={truncate(exc.errors(include_url=False), 500)} raw={truncate(raw, settings.log_payload_chars)}"
        log.warning(
            "local extraction failed (%s), escalating to OpenRouter.%s", meta["local_error"], extra
        )
    meta["escalated"] = True
    try:
        raw, info = await remote.chat_json(SYSTEM, user)
    except OpenRouterUnavailable as exc:
        meta["remote_error"] = {"reason": exc.reason, "detail": exc.detail}
        log.error("OpenRouter extraction fallback failed: %s", exc)
        raise
    meta["remote"] = info
    try:
        ex = _finish(raw, settings, message, meta)
        ex = await _carry_forward_seed(local, settings, message, history, ex, meta)
        return ex, meta
    except ValidationError as exc:
        log.error(
            "OpenRouter extraction output failed validation: %s raw=%s",
            truncate(exc.errors(include_url=False), 500),
            truncate(raw, settings.log_payload_chars),
        )
        raise
