import logging
from typing import Any

from sqlalchemy import select

from app.config import Settings
from app.db import get_sessionmaker
from app.enums import ItemStatus, JobKind
from app.jobs.runner import JobContext, handler
from app.llm.ollama import OllamaClient
from app.models import Item, ItemProfile
from app.vocab import Vocab, load_vocab

log = logging.getLogger("profiles")

SYSTEM = (
    "You label a work using only the synopsis provided. Choose themes and moods strictly from "
    "the allowed lists. Do not use outside knowledge about the work."
)


def make_ollama(s: Settings) -> OllamaClient:
    return OllamaClient(s)


def profile_schema(vocab: Vocab, max_themes: int, max_moods: int) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "themes": {
                "type": "array",
                "items": {"type": "string", "enum": vocab.themes},
                "maxItems": max_themes,
            },
            "moods": {
                "type": "array",
                "items": {"type": "string", "enum": vocab.moods},
                "maxItems": max_moods,
            },
        },
        "required": ["themes", "moods"],
    }


def clean_profile(raw: dict[str, Any], vocab: Vocab, max_themes: int, max_moods: int):
    def pick(values: Any, allowed: list[str], cap: int) -> list[str]:
        out: list[str] = []
        for v in values if isinstance(values, list) else []:
            if v in allowed and v not in out:
                out.append(v)
        return out[:cap]

    return pick(raw.get("themes"), vocab.themes, max_themes), pick(
        raw.get("moods"), vocab.moods, max_moods
    )


async def profile_one(
    llm: OllamaClient, s: Settings, vocab: Vocab, schema: dict[str, Any], title: str, synopsis: str
) -> tuple[list[str], list[str]]:
    user = f"Title: {title}\nSynopsis: {synopsis[: s.profile_synopsis_chars]}"
    raw = await llm.chat_json(SYSTEM, user, schema)
    return clean_profile(raw, vocab, s.profile_max_themes, s.profile_max_moods)


@handler(JobKind.PROFILE)
async def run_profiles(ctx: JobContext) -> None:
    s = ctx.settings
    vocab = load_vocab(s)
    schema = profile_schema(vocab, s.profile_max_themes, s.profile_max_moods)
    limit = int(ctx.params.get("limit", 0))
    sm = get_sessionmaker()
    llm = make_ollama(s)
    last_id = int(ctx.cursor.get("last_id", 0))
    done = int(ctx.stats.get("profiled", 0))
    failed = int(ctx.stats.get("failed", 0))
    consecutive = 0
    try:
        while not limit or done < limit:
            if await ctx.cancelled():
                return
            async with sm() as session:
                rows = (
                    await session.execute(
                        select(Item.id, Item.title, Item.synopsis)
                        .outerjoin(ItemProfile, ItemProfile.item_id == Item.id)
                        .where(
                            Item.id > last_id,
                            Item.status != ItemStatus.INSUFFICIENT_TEXT.value,
                            Item.synopsis.is_not(None),
                            (ItemProfile.item_id.is_(None))
                            | (ItemProfile.vocab_version != vocab.version),
                        )
                        .order_by(Item.id)
                        .limit(10)
                    )
                ).all()
            if not rows:
                break
            for item_id, title, synopsis in rows:
                last_id = item_id
                try:
                    themes, moods = await profile_one(llm, s, vocab, schema, title, synopsis)
                    async with sm() as session:
                        await session.merge(
                            ItemProfile(
                                item_id=item_id,
                                themes=themes,
                                moods=moods,
                                model=s.ollama_llm_model,
                                vocab_version=vocab.version,
                            )
                        )
                        await session.commit()
                    done += 1
                    consecutive = 0
                except Exception as exc:
                    failed += 1
                    consecutive += 1
                    log.warning(
                        "profile failed for item %s (%s): %s%s",
                        item_id,
                        type(exc).__name__,
                        exc,
                        f" raw={getattr(exc, 'raw', '')!r}"[:600]
                        if getattr(exc, "raw", None)
                        else "",
                    )
                    if consecutive >= 5:
                        raise RuntimeError(f"5 consecutive profile failures, last: {exc}") from exc
            log.info("profiled=%d failed=%d last_id=%d", done, failed, last_id)
            await ctx.checkpoint({"last_id": last_id}, profiled=done, failed=failed)
    finally:
        await llm.aclose()
