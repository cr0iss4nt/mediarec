import re
from typing import Any

from app.ingest import wikidata as wd
from app.pipeline.resolve import Mention
from app.text import normalize_title

_CYRILLIC = re.compile(r"[\u0400-\u04FF]")

CLASS_MEDIUM: dict[str, str] = {
    wd.FILM: "screen",
    wd.TV_SERIES: "screen",
    "Q63952888": "anime",
    "Q20650540": "anime",
    "Q8261": "book",
    "Q7725634": "book",
    "Q571": "book",
    "Q49084": "book",
    "Q7889": "game",
    "Q482994": "music",
    "Q215380": "music",
    "Q21198342": "manga",
    "Q8274": "manga",
}
MUSICIAN_OCCUPATIONS = {"Q177220", "Q639669"}
HUMAN = "Q5"


def has_cyrillic(text: str) -> bool:
    return bool(_CYRILLIC.search(text))


def _claim_values(entity: dict[str, Any], prop: str) -> set[str]:
    out = set()
    for claim in entity.get("claims", {}).get(prop, []):
        try:
            out.add(claim["mainsnak"]["datavalue"]["value"]["id"])
        except (KeyError, TypeError):
            continue
    return out


def creative_medium(entity: dict[str, Any]) -> str | None:
    classes = _claim_values(entity, "P31")
    for cls in classes:
        if cls in CLASS_MEDIUM:
            return CLASS_MEDIUM[cls]
    if HUMAN in classes and _claim_values(entity, "P106") & MUSICIAN_OCCUPATIONS:
        return "music"
    return None


def _medium_ok(medium: str, hint: str | None) -> bool:
    if hint is None or hint == medium:
        return True
    return hint == "anime" and medium == "screen"


def pick_translation(
    entities: dict[str, Any], order: list[str], mention: Mention, min_ratio: float
) -> str | None:
    from app.pipeline.lookup import ratio

    for qid in order:
        ent = entities.get(qid)
        if not ent:
            continue
        labels = ent.get("labels", {})
        english = labels.get("en", {}).get("value")
        original = labels.get("ru", {}).get("value")
        medium = creative_medium(ent)
        if not english or not original or medium is None:
            continue
        if not _medium_ok(medium, mention.medium_hint):
            continue
        if ratio(mention.title, original) < min_ratio:
            continue
        return english
    return None


def same_title(a: str | None, b: str | None) -> bool:
    return bool(a and b and normalize_title(a) == normalize_title(b))
