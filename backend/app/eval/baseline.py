import csv
import io
import json
import random
from typing import Any

from app.eval.cases import BaselineQuery
from app.llm.openrouter import OpenRouterClient
from app.pipeline.orchestrator import Deps, new_trace_id, run_recommend

CRITERIA = ["grounding", "freshness", "control"]

PURE_SYSTEM = """You are a recommender. From the works the user names, recommend up to 5 works per requested medium (book, screen, anime, manga, music, game). If no medium is requested, use media other than those of the named works.
Output JSON only: {"items":[{"title":"...","medium":"...","year":<number or null>,"reason":"..."}]}"""


async def pipeline_answer(deps: Deps, message: str) -> dict[str, Any]:
    final: tuple[str, dict[str, Any]] = ("error", {})
    async for name, data in run_recommend(deps, message, [], new_trace_id()):
        if name in ("result", "clarification", "error"):
            final = (name, data)
    name, data = final
    if name != "result":
        return {"items": [], "note": name, "detail": data}
    return {
        "items": [
            {"title": i["title"], "medium": i["medium"], "year": i["year"], "reason": i["reason"]}
            for i in data["items"]
        ],
        "note": "unresolved: " + ", ".join(u["title"] for u in data["unresolved"])
        if data["unresolved"]
        else "",
    }


async def pure_llm_answer(remote: OpenRouterClient, message: str) -> dict[str, Any]:
    data, _ = await remote.chat_json(PURE_SYSTEM, message)
    items = data.get("items", []) if isinstance(data.get("items"), list) else []
    return {
        "items": [
            {k: i.get(k) for k in ("title", "medium", "year", "reason")}
            for i in items
            if isinstance(i, dict)
        ],
        "note": "",
    }


def blind(
    queries: list[BaselineQuery],
    answers: dict[str, dict[str, dict[str, Any]]],
    seed: int,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    """answers[query_id] = {"pipeline": ..., "pure": ...}; returns the sheet and the key."""
    rng = random.Random(seed)
    sheet, key = [], {}
    for q in queries:
        pipeline_first = rng.random() < 0.5
        a, b = ("pipeline", "pure") if pipeline_first else ("pure", "pipeline")
        sheet.append({"id": q.id, "query": q.message, "A": answers[q.id][a], "B": answers[q.id][b]})
        key[q.id] = "A" if pipeline_first else "B"
    return sheet, key


def judgments_template(sheet: list[dict[str, Any]]) -> str:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["id", *CRITERIA])
    for entry in sheet:
        writer.writerow([entry["id"], "", "", ""])
    return out.getvalue()


def score_judgments(judgments_csv: str, key: dict[str, str]) -> dict[str, Any]:
    rows = list(csv.DictReader(io.StringIO(judgments_csv)))
    result: dict[str, Any] = {}
    for crit in CRITERIA:
        wins = losses = ties = pending = 0
        for row in rows:
            verdict = (row.get(crit) or "").strip().upper()
            pipeline_side = key.get(row["id"])
            if verdict == "":
                pending += 1
            elif verdict == "TIE":
                ties += 1
            elif verdict in ("A", "B") and pipeline_side:
                wins += verdict == pipeline_side
                losses += verdict != pipeline_side
            else:
                raise ValueError(f"bad verdict {verdict!r} for {row['id']}/{crit}")
        judged = wins + losses + ties
        result[crit] = {
            "pipeline_wins": wins,
            "pure_wins": losses,
            "ties": ties,
            "pending": pending,
            "pipeline_win_rate": (wins + 0.5 * ties) / judged if judged else None,
        }
    return result


def dump(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2)
