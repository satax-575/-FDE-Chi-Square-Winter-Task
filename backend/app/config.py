from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "sqlite+aiosqlite:///./dev.db"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"
    groq_api_key: str = ""
    groq_model: str = "openai/gpt-oss-20b"
    llm_rpm: int = 12
    llm_rpd_cap: int = 0
    enrich_concurrency: int = 5
    max_stored_leads: int = 2000
    allow_private_targets: bool = False
    port: int = 8000


@lru_cache
def get_settings() -> Settings:
    return Settings()
