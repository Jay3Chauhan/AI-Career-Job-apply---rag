from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    groq_api_key: str = ""
    groq_models: str = ""  # comma-separated override, e.g. "openai/gpt-oss-20b,openai/gpt-oss-120b"
    google_api_key: str = ""
    openrouter_api_key: str = ""

    ollama_base_url: str = "http://localhost:11434/v1"
    ollama_model: str = "qwen3:1.7b"

    gmail_address: str = ""
    gmail_app_password: str = ""

    common_password: str = "ChangeMe123!"

    linkedin_email: str = ""
    linkedin_password: str = ""
    naukri_email: str = ""
    naukri_password: str = ""
    instahyre_email: str = ""
    instahyre_password: str = ""

    ntfy_topic: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""

    dry_run: bool = True
    headless: bool = False
    dashboard_host: str = "127.0.0.1"
    dashboard_port: int = 8080

    data_dir: Path = Field(default=ROOT / "data")
    config_dir: Path = Field(default=ROOT / "config")
    database_url: str = f"sqlite:///{(ROOT / 'data' / 'jobpilot.db').as_posix()}"

    match_threshold: float = 0.55
    llm_confidence_threshold: float = 0.65
    novnc_url: str = "http://127.0.0.1:6080"

    @property
    def screenshots_dir(self) -> Path:
        path = self.data_dir / "screenshots"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def browser_profile_dir(self) -> Path:
        path = self.data_dir / "browser_profile"
        path.mkdir(parents=True, exist_ok=True)
        return path

    @property
    def resume_path(self) -> Path:
        return self.data_dir / "resume.pdf"

    @property
    def portfolio_path(self) -> Path:
        return self.data_dir / "portfolio.pdf"


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.config_dir.mkdir(parents=True, exist_ok=True)
    return settings
