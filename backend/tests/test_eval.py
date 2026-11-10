import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import ValidationError
from test_recommend import CFG, FakeLocal, FakeRemote, collect, deps, env, ex  # noqa: F401

from app.eval import baseline, decide, ops
from app.eval.cases import BaselineQuery, ExtractionCase, ItemRef, RetrievalCase, load_cases
from app.eval.extraction import aggregate, run_extraction_eval, score_extraction
from app.eval.metrics import hit_at_k, mean, percentile, recall_at_k, reciprocal_rank, set_f1
from app.eval.retrieval import run_retrieval_eval
from app.eval.store import latest_runs, save_run
from app.pipeline.extract import Extraction

EVAL_DIR = Path(__file__).resolve().parents[2] / "eval"


def test_metrics():
    assert hit_at_k([5, 6, 7], [7], 3) and not hit_at_k([5, 6, 7], [7], 2)
    assert recall_at_k([1, 2, 3], [2, 9], 3) == 0.5 and recall_at_k([], [], 3) == 0.0
    assert reciprocal_rank([4, 5, 6], [6, 5]) == 0.5 and reciprocal_rank([1], [2]) == 0.0
    assert percentile([1, 2, 3, 4], 50) == 2.5 and percentile([7], 95) == 7
    assert percentile([], 50) is None and percentile([0, 10], 95) == pytest.approx(9.5)
    assert mean([]) is None and mean([1, 2]) == 1.5
    assert set_f1(set(), set()) == 1.0 and set_f1({"a"}, set()) == 0.0
    assert set_f1({"a", "b"}, {"b", "c"}) == pytest.approx(0.5)


def test_shipped_case_files_are_valid():
    ret = load_cases(EVAL_DIR / "retrieval_cases.json", RetrievalCase)
    ext = load_cases(EVAL_DIR / "extraction_cases.json", ExtractionCase)
    base = load_cases(EVAL_DIR / "baseline_queries.json", BaselineQuery)
    assert ret and len(ext) >= 12 and base
    assert {c.language for c in ext} == {"en", "ru"} and any(not c.liked for c in ext)
    assert decide.load_thresholds(EVAL_DIR / "thresholds.json")["profile_min_gain_hit_at_10"] > 0


def test_case_validation(tmp_path):
    with pytest.raises(ValidationError):
        ItemRef()
    bad = tmp_path / "c.json"
    dup = {"id": "a", "message": "m", "liked": []}
    bad.write_text(json.dumps([dup, dup]))
    with pytest.raises(ValueError, match="duplicate"):
        load_cases(bad, ExtractionCase)
    bad.write_text("{}")
    with pytest.raises(ValueError, match="array"):
        load_cases(bad, ExtractionCase)


def _case(**kw):
    base = dict(
        id="c",
        message="m",
        liked=["Dune", "Foundation"],
        disliked=["Twilight"],
        target_media=["game"],
        language="en",
        medium_hints={"Dune": "book"},
    )
    return ExtractionCase(**{**base, **kw})


def test_score_extraction():
    perfect = Extraction.model_validate(
        {
            "liked": [{"title": "dune", "medium_hint": "book"}, {"title": "Foundation"}],
            "disliked": [{"title": "Twilight!"}],
            "target_media": ["game"],
            "language": "en",
        }
    )
    s = score_extraction(_case(), perfect)
    keys = ("valid", "liked_f1", "disliked_f1", "target_f1", "target_exact", "language", "hint_acc")
    assert all(s[k] == 1.0 for k in keys)

    partial = Extraction.model_validate(
        {
            "liked": [{"title": "Dune"}, {"title": "Extra"}],
            "disliked": [],
            "target_media": ["game", "book"],
            "language": "ru",
        }
    )
    s = score_extraction(_case(), partial)
    assert s["liked_f1"] == pytest.approx(0.5) and s["disliked_f1"] == 0.0
    assert s["target_f1"] == pytest.approx(2 / 3) and s["target_exact"] == 0.0
    assert s["language"] == 0.0 and s["hint_acc"] == 0.0

    translated = Extraction.model_validate(
        {"liked": [{"title": "Дюна", "title_en": "Dune"}], "language": "ru"}
    )
    plain = _case(liked=["Dune"], disliked=[], target_media=[], medium_hints={}, language="ru")
    assert score_extraction(plain, translated)["liked_f1"] == 1.0

    nothing = _case(liked=[], disliked=[], target_media=[], medium_hints={})
    empty_ok = score_extraction(nothing, Extraction())
    assert empty_ok["liked_f1"] == 1.0 and empty_ok["hint_acc"] is None
    invalid = score_extraction(_case(), None)
    assert invalid["valid"] == 0.0 and invalid["liked_f1"] == 0.0
    agg = aggregate([s, invalid])
    assert agg["cases"] == 2 and agg["valid"] == 0.5 and 0 <= agg["field_accuracy"] <= 1


async def test_run_extraction_eval_with_fake_models():
    cases = [
        _case(
            id="a",
            message="I like Dune",
            liked=["Dune"],
            disliked=[],
            target_media=[],
            medium_hints={},
        ),
        _case(id="b", message="Dune and Foundation"),
    ]

    class Local:
        async def chat_json(self, system, user, schema):
            if "Foundation" not in user:
                return {"liked": [{"title": "Dune"}]}
            raise RuntimeError("model broke")

    res = await run_extraction_eval(cases, Local(), None, CFG, "local")
    by_id = {c["id"]: c for c in res["cases"]}
    assert (
        by_id["a"]["error"] is None and by_id["a"]["liked_f1"] == 1.0 and by_id["a"]["valid"] == 1.0
    )
    assert by_id["b"]["error"] and by_id["b"]["valid"] == 0.0
    with pytest.raises(ValueError):
        await run_extraction_eval(cases, None, None, CFG, "both")


async def test_retrieval_eval_end_to_end(env):
    sm, qd, ids = env
    algernon = [ItemRef(title="Flowers for Algernon")]

    def case(cid, liked, expected, medium="screen"):
        return RetrievalCase(id=cid, liked=liked, target_medium=medium, expected=expected)

    cases = [
        case("close", algernon, [ItemRef(title="Close Match Film")]),
        case("far", algernon, [ItemRef(title="Far Film")]),
        case("by_id", [ItemRef(id=ids["b1"])], [ItemRef(id=ids["m1"])]),
        case("unknown", [ItemRef(title="Zzxq Nothing")], [ItemRef(title="Far Film")]),
        case("no_expected", algernon, [ItemRef(title="Qqzx Missing")]),
        case("ambiguous", [ItemRef(title="Dune")], [ItemRef(title="Some Game")], "game"),
    ]
    res = await run_retrieval_eval(sm, qd, CFG, cases, strategy="best_score", k=1)
    m = res["metrics"]
    by_id = {c["id"]: c for c in res["cases"]}
    assert by_id["close"]["hit"] and by_id["by_id"]["hit"] and not by_id["far"]["hit"]
    assert m["cases"] == 6 and m["evaluated"] == 3 and m["skipped"] == 3
    assert m["hit_at_1"] == pytest.approx(2 / 3) and m["by_medium"]["screen"]["n"] == 3
    assert "ambiguous" in m["skipped_reasons"]["ambiguous"]
    assert "not_found" in m["skipped_reasons"]["unknown"]

    full = await run_retrieval_eval(sm, qd, CFG, cases[:2], strategy="average_vector", k=10)
    assert full["metrics"]["hit_at_10"] == 1.0 and full["metrics"]["mrr"] <= 1.0


async def test_run_storage_and_history(sm):
    async with sm() as s:
        await save_run(s, "retrieval", {"name": "a"}, {"hit_at_10": 0.5})
        await save_run(s, "extraction", {"name": "local"}, {"field_accuracy": 0.9})
        runs = await latest_runs(s, "retrieval")
        allr = await latest_runs(s)
    assert [r.config["name"] for r in runs] == ["a"] and allr[0].suite == "extraction"


def test_baseline_blinding_is_balanced_and_scored_against_the_key():
    queries = [BaselineQuery(id=f"q{i}", message="m") for i in range(40)]
    answers = {
        q.id: {"pipeline": {"items": [{"title": "P"}]}, "pure": {"items": [{"title": "L"}]}}
        for q in queries
    }
    sheet, key = baseline.blind(queries, answers, seed=3)
    assert baseline.blind(queries, answers, seed=3)[1] == key
    assert 10 < sum(v == "A" for v in key.values()) < 30
    for entry in sheet:
        assert entry[key[entry["id"]]]["items"][0]["title"] == "P"
        assert "pipeline" not in json.dumps(entry).lower()
    template = baseline.judgments_template(sheet)
    assert template.splitlines()[0] == "id,grounding,freshness,control"
    assert len(template.splitlines()) == 41

    lines = ["id,grounding,freshness,control"]
    for i, (qid, side) in enumerate(key.items()):
        other = "B" if side == "A" else "A"
        lines.append(f"{qid},{side},{'tie' if i % 4 == 0 else other},")
    res = baseline.score_judgments("\n".join(lines), key)
    assert res["grounding"]["pipeline_win_rate"] == 1.0 and res["control"]["pending"] == 40
    assert res["freshness"]["ties"] == 10 and res["freshness"]["pipeline_wins"] == 0
    assert res["freshness"]["pipeline_win_rate"] == pytest.approx(10 * 0.5 / 40)
    with pytest.raises(ValueError):
        baseline.score_judgments("id,grounding,freshness,control\nq0,X,,\n", key)


async def test_baseline_answers_from_pipeline_and_pure_llm(env):
    sm, qd, _ = env
    d = deps(sm, qd, FakeLocal(ex(["Flowers for Algernon"], ["screen"])), FakeRemote())
    ans = await baseline.pipeline_answer(d, "x")
    assert ans["items"] and set(ans["items"][0]) == {"title", "medium", "year", "reason"}

    class Remote:
        async def chat_json(self, system, user):
            item = {"title": "T", "medium": "book", "year": 2000, "reason": "r", "extra": 1}
            return {"items": [item, "junk"]}, {}

    pure = await baseline.pure_llm_answer(Remote(), "x")
    assert pure["items"] == [{"title": "T", "medium": "book", "year": 2000, "reason": "r"}]
    d2 = deps(sm, qd, FakeLocal(ex(["Dune"])), FakeRemote())
    assert (await baseline.pipeline_answer(d2, "x"))["note"] == "clarification"


def _row(day=1, total=1.0, usage=None, output=None, candidates=None, parsed=None, timings=None):
    return {
        "trace_id": f"t{day}{total}",
        "ts": datetime(2026, 11, day, tzinfo=UTC),
        "timings": timings or {"parsing": 0.2, "lookup:0": 0.3, "lookup:1": 0.1, "total": total},
        "token_usage": usage or {},
        "output": output if output is not None else {"items": []},
        "candidates": candidates or {},
        "parsed": parsed or {},
    }


def test_latency_summary():
    escalated = {
        "rerank_error": {"reason": "rate_limited"},
        "extraction": {"escalated": True, "remote": {"usage": {"total_tokens": 50}}},
    }
    rows = [
        _row(1, 1.0, {"rerank": {"usage": {"total_tokens": 100}}}),
        _row(1, 3.0, escalated),
        _row(2, 2.0, output={"error": "no_items"}),
        _row(2, 4.0, output={"clarification": []}),
    ]
    s = ops.summarize_latency(rows)
    assert s["requests"] == 4 and s["terminals"] == {"result": 2, "error": 1, "clarification": 1}
    assert s["stages"]["total"]["p50"] == 2.5
    assert s["stages"]["lookup"]["p50"] == pytest.approx(0.4)
    assert s["rerank_fallback_rate"] == 0.25 and s["extraction_escalation_rate"] == 0.25
    assert s["openrouter_calls_per_day"] == {"2026-11-01": 2}
    assert s["max_openrouter_calls_in_a_day"] == 2
    assert s["mean_openrouter_tokens_per_request"] == pytest.approx(37.5)
    assert ops.summarize_latency([])["requests"] == 0


def test_faithfulness_summary():
    ok = _row(
        1,
        usage={"rerank_check": {"returned": 5, "valid": 4, "candidates": 8}},
        output={"items": [{"id": 1}, {"id": 2}]},
        candidates={"screen": [{"id": 1}, {"id": 2}, {"id": 3}]},
    )
    bad = _row(2, output={"items": [{"id": 9}]}, candidates={"screen": [{"id": 1}]})
    s = ops.summarize_faithfulness([ok, bad])
    assert s["llm_entries_returned"] == 5
    assert s["invalid_before_validation_rate"] == pytest.approx(0.2)
    assert s["ids_outside_candidates_after_validation"] == 1 and s["requests_with_output"] == 2


async def test_query_log_records_rerank_check_and_review_sheet(env):
    sm, qd, ids = env
    await collect(deps(sm, qd, FakeLocal(ex(["Flowers for Algernon"], ["screen"])), FakeRemote()))
    async with sm() as s:
        rows = await ops.load_rows(s, 1)
        sheet = await ops.review_sheet(s, rows, 5)
    check = rows[0]["token_usage"]["rerank_check"]
    assert check["returned"] == 2 and check["valid"] == 1
    faith = ops.summarize_faithfulness(rows)
    assert faith["ids_outside_candidates_after_validation"] == 0
    assert faith["invalid_before_validation_rate"] == 0.5
    assert "Close Match Film" in sheet and "reason: because" in sheet and "- [ ]" in sheet


T = decide.load_thresholds(EVAL_DIR / "thresholds.json")


def run(suite, name, **metrics):
    return {"suite": suite, "config": {"name": name}, "metrics": metrics}


def verdicts(runs):
    return {v["topic"]: v for v in decide.decide(runs, T)}


def test_decide_nothing_run_yet():
    assert all(x["verdict"] == "not run" for x in verdicts([]).values())


def test_decide_profile_strategy_and_data_sufficiency():
    base = dict(evaluated=40)
    runs = [
        run("retrieval", "best_score_profiles", hit_at_10=0.62, **base),
        run("retrieval", "average_vector_profiles", hit_at_10=0.70, **base),
        run("retrieval", "best_score_noprofiles", hit_at_10=0.60, **base),
    ]
    v = verdicts(runs)
    assert v["retrieval strategy"]["verdict"] == "use average_vector"
    assert v["profile step"]["verdict"].startswith("switch off")
    runs[2] = run("retrieval", "best_score_noprofiles", hit_at_10=0.50, **base)
    assert verdicts(runs)["profile step"]["verdict"] == "keep"
    small = [run("retrieval", "best_score_profiles", hit_at_10=0.5, evaluated=5)]
    assert verdicts(small)["retrieval data"]["verdict"] == "insufficient data"
    newest_first = [
        run("retrieval", "best_score_profiles", hit_at_10=0.9, **base),
        run("retrieval", "best_score_profiles", hit_at_10=0.1, **base),
    ]
    latest = decide.latest_by_name(newest_first)[("retrieval", "best_score_profiles")]
    assert latest["metrics"]["hit_at_10"] == 0.9


def test_decide_extraction_faithfulness_latency_baseline():
    runs = [
        run("extraction", "local", field_accuracy=0.8, cases=14),
        run(
            "faithfulness",
            "live",
            ids_outside_candidates_after_validation=0,
            invalid_before_validation_rate=0.3,
        ),
        run("latency", "live", stages={"total": {"p50": 5, "p95": 40}}),
        run(
            "baseline",
            "judged",
            grounding={"pipeline_win_rate": 0.8},
            freshness={"pipeline_win_rate": 0.4},
            control={"pipeline_win_rate": None},
        ),
    ]
    v = verdicts(runs)
    assert v["extraction model"]["verdict"].startswith("insufficient data")
    assert "below threshold" in v["extraction model"]["verdict"]
    assert v["faithfulness ids"]["verdict"] == "pass"
    assert "invents ids" in v["model id discipline"]["verdict"]
    assert v["latency"]["verdict"] == "too slow"
    assert v["baseline comparison"]["verdict"].startswith("below threshold")
    assert "freshness" in v["baseline comparison"]["verdict"]
    runs[1] = run(
        "faithfulness",
        "live",
        ids_outside_candidates_after_validation=2,
        invalid_before_validation_rate=None,
    )
    assert verdicts(runs)["faithfulness ids"]["verdict"] == "FAIL"


def test_decide_latency_without_data_is_not_judged_slow():
    empty = [run("latency", "live", stages={})]
    assert verdicts(empty)["latency"]["verdict"] == "insufficient data"


def test_cli_reports_unreadable_case_files(tmp_path):
    from typer.testing import CliRunner

    from app.cli import app

    bad = tmp_path / "bad.json"
    bad.write_text("{}")
    args = ["eval", "extraction", "--no-save", "--cases"]
    result = CliRunner().invoke(app, [*args, str(bad)])
    assert result.exit_code == 2 and "cannot load cases" in result.output
    missing = CliRunner().invoke(app, [*args, str(tmp_path / "none.json")])
    assert missing.exit_code == 2
