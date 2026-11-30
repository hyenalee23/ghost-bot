"""환경변수(.env)에서 봇 설정을 읽어온다."""

import os
from dataclasses import dataclass
from datetime import timedelta, timezone

from dotenv import load_dotenv

KST = timezone(timedelta(hours=9), "KST")  # 한국은 서머타임이 없어 고정 오프셋으로 충분


def _required_int(name: str) -> int:
    value = os.getenv(name, "").strip()
    if not value.isdigit():
        raise SystemExit(f".env 파일에 {name} 값을 숫자로 설정해주세요.")
    return int(value)


def _optional_int(name: str) -> int | None:
    value = os.getenv(name, "").strip()
    return int(value) if value.isdigit() else None


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name, "").strip().lower()
    if not value:
        return default
    return value in ("1", "true", "yes", "y", "on")


@dataclass(frozen=True)
class Config:
    token: str
    guild_id: int
    clan_role_id: int
    admin_role_id: int
    admin_channel_id: int | None
    ghost_days: int
    activity_minutes: int
    daily_check_hour_kst: int
    exclude_afk: bool
    db_path: str


def load_config() -> Config:
    load_dotenv()
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit(".env 파일에 DISCORD_TOKEN을 설정해주세요.")
    return Config(
        token=token,
        guild_id=_required_int("GUILD_ID"),
        clan_role_id=_required_int("CLAN_ROLE_ID"),
        admin_role_id=_required_int("ADMIN_ROLE_ID"),
        admin_channel_id=_optional_int("ADMIN_CHANNEL_ID"),
        ghost_days=_optional_int("GHOST_DAYS") or 45,
        activity_minutes=_optional_int("ACTIVITY_MINUTES") or 5,
        daily_check_hour_kst=_optional_int("DAILY_CHECK_HOUR_KST") or 6,
        exclude_afk=_bool("EXCLUDE_AFK_CHANNEL", True),
        db_path=os.getenv("DB_PATH", "").strip() or "ghostbot.db",
    )
