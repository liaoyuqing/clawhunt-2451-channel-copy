"""All settings come from environment variables only (no secrets in code or config files)."""
from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="OPS_", env_file=None, extra="ignore")

    # PostgreSQL 16 is the deployment target; the URL comes from create_app() or OPS_DATABASE_URL.
    database_url: str | None = None
    # S5-GW model gateway (a dependency of this work order; stubbed until it ships).
    gateway_base_url: str = "stub://"
    gateway_timeout_seconds: float = 20.0
    gateway_api_key: str | None = None
    # Per-org daily generation budget, counted per child task (= per channel).
    daily_channel_limit: int = 200
    daily_limit_timezone: str = "Asia/Shanghai"
    default_org_id: str = "00000000-0000-0000-0000-000000000001"
    default_site_id: str = "00000000-0000-0000-0000-000000000002"
    default_created_by: str = "00000000-0000-0000-0000-000000000003"


settings = Settings()
