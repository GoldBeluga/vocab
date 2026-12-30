"""Settings that come from the environment (see .env.example)."""
import os
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo


def _env(name: str, default: str = "") -> str:
    # Compose passes unset variables through as empty strings.
    return os.environ.get(name, "").strip() or default


@dataclass
class Config:
    data_dir: Path = field(default_factory=lambda: Path(_env("DATA_DIR", "data")))
    timezone: str = field(default_factory=lambda: _env("TIMEZONE", "UTC"))
    password: str = field(default_factory=lambda: _env("APP_PASSWORD"))
    api_key: str = field(default_factory=lambda: _env("ANTHROPIC_API_KEY"))
    model: str = field(default_factory=lambda: _env("AI_MODEL", "claude-opus-5-6"))
    allowed_hosts: str = field(default_factory=lambda: _env("ALLOWED_HOSTS"))
    bind_address: str = field(default_factory=lambda: _env("BIND_ADDRESS", "127.0.0.1"))
    telegram_token: str = field(default_factory=lambda: _env("TELEGRAM_BOT_TOKEN"))
    telegram_chat: str = field(default_factory=lambda: _env("TELEGRAM_CHAT_ID"))

    def __post_init__(self):
        self.tz = ZoneInfo(self.timezone)  # fail at start-up on a bad name
        if not self.password and self.bind_address not in ("127.0.0.1", "::1", "localhost"):
            raise SystemExit("BIND_ADDRESS opens the app to other devices, so APP_PASSWORD must be set in .env.")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "vocab.db"

    def now(self) -> datetime:
        return datetime.now(self.tz)

    def today(self) -> date:
        return self.now().date()
