"""Runtime settings, read from the environment (.env through docker compose)."""

from __future__ import annotations

import ipaddress
from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

VERSION = "0.1.0"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=None, extra="ignore", case_sensitive=False)

    teraops_env: str = Field(default="production", pattern="^(production|development|test)$")
    database_url: str = "sqlite+aiosqlite:///:memory:"
    prometheus_url: str = "http://prometheus:9090"

    public_base_url: str = "http://localhost:7950"
    agent_api_url: str = "http://<SERVER_HOST>:7951"
    cookie_secure: bool = True

    secret_key: str = ""
    command_signing_key: str = ""
    vapid_private_key: str = ""
    vapid_subject: str = "mailto:admin@example.invalid"
    alertmanager_webhook_token: str = ""

    simulator_enabled: bool = False
    simulator_token: str = ""
    test_helpers_enabled: bool = False

    hiveos_api_token: str = ""
    hiveos_farm_id: str = ""
    hiveos_api_url: str = "https://api2.hiveos.farm/api/v2"
    hiveos_poll_seconds: int = 60

    # Peers allowed to set X-Forwarded-For (the web container and Docker networks).
    trusted_proxy_cidrs: str = "127.0.0.1/32,::1/128"  # compose adds the web proxy's fixed address
    # Client addresses allowed to reach the first-run setup (see docs/decisions.md D-12).
    setup_allowed_cidrs: str = "127.0.0.0/8,::1/128"  # compose adds the Docker gateway

    session_idle_hours: int = 72
    session_absolute_days: int = 14
    step_up_ttl_seconds: int = 300
    pairing_code_ttl_seconds: int = 900
    command_ttl_seconds: int = 120

    background_tasks_enabled: bool = True

    @field_validator("trusted_proxy_cidrs", "setup_allowed_cidrs")
    @classmethod
    def _valid_cidrs(cls, value: str) -> str:
        for part in value.split(","):
            if part.strip():
                ipaddress.ip_network(part.strip(), strict=False)
        return value

    @property
    def is_production(self) -> bool:
        return self.teraops_env == "production"

    @staticmethod
    def _networks(value: str) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
        return [ipaddress.ip_network(p.strip(), strict=False) for p in value.split(",") if p.strip()]

    @property
    def trusted_proxies(self):
        return self._networks(self.trusted_proxy_cidrs)

    @property
    def setup_networks(self):
        return self._networks(self.setup_allowed_cidrs)

    def validate_secrets(self) -> None:
        """Refuse to start without the secrets that protect sessions and commands."""
        missing = [
            name
            for name, value in (
                ("SECRET_KEY", self.secret_key),
                ("COMMAND_SIGNING_KEY", self.command_signing_key),
            )
            if len(value) < 32
        ]
        if missing:
            raise RuntimeError(f"Missing or too short secrets: {', '.join(missing)}. Run scripts/gen-secrets.")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
