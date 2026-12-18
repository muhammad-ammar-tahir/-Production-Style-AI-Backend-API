"""Environment-backed configuration; development fixtures are not production secrets."""
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent

# Public classroom fixtures required by the unmodified instructor tests.
DEMO_KEYS = {"demo-reader": "demo-key-123", "demo-editor": "demo-key-456", "demo-admin": "demo-key-789"}
DEMO_ROLES = {"demo-reader": "reader", "demo-editor": "editor", "demo-admin": "admin"}
DEMO_SECRET = "dev-only-secret-change-me-please-32-bytes"


class Settings(BaseSettings):
    app_name: str = "Orbit Docs AI API"
    version: str = "1.0.0"
    app_env: Literal["development", "production"] = "development"
    llm_provider: Literal["local", "azure"] = "local"
    database_url: str = f"sqlite:///{BASE_DIR / 'data' / 'app.db'}"
    docs_dir: Path = BASE_DIR / "data" / "docs"
    upload_dir: Path = BASE_DIR / "data" / "uploads"
    max_upload_bytes: int = Field(200_000, gt=0)
    allowed_extensions: tuple[str, ...] = (".md", ".txt")
    api_keys: dict[str, str] = Field(default_factory=lambda: DEMO_KEYS.copy(), repr=False)
    api_roles: dict[str, Literal["reader", "editor", "admin"]] = Field(default_factory=lambda: DEMO_ROLES.copy())
    jwt_secret: str = Field(DEMO_SECRET, min_length=32, repr=False)
    jwt_minutes: int = 30  # Negative is allowed only for the instructor's expiry test.
    rate_limit_per_minute: int = Field(30, gt=0)
    max_body_bytes: int = Field(1_000_000, gt=0)
    provider_timeout_seconds: float = Field(5.0, gt=0)
    provider_retries: int = Field(2, ge=1, le=5)  # total attempts, including the first
    report_delay_seconds: float = Field(0.2, ge=0)
    cors_origins: list[str] = ["http://localhost:8501"]
    azure_openai_endpoint: str = ""
    azure_openai_api_key: str = Field("", repr=False)
    azure_openai_deployment: str = ""
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    @model_validator(mode="after")
    def validate_configuration(self):
        if not self.api_keys or not all(self.api_keys.values()) or len(set(self.api_keys.values())) != len(self.api_keys):
            raise ValueError("API keys must be nonempty and unique")
        if set(self.allowed_extensions) - {".md", ".txt"}:
            raise ValueError("Only Markdown and plain text extensions are supported")
        if self.app_env == "production":
            if self.jwt_secret == DEMO_SECRET or "change-me" in self.jwt_secret.lower():
                raise ValueError("Production requires a generated JWT_SECRET")
            if any(len(k) < 32 or k in DEMO_KEYS.values() for k in self.api_keys.values()):
                raise ValueError("Production requires generated API keys of at least 32 characters")
            if self.jwt_minutes <= 0:
                raise ValueError("Production JWT lifetime must be positive")
        if self.llm_provider == "azure":
            endpoint = urlparse(self.azure_openai_endpoint)
            if endpoint.scheme != "https" or not endpoint.hostname or not self.azure_openai_api_key or not self.azure_openai_deployment:
                raise ValueError("Azure requires an HTTPS endpoint, API key and deployment")
        return self


def get_settings() -> Settings:
    return Settings()
