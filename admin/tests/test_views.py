import pytest

import views


def test_parse_params():
    assert views.parse_params("") == {}
    assert views.parse_params('{"kind": "game", "limit": 10}') == {"kind": "game", "limit": 10}
    with pytest.raises(ValueError, match="valid JSON"):
        views.parse_params("{kind}")
    with pytest.raises(ValueError, match="object"):
        views.parse_params("[1]")


def test_job_rows_and_active_ids():
    jobs = [
        {
            "id": 1,
            "source": "local",
            "kind": "noop",
            "status": "running",
            "stats": {"a": 1},
            "error": None,
        },
        {"id": 2, "source": "local", "kind": "noop", "status": "done", "stats": {}, "error": "x"},
        {
            "id": 3,
            "source": "local",
            "kind": "noop",
            "status": "cancel_requested",
            "stats": {},
            "error": None,
        },
    ]
    rows = views.job_rows(jobs)
    assert rows[0]["stats"] == '{"a": 1}' and rows[1]["error"] == "x" and rows[0]["error"] == ""
    assert views.active_job_ids(jobs) == [1, 3]


def test_item_status_table():
    items = [
        {"item_type": "book", "status": "indexed", "count": 3},
        {"item_type": "book", "status": "pending", "count": 1},
        {"item_type": "game", "status": "indexed", "count": 2},
    ]
    assert views.item_status_table(items) == {
        "book": {"indexed": 3, "pending": 1},
        "game": {"indexed": 2},
    }


def test_event_and_resolution_rows():
    events = [
        {"event": "status", "data": {"stage": "parsing", "code": "parsing.extracting"}},
        {
            "event": "status",
            "data": {"stage": "lookup", "code": "lookup.found", "params": {"title": "Дюна"}},
        },
        {"event": "error", "data": {"code": "no_items", "trace_id": "t"}},
    ]
    rows = views.event_rows(events)
    assert rows[1]["params"] == '{"title": "Дюна"}' and rows[2]["code"] == "no_items"
    resolved = {
        "liked": [{"title": "A", "status": "resolved"}],
        "disliked": [{"title": "B", "status": "not_found"}],
    }
    assert views.resolved_rows(resolved) == [
        {"kind": "liked", "title": "A", "status": "resolved"},
        {"kind": "disliked", "title": "B", "status": "not_found"},
    ]
    assert views.resolved_rows(None) == []


def test_candidate_and_output_rows():
    out = {"items": [{"id": 2, "medium": "screen", "title": "T", "year": 1999, "reason": "r"}]}
    assert views.chosen_ids(out) == {2} and views.chosen_ids(None) == set()
    rows = views.candidate_rows(
        [{"id": 1, "title": "A", "score": 0.5}, {"id": 2, "score": 0.4}], {2}
    )
    assert [(r["rank"], r["in_result"]) for r in rows] == [(1, False), (2, True)]
    assert views.output_rows(out)[0]["reason"] == "r"


def test_theme_counts_and_log_label():
    rows = [{"themes": ["a", "b"]}, {"themes": ["a"]}]
    assert views.theme_counts(rows, "themes") == {"a": 2, "b": 1}
    label = views.log_label(
        {"ts": "2026-11-06T10:11:12.5+00:00", "input": {"message": "hello\n  world " * 20}}
    )
    assert (
        label.startswith("2026-11-06T10:11:12") and len(label) <= 19 + 2 + 70 and "\n" not in label
    )


def test_log_views_and_check_counts():
    logs = [
        {
            "ts": "2026-11-06T10:00:01.123456+00:00",
            "level": "ERROR",
            "process": "api",
            "logger": "x",
            "trace_id": "t",
            "job_id": None,
            "message": "m",
            "exc_text": "tb",
        },
        {
            "ts": "2026-11-06T10:00:00.000000+00:00",
            "level": "WARNING",
            "process": "worker",
            "logger": "y",
            "trace_id": None,
            "job_id": 3,
            "message": "n",
            "exc_text": None,
        },
    ]
    rows = views.log_rows(logs)
    assert (
        rows[0]["time"] == "2026-11-06T10:00:01.123"
        and rows[1]["trace"] == ""
        and rows[1]["job"] == 3
    )
    assert [e["message"] for e in views.logs_with_traceback(logs)] == ["m"]
    assert views.check_counts([{"status": "ok"}, {"status": "fail"}, {"status": "ok"}]) == {
        "ok": 2,
        "warn": 0,
        "fail": 1,
    }
