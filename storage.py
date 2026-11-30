"""SQLite 저장소. 모든 시각은 UTC ISO-8601 문자열로 저장한다."""

import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone

SCHEMA = """
CREATE TABLE IF NOT EXISTS members (
    guild_id         INTEGER NOT NULL,
    user_id          INTEGER NOT NULL,
    joined_at        TEXT,                       -- 서버 가입일
    tracked_since    TEXT    NOT NULL,           -- 관리 시작일 (봇 도입일 또는 클랜원 역할 부여일)
    last_activity_at TEXT,                       -- 마지막 활동 인정 시각
    ghost_status     INTEGER NOT NULL DEFAULT 0, -- 유령멤버 여부
    ghost_since      TEXT,                       -- 유령멤버 분류일
    is_tracked       INTEGER NOT NULL DEFAULT 1, -- 클랜원 역할 보유(관리 대상) 여부
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS voice_sessions (
    guild_id            INTEGER NOT NULL,
    user_id             INTEGER NOT NULL,
    session_start       TEXT    NOT NULL,           -- 최초 음성채널 입장 시각
    current_channel_id  INTEGER,                    -- 현재 음성채널
    accumulated_seconds REAL    NOT NULL DEFAULT 0, -- 마지막 체크포인트까지의 누적 접속 시간
    last_checkpoint_at  TEXT    NOT NULL,           -- 누적 시간을 마지막으로 저장한 시각
    activity_credited   INTEGER NOT NULL DEFAULT 0, -- 이번 세션이 5분을 채워 활동 인정되었는지
    is_active           INTEGER NOT NULL DEFAULT 1, -- 세션 유지 여부
    PRIMARY KEY (guild_id, user_id)
);
"""


def to_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def from_iso(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


@dataclass
class Member:
    user_id: int
    joined_at: datetime | None
    tracked_since: datetime
    last_activity_at: datetime | None
    ghost_status: bool
    ghost_since: datetime | None
    is_tracked: bool


@dataclass
class Session:
    user_id: int
    session_start: datetime
    current_channel_id: int | None
    accumulated_seconds: float
    last_checkpoint_at: datetime
    activity_credited: bool
    is_active: bool


class Store:
    def __init__(self, path: str, guild_id: int):
        self.guild_id = guild_id
        self.conn = sqlite3.connect(path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)
        self.conn.commit()

    # ------------------------------------------------------------ members
    @staticmethod
    def _member(row: sqlite3.Row) -> Member:
        return Member(
            user_id=row["user_id"],
            joined_at=from_iso(row["joined_at"]),
            tracked_since=from_iso(row["tracked_since"]),
            last_activity_at=from_iso(row["last_activity_at"]),
            ghost_status=bool(row["ghost_status"]),
            ghost_since=from_iso(row["ghost_since"]),
            is_tracked=bool(row["is_tracked"]),
        )

    def get_member(self, user_id: int) -> Member | None:
        row = self.conn.execute(
            "SELECT * FROM members WHERE guild_id=? AND user_id=?", (self.guild_id, user_id)
        ).fetchone()
        return self._member(row) if row else None

    def tracked_members(self) -> list[Member]:
        rows = self.conn.execute(
            "SELECT * FROM members WHERE guild_id=? AND is_tracked=1", (self.guild_id,)
        ).fetchall()
        return [self._member(r) for r in rows]

    def all_member_ids(self) -> set[int]:
        rows = self.conn.execute("SELECT user_id FROM members WHERE guild_id=?", (self.guild_id,))
        return {r["user_id"] for r in rows}

    def track(self, user_id: int, joined_at: datetime | None, now: datetime) -> None:
        """클랜원으로 관리 시작. 처음 보거나 다시 역할을 받은 경우 관리 시작일을 now로 설정한다."""
        member = self.get_member(user_id)
        joined = to_iso(joined_at) if joined_at else None
        if member is None:
            self.conn.execute(
                "INSERT INTO members (guild_id, user_id, joined_at, tracked_since) VALUES (?,?,?,?)",
                (self.guild_id, user_id, joined, to_iso(now)),
            )
        elif not member.is_tracked:
            self.conn.execute(
                "UPDATE members SET is_tracked=1, tracked_since=?, joined_at=?, ghost_status=0, ghost_since=NULL "
                "WHERE guild_id=? AND user_id=?",
                (to_iso(now), joined, self.guild_id, user_id),
            )
        else:
            self.conn.execute(
                "UPDATE members SET joined_at=? WHERE guild_id=? AND user_id=?",
                (joined, self.guild_id, user_id),
            )
        self.conn.commit()

    def untrack(self, user_id: int) -> None:
        """클랜원 역할 제거: 기록은 남기고 관리 대상에서만 제외한다."""
        self.conn.execute(
            "UPDATE members SET is_tracked=0, ghost_status=0, ghost_since=NULL WHERE guild_id=? AND user_id=?",
            (self.guild_id, user_id),
        )
        self.end_session(user_id)

    def delete_member(self, user_id: int) -> None:
        """서버 퇴장: 모든 기록 삭제."""
        self.conn.execute("DELETE FROM members WHERE guild_id=? AND user_id=?", (self.guild_id, user_id))
        self.conn.execute("DELETE FROM voice_sessions WHERE guild_id=? AND user_id=?", (self.guild_id, user_id))
        self.conn.commit()

    def record_activity(self, user_id: int, at: datetime) -> None:
        """활동 인정: 마지막 활동 시각 갱신 + 유령멤버 해제."""
        self.conn.execute(
            "UPDATE members SET last_activity_at=?, ghost_status=0, ghost_since=NULL "
            "WHERE guild_id=? AND user_id=? AND is_tracked=1",
            (to_iso(at), self.guild_id, user_id),
        )
        self.conn.commit()

    def set_ghost(self, user_id: int, is_ghost: bool, at: datetime) -> None:
        self.conn.execute(
            "UPDATE members SET ghost_status=?, ghost_since=? WHERE guild_id=? AND user_id=?",
            (int(is_ghost), to_iso(at) if is_ghost else None, self.guild_id, user_id),
        )
        self.conn.commit()

    # ----------------------------------------------------------- sessions
    @staticmethod
    def _session(row: sqlite3.Row) -> Session:
        return Session(
            user_id=row["user_id"],
            session_start=from_iso(row["session_start"]),
            current_channel_id=row["current_channel_id"],
            accumulated_seconds=row["accumulated_seconds"],
            last_checkpoint_at=from_iso(row["last_checkpoint_at"]),
            activity_credited=bool(row["activity_credited"]),
            is_active=bool(row["is_active"]),
        )

    def get_session(self, user_id: int) -> Session | None:
        row = self.conn.execute(
            "SELECT * FROM voice_sessions WHERE guild_id=? AND user_id=? AND is_active=1",
            (self.guild_id, user_id),
        ).fetchone()
        return self._session(row) if row else None

    def active_sessions(self) -> list[Session]:
        rows = self.conn.execute(
            "SELECT * FROM voice_sessions WHERE guild_id=? AND is_active=1", (self.guild_id,)
        ).fetchall()
        return [self._session(r) for r in rows]

    def start_session(self, user_id: int, channel_id: int, now: datetime) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO voice_sessions "
            "(guild_id, user_id, session_start, current_channel_id, accumulated_seconds, "
            " last_checkpoint_at, activity_credited, is_active) VALUES (?,?,?,?,0,?,0,1)",
            (self.guild_id, user_id, to_iso(now), channel_id, to_iso(now)),
        )
        self.conn.commit()

    def save_session(self, s: Session) -> None:
        self.conn.execute(
            "UPDATE voice_sessions SET current_channel_id=?, accumulated_seconds=?, last_checkpoint_at=?, "
            "activity_credited=? WHERE guild_id=? AND user_id=?",
            (s.current_channel_id, s.accumulated_seconds, to_iso(s.last_checkpoint_at),
             int(s.activity_credited), self.guild_id, s.user_id),
        )
        self.conn.commit()

    def end_session(self, user_id: int) -> None:
        self.conn.execute(
            "UPDATE voice_sessions SET is_active=0 WHERE guild_id=? AND user_id=?", (self.guild_id, user_id)
        )
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()
