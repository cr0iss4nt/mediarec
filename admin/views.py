import json
from collections import Counter
from typing import Any

JOB_COLUMNS = ["id", "source", "kind", "status", "created_at", "started_at", "finished_at"]
ACTIVE = {"pending", "running", "cancel_requested"}


def parse_params(text: str) -> dict[str, Any]:
    text = text.strip() or "{}"
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"params are not valid JSON: {exc.msg}") from exc
    if not isinstance(value, dict):
        raise ValueError("params must be a JSON object")
    return value


def job_rows(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for j in jobs:
        row = {c: j.get(c) for c in JOB_COLUMNS}
        row["stats"] = json.dumps(j.get("stats") or {}, ensure_ascii=False)
        row["error"] = j.get("error") or ""
        rows.append(row)
    return rows


def active_job_ids(jobs: list[dict[str, Any]]) -> list[int]:
    return [j["id"] for j in jobs if j["status"] in ACTIVE]


def item_status_table(items: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    table: dict[str, dict[str, int]] = {}
    for row in items:
        table.setdefault(row["item_type"], {})[row["status"]] = row["count"]
    return table


def event_rows(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows = []
    for e in events:
        data = e["data"]
        if e["event"] == "status":
            rows.append(
                {
                    "event": "status",
                    "stage": data["stage"],
                    "code": data["code"],
                    "params": json.dumps(data.get("params") or {}, ensure_ascii=False),
                }
            )
        else:
            rows.append(
                {"event": e["event"], "stage": "", "code": data.get("code", ""), "params": ""}
            )
    return rows


def resolved_rows(resolved: dict[str, Any] | None) -> list[dict[str, str]]:
    rows = []
    for kind in ("liked", "disliked"):
        for r in (resolved or {}).get(kind, []):
            rows.append({"kind": kind, "title": r["title"], "status": r["status"]})
    return rows


def candidate_rows(candidates: list[dict[str, Any]], chosen: set[int]) -> list[dict[str, Any]]:
    return [
        {
            "rank": n,
            "id": c["id"],
            "title": c.get("title", ""),
            "score": c["score"],
            "in_result": c["id"] in chosen,
        }
        for n, c in enumerate(candidates, start=1)
    ]


def chosen_ids(output: dict[str, Any] | None) -> set[int]:
    return {i["id"] for i in (output or {}).get("items", [])}


def output_rows(output: dict[str, Any] | None) -> list[dict[str, Any]]:
    return [
        {
            "medium": i["medium"],
            "id": i["id"],
            "title": i["title"],
            "year": i["year"],
            "reason": i["reason"],
        }
        for i in (output or {}).get("items", [])
    ]


def theme_counts(rows: list[dict[str, Any]], key: str) -> dict[str, int]:
    counts = Counter(v for r in rows for v in r[key])
    return dict(counts.most_common())


def log_label(log: dict[str, Any]) -> str:
    message = (log.get("input") or {}).get("message", "")
    flat = " ".join(message.split())
    return f"{log['ts'][:19]}  {flat[:70]}"


LOG_LEVELS = ["DEBUG", "INFO", "WARNING", "ERROR"]


def log_rows(logs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "time": entry["ts"][:23],
            "level": entry["level"],
            "process": entry["process"],
            "logger": entry["logger"],
            "trace": entry.get("trace_id") or "",
            "job": entry.get("job_id") or "",
            "message": entry["message"],
        }
        for entry in logs
    ]


def logs_with_traceback(logs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [entry for entry in logs if entry.get("exc_text")]


def check_counts(checks: list[dict[str, str]]) -> dict[str, int]:
    counts = {"ok": 0, "warn": 0, "fail": 0}
    for c in checks:
        counts[c["status"]] = counts.get(c["status"], 0) + 1
    return counts
