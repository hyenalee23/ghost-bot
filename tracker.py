"""음성채널 접속 시간 측정과 유령멤버 분류 로직 (디스코드와 무관한 순수 로직)."""

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Callable

from config import KST
from storage import Member, Session, Store


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class VoiceTracker:
    """
    - 음성채널 입장 시 세션 시작, 음성채널 간 이동 시 시간 유지, 완전 퇴장 시 세션 종료
    - 세션 시간이 기준(5분)에 도달하면 즉시 활동 인정, 퇴장 시 퇴장 시각으로 한 번 더 갱신
    - 누적 시간은 tick()마다 DB에 저장되어 봇 재시작 후 복구된다
    """

    def __init__(self, store: Store, threshold_seconds: int, clock: Callable[[], datetime] = utcnow):
        self.store = store
        self.threshold = threshold_seconds
        self.clock = clock

    def elapsed(self, s: Session, now: datetime) -> float:
        return s.accumulated_seconds + max(0.0, (now - s.last_checkpoint_at).total_seconds())

    def join(self, user_id: int, channel_id: int) -> None:
        if self.store.get_session(user_id):
            return self.move(user_id, channel_id)
        self.store.start_session(user_id, channel_id, self.clock())

    def move(self, user_id: int, channel_id: int) -> None:
        s = self.store.get_session(user_id)
        if s is None:
            return self.join(user_id, channel_id)
        s.current_channel_id = channel_id  # 누적 시간은 그대로 유지
        self.store.save_session(s)

    def leave(self, user_id: int) -> bool:
        """완전 퇴장. 이번 세션이 활동으로 인정되었으면 True."""
        s = self.store.get_session(user_id)
        if s is None:
            return False
        now = self.clock()
        credited = s.activity_credited or self.elapsed(s, now) >= self.threshold
        if credited:
            self.store.record_activity(user_id, now)
        self.store.end_session(user_id)
        return credited

    def drop(self, user_id: int) -> None:
        """활동 인정 없이 세션만 종료 (클랜원 역할 제거 등)."""
        self.store.end_session(user_id)

    def tick(self) -> list[int]:
        """주기적으로 호출: 누적 시간 저장 + 5분 도달한 세션 활동 인정. 새로 인정된 user_id 목록 반환."""
        now = self.clock()
        newly = []
        for s in self.store.active_sessions():
            s.accumulated_seconds = self.elapsed(s, now)
            s.last_checkpoint_at = now
            if not s.activity_credited and s.accumulated_seconds >= self.threshold:
                s.activity_credited = True
                self.store.record_activity(s.user_id, now)
                newly.append(s.user_id)
            self.store.save_session(s)
        return newly

    def recover(self, in_voice: dict[int, int]) -> None:
        """
        봇 시작 시 호출. in_voice = 현재 음성채널에 있는 클랜원 {user_id: channel_id}
        - 아직 접속 중: 저장된 누적 시간에 이어서 측정 (봇이 꺼져 있던 시간은 제외)
        - 이미 퇴장: 세션 종료 (봇 중단 중 활동은 알 수 없으므로 기존 기록 유지)
        - 세션이 없는데 접속 중: 새 세션 시작
        """
        now = self.clock()
        for s in self.store.active_sessions():
            if s.user_id in in_voice:
                s.current_channel_id = in_voice[s.user_id]
                s.last_checkpoint_at = now
                self.store.save_session(s)
            else:
                self.store.end_session(s.user_id)
        for user_id, channel_id in in_voice.items():
            if self.store.get_session(user_id) is None:
                self.store.start_session(user_id, channel_id, now)


# ---------------------------------------------------------------- 유령멤버 분류
def baseline(m: Member) -> datetime:
    """미활동 기간 계산 기준: 마지막 활동 시각과 관리 시작일 중 늦은 쪽."""
    if m.last_activity_at and m.last_activity_at > m.tracked_since:
        return m.last_activity_at
    return m.tracked_since


def kst_date(dt: datetime) -> date:
    return dt.astimezone(KST).date()


def inactive_days(m: Member, now: datetime) -> int:
    """날짜 단위(한국 시간) 미활동 일수."""
    return (kst_date(now) - kst_date(baseline(m))).days


@dataclass
class ClassifyResult:
    new_ghosts: list[int]
    recovered: list[int]


def classify(store: Store, ghost_days: int, now: datetime) -> ClassifyResult:
    result = ClassifyResult([], [])
    for m in store.tracked_members():
        is_ghost = inactive_days(m, now) >= ghost_days
        if is_ghost and not m.ghost_status:
            store.set_ghost(m.user_id, True, now)
            result.new_ghosts.append(m.user_id)
        elif not is_ghost and m.ghost_status:
            store.set_ghost(m.user_id, False, now)
            result.recovered.append(m.user_id)
    return result
