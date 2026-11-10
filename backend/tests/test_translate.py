import httpx
from test_lookup import run_find
from test_lookup_sources import install, jikan_entry

from app.eval.cases import ExtractionCase
from app.eval.extraction import aggregate, score_extraction
from app.pipeline.extract import Extraction
from app.pipeline.resolve import Mention
from app.pipeline.translate import creative_medium, has_cyrillic, pick_translation


def ent(qid, ru, en, cls=None, occupation=None):
    claims = {}
    if cls:
        claims["P31"] = [{"mainsnak": {"datavalue": {"value": {"id": cls}}}}]
    if occupation:
        claims["P106"] = [{"mainsnak": {"datavalue": {"value": {"id": occupation}}}}]
    labels = {}
    if ru:
        labels["ru"] = {"value": ru}
    if en:
        labels["en"] = {"value": en}
    return {"id": qid, "labels": labels, "claims": claims}


def wd_handler(entities, calls=None):
    def h(req):
        if calls is not None:
            calls.append(req.url.params["action"])
        if req.url.params["action"] == "wbsearchentities":
            return httpx.Response(200, json={"search": [{"id": q} for q in entities]})
        return httpx.Response(200, json={"entities": entities})

    return h


AOT = {
    "Q1": ent("Q1", "Атака титанов", "Attack on Titan (person)", cls="Q5"),
    "Q2": ent("Q2", "Атака титанов", "Attack on Titan", cls="Q63952888"),
}


def test_helpers():
    assert has_cyrillic("Дюна") and not has_cyrillic("Dune") and has_cyrillic("Ёжик 2")
    assert creative_medium(ent("Q", "a", "b", cls="Q5", occupation="Q177220")) == "music"
    assert creative_medium(ent("Q", "a", "b", cls="Q5")) is None
    assert creative_medium(ent("Q", "a", "b", cls="Q8261")) == "book"


def test_pick_translation_filters_by_class_hint_and_ratio():
    m = Mention("Атака титанов", medium_hint="anime")
    assert pick_translation(AOT, ["Q1", "Q2"], m, 0.85) == "Attack on Titan"
    assert (
        pick_translation(AOT, ["Q1", "Q2"], Mention("Атака титанов", medium_hint="book"), 0.85)
        is None
    )
    assert pick_translation(AOT, ["Q2"], Mention("Совсем другое"), 0.85) is None
    assert (
        pick_translation(
            {"Q3": ent("Q3", "Дюна", None, cls="Q8261")}, ["Q3"], Mention("Дюна"), 0.85
        )
        is None
    )


async def test_cyrillic_title_is_translated_before_the_source_search(monkeypatch):
    seen = {}

    def jk(req):
        seen["q"] = req.url.params["q"]
        return httpx.Response(
            200,
            json={
                "data": [jikan_entry(title="Shingeki no Kyojin", title_english="Attack on Titan")]
            },
        )

    lk = install(monkeypatch, jikan_h=jk, wd_h=wd_handler(AOT))
    events = await run_find(lk, Mention("Атака титанов", medium_hint="anime"))
    assert seen["q"] == "Attack on Titan"
    assert [e for e in events if e[0] == "searching"] == [
        ("searching", "wikidata"),
        ("searching", "jikan"),
    ]
    assert events[-1][1].source == "jikan"


async def test_latin_title_makes_no_translation_request(monkeypatch):
    calls = []
    lk = install(
        monkeypatch,
        jikan_h=lambda r: httpx.Response(200, json={"data": [jikan_entry()]}),
        wd_h=wd_handler(AOT, calls),
    )
    await run_find(lk, Mention("Cowboy Bebop", medium_hint="anime"))
    assert calls == []


async def test_wrong_title_en_is_retried_with_the_wikidata_title(monkeypatch):
    queries = []

    def jk(req):
        queries.append(req.url.params["q"])
        if req.url.params["q"] == "Titan Attack":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(
            200,
            json={
                "data": [jikan_entry(title="Shingeki no Kyojin", title_english="Attack on Titan")]
            },
        )

    calls = []
    lk = install(monkeypatch, jikan_h=jk, wd_h=wd_handler(AOT, calls))
    events = await run_find(
        lk, Mention("Атака титанов", title_en="Titan Attack", medium_hint="anime")
    )
    assert queries == ["Titan Attack", "Attack on Titan"]
    assert [e for e in events if e[0] == "searching"] == [
        ("searching", "jikan"),
        ("searching", "wikidata"),
    ]
    assert events[-1][1].title == "Attack on Titan"
    assert calls.count("wbsearchentities") == 1


async def test_no_retry_when_translation_matches_title_en(monkeypatch):
    queries = []

    def jk(req):
        queries.append(req.url.params["q"])
        return httpx.Response(200, json={"data": []})

    lk = install(monkeypatch, jikan_h=jk, wd_h=wd_handler(AOT))
    events = await run_find(
        lk, Mention("Атака титанов", title_en="Attack on Titan", medium_hint="anime")
    )
    assert queries == ["Attack on Titan"] and events[-1] == ("result", None)


async def test_translation_failure_falls_back_to_the_original_title(monkeypatch):
    queries = []

    def jk(req):
        queries.append(req.url.params["q"])
        return httpx.Response(200, json={"data": []})

    lk = install(monkeypatch, jikan_h=jk, wd_h=lambda r: httpx.Response(400))
    events = await run_find(lk, Mention("Атака титанов", medium_hint="anime"))
    assert queries == ["Атака титанов"] and events[-1] == ("result", None)


def test_title_en_accuracy_metric():
    case = ExtractionCase(
        id="x",
        message="m",
        liked=["Дюна"],
        language="ru",
        english_titles={"Дюна": "Dune"},
    )
    good = Extraction.model_validate(
        {"liked": [{"title": "Дюна", "title_en": "dune"}], "language": "ru"}
    )
    bad = Extraction.model_validate({"liked": [{"title": "Дюна"}], "language": "ru"})
    assert score_extraction(case, good)["title_en_acc"] == 1.0
    assert score_extraction(case, bad)["title_en_acc"] == 0.0
    assert score_extraction(case, None)["title_en_acc"] == 0.0
    plain = ExtractionCase(id="y", message="m", liked=["A"])
    assert score_extraction(plain, bad)["title_en_acc"] is None
    assert (
        aggregate([score_extraction(case, good), score_extraction(plain, bad)])["title_en_acc"]
        == 1.0
    )
