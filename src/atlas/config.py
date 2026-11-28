from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="ATLAS_", env_file=".env", extra="ignore")

    database_url: str = "postgresql://atlas:atlas@localhost:5433/atlas"

    # local:<model>, openai:<model> or hashing. see atlas.embedding.get_embedder
    embedder: str = "local:BAAI/bge-small-en-v1.5"
    # only used by openai:<model>. any server with the same API works
    embedding_base_url: str = "https://api.openai.com/v1"
    embedding_api_key: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
