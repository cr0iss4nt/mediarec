from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.eval.metrics import mean, percentile
from app.models import Item, QueryLog


async def load_rows(session: AsyncSession, days: int) -> list[dict[str, Any]]:
    since = datetime.now(UTC) - timedelta(days=days)
    rows = (
        await session.execute(select(QueryLog).where(QueryLog.ts >= since).order_by(QueryLog.ts))
    ).scalars()
    return [
        {
            "trace_id": r.trace_id,
            "ts": r.ts,
            "timings": r.timings or {},
            "token_usage": r.token_usage or {},
            "output": r.output or {},
            "candidates": r.candidates or {},
            "parsed": r.parsed or {},
        }
        for r in rows
    ]


def _terminal(row: dict[str, Any]) -> str:
    out = row["output"]
    if "error" in out:
        return "error"
    if "clarification" in out:
        return "clarification"
    return "result" if "items" in out else "unknown"


def _stage(name: str) -> str:
    return name.split(":", 1)[0]


def summarize_latency(rows: list[dict[str, Any]], quota_per_day: int = 50) -> dict[str, Any]:
    stages: dict[str, list[float]] = defaultdict(list)
    terminals: dict[str, int] = defaultdict(int)
    tokens, calls_per_day = [], defaultdict(int)
    fallbacks = rerank_calls = escalations = 0
    for r in rows:
        terminals[_terminal(r)] += 1
        grouped: dict[str, float] = defaultdict(float)
        for name, seconds in r["timings"].items():
            grouped[_stage(name)] += seconds
        for name, seconds in grouped.items():
            stages[name].append(seconds)
        usage = r["token_usage"]
        day = r["ts"].date().isoformat()
        total = 0
        if "rerank" in usage:
            rerank_calls += 1
            calls_per_day[day] += 1
            total += (usage["rerank"].get("usage") or {}).get("total_tokens") or 0
        if "rerank_error" in usage:
            fallbacks += 1
        ext = usage.get("extraction") or {}
        if ext.get("escalated"):
            escalations += 1
            calls_per_day[day] += 1
            total += ((ext.get("remote") or {}).get("usage") or {}).get("total_tokens") or 0
        tokens.append(total)
    n = len(rows)
    return {
        "requests": n,
        "terminals": dict(terminals),
        "stages": {
            name: {"p50": percentile(v, 50), "p95": percentile(v, 95)}
            for name, v in sorted(stages.items())
        },
        "rerank_fallback_rate": fallbacks / n if n else None,
        "extraction_escalation_rate": escalations / n if n else None,
        "openrouter_calls_per_day": dict(calls_per_day),
        "max_openrouter_calls_in_a_day": max(calls_per_day.values(), default=0),
        "free_quota_per_day": quota_per_day,
        "mean_openrouter_tokens_per_request": mean(tokens),
        "rerank_calls": rerank_calls,
    }


def summarize_faithfulness(rows: list[dict[str, Any]]) -> dict[str, Any]:
    returned = valid = post_invalid = checked = 0
    for r in rows:
        check = r["token_usage"].get("rerank_check")
        if check:
            returned += check["returned"]
            valid += check["valid"]
        out_ids = {i["id"] for i in r["output"].get("items", [])}
        cand_ids = {c["id"] for rows_ in r["candidates"].values() for c in rows_}
        if out_ids:
            checked += 1
            post_invalid += len(out_ids - cand_ids)
    return {
        "requests_with_output": checked,
        "llm_entries_returned": returned,
        "llm_entries_valid": valid,
        "invalid_before_validation_rate": (returned - valid) / returned if returned else None,
        "ids_outside_candidates_after_validation": post_invalid,
    }


async def review_sheet(session: AsyncSession, rows: list[dict[str, Any]], n: int) -> str:
    picked = [r for r in rows if r["output"].get("items")][-n:]
    ids = {i["id"] for r in picked for i in r["output"]["items"]}
    items = {
        i.id: i for i in (await session.execute(select(Item).where(Item.id.in_(ids)))).scalars()
    }
    lines = [
        "# Reason review sheet",
        "",
        "For each reason, mark whether every fact in it is supported by the metadata shown.",
        "",
    ]
    for r in picked:
        liked = (r.get("parsed") or {}).get("liked", [])
        lines.append(f"## trace {r['trace_id']}  liked: {[x.get('title') for x in liked]}")
        for out in r["output"]["items"]:
            item = items.get(out["id"])
            if not item:
                continue
            lines += [
                f"- [ ] **{out['title']}** ({out['medium']}, {out['year']})",
                f"  - reason: {out['reason']}",
                f"  - creators: {item.creators} | tags: {item.tags[:8]}",
                f"  - synopsis: {(item.synopsis or '')[:400]}",
            ]
        lines.append("")
    return "\n".join(lines)
