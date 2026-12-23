"""Application settings, read once from the environment (or a local .env file)."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent
Mode = Literal["live", "demo"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore", env_ignore_empty=True)

    anthropic_api_key: SecretStr | None = None
    anthropic_model: str = "claude-opus-5-6"
    agent_mode: Literal["auto", "live", "demo"] = "auto"
    live_requests_per_hour: int = Field(default=60, ge=1)
    # Postgres, with a login that can only read. Without it the app uses the SQLite file below.
    database_url: SecretStr | None = None
    database_path: Path = ROOT / "data" / "mersey_freight.db"

    @property
    def mode(self) -> Mode:
        """Live needs a key, unless AGENT_MODE=live delegates credential lookup to the SDK."""
        if self.agent_mode == "auto":
            return "live" if self.anthropic_api_key else "demo"
        return self.agent_mode


@lru_cache
def get_settings() -> Settings:
    return Settings()
