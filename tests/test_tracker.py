from datetime import datetime, timedelta, timezone

import pytest

from storage import Store
from tracker import VoiceTracker, classify, inactive_days

GUILD = 1
A, B = 100, 200  # 채널
U = 42  # 유저
T0 = datetime(2026, 12, 1, 3, 0, tzinfo=timezone.utc)  # 한국 시간 12:00


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t

    def advance(self, **kw):
        self.t += timedelta(**kw)


@pytest.fixture
def env(tmp_path):
    clock = Clock(T0)
    store = Store(str(tmp_path / "t.db"), GUILD)
    store.track(U, T0 - timedelta(days=400), T0)
    return store, VoiceTracker(store, 300, clock), clock


def last(store):
    return store.get_member(U).last_activity_at


def test_move_between_channels_keeps_time(env):
    """A채널 3분 → B채널 4분: 총 7분, 활동 인정"""
    store, tr, clock = env
    tr.join(U, A)
    clock.advance(minutes=3)
    tr.move(U, B)
    clock.advance(minutes=4)
    assert tr.leave(U) is True
    assert last(store) == clock.t


def test_leave_and_rejoin_resets(env):
    """A채널 4분 → 퇴장 → 재입장 후 2분: 활동 미인정"""
    store, tr, clock = env
    tr.join(U, A)
    clock.advance(minutes=4)
    assert tr.leave(U) is False
    tr.join(U, A)
    clock.advance(minutes=2)
    assert tr.leave(U) is False
    assert last(store) is None


def test_credited_at_five_minutes_then_updated_on_leave(env):
    store, tr, clock = env
    tr.join(U, A)
    clock.advance(minutes=4, seconds=50)
    assert tr.tick() == []
    clock.advance(seconds=10)
    assert tr.tick() == [U]
    credited_at = clock.t
    assert last(store) == credited_at
    clock.advance(minutes=5)
    assert tr.tick() == []  # 같은 세션에서 중복 인정 없음
    tr.move(U, B)  # 10분 접속 후 이동: 활동 유지
    clock.advance(minutes=1)
    tr.leave(U)
    assert last(store) == clock.t  # 퇴장 시각으로 갱신


def test_restart_recovery_excludes_downtime(env, tmp_path):
    store, tr, clock = env
    tr.join(U, A)
    clock.advance(minutes=3)
    tr.tick()  # 3분 저장됨
    clock.advance(hours=2)  # 봇 다운
    tr2 = VoiceTracker(Store(str(tmp_path / "t.db"), GUILD), 300, clock)  # 재시작
    tr2.recover({U: B})
    clock.advance(minutes=1, seconds=59)
    assert tr2.tick() == []  # 3분 + 1분59초 < 5분 (다운타임 미포함)
    clock.advance(seconds=1)
    assert tr2.tick() == [U]


def test_recovery_ends_session_if_left_while_down(env):
    store, tr, clock = env
    tr.join(U, A)
    clock.advance(minutes=3)
    tr.tick()
    tr.recover({})
    assert store.get_session(U) is None
    assert last(store) is None


def test_ghost_classification_date_based(env):
    store, tr, clock = env
    # 관리 시작: 2026-12-01 KST. 44일 뒤 = 2027-01-14 → 정상, 45일 뒤 → 유령
    assert classify(store, 45, T0 + timedelta(days=44)).new_ghosts == []
    late_night = datetime(2027, 1, 14, 14, 59, tzinfo=timezone.utc)  # KST 1/14 23:59
    assert classify(store, 45, late_night).new_ghosts == []
    early = datetime(2027, 1, 14, 15, 0, tzinfo=timezone.utc)  # KST 1/15 00:00
    assert classify(store, 45, early).new_ghosts == [U]
    m = store.get_member(U)
    assert m.ghost_status and inactive_days(m, early) == 45


def test_ghost_recovers_after_activity(env):
    store, tr, clock = env
    clock.advance(days=50)
    classify(store, 45, clock.t)
    assert store.get_member(U).ghost_status
    tr.join(U, A)
    clock.advance(minutes=5)
    tr.tick()
    m = store.get_member(U)
    assert not m.ghost_status and m.ghost_since is None


def test_role_regrant_resets_tracking_start(env):
    store, tr, clock = env
    clock.advance(days=100)
    store.untrack(U)
    store.track(U, None, clock.t)  # 역할 재부여
    assert inactive_days(store.get_member(U), clock.t) == 0
    assert classify(store, 45, clock.t).new_ghosts == []


def test_member_leave_deletes(env):
    store, tr, clock = env
    tr.join(U, A)
    store.delete_member(U)
    assert store.get_member(U) is None and store.get_session(U) is None
