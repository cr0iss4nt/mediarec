import json
from pathlib import Path
from typing import Any


def load_thresholds(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def latest_by_name(runs: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """runs are newest first; keeps the newest run per (suite, config name)."""
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for run in runs:
        key = (run["suite"], run["config"].get("name", ""))
        out.setdefault(key, run)
    return out


def _hit(run: dict[str, Any] | None) -> float | None:
    return run["metrics"].get("hit_at_10") if run else None


def decide(runs: list[dict[str, Any]], t: dict[str, Any]) -> list[dict[str, str]]:
    by = latest_by_name(runs)
    verdicts: list[dict[str, str]] = []

    def add(topic: str, verdict: str, detail: str) -> None:
        verdicts.append({"topic": topic, "verdict": verdict, "detail": detail})

    best = by.get(("retrieval", "best_score_profiles"))
    avg = by.get(("retrieval", "average_vector_profiles"))
    noprof = by.get(("retrieval", "best_score_noprofiles"))

    for run in (best, avg, noprof):
        if run and run["metrics"]["evaluated"] < t["min_cases_retrieval"]:
            add(
                "retrieval data",
                "insufficient data",
                f"{run['config']['name']}: {run['metrics']['evaluated']} evaluated cases, "
                f"need {t['min_cases_retrieval']}",
            )

    if _hit(best) is not None and _hit(avg) is not None:
        diff = _hit(avg) - _hit(best)
        if diff >= t["strategy_min_gain_hit_at_10"]:
            add(
                "retrieval strategy",
                "use average_vector",
                f"Hit@10 {_hit(avg):.3f} vs {_hit(best):.3f}",
            )
        else:
            add(
                "retrieval strategy",
                "keep best_score",
                f"Hit@10 {_hit(best):.3f} vs average_vector {_hit(avg):.3f}",
            )
    else:
        add(
            "retrieval strategy", "not run", "needs best_score_profiles and average_vector_profiles"
        )

    if _hit(best) is not None and _hit(noprof) is not None:
        gain = _hit(best) - _hit(noprof)
        keep = gain >= t["profile_min_gain_hit_at_10"]
        add(
            "profile step",
            "keep" if keep else "switch off (PROFILE_ENABLED=false)",
            f"Hit@10 gain {gain:+.3f} with profiles (threshold {t['profile_min_gain_hit_at_10']})",
        )
    else:
        add("profile step", "not run", "needs best_score_profiles and best_score_noprofiles")

    local = by.get(("extraction", "local"))
    if local:
        acc = local["metrics"]["field_accuracy"]
        small = local["metrics"]["cases"] < t["min_cases_extraction"]
        ok = acc is not None and acc >= t["extraction_local_min_field_accuracy"]
        add(
            "extraction model",
            ("insufficient data; " if small else "")
            + (
                "local model is enough"
                if ok
                else "local model below threshold, prefer the OpenRouter model"
            ),
            f"field accuracy {acc:.3f} (threshold {t['extraction_local_min_field_accuracy']}), "
            f"{local['metrics']['cases']} cases",
        )
    else:
        add("extraction model", "not run", "run `recommender eval extraction --mode local`")

    faith = by.get(("faithfulness", "live"))
    if faith:
        m = faith["metrics"]
        bad = m["ids_outside_candidates_after_validation"]
        rate = m["invalid_before_validation_rate"]
        ok = bad <= t["faithfulness_max_ids_outside_candidates"]
        add(
            "faithfulness ids",
            "pass" if ok else "FAIL",
            f"{bad} ids outside the candidate set after validation",
        )
        if rate is not None:
            limit = t["faithfulness_max_invalid_before_validation_rate"]
            add(
                "model id discipline",
                "ok" if rate <= limit else "model invents ids often, consider another free model",
                f"{rate:.3f} of entries invalid before validation (limit {limit})",
            )
    else:
        add("faithfulness ids", "not run", "run `recommender eval faithfulness`")

    lat = by.get(("latency", "live"))
    if lat:
        p95 = (lat["metrics"]["stages"].get("total") or {}).get("p95")
        limit = t["latency_p95_total_s_max"]
        if p95 is None:
            add("latency", "insufficient data", "no logged requests in the window")
        else:
            add(
                "latency",
                "ok" if p95 <= limit else "too slow",
                f"p95 total {round(p95, 2)} s (limit {limit} s)",
            )
    else:
        add("latency", "not run", "run `recommender eval latency`")

    base = by.get(("baseline", "judged"))
    if base:
        rates = {c: v["pipeline_win_rate"] for c, v in base["metrics"].items()}
        low = [c for c, r in rates.items() if r is None or r < t["baseline_min_pipeline_win_rate"]]
        add(
            "baseline comparison",
            "pipeline wins" if not low else f"below threshold on {low}",
            f"win rates {rates}",
        )
    else:
        add(
            "baseline comparison",
            "not run",
            "run `recommender eval baseline-prepare`, judge, then `baseline-score`",
        )
    return verdicts
