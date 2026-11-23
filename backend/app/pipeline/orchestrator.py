import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
from qdrant_client import AsyncQdrantClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from app.config import Settings
from app.enums import ItemStatus, Medium
from app.llm.ollama import OllamaClient
from app.llm.openrouter import OpenRouterClient, OpenRouterUnavailable
from app.logging_config import trace_id_var, truncate
from app.models import Item, QueryLog
from app.pipeline.extract import extract
from app.pipeline.mmr import mmr_select
from app.pipeline.rerank import build_prompt, fallback_reason, validate_results
from app.pipeline.resolve import Mention, resolve
from app.pipeline.retrieve import related_ids, retrieve_medium

Event = tuple[str, dict[str, Any]]

logger = logging.getLogger("pipeline")

SOURCE_URLS = {
    "openlibrary": "https://openlibrary.org/works/{id}",
    "wikidata": "https://www.wikidata.org/wiki/{id}",
}


@dataclass
class Deps:
    sm: async_sessionmaker[AsyncSession]
    qdrant: AsyncQdrantClient
    local: OllamaClient
    remote: OpenRouterClient
    settings: Settings
    lookup: Any = None


def status(stage: str, code: str, **params: Any) -> Event:
    data: dict[str, Any] = {"stage": stage, "code": code}
    if params:
        data["params"] = params
    return "status", data


def source_link(item: Item) -> str | None:
    for src in item.sources:
        if src.source in SOURCE_URLS:
            return SOURCE_URLS[src.source].format(id=src.source_id)
    return None


def attribution(item: Item) -> str | None:
    return next((s.attribution for s in item.sources if s.attribution), None)


def result_item(item: Item, reason: str) -> dict[str, Any]:
    return {
        "id": item.id,
        "medium": item.medium,
        "item_type": item.item_type,
        "title": item.title,
        "year": item.year,
        "creators": item.creators,
        "cover_url": item.cover_url,
        "source_url": source_link(item),
        "attribution": attribution(item),
        "reason": reason,
    }


async def load_items(session: AsyncSession, ids: list[int]) -> dict[int, Item]:
    if not ids:
        return {}
    rows = await session.execute(
        select(Item)
        .where(Item.id.in_(ids))
        .options(selectinload(Item.profile), selectinload(Item.sources))
    )
    return {i.id: i for i in rows.scalars()}


async def run_recommend(
    deps: Deps,
    message: str,
    history: list[dict[str, str]],
    trace_id: str,
    is_disconnected: Callable[[], Awaitable[bool]] | None = None,
    clarification_round: int = 0,
) -> AsyncIterator[Event]:
    s = deps.settings
    log: dict[str, Any] = {
        "input": {"message": message, "history": history},
        "timings": {},
        "token_usage": {},
    }
    terminal = "error"
    t0 = time.perf_counter()
    token = trace_id_var.set(trace_id)
    current = ["start"]

    def step(stage: str, code: str, **params: Any) -> Event:
        current[0] = code
        return status(stage, code, **params)

    logger.info(
        "recommend start message=%r history_messages=%d", truncate(message, 200), len(history)
    )

    def lap(stage: str, start: float) -> None:
        log["timings"][stage] = round(time.perf_counter() - start, 3)

    try:
        yield step("parsing", "parsing.extracting")
        t = time.perf_counter()
        try:
            extraction, meta = await extract(deps.local, deps.remote, s, message, history)
        except Exception as exc:
            detail = f"{type(exc).__name__}: {truncate(str(exc), 300)}"
            logger.error(
                "extraction failed (local model and OpenRouter): %s", detail, exc_info=True
            )
            log["output"] = {"error": "extraction_failed", "detail": detail}
            yield "error", {"code": "extraction_failed", "trace_id": trace_id}
            return
        lap("parsing", t)
        logger.info(
            "extraction ok ms=%d liked=%s disliked=%s targets=%s lang=%s escalated=%s",
            log["timings"]["parsing"] * 1000,
            [i.title for i in extraction.liked],
            [i.title for i in extraction.disliked],
            [m.value for m in extraction.target_media],
            extraction.language,
            meta["escalated"],
        )
        log["parsed"] = extraction.model_dump(mode="json")
        log["token_usage"]["extraction"] = meta
        if meta["escalated"]:
            yield step("parsing", "parsing.escalated")
        has_preferences = any((extraction.genres, extraction.tropes, extraction.moods))
        if not extraction.liked and not has_preferences:
            logger.warning(
                "extraction found no liked items in message=%r (parsed=%s)",
                truncate(message, 200),
                truncate(log["parsed"], 400),
            )
            log["output"] = {"error": "no_items"}
            yield "error", {"code": "no_items", "trace_id": trace_id}
            return

        if extraction.liked or extraction.disliked:
            yield step("resolving", "resolving.titles", count=len(extraction.liked))
        else:
            yield step("resolving", "resolving.preferences")
        t = time.perf_counter()
        unresolved: list[dict[str, Any]] = []
        liked_ids: list[int] = []
        disliked_ids: list[int] = []
        ambiguous: list[dict[str, Any]] = []
        missing: list[Any] = []
        resolved_log: dict[str, Any] = {"liked": [], "disliked": []}
        async with deps.sm() as session:
            for kind, mentions in (("liked", extraction.liked), ("disliked", extraction.disliked)):
                for m in mentions:
                    res = await resolve(session, Mention(**m.model_dump(mode="json")), s)
                    resolved_log[kind].append({"title": m.title, "status": res.status})
                    logger.info(
                        "resolve %s %r -> %s item=%s candidates=%s",
                        kind,
                        m.title,
                        res.status,
                        res.item_id,
                        [
                            (c.item_id, c.title, c.medium, round(c.sim, 2), round(c.score, 2))
                            for c in res.candidates[:4]
                        ],
                    )
                    if res.status == "resolved":
                        (liked_ids if kind == "liked" else disliked_ids).append(res.item_id)
                    elif res.status == "ambiguous" and kind == "liked":
                        if clarification_round >= s.max_clarification_rounds:
                            closest = res.candidates[0]
                            liked_ids.append(closest.item_id)
                            resolved_log[kind][-1].update(
                                status="closest_match", selected_id=closest.item_id
                            )
                            logger.info(
                                "clarification limit reached; using closest match for %r: %r "
                                "(score=%.3f)",
                                m.title,
                                closest.title,
                                closest.score,
                            )
                        else:
                            ambiguous.append(
                                {
                                    "title": m.title,
                                    "candidates": [
                                        {
                                            "id": c.item_id,
                                            "title": c.title,
                                            "medium": c.medium,
                                            "item_type": c.item_type,
                                            "year": c.year,
                                            "creators": c.creators[:3],
                                        }
                                        for c in res.candidates
                                    ],
                                }
                            )
                    elif res.status == "not_found" and kind == "liked" and deps.lookup:
                        missing.append(m)
                    else:
                        unresolved.append(
                            {
                                "title": m.title,
                                "kind": kind,
                                "reason": "ambiguous"
                                if res.status == "ambiguous"
                                else "not_in_catalog",
                            }
                        )
            lap("resolving", t)
            log["resolved"] = resolved_log
            if ambiguous and clarification_round < s.max_clarification_rounds:
                logger.info("asking for clarification on %s", [a["title"] for a in ambiguous])
                terminal = "clarification"
                log["output"] = {"clarification": ambiguous}
                yield "clarification", {"mentions": ambiguous, "trace_id": trace_id}
                return
            liked_ids = list(dict.fromkeys(liked_ids))
            disliked_ids = [i for i in dict.fromkeys(disliked_ids) if i not in liked_ids]
            items = await load_items(session, liked_ids + disliked_ids)
            for iid in list(liked_ids):
                if items[iid].status != ItemStatus.INDEXED.value:
                    liked_ids.remove(iid)
                    logger.warning(
                        "liked item %d %r has status=%s, so it has no vector in Qdrant "
                        "(run profile/reindex jobs)",
                        iid,
                        items[iid].title,
                        items[iid].status,
                    )
                    unresolved.append(
                        {"title": items[iid].title, "kind": "liked", "reason": "not_indexed"}
                    )
            disliked_ids = [i for i in disliked_ids if items[i].status == ItemStatus.INDEXED.value]

        found_list: list[Any] = []
        looked_up_tried = False
        for idx, m in enumerate(missing):
            if idx >= s.max_lookups_per_request:
                unresolved.append({"title": m.title, "kind": "liked", "reason": "lookup_limit"})
                continue
            if is_disconnected and await is_disconnected():
                return
            looked_up_tried = True
            t = time.perf_counter()
            tried: list[str] = []
            found = None
            async for kind, payload in deps.lookup.find(Mention(**m.model_dump(mode="json"))):
                if kind == "searching":
                    tried.append(payload)
                    yield step("lookup", "lookup.searching", source=payload, title=m.title)
                else:
                    found = payload
            lap(f"lookup:{idx}", t)
            logger.info(
                "lookup %r sources=%s -> %s ms=%d",
                m.title,
                tried,
                f"found {found.title!r} ({found.source})" if found else "not found",
                log["timings"][f"lookup:{idx}"] * 1000,
            )
            if found:
                found_list.append(found)
                yield step("lookup", "lookup.found", title=found.title, source=found.source)
            else:
                if tried:
                    yield step("lookup", "lookup.not_found", title=m.title, sources=tried)
                unresolved.append({"title": m.title, "kind": "liked", "reason": "not_in_catalog"})
        if looked_up_tried:
            log["lookups"] = [
                {"title": f.title, "source": f.source, "medium": f.medium} for f in found_list
            ]

        if not liked_ids and not found_list and not has_preferences:
            logger.warning(
                "nothing to recommend from: no liked item is usable (unresolved=%s)", unresolved
            )
            terminal = "result"
            out = {"items": [], "unresolved": unresolved, "looked_up": [], "trace_id": trace_id}
            log["output"] = out
            yield "result", out
            return

        targets = [m.value for m in extraction.target_media] or [
            m.value for m in Medium
        ]
        positives: list[int | list[float]] = [*liked_ids, *[f.vector for f in found_list]]
        preferences = {
            "genres": extraction.genres,
            "tropes": extraction.tropes,
            "moods": extraction.moods,
        }
        if has_preferences:
            preference_text = "\n".join(
                f"{label}: {', '.join(values)}"
                for label, values in (
                    ("Genres", extraction.genres),
                    ("Tropes", extraction.tropes),
                    ("Moods", extraction.moods),
                )
                if values
            )
            positives.append((await deps.local.embed([preference_text]))[0])
        liked_items = [items[i] for i in liked_ids] + [
            transient_item(f, n) for n, f in enumerate(found_list)
        ]
        language = extraction.language

        async with deps.sm() as session:
            exclude = await related_ids(session, liked_ids)
            t = time.perf_counter()
            per_medium: dict[str, list[int]] = {}
            hit_info: dict[str, Any] = {}
            for medium in targets:
                yield step("retrieving", "retrieving.medium", medium=medium)
                t_med = time.perf_counter()
                hits = await retrieve_medium(
                    deps.qdrant, s, medium, positives, disliked_ids, exclude
                )
                if not hits:
                    logger.warning(
                        "no candidates for medium=%s (positives=%d negatives=%d excluded=%d "
                        "min_popularity_pct=%s); the medium may be empty or not indexed, or the "
                        "popularity filter removes everything",
                        medium,
                        len(positives),
                        len(disliked_ids),
                        len(exclude),
                        s.min_popularity_pct,
                    )
                    continue
                vecs = np.array([h.vector for h in hits], dtype=np.float32)
                rel = np.array([h.score for h in hits], dtype=np.float32)
                picked = mmr_select(vecs, rel, s.rerank_candidates_per_medium, s.mmr_lambda)
                per_medium[medium] = [hits[i].item_id for i in picked]
                logger.info(
                    "retrieve medium=%s strategy=%s positives=%d negatives=%d hits=%d picked=%d "
                    "top_score=%.3f ms=%d",
                    medium,
                    s.retrieval_strategy,
                    len(positives),
                    len(disliked_ids),
                    len(hits),
                    len(picked),
                    hits[0].score,
                    (time.perf_counter() - t_med) * 1000,
                )
                hit_info[medium] = [
                    {"id": hits[i].item_id, "score": round(float(hits[i].score), 4)} for i in picked
                ]
            lap("retrieving", t)
            all_ids = [i for ids in per_medium.values() for i in ids]
            cand_items = await load_items(session, all_ids)
            for rows in hit_info.values():
                for row in rows:
                    row["title"] = cand_items[row["id"]].title
            log["candidates"] = hit_info

        yield step("ranking", "ranking.diversified", media=list(per_medium))
        reasons: dict[int, str] = {}
        if all_ids and not (is_disconnected and await is_disconnected()):
            yield step("writing", "writing.explaining")
            t = time.perf_counter()
            system, user = build_prompt(
                liked_items,
                {m: [cand_items[i] for i in ids] for m, ids in per_medium.items()},
                language,
                s.results_per_medium,
                preferences,
            )
            try:
                raw, info = await deps.remote.chat_json(system, user)
                log["token_usage"]["rerank"] = info
                reasons = validate_results(raw, cand_items, s.results_per_medium)
                returned = raw.get("results")
                returned_n = len(returned) if isinstance(returned, list) else 0
                log["rerank"] = {
                    "returned": returned_n,
                    "valid": len(reasons),
                    "candidates": len(all_ids),
                }
                logger.info(
                    "rerank model=%s returned=%d valid=%d candidates=%d",
                    info.get("model"),
                    returned_n,
                    len(reasons),
                    len(all_ids),
                )
                if returned_n > len(reasons):
                    logger.warning(
                        "rerank dropped %d invalid entries (unknown ids, duplicates, missing "
                        "reasons or over quota): %s",
                        returned_n - len(reasons),
                        truncate(raw, 500),
                    )
                if not reasons:
                    raise OpenRouterUnavailable(
                        "invalid_output", "no valid entries after validation"
                    )
            except OpenRouterUnavailable as exc:
                logger.warning("using the basic ranking: %s", exc)
                log["token_usage"]["rerank_error"] = {"reason": exc.reason, "detail": exc.detail}
                yield step("ranking", "ranking.llm_fallback", reason=exc.reason)
            lap("writing", t)

        liked_titles = [i.title for i in liked_items]
        out_items: list[dict[str, Any]] = []
        for ids in per_medium.values():
            if reasons:
                chosen = [i for i in reasons if i in ids] or ids[: s.results_per_medium]
            else:
                chosen = ids[: s.results_per_medium]
            for iid in chosen[: s.results_per_medium]:
                reason = reasons.get(iid) or fallback_reason(
                    language, liked_titles, cand_items[iid]
                )
                out_items.append(result_item(cand_items[iid], reason))

        terminal = "result"
        out = {
            "items": out_items,
            "unresolved": unresolved,
            "looked_up": [
                {
                    "title": f.title,
                    "medium": f.medium,
                    "source": f.source,
                    "source_url": f.source_url,
                    "attribution": f.attribution,
                }
                for f in found_list
            ],
            "trace_id": trace_id,
        }
        logger.info(
            "recommend done items=%d unresolved=%d looked_up=%d media=%s",
            len(out_items),
            len(unresolved),
            len(found_list),
            list(per_medium),
        )
        log["output"] = out
        yield "result", out
    except Exception as exc:
        detail = f"{type(exc).__name__}: {truncate(str(exc), 300)}"
        logger.error("pipeline crashed after step %s: %s", current[0], detail, exc_info=True)
        log["output"] = {"error": "internal_error", "step": current[0], "detail": detail}
        yield "error", {"code": "internal_error", "trace_id": trace_id}
    finally:
        log["timings"]["total"] = round(time.perf_counter() - t0, 3)
        if "output" not in log:
            logger.info(
                "request ended without a terminal event at step %s (client disconnected?)",
                current[0],
            )
        log["output"] = log.get("output") or {"terminal": terminal, "step": current[0]}
        total = log["timings"]["total"]
        logger.log(
            logging.WARNING if total > s.slow_query_s else logging.INFO,
            "recommend finished terminal=%s total=%.2fs timings=%s",
            terminal,
            total,
            log["timings"],
        )
        try:
            async with deps.sm() as session:
                session.add(
                    QueryLog(
                        trace_id=trace_id,
                        input=log["input"],
                        parsed=log.get("parsed"),
                        resolved=log.get("resolved"),
                        candidates=log.get("candidates"),
                        output=log["output"],
                        timings=log["timings"],
                        token_usage={
                            **log["token_usage"],
                            **({"rerank_check": log["rerank"]} if "rerank" in log else {}),
                        },
                    )
                )
                await session.commit()
        except Exception:
            logger.exception("failed to write query log")
        try:
            trace_id_var.reset(token)
        except ValueError:
            pass


def transient_item(found: Any, n: int) -> Item:
    return Item(
        id=-(n + 1),
        medium=found.medium,
        item_type=found.item_type,
        title=found.title,
        year=found.year,
        creators=[],
        synopsis=found.synopsis,
        tags=found.tags,
    )


def new_trace_id() -> str:
    return str(uuid.uuid4())
