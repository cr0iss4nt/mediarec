import pytest

from app.config import get_settings
from app.enums import Medium
from app.pipeline.extract import extract
from app.pipeline.media_words import detect, ground_targets

B, S, A, M, MU, G = (
    Medium.BOOK, Medium.SCREEN, Medium.ANIME, Medium.MANGA, Medium.MUSIC, Medium.GAME,
)
ALL = list(Medium)


@pytest.mark.parametrize(
    ("message", "titles", "model", "hints", "expected"),
    [
        ("which books do you recommend", [], [], set(), [B]),
        ("which books do you recommend", [], ALL, set(), [B]),
        ("I read Flowers for Algernon, recommend movies", ["Flowers for Algernon"], [], {B}, [S]),
        ("I read the book Dune, recommend movies", ["Dune"], [], set(), [S]),
        ("I read Dune (book), recommend films", ["Dune"], [], set(), [S]),
        ("I read Dune, recommend more books", ["Dune"], [], {B}, [B]),
        ("I liked Game of Thrones, recommend books", ["Game of Thrones"], [], set(), [B]),
        ("I liked Game of Thrones, recommend books", ["Game of Thrones"], [G, B], set(), [B]),
        ("books and games please", [], [B, G, MU], set(), [B, G]),
        ("movies about books", [], [S], set(), [S]),
        ("Хочу фильмы и аниме", [], [], set(), [S, A]),
        ("Я прочитал «Мастер и Маргарита», посоветуй сериалы", ["Мастер и Маргарита"], [], {B}, [S]),
        ("Мне понравилась игра Hollow Knight, посоветуй книги", ["Hollow Knight"], [], set(), [B]),
        ("Мне понравился Hades, посоветуй игры", ["Hades"], [], set(), [G]),
        ("recommend something like Hades, but not games", ["Hades"], [], set(), [B, S, A, M, MU]),
        ("посоветуй что-нибудь как Hades, кроме игр", ["Hades"], [], set(), [B, S, A, M, MU]),
        ("recommend something to watch", [], [S], set(), [S]),
        ("recommend something like Dune", ["Dune"], [G, B], set(), [G, B]),
        ("recommend something like Dune", ["Dune"], [], set(), []),
    ],
)
def test_ground_targets(message, titles, model, hints, expected):
    assert ground_targets(message, titles, model, hints) == expected


def test_detect_reports_negated_media_separately():
    assert detect("anime yes, but no movies") == ([A], [S])


class FakeLocal:
    def __init__(self, raw):
        self.raw = raw

    async def chat_json(self, system, user, schema):
        return self.raw


async def test_extract_corrects_overbroad_targets_and_records_it():
    raw = {
        "liked": [{"title": "Hades", "medium_hint": "game"}],
        "disliked": [],
        "target_media": [m.value for m in Medium],
        "language": "en",
    }
    ex, meta = await extract(
        FakeLocal(raw), None, get_settings(), "I liked Hades, which books do you recommend?", []
    )
    assert ex.target_media == [B]
    assert meta["target_guard"] == {"model": [m.value for m in Medium], "final": ["book"]}
    assert meta["escalated"] is False


async def test_extract_leaves_correct_targets_untouched():
    raw = {"liked": [{"title": "Dune"}], "target_media": ["screen"], "language": "en"}
    ex, meta = await extract(FakeLocal(raw), None, get_settings(), "I read Dune, recommend films", [])
    assert ex.target_media == [S]
    assert "target_guard" not in meta
