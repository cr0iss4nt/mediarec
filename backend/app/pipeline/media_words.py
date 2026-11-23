import re
from collections.abc import Iterable

from app.enums import Medium

_WORDS: dict[Medium, str] = {
    Medium.BOOK: r"books?|novels?|novellas?|short stories|книг(?:а|и|у|е|ой|ам|ами|ах)?|роман(?:ы|а|у|ов|е|ом|ах|ами)?",
    Medium.SCREEN: (
        r"movies?|films?|cinema|tv|television|tv series|tv shows?|sitcoms?|cartoons?"
        r"|фильм\w*|кино|сериал\w*|мультфильм\w*|мультсериал\w*"
    ),
    Medium.ANIME: r"anime|аниме",
    Medium.MANGA: r"manga|manhwa|manhua|манг(?:а|и|е|у|ой|ам|ами)?",
    Medium.MUSIC: (
        r"music|songs?|albums?|bands?|artists?|singers?|musicians?|tracks?|playlists?"
        r"|музык\w*|песн\w*|альбом\w*|исполнител\w*|певц\w*|певиц\w*"
    ),
    Medium.GAME: r"games?|video games?|gaming|игр(?:а|ы|у|е|ой|ам|ами|ах)?|поигра\w*",
}

_PATTERNS = {m: re.compile(rf"(?<!\w)(?:{w})(?!\w)", re.IGNORECASE) for m, w in _WORDS.items()}
_ANY = "|".join(f"(?:{w})" for w in _WORDS.values())
_MARK = "\u00a7"

_BEFORE_TITLE = re.compile(
    rf"(?<!\w)(?:{_ANY})(?!\w)\s+(?:(?:called|named|titled|под названием|называется)\s+)?[«\"“']?{_MARK}",
    re.IGNORECASE,
)

_AFTER_TITLE = re.compile(
    rf"{_MARK}[»\"”']?\s*[(\[]\s*(?:the\s+)?(?:{_ANY})\s*[)\]]", re.IGNORECASE
)
_NEGATION = re.compile(
    r"(?<!\w)(?:not|no|except|excluding|without|кроме|без|не)\s+(?:\w+\s+)?$", re.IGNORECASE
)


def _strip_titles(message: str, titles: Iterable[str]) -> str:
    text = message
    for title in sorted({t.strip() for t in titles if t and t.strip()}, key=len, reverse=True):
        text = re.sub(re.escape(title), _MARK, text, flags=re.IGNORECASE)
    text = _BEFORE_TITLE.sub(_MARK, text)
    return _AFTER_TITLE.sub(_MARK, text)


def detect(message: str, titles: Iterable[str] = ()) -> tuple[list[Medium], list[Medium]]:
    text = _strip_titles(message, titles)
    positive: list[Medium] = []
    negated: list[Medium] = []
    for medium, pattern in _PATTERNS.items():
        for match in pattern.finditer(text):
            bucket = negated if _NEGATION.search(text[max(0, match.start() - 24) : match.start()]) else positive
            if medium not in bucket:
                bucket.append(medium)
    return positive, [m for m in negated if m not in positive]


def ground_targets(
    message: str,
    titles: Iterable[str],
    model_targets: list[Medium],
    liked_hints: set[Medium],
) -> list[Medium]:
    positive, negated = detect(message, titles)
    if positive:
        kept = [m for m in model_targets if m in positive]
        return kept or [m for m in positive if m not in liked_hints] or positive
    if negated:
        return [m for m in (model_targets or list(Medium)) if m not in negated]
    return list(model_targets)
