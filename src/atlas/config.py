from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ATLAS_", env_file=".env", extra="ignore")

    database_url: str = "postgresql://atlas:atlas@localhost:5433/atlas"

    # local:<model>, openai:<model> or hashing. see atlas.embedding.get_embedder
    embedder: str = "local:BAAI/bge-small-en-v1.5"
    # only used by openai:<model>. any server with the same API works
    embedding_base_url: str = "https://api.openai.com/v1"
    embedding_api_key: str | None = None

    # the Claude model that writes answers, and how hard it thinks (low, medium,
    # high, ...). leaving effort empty uses the model's own default
    answer_model: str = "claude-opus-5-5"
    answer_effort: str | None = None
    # read under the name the Anthropic SDK uses, so one line in .env is enough
    anthropic_api_key: str | None = Field(
        default=None, validation_alias=AliasChoices("ANTHROPIC_API_KEY", "ATLAS_ANTHROPIC_API_KEY")
    )
    # questions whose closest chunk is further away than this get no answer.
    # empty picks the value tuned for the embedder, see atlas.answer.pipeline
    min_similarity: float | None = None

    # `atlas serve`. origins a browser may call the API from, for a web UI
    # served from somewhere else: ATLAS_CORS_ORIGINS='["http://localhost:5173"]'
    cors_origins: list[str] = []
    # database connections kept for requests. each request holds one while it runs
    api_pool_size: int = 8
    # the built web UI (`npm run build` in web/). served at / when it is there
    web_dir: Path = Path("web/dist")
    # whether the API may add, refresh and remove repositories. even when it may,
    # only requests from this machine are let through
    manage_repos: bool = True
    # where repositories added by git URL are cloned to
    clone_dir: Path = Path(".atlas/repos")


@lru_cache
def get_settings() -> Settings:
    return Settings()
