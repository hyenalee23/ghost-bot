import sqlite3
from datetime import date, datetime

import pytest

from config import KST
from vip_service import (REASON_EARLY, REASON_MANUAL, REASON_PERFORMANCE, VipService,
                         parse_date, parse_month)

ADMIN = 1
A, B, C = 101, 102, 103


class Clock:
    def __init__(self, y, m, d, hh=12):
        self.set(y, m, d, hh)

    def set(self, y, m, d, hh=12):
        self.t = datetime(y, m, d, hh, 0, tzinfo=KST)

    def __call__(self):
        return self.t


@pytest.fixture
def env():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    clock = Clock(2026, 12, 3)
    svc = VipService(conn, 1, clock)
    svc.pending_settlements()  # 처음 켜짐: 11월까지 정산된 것으로 표시
    return svc, clock


def give(svc, user, amount, d):
    return svc.add_donation(user, amount, d, None, ADMIN)


def test_spec_example_december_then_nothing_in_january(env):
    """기획서 예시: 12/3 2만원 → 12/15 3만원(즉시 VIP, 1/31까지) → 1/1 확정 → 2/1 회수"""
    svc, clock = env
    r = give(svc, A, 20000, date(2026, 12, 3))
    assert r.month_total == 20000 and r.early is None
    assert svc.status_rows()[0].label == "VIP까지 30,000원"

    clock.set(2026, 12, 15)
    r = give(svc, A, 30000, date(2026, 12, 15))
    assert r.month_total == 50000
    assert r.early.add and r.early.until == date(2027, 1, 31)

    clock.set(2027, 1, 1, 0)
    assert svc.pending_settlements() == [(2026, 12)]
    res = svc.settle(2026, 12)
    assert res.kept == [A] and res.revoked == []
    assert svc.get_vip(A).vip_until == date(2027, 1, 31)

    clock.set(2027, 2, 1, 0)
    assert svc.pending_settlements() == [(2027, 1)]
    res = svc.settle(2027, 1)
    assert res.revoked == [(A, 0)]
    assert svc.get_vip(A) is None
    assert svc.pending_settlements() == []


def test_settlement_grants_without_early_grant(env):
    svc, clock = env
    svc.set_setting("early_grant", "0")
    r = give(svc, A, 60000, date(2026, 12, 3))
    assert r.early is None and svc.get_vip(A) is None
    assert svc.status_rows()[0].label == "다음 달 VIP 예정"
    clock.set(2027, 1, 1, 0)
    res = svc.settle(2026, 12)
    assert res.new == [A]
    assert svc.get_vip(A).vip_until == date(2027, 1, 31)
    assert svc.get_vip(A).reason == REASON_PERFORMANCE


def test_big_donation_still_one_month(env):
    """15만원을 내도 VIP는 다음 달 말일까지 (큰 금액 별도 대우 없음)"""
    svc, clock = env
    r = give(svc, A, 150000, date(2026, 12, 3))
    assert r.early.until == date(2027, 1, 31)


def test_late_entry_and_rerun(env):
    """말일 후원을 1일 이후 입력 → 지난달 기록이라고 알려주고, 다시 정산하면 VIP"""
    svc, clock = env
    clock.set(2027, 1, 1, 0)
    svc.settle(2026, 12)
    clock.set(2027, 1, 2)
    r = give(svc, A, 50000, date(2026, 12, 31))
    assert r.settled_month and r.early is None
    res = svc.settle(2026, 12)
    assert res.new == [A] and svc.get_vip(A).vip_until == date(2027, 1, 31)


def test_rerun_after_correction_revokes(env):
    svc, clock = env
    give(svc, A, 50000, date(2026, 12, 3))  # 조기 부여
    clock.set(2027, 1, 1, 0)
    svc.settle(2026, 12)
    d = svc.donations_of(A, 2026, 12)[0]
    svc.edit_donation(d.id, 5000, d.donated_on, None)  # 오입력 수정
    res = svc.settle(2026, 12)
    assert res.revoked == [(A, 5000)] and svc.get_vip(A) is None


def test_manual_vip_not_revoked_until_expiry(env):
    svc, clock = env
    ch = svc.grant_manual(B, 2)  # 12월 기준 2개월 → 1/31까지
    assert ch.until == date(2027, 1, 31) and svc.get_vip(B).reason == REASON_MANUAL
    clock.set(2027, 1, 1, 0)
    assert svc.settle(2026, 12).revoked == []
    clock.set(2027, 2, 1, 0)
    assert svc.settle(2027, 1).revoked == [(B, 0)]


def test_missed_settlements_caught_up(env):
    svc, clock = env
    give(svc, A, 50000, date(2026, 12, 3))
    clock.set(2027, 3, 4)  # 봇이 오래 꺼져 있었음
    assert svc.pending_settlements() == [(2026, 12), (2027, 1), (2027, 2)]
    for ym in svc.pending_settlements():
        svc.settle(*ym)
    assert svc.get_vip(A) is None  # 1/31에 끝났으므로 회수
    assert svc.get_setting("last_settled_month") == "2027-02"


def test_warn_period_marks_revocation(env):
    svc, clock = env
    give(svc, A, 50000, date(2026, 12, 3))
    clock.set(2027, 1, 1, 0)
    svc.settle(2026, 12)
    give(svc, A, 30000, date(2027, 1, 1))
    clock.set(2027, 1, 27)  # 말일 3일 전(1/28) 이전
    assert not svc.status_rows()[0].warn
    clock.set(2027, 1, 28)
    row = svc.status_rows()[0]
    assert row.warn and "회수 예정, 20,000원 부족" in row.label


def test_deleted_donation_not_counted(env):
    svc, clock = env
    r = give(svc, A, 30000, date(2026, 12, 3))
    svc.delete_donation(r.donation.id, ADMIN)
    assert svc.month_total(A, 2026, 12) == 0
    assert svc.get_donation(r.donation.id).deleted  # 기록은 남아 있음


def test_future_date_rejected(env):
    svc, clock = env
    with pytest.raises(ValueError):
        give(svc, A, 1000, date(2026, 12, 4))


def test_status_sorted_by_total(env):
    svc, clock = env
    give(svc, A, 10000, date(2026, 12, 1))
    give(svc, B, 120000, date(2026, 12, 2))
    give(svc, C, 30000, date(2026, 12, 3))
    assert [r.user_id for r in svc.status_rows()] == [B, C, A]


def test_parse_helpers():
    today = date(2027, 1, 2)
    assert parse_date("2026-12-31", today) == date(2026, 12, 31)
    assert parse_date("12/31", today) == date(2026, 12, 31)
    assert parse_date("1.2", today) == date(2027, 1, 2)
    assert parse_month("12", today) == (2026, 12)
    assert parse_month("2027-01", today) == (2027, 1)
    with pytest.raises(ValueError):
        parse_month("13", today)


def test_all_time_totals_across_months(env):
    svc, clock = env
    give(svc, A, 30000, date(2026, 12, 3))
    clock.set(2027, 1, 10)
    give(svc, A, 20000, date(2027, 1, 5))
    r = give(svc, B, 10000, date(2027, 1, 6))
    svc.delete_donation(r.donation.id, ADMIN)
    assert svc.all_time_totals() == {A: 50000}
    assert svc.first_donation_date() == date(2026, 12, 3)
