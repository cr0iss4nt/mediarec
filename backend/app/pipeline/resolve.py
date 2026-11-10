from dataclasses import dataclass, field
from typing import Literal

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings
from app.text import normalize_title


@dataclass
class Mention:
    title: str
    title_en: str | None = None
    medium_hint: str | None = None
    creator_hint: str | None = None
    year_hint: int | None = None


@dataclass
class Candidate:
    item_id: int
    title: str
    medium: str
    item_type: str
    year: int | None
    creators: list
    sim: float
    score: float = 0.0


@dataclass
class Resolution:
    status: Literal["resolved", "ambiguous", "not_found"]
    item_id: int | None = None
    candidates: list[Candidate] = field(default_factory=list)


_SQL = text(
    """
    SELECT i.id, i.title, i.medium, i.item_type, i.year, i.creators, i.popularity_pct,
           MAX(similarity(t.title_norm, :q)) AS sim
    FROM item_titles t JOIN items i ON i.id = t.item_id
    WHERE t.title_norm % :q
    GROUP BY i.id
    ORDER BY sim DESC
    LIMIT :n
    """
)


async def find_candidates(
    session: AsyncSession, mention: Mention, settings: Settings, limit: int = 15
) -> list[Candidate]:
    await session.execute(
        text("SELECT set_config('pg_trgm.similarity_threshold', :v, true)"),
        {"v": str(settings.resolve_min_sim)},
    )
    keys = [k for k in (mention.title, mention.title_en) if k]
    best: dict[int, Candidate] = {}
    for key in dict.fromkeys(normalize_title(k) for k in keys):
        if not key:
            continue
        for row in (await session.execute(_SQL, {"q": key, "n": limit})).mappings():
            cand = Candidate(
                item_id=row["id"],
                title=row["title"],
                medium=row["medium"],
                item_type=row["item_type"],
                year=row["year"],
                creators=row["creators"] or [],
                sim=float(row["sim"]),
                score=float(row["sim"]) + 0.05 * float(row["popularity_pct"] or 0),
            )
            if cand.item_id not in best or cand.sim > best[cand.item_id].sim:
                best[cand.item_id] = cand
    for c in best.values():
        c.score += hint_bonus(c, mention, settings.resolve_hint_bonus)
    return sorted(best.values(), key=lambda c: -c.score)


def hint_bonus(c: Candidate, m: Mention, bonus: float) -> float:
    total = 0.0
    if m.medium_hint and m.medium_hint in (c.medium, c.item_type):
        total += bonus
    if m.year_hint and c.year == m.year_hint:
        total += bonus
    if m.creator_hint:
        hint = normalize_title(m.creator_hint)
        if any(hint in normalize_title(str(x)) for x in c.creators):
            total += bonus
    return total


def decide(cands: list[Candidate], settings: Settings) -> Resolution:
    cands = [c for c in cands if c.sim >= settings.resolve_min_sim]
    if not cands:
        return Resolution("not_found")
    if len(cands) == 1 or cands[0].score - cands[1].score >= settings.resolve_margin:
        return Resolution("resolved", cands[0].item_id, cands[:1])
    close = [c for c in cands if cands[0].score - c.score < settings.resolve_margin]
    return Resolution("ambiguous", None, close)


async def resolve(session: AsyncSession, mention: Mention, settings: Settings) -> Resolution:
    return decide(await find_candidates(session, mention, settings), settings)
