import json
from dataclasses import dataclass
from pathlib import Path

from app.config import Settings


@dataclass(frozen=True)
class Vocab:
    version: int
    themes: list[str]
    moods: list[str]


def load_vocab(settings: Settings) -> Vocab:
    path = Path(settings.vocab_dir) / f"vocab_v{settings.vocab_version}.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    if data["version"] != settings.vocab_version:
        raise ValueError(f"{path} declares version {data['version']}")
    return Vocab(data["version"], list(data["themes"]), list(data["moods"]))
