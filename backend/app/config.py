from functools import lru_cache
from typing import Annotated

from pydantic import field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(".env", "../.env"), extra="ignore")

    database_url: str
    qdrant_url: str = "http://localhost:6333"
    qdrant_collection: str = "items"
    embed_dim: int = 1024

    ollama_base_url: str = "http://localhost:11434"
    ollama_llm_model: str = "gemma4:e4b"
    ollama_embed_model: str = "bge-m3"
    ollama_num_ctx: int = 8192
    ollama_think: bool | None = None
    ollama_timeout_s: float = 300
    ollama_max_output_tokens: int = 600

    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    openrouter_models: Annotated[list[str], NoDecode] = ["openrouter/free"]
    openrouter_max_output_tokens: int = 1500

    admin_token: str
    cors_origins: Annotated[list[str], NoDecode] = []

    log_level: str = "INFO"
    log_format: str = "text"
    log_db_level: str = "WARNING"
    log_payload_chars: int = 600
    slow_query_s: float = 20

    rate_limit_per_minute: int = 20
    log_retention_days: int = 30
    housekeeping_interval_s: float = 3600
    refresh_after_days: int = 30
    sync_payload_after_ingest: bool = True
    trust_forwarded_for: bool = False

    retrieval_strategy: str = "best_score"
    candidates_per_medium: int = 50
    rerank_candidates_per_medium: int = 8
    mmr_lambda: float = 0.7
    min_popularity_pct: float = 0.2
    max_lookups_per_request: int = 3
    results_per_medium: int = 5
    max_message_chars: int = 2000
    max_history_messages: int = 4
    max_clarification_rounds: int = 3
    max_items_per_list: int = 8
    lookup_min_ratio: float = 0.85
    resolve_min_sim: float = 0.35
    resolve_margin: float = 0.1
    resolve_hint_bonus: float = 0.1
    sse_keepalive_s: float = 15

    eval_dir: str = "eval"
    catalog_target_per_type: int = 5000
    min_tags_for_index: int = 3
    worker_poll_interval_s: float = 3
    min_synopsis_chars: int = 80
    profile_enabled: bool = True
    profile_max_themes: int = 5
    profile_max_moods: int = 3
    profile_synopsis_chars: int = 3000
    embed_batch_size: int = 16
    embed_max_chars: int = 6000
    vocab_dir: str = "vocab"
    vocab_version: int = 1

    contact_email: str = "you@example.com"
    openlibrary_rps: float = 1
    openlibrary_sort: str = "readinglog"
    openlibrary_min_readinglog: int = 100
    openlibrary_base_url: str = "https://openlibrary.org"
    jikan_base_url: str = "https://api.jikan.moe/v4"
    jikan_rps: float = 1
    musicbrainz_base_url: str = "https://musicbrainz.org/ws/2"
    musicbrainz_rps: float = 1
    igdb_client_id: str = ""
    igdb_client_secret: str = ""
    igdb_rps: float = 4
    igdb_base_url: str = "https://api.igdb.com/v4"
    twitch_base_url: str = "https://id.twitch.tv"
    wikidata_rps: float = 5
    wikidata_api_rps: float = 1
    wikidata_wikipedia_rps: float = 1
    wikidata_sparql_url: str = "https://query.wikidata.org/sparql"
    wikidata_api_url: str = "https://www.wikidata.org/w/api.php"
    wikipedia_rest_url: str = "https://en.wikipedia.org/api/rest_v1"
    wikidata_min_sitelinks: int = 30

    @field_validator("openrouter_models", "cors_origins", mode="before")
    @classmethod
    def _split_csv(cls, v):
        if isinstance(v, str):
            return [p.strip() for p in v.split(",") if p.strip()]
        return v

    @field_validator("ollama_think", mode="before")
    @classmethod
    def _empty_to_none(cls, v):
        return None if v == "" else v

    @field_validator("retrieval_strategy")
    @classmethod
    def _strategy(cls, v):
        if v not in {"best_score", "average_vector"}:
            raise ValueError("retrieval_strategy must be best_score or average_vector")
        return v

    @property
    def user_agent(self) -> str:
        return f"cross-medium-recommender/0.1 ({self.contact_email})"


@lru_cache
def get_settings() -> Settings:
    return Settings()
