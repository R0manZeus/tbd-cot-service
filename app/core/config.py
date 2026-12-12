"""Service-specific settings (monolith: app/core/config.py). Everything comes from the environment."""

from functools import lru_cache
from typing import Literal

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def normalize_database_url(url: str) -> str:
    """CNPG hands out postgresql:// URIs; SQLAlchemy async needs the asyncpg driver."""
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+asyncpg://" + url[len(prefix) :]
    return url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    app_env: Literal["development", "staging", "production"] = "development"
    log_level: str = "INFO"

    # Database (Secret)
    database_url: str

    # Events. DAPR_HTTP_PORT is injected by the Dapr sidecar injector.
    events_backend: Literal["dapr", "log"] = "dapr"
    pubsub_name: str = "kafka-pubsub"
    topic_cot_positioning_updated: str = "cot.positioning.updated"
    dapr_host: str = "127.0.0.1"
    dapr_http_port: int = 3500

    # Auth (Keycloak / OIDC). Verified here even though Istio verifies too.
    auth_enabled: bool = True
    oidc_issuer: str | None = None
    oidc_jwks_url: str | None = None
    oidc_audience: str | None = None

    # CFTC source
    cftc_legacy_url: str = "https://www.cftc.gov/files/dea/history/deacot{year}.zip"
    cftc_tff_url: str = "https://www.cftc.gov/files/dea/history/fut_fin_txt_{year}.zip"
    cftc_timeout_seconds: float = 30
    cftc_retry_delay_seconds: float = 5
    cftc_max_download_bytes: int = 50 * 1024 * 1024
    cftc_max_uncompressed_bytes: int = 300 * 1024 * 1024

    @field_validator("database_url")
    @classmethod
    def _async_driver(cls, value: str) -> str:
        return normalize_database_url(value)

    @model_validator(mode="after")
    def _fail_closed_outside_development(self) -> "Settings":
        if self.app_env != "development":
            if not self.auth_enabled:
                raise ValueError("AUTH_ENABLED must be true outside development")
            if not (self.oidc_issuer and self.oidc_jwks_url):
                raise ValueError("OIDC_ISSUER and OIDC_JWKS_URL are required when auth is enabled")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
