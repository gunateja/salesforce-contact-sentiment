"""
Application Configuration
=========================
Centralized settings management using pydantic-settings.
All configuration is loaded from environment variables / .env file.
"""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ─── ArangoDB ─────────────────────────────────────────────
    arango_host: str = "http://localhost:8529"
    arango_root_password: str = "sentiment_root_2024"
    arango_db_name: str = "sentiment_db"
    arango_username: str = "root"

    # ─── OpenAI ───────────────────────────────────────────────
    openai_api_key: str = ""
    openai_embedding_model: str = "text-embedding-3-small"
    openai_chat_model: str = "gpt-4o"

    # ─── Salesforce ───────────────────────────────────────────
    sf_username: str = ""
    sf_password: str = ""
    sf_security_token: str = ""
    sf_domain: str = "login"

    # ─── App Config ───────────────────────────────────────────
    api_token: str = "your-secure-api-token-here"
    chunk_size: int = 1000
    chunk_overlap: int = 200
    embedding_dimensions: int = 1536
    rag_top_k: int = 10
    log_level: str = "INFO"

    # ─── Derived Properties ───────────────────────────────────
    @property
    def arango_collections(self) -> dict:
        """ArangoDB collection names."""
        return {
            "contacts": "contacts",
            "transcripts": "transcripts",
            "emails": "emails",
            "sentiment_results": "sentiment_results",
            "edges": "contact_communications",
        }


@lru_cache()
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()
