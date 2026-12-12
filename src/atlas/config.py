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
    # the path the site serves Atlas under, such as /atlas for example.com/atlas.
    # requests under it have it taken off. build the UI for the same path
    base_path: str = ""
    # when set, every request must carry it in X-Atlas-Proxy. the proxy in front
    # adds it, so nobody can reach the server around the proxy and its limits
    proxy_secret: str | None = None

    # a public demo: questions are limited and paid for once, and repositories
    # cannot be added or removed. the settings below only apply with it on
    demo: bool = False
    # dollars a day of questions may cost. resets at midnight UTC
    daily_budget: float = 1.0
    # questions one visitor may send to the model
    asks_per_hour: int = 5
    asks_per_day: int = 20
    # model calls one question may make. 2 keeps fetching missing code but
    # gives up the repair when the fetch already took the second call
    max_model_calls: int = 2
    demo_question_chars: int = 300
    # visitors adding public GitHub repositories. 0 turns it off
    demo_adds_per_day: int = 2
    # GitHub's size for the repo, history included
    demo_max_repo_mb: int = 50
    demo_max_files: int = 1000
    # an added repo is removed this long after the last visitor added it
    demo_repo_hours: int = 24
    # added repos kept at once, across all visitors
    demo_max_repos: int = 20
    # Cloudflare Turnstile. the site key is public and goes to the page, the
    # secret stays here. with both set, a question that calls the model and a
    # repo add need a token that shows a person is there
    turnstile_site_key: str | None = None
    turnstile_secret: str | None = None
    # header that names the visitor's address when a proxy sits in front, such
    # as CF-Connecting-IP behind Cloudflare. only set it when the server cannot
    # be reached except through that proxy, since anyone can send the header
    client_ip_header: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
