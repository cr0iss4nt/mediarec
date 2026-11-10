from enum import StrEnum


class Medium(StrEnum):
    BOOK = "book"
    SCREEN = "screen"
    ANIME = "anime"
    MANGA = "manga"
    MUSIC = "music"
    GAME = "game"


class ItemType(StrEnum):
    BOOK = "book"
    MOVIE_TV = "movie_tv"
    ANIME = "anime"
    MANGA = "manga"
    ARTIST = "artist"
    ALBUM = "album"
    GAME = "game"


ITEM_TYPE_MEDIUM: dict[ItemType, Medium] = {
    ItemType.BOOK: Medium.BOOK,
    ItemType.MOVIE_TV: Medium.SCREEN,
    ItemType.ANIME: Medium.ANIME,
    ItemType.MANGA: Medium.MANGA,
    ItemType.ARTIST: Medium.MUSIC,
    ItemType.ALBUM: Medium.MUSIC,
    ItemType.GAME: Medium.GAME,
}


class ItemStatus(StrEnum):
    PENDING = "pending"
    INDEXED = "indexed"
    INSUFFICIENT_TEXT = "insufficient_text"


class JobStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    CANCEL_REQUESTED = "cancel_requested"
    CANCELLED = "cancelled"


class JobKind(StrEnum):
    INGEST = "ingest"
    PROFILE = "profile"
    REINDEX = "reindex"
    REFRESH = "refresh"
    LINK = "link"
    NOOP = "noop"
