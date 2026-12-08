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


def _int_set(name: str) -> frozenset[int]:
    """쉼표로 구분된 ID 목록. 비어 있으면 빈 집합."""
    raw = os.getenv(name, "")
    ids = set()
    for part in raw.replace(" ", "").split(","):
        if not part:
            continue
        if not part.isdigit():
            raise SystemExit(f".env 파일의 {name} 값이 올바르지 않아요: {part}")
        ids.add(int(part))
    return frozenset(ids)


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name, "").strip().lower()
    if not value:
        return default
    return value in ("1", "true", "yes", "y", "on")


@dataclass(frozen=True)
class Config:
    token: str
    guild_id: int
    clan_role_ids: frozenset[int]  # 비어 있으면 서버의 모든 멤버(봇 제외)를 관리
    admin_role_id: int
    vip_admin_role_ids: frozenset[int]  # 후원 명령어를 쓸 역할 (비우면 ADMIN_ROLE_ID)
    admin_channel_id: int | None
    ghost_days: int
    activity_minutes: int
    daily_check_hour_kst: int
    exclude_afk: bool
    db_path: str
    member_role_id: int | None  # 회원등록 때 주는 역할
    friend_role_id: int | None  # 지인등록 때 주는 역할
    alt_role_id: int | None  # 부계정 등록 때 주는 역할
    register_remove_role_ids: frozenset[int]  # 등록할 때 빼는 역할 (예: 미등록)
    register_log_channel_id: int | None


def load_config() -> Config:
    load_dotenv()
    token = os.getenv("DISCORD_TOKEN", "").strip()
    if not token:
        raise SystemExit(".env 파일에 DISCORD_TOKEN을 설정해주세요.")
    return Config(
        token=token,
        guild_id=_required_int("GUILD_ID"),
        clan_role_ids=_int_set("CLAN_ROLE_ID"),
        admin_role_id=_required_int("ADMIN_ROLE_ID"),
        vip_admin_role_ids=_int_set("VIP_ADMIN_ROLE_IDS"),
        admin_channel_id=_optional_int("ADMIN_CHANNEL_ID"),
        ghost_days=_optional_int("GHOST_DAYS") or 45,
        activity_minutes=_optional_int("ACTIVITY_MINUTES") or 5,
        daily_check_hour_kst=_optional_int("DAILY_CHECK_HOUR_KST") or 6,
        exclude_afk=_bool("EXCLUDE_AFK_CHANNEL", True),
        db_path=os.getenv("DB_PATH", "").strip() or "ghostbot.db",
        member_role_id=_optional_int("MEMBER_ROLE_ID"),
        friend_role_id=_optional_int("FRIEND_ROLE_ID"),
        alt_role_id=_optional_int("ALT_ROLE_ID"),
        register_remove_role_ids=_int_set("REGISTER_REMOVE_ROLE_IDS"),
        register_log_channel_id=_optional_int("REGISTER_LOG_CHANNEL_ID"),
    )
