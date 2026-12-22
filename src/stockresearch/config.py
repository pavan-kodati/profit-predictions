"""Application settings, read from environment variables or a .env file."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

IST = ZoneInfo("Asia/Kolkata")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Web
    app_user: str = "admin"
    app_password: SecretStr = SecretStr("")
    session_secret: SecretStr = SecretStr("")
    cookie_secure: bool = True
    app_url: str = "http://localhost:8000"

    # Sign in with Google. When set, only the invited addresses can sign in and the password is switched off.
    google_client_id: str = ""
    google_client_secret: SecretStr = SecretStr("")
    allowed_emails: str = ""  # comma-separated

    # Storage
    database_url: str = "sqlite:///data/app.db"
    data_dir: Path = Path("data")

    # AI
    gemini_api_key: SecretStr = SecretStr("")
    gemini_model: str = "gemini-3.5-flash"
    gemini_daily_call_budget: int = Field(200, ge=0)
    gemini_min_interval_seconds: float = Field(6.0, ge=0)

    # Research and picks
    shortlist_per_group: int = Field(10, ge=1, le=50)  # per size group: large, mid-size, small
    picks_per_group: int = Field(3, ge=1, le=10)
    pick_min_rating: float = Field(3.5, ge=1, le=5)
    min_turnover_cr: float = Field(5.0, ge=0)
    max_pledge_pct: float = Field(25.0, ge=0, le=100)
    research_batch_size: int = Field(4, ge=1, le=50)
    on_demand_daily_limit: int = Field(10, ge=0)

    # Costs
    brokerage_per_order: float = Field(20.0, ge=0)
    dp_charge_per_sell: float = Field(15.93, ge=0)
    short_term_tax_rate: float = Field(0.20, ge=0, le=1)
    long_term_tax_rate: float = Field(0.125, ge=0, le=1)
    reference_investment: float = Field(40000.0, gt=0)  # typical real trade size, used for cost estimates
    practice_amount: float = Field(10000.0, gt=0)  # pretend money put into every pick

    # Notifications
    smtp_host: str = "smtp.gmail.com"
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: SecretStr = SecretStr("")
    email_to: str = ""
    telegram_bot_token: SecretStr = SecretStr("")
    telegram_chat_id: str = ""

    # Sensex options watcher (plan v6). Pretend money only; the app never places orders.
    upstox_token: SecretStr = SecretStr("")  # free read-only "Analytics Token", lasts a year. Used before Groww if both are set
    groww_api_key: SecretStr = SecretStr("")
    groww_api_secret: SecretStr = SecretStr("")  # key + secret: needs a daily approval tap on Groww's page
    groww_totp_secret: SecretStr = SecretStr("")  # or key + authenticator secret: logs in by itself
    options_budget: float = Field(30000.0, gt=0)  # pretend money per call
    options_max_lots: int = Field(7, ge=1)
    options_target_points: float = Field(10.0, gt=0)
    options_stop_points: float = Field(10.0, gt=0)
    options_trades_per_strategy: int = Field(10, ge=1)  # paper trades a day for each of the five strategies
    options_max_calls: int = Field(15, ge=1)  # alerts a day sent to the phone; there is no minimum
    options_day_loss_limit: float = Field(3000.0, gt=0)  # no more alerts after they lose this much in a day
    options_ai_model: str = "gemini-3.8-flash,gemini-3.5-flash-lite"  # second opinion, asked in this order; empty = GEMINI_MODEL
    demo: bool = False  # shows a "sample data" banner on every page

    # The stock side: picks, emails and stock pretend trades. Paused since plan v6; data and pages stay.
    stock_jobs_enabled: bool = False

    @property
    def groww_enabled(self) -> bool:
        return bool(self.groww_api_key.get_secret_value()
                    and (self.groww_api_secret.get_secret_value() or self.groww_totp_secret.get_secret_value()))

    @property
    def ai_enabled(self) -> bool:
        return bool(self.gemini_api_key.get_secret_value())

    @property
    def email_enabled(self) -> bool:
        return bool(self.smtp_user and self.smtp_password.get_secret_value() and self.email_to)

    @property
    def telegram_enabled(self) -> bool:
        return bool(self.telegram_bot_token.get_secret_value() and self.telegram_chat_id)

    @property
    def invited(self) -> frozenset[str]:
        return frozenset(x.strip().lower() for x in self.allowed_emails.split(",") if x.strip())

    @property
    def google_login(self) -> bool:
        """Any Google setting switches the password off, so a half-finished setup is never open to it."""
        return bool(self.google_client_id or self.google_client_secret.get_secret_value() or self.invited)

    @property
    def login_configured(self) -> bool:
        if len(self.session_secret.get_secret_value()) < 32:
            return False
        if self.google_login:
            return bool(self.google_client_id and self.google_client_secret.get_secret_value() and self.invited)
        return len(self.app_password.get_secret_value()) >= 12


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
