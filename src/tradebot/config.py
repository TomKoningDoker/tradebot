from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _parse_csv(raw: str) -> set[str]:
    return {item.strip().upper() for item in raw.split(",") if item.strip()}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Alpaca credentials
    alpaca_api_key: SecretStr = Field(default=SecretStr(""))
    alpaca_secret_key: SecretStr = Field(default=SecretStr(""))
    alpaca_paper: bool = True
    allow_live_trading: bool = False
    alpaca_stock_feed: Literal["iex", "sip"] = "iex"

    # Risk guardrails
    risk_max_order_notional: float = Field(default=1000.0, gt=0)
    risk_max_order_qty: float = Field(default=100.0, gt=0)
    risk_allowed_symbols: str = ""
    risk_blocked_symbols: str = ""

    # Storage & testing
    db_path: str = "data/tradebot.db"
    demo_mode: bool = False
    app_browser: Literal["auto", "brave", "edge", "chrome"] = "auto"

    # API server
    api_host: str = "127.0.0.1"
    api_port: int = 8000
    cors_origins: str = "http://localhost:3000,http://localhost:5173"
    log_level: str = "INFO"

    @model_validator(mode="after")
    def _enforce_live_trading_opt_in(self) -> Settings:
        if not self.alpaca_paper and not self.allow_live_trading:
            raise ValueError(
                "Live trading is disabled by default. Set ALLOW_LIVE_TRADING=true "
                "alongside ALPACA_PAPER=false to connect to a live Alpaca account."
            )
        return self

    @property
    def has_alpaca_credentials(self) -> bool:
        key = self.alpaca_api_key.get_secret_value().strip()
        secret = self.alpaca_secret_key.get_secret_value().strip()
        return bool(
            key
            and secret
            and not key.startswith("your_")
            and not secret.startswith("your_")
        )

    @property
    def allowed_symbols_set(self) -> set[str]:
        return _parse_csv(self.risk_allowed_symbols)

    @property
    def blocked_symbols_set(self) -> set[str]:
        return _parse_csv(self.risk_blocked_symbols)

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
