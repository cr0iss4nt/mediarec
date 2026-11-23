import json
from typing import Any

from app.models import Item

LANG_NAME = {"en": "English", "ru": "Russian"}

SYSTEM = """You select and explain recommendations.
You receive the user's liked works and candidate works with metadata, grouped by id.
You may also receive requested genres, tropes, and moods. Treat these as direct user preferences, prioritize candidates whose metadata matches them, and do not claim a match when the supplied metadata does not support it.
Pick the best candidates (at most the requested number per medium) and give each a one or two sentence reason in {language}.
Use only facts present in the supplied metadata. Do not add plot details, awards, creators or any fact that is not in the metadata.
Output JSON only: {{"results":[{{"id":<candidate id>,"reason":"<text>"}}]}}. Use only candidate ids from the input."""


def candidate_view(item: Item) -> dict[str, Any]:
    view: dict[str, Any] = {
        "id": item.id,
        "medium": item.medium,
        "title": item.title,
        "year": item.year,
        "creators": item.creators[:3],
        "tags": [str(t) for t in item.tags[:8]],
        "synopsis": (item.synopsis or "")[:300],
    }
    if item.profile:
        view["themes"] = item.profile.themes
        view["moods"] = item.profile.moods
    return view


def build_prompt(
    liked: list[Item],
    candidates: dict[str, list[Item]],
    language: str,
    per_medium: int,
    preferences: dict[str, list[str]] | None = None,
) -> tuple[str, str]:
    system = SYSTEM.format(language=LANG_NAME.get(language, "English"))
    payload = {
        "max_per_medium": per_medium,
        "requested_preferences": preferences or {},
        "liked": [candidate_view(i) for i in liked],
        "candidates": {m: [candidate_view(i) for i in items] for m, items in candidates.items()},
    }
    return system, json.dumps(payload, ensure_ascii=False)


def validate_results(
    raw: dict[str, Any], allowed: dict[int, Item], per_medium: int
) -> dict[int, str]:
    out: dict[int, str] = {}
    counts: dict[str, int] = {}
    for entry in raw.get("results", []) if isinstance(raw.get("results"), list) else []:
        if not isinstance(entry, dict):
            continue
        cid, reason = entry.get("id"), entry.get("reason")
        if not isinstance(cid, int) or cid not in allowed or cid in out:
            continue
        if not isinstance(reason, str) or not reason.strip():
            continue
        medium = allowed[cid].medium
        if counts.get(medium, 0) >= per_medium:
            continue
        counts[medium] = counts.get(medium, 0) + 1
        out[cid] = reason.strip()
    return out


def fallback_reason(language: str, liked_titles: list[str], item: Item) -> str:
    names = ", ".join(liked_titles[:3])
    if language == "ru":
        return f"Похоже на: {names}"
    shared = ""
    if item.profile and item.profile.themes:
        shared = f" (themes: {', '.join(item.profile.themes[:3])})"
    return f"Similar to {names}{shared}"
