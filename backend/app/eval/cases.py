import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.enums import Medium


class ItemRef(BaseModel):
    title: str | None = None
    qid: str | None = None
    id: int | None = None
    medium: str | None = None
    year: int | None = None
    creator: str | None = None

    @model_validator(mode="after")
    def _has_key(self):
        if not (self.title or self.qid or self.id):
            raise ValueError("an item reference needs a title, qid or id")
        return self


class RetrievalCase(BaseModel):
    id: str
    liked: list[ItemRef] = Field(min_length=1)
    disliked: list[ItemRef] = []
    target_medium: Medium
    expected: list[ItemRef] = Field(min_length=1)
    note: str | None = None


class ExtractionCase(BaseModel):
    id: str
    message: str
    liked: list[str]
    disliked: list[str] = []
    target_media: list[Medium] = []
    language: Literal["en", "ru"] = "en"
    medium_hints: dict[str, Medium] = {}
    english_titles: dict[str, str] = {}


class BaselineQuery(BaseModel):
    id: str
    message: str


def load_cases[T: BaseModel](path: str | Path, model: type[T]) -> list[T]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"{path} must contain a JSON array")
    cases = [model.model_validate(entry) for entry in raw]
    ids = [c.id for c in cases]  # type: ignore[attr-defined]
    if len(set(ids)) != len(ids):
        raise ValueError(f"{path} contains duplicate case ids")
    return cases
