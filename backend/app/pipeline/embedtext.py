from app.models import Item, ItemProfile


def build_embed_text(item: Item, profile: ItemProfile | None, max_chars: int) -> str:
    parts: list[str] = []
    if item.synopsis:
        parts.append(item.synopsis.strip()[:max_chars])
    if item.tags:
        parts.append("Tags: " + ", ".join(str(t) for t in item.tags))
    if profile is not None:
        if profile.themes:
            parts.append("Themes: " + ", ".join(profile.themes))
        if profile.moods:
            parts.append("Moods: " + ", ".join(profile.moods))
    return "\n".join(parts)
