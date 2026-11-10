from dataclasses import dataclass, field


@dataclass
class SourceHit:
    key: str
    title: str
    names: list[str]
    year: int | None = None
    creators: list[str] = field(default_factory=list)
    synopsis: str | None = None
    tags: list[str] = field(default_factory=list)
    url: str = ""
    weight: float = 0.0
