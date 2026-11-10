from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from app.enums import JobKind

Source = Literal["openlibrary", "jikan", "musicbrainz", "igdb", "wikidata", "local"]


class JobCreate(BaseModel):
    source: Source
    kind: JobKind
    params: dict[str, Any] = {}


class JobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    source: str
    kind: str
    status: str
    params: dict[str, Any]
    cursor: dict[str, Any] | None
    error: str | None
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    stats: dict[str, Any]


class TitleOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    title: str
    lang: str | None
    is_primary: bool


class SourceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    source: str
    source_id: str
    fetched_at: datetime
    expires_at: datetime | None
    license: str | None
    attribution: str | None


class ProfileOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    themes: list[str]
    moods: list[str]
    model: str
    vocab_version: int


class ItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    medium: str
    item_type: str
    title: str
    year: int | None
    creators: list[Any]
    synopsis: str | None
    tags: list[Any]
    popularity_raw: float | None
    popularity_pct: float | None
    cover_url: str | None
    wikidata_qid: str | None
    adaptation_of: int | None
    status: str
    titles: list[TitleOut]
    sources: list[SourceOut]
    profile: ProfileOut | None


class QueryLogOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    trace_id: str
    ts: datetime
    input: dict[str, Any]
    parsed: dict[str, Any] | None
    resolved: dict[str, Any] | None
    candidates: dict[str, Any] | None
    output: dict[str, Any] | None
    timings: dict[str, Any] | None
    token_usage: dict[str, Any] | None


class ItemBrief(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    medium: str
    item_type: str
    year: int | None
    status: str
    popularity_pct: float | None


class ProfileRow(BaseModel):
    id: int
    title: str
    medium: str
    synopsis: str | None
    themes: list[str]
    moods: list[str]
    model: str
    vocab_version: int


class ProfilePage(BaseModel):
    total: int
    rows: list[ProfileRow]


class StatsOut(BaseModel):
    items: list[dict[str, Any]]
    jobs: list[dict[str, Any]]
    profiles: int
    indexed: int
    query_logs: int
