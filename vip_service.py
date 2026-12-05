"""VIP 자동 역할 관리: 후원 기록 저장, 조기 부여, 매월 1일 전월 실적 정산 (디스코드와 무관한 순수 로직).

모든 날짜는 한국 시간(KST) 기준 'YYYY-MM-DD' 문자열로 저장한다.
VIP 종료일(vip_until)은 항상 어느 달의 말일이다.
"""

import calendar
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Callable

from config import KST

SCHEMA = """
CREATE TABLE IF NOT EXISTS vip_donations (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id    INTEGER NOT NULL,
    user_id     INTEGER NOT NULL,   -- 후원자
    amount      INTEGER NOT NULL,   -- 후원 금액(원)
    donated_on  TEXT    NOT NULL,   -- 후원한 날 (정산은 이 날짜의 월로 합산)
    memo        TEXT,
    added_by    INTEGER NOT NULL,   -- 입력한 관리자
    created_at  TEXT    NOT NULL,   -- 입력 시각 (UTC)
    deleted_at  TEXT,               -- 삭제 시각. 기록은 지우지 않고 표시만 한다
    deleted_by  INTEGER
);
CREATE INDEX IF NOT EXISTS vip_donations_month ON vip_donations (guild_id, donated_on);

CREATE TABLE IF NOT EXISTS vip_members (
    guild_id  INTEGER NOT NULL,
    user_id   INTEGER NOT NULL,
    vip_until TEXT    NOT NULL,     -- VIP 종료일 (말일)
    reason    TEXT    NOT NULL,     -- 실적 / 조기 부여 / 수동
    PRIMARY KEY (guild_id, user_id)
);

CREATE TABLE IF NOT EXISTS vip_settings (
    guild_id INTEGER NOT NULL,
    key      TEXT    NOT NULL,
    value    TEXT,
    PRIMARY KEY (guild_id, key)
);
"""

REASON_PERFORMANCE = "실적"
REASON_EARLY = "조기 부여"
REASON_MANUAL = "수동"

DEFAULTS = {
    "threshold": "50000",
    "early_grant": "1",
    "warn_days": "3",
}


# ------------------------------------------------------------------ 날짜 도우미
def month_start(y: int, m: int) -> date:
    return date(y, m, 1)


def month_end(y: int, m: int) -> date:
    return date(y, m, calendar.monthrange(y, m)[1])


def add_months(y: int, m: int, n: int) -> tuple[int, int]:
    idx = y * 12 + (m - 1) + n
    return idx // 12, idx % 12 + 1


def month_label(y: int, m: int) -> str:
    return f"{y}-{m:02d}"


def parse_month_label(value: str) -> tuple[int, int]:
    y, m = value.split("-")
    return int(y), int(m)


def parse_date(text: str, today: date) -> date:
    """'2026-12-31', '2026.12.31', '12-31', '12/31' 형식. 연도를 생략하면 오늘 이전의 가장 가까운 날짜."""
    parts = [p for p in re.split(r"[-./\s]+", text.strip()) if p]
    if len(parts) == 3:
        return date(int(parts[0]), int(parts[1]), int(parts[2]))
    if len(parts) == 2:
        d = date(today.year, int(parts[0]), int(parts[1]))
        return d if d <= today else date(today.year - 1, d.month, d.day)
    raise ValueError(text)


def parse_month(text: str, today: date) -> tuple[int, int]:
    """'2026-12', '2026.12', '12' 형식. 연도를 생략하면 이번 달 이전의 가장 가까운 그 달."""
    parts = [p for p in re.split(r"[-./\s]+", text.strip()) if p]
    if len(parts) == 2:
        y, m = int(parts[0]), int(parts[1])
    elif len(parts) == 1:
        m = int(parts[0])
        y = today.year if m <= today.month else today.year - 1
    else:
        raise ValueError(text)
    if not 1 <= m <= 12:
        raise ValueError(text)
    return y, m


def won(amount: int) -> str:
    return f"{amount:,}원"


def short_date(d: date) -> str:
    return f"{d.month}/{d.day}"


# ------------------------------------------------------------------ 데이터
@dataclass
class Donation:
    id: int
    user_id: int
    amount: int
    donated_on: date
    memo: str | None
    added_by: int
    created_at: datetime
    deleted: bool


@dataclass
class VipMember:
    user_id: int
    vip_until: date
    reason: str


@dataclass
class RoleChange:
    user_id: int
    add: bool  # True = VIP 역할 부여, False = 회수
    reason: str  # 로그용 사유
    until: date | None = None


@dataclass
class DonationResult:
    donation: Donation
    month_total: int
    early: RoleChange | None
    settled_month: bool  # 이미 정산이 끝난 달의 기록인지 (다시 정산 필요)


@dataclass
class SettleResult:
    year: int
    month: int
    kept: list[int] = field(default_factory=list)
    new: list[int] = field(default_factory=list)
    revoked: list[tuple[int, int]] = field(default_factory=list)  # (user_id, 그 달 합계)
    changes: list[RoleChange] = field(default_factory=list)

    def summary(self) -> str:
        return (f"{self.month}월 정산: 유지 {len(self.kept)}명, 신규 {len(self.new)}명, "
                f"회수 {len(self.revoked)}명")


@dataclass
class StatusRow:
    user_id: int
    total: int
    vip: VipMember | None
    label: str
    warn: bool  # 회수 예정


# ------------------------------------------------------------------ 서비스
class VipService:
    def __init__(self, conn: sqlite3.Connection, guild_id: int,
                 clock: Callable[[], datetime] = lambda: datetime.now(KST)):
        self.conn = conn
        self.guild_id = guild_id
        self.clock = clock
        conn.executescript(SCHEMA)
        conn.commit()

    def now(self) -> datetime:
        return self.clock().astimezone(KST)

    def today(self) -> date:
        return self.now().date()

    # ---------------------------------------------------------- settings
    def get_setting(self, key: str) -> str | None:
        row = self.conn.execute(
            "SELECT value FROM vip_settings WHERE guild_id=? AND key=?", (self.guild_id, key)
        ).fetchone()
        return row[0] if row and row[0] is not None else DEFAULTS.get(key)

    def set_setting(self, key: str, value) -> None:
        self.conn.execute(
            "INSERT INTO vip_settings (guild_id, key, value) VALUES (?,?,?) "
            "ON CONFLICT (guild_id, key) DO UPDATE SET value=excluded.value",
            (self.guild_id, key, None if value is None else str(value)),
        )
        self.conn.commit()

    def int_setting(self, key: str) -> int | None:
        v = self.get_setting(key)
        return int(v) if v not in (None, "") else None

    @property
    def threshold(self) -> int:
        return self.int_setting("threshold")

    @property
    def early_grant(self) -> bool:
        return self.get_setting("early_grant") == "1"

    @property
    def warn_days(self) -> int:
        return self.int_setting("warn_days")

    # ---------------------------------------------------------- donations
    def _donation(self, row) -> Donation:
        return Donation(
            id=row["id"], user_id=row["user_id"], amount=row["amount"],
            donated_on=date.fromisoformat(row["donated_on"]), memo=row["memo"],
            added_by=row["added_by"], created_at=datetime.fromisoformat(row["created_at"]),
            deleted=row["deleted_at"] is not None,
        )

    def get_donation(self, donation_id: int) -> Donation | None:
        row = self.conn.execute(
            "SELECT * FROM vip_donations WHERE guild_id=? AND id=?", (self.guild_id, donation_id)
        ).fetchone()
        return self._donation(row) if row else None

    def donations_of(self, user_id: int, y: int, m: int) -> list[Donation]:
        rows = self.conn.execute(
            "SELECT * FROM vip_donations WHERE guild_id=? AND user_id=? AND deleted_at IS NULL "
            "AND donated_on BETWEEN ? AND ? ORDER BY donated_on, id",
            (self.guild_id, user_id, month_start(y, m).isoformat(), month_end(y, m).isoformat()),
        ).fetchall()
        return [self._donation(r) for r in rows]

    def month_totals(self, y: int, m: int) -> dict[int, int]:
        rows = self.conn.execute(
            "SELECT user_id, SUM(amount) FROM vip_donations WHERE guild_id=? AND deleted_at IS NULL "
            "AND donated_on BETWEEN ? AND ? GROUP BY user_id",
            (self.guild_id, month_start(y, m).isoformat(), month_end(y, m).isoformat()),
        ).fetchall()
        return {r[0]: r[1] for r in rows}

    def all_time_totals(self) -> dict[int, int]:
        rows = self.conn.execute(
            "SELECT user_id, SUM(amount) FROM vip_donations WHERE guild_id=? AND deleted_at IS NULL "
            "GROUP BY user_id", (self.guild_id,)
        ).fetchall()
        return {r[0]: r[1] for r in rows}

    def first_donation_date(self) -> date | None:
        row = self.conn.execute(
            "SELECT MIN(donated_on) FROM vip_donations WHERE guild_id=? AND deleted_at IS NULL", (self.guild_id,)
        ).fetchone()
        return date.fromisoformat(row[0]) if row and row[0] else None

    def month_total(self, user_id: int, y: int, m: int) -> int:
        return self.month_totals(y, m).get(user_id, 0)

    def is_settled(self, y: int, m: int) -> bool:
        last = self.get_setting("last_settled_month")
        return bool(last) and parse_month_label(last) >= (y, m)

    def add_donation(self, user_id: int, amount: int, donated_on: date, memo: str | None,
                     added_by: int) -> DonationResult:
        if amount <= 0:
            raise ValueError("금액은 0보다 커야 해요.")
        if donated_on > self.today():
            raise ValueError("후원 날짜가 미래일 수 없어요.")
        cur = self.conn.execute(
            "INSERT INTO vip_donations (guild_id, user_id, amount, donated_on, memo, added_by, created_at) "
            "VALUES (?,?,?,?,?,?,?)",
            (self.guild_id, user_id, amount, donated_on.isoformat(), memo, added_by,
             self.now().isoformat()),
        )
        self.conn.commit()
        return self._after_change(self.get_donation(cur.lastrowid))

    def edit_donation(self, donation_id: int, amount: int, donated_on: date,
                      memo: str | None) -> tuple[Donation, DonationResult]:
        before = self.get_donation(donation_id)
        if before is None or before.deleted:
            raise ValueError("해당 후원 기록이 없어요.")
        if amount <= 0:
            raise ValueError("금액은 0보다 커야 해요.")
        if donated_on > self.today():
            raise ValueError("후원 날짜가 미래일 수 없어요.")
        self.conn.execute(
            "UPDATE vip_donations SET amount=?, donated_on=?, memo=? WHERE guild_id=? AND id=?",
            (amount, donated_on.isoformat(), memo, self.guild_id, donation_id),
        )
        self.conn.commit()
        return before, self._after_change(self.get_donation(donation_id))

    def delete_donation(self, donation_id: int, deleted_by: int) -> Donation:
        before = self.get_donation(donation_id)
        if before is None or before.deleted:
            raise ValueError("해당 후원 기록이 없어요.")
        self.conn.execute(
            "UPDATE vip_donations SET deleted_at=?, deleted_by=? WHERE guild_id=? AND id=?",
            (self.now().isoformat(), deleted_by, self.guild_id, donation_id),
        )
        self.conn.commit()
        return before

    def _after_change(self, d: Donation) -> DonationResult:
        y, m = d.donated_on.year, d.donated_on.month
        total = self.month_total(d.user_id, y, m)
        today = self.today()
        early = None
        if (y, m) == (today.year, today.month):
            early = self.check_early_grant(d.user_id)
        return DonationResult(d, total, early, settled_month=self.is_settled(y, m))

    def check_early_grant(self, user_id: int) -> RoleChange | None:
        """이번 달 누적이 기준 이상이면 즉시 VIP, 다음 달 말일까지."""
        if not self.early_grant:
            return None
        today = self.today()
        if self.month_total(user_id, today.year, today.month) < self.threshold:
            return None
        target = month_end(*add_months(today.year, today.month, 1))
        current = self.get_vip(user_id)
        if current and current.vip_until >= target:
            return None
        self.set_vip(user_id, target, REASON_EARLY)
        return RoleChange(user_id, True, REASON_EARLY, target)

    # ---------------------------------------------------------- VIP members
    def get_vip(self, user_id: int) -> VipMember | None:
        row = self.conn.execute(
            "SELECT * FROM vip_members WHERE guild_id=? AND user_id=?", (self.guild_id, user_id)
        ).fetchone()
        return VipMember(row["user_id"], date.fromisoformat(row["vip_until"]), row["reason"]) if row else None

    def vip_members(self) -> list[VipMember]:
        rows = self.conn.execute("SELECT * FROM vip_members WHERE guild_id=?", (self.guild_id,)).fetchall()
        return [VipMember(r["user_id"], date.fromisoformat(r["vip_until"]), r["reason"]) for r in rows]

    def set_vip(self, user_id: int, until: date, reason: str) -> None:
        self.conn.execute(
            "INSERT INTO vip_members (guild_id, user_id, vip_until, reason) VALUES (?,?,?,?) "
            "ON CONFLICT (guild_id, user_id) DO UPDATE SET vip_until=excluded.vip_until, reason=excluded.reason",
            (self.guild_id, user_id, until.isoformat(), reason),
        )
        self.conn.commit()

    def remove_vip(self, user_id: int) -> VipMember | None:
        current = self.get_vip(user_id)
        if current:
            self.conn.execute("DELETE FROM vip_members WHERE guild_id=? AND user_id=?", (self.guild_id, user_id))
            self.conn.commit()
        return current

    def grant_manual(self, user_id: int, months: int) -> RoleChange:
        """실적 없이 VIP. 1 = 이번 달 말일까지, 2 = 다음 달 말일까지 ..."""
        today = self.today()
        target = month_end(*add_months(today.year, today.month, months - 1))
        current = self.get_vip(user_id)
        until = max(target, current.vip_until) if current else target
        self.set_vip(user_id, until, REASON_MANUAL)
        return RoleChange(user_id, True, REASON_MANUAL, until)

    # ---------------------------------------------------------- 정산
    def settle(self, y: int, m: int) -> SettleResult:
        """y년 m월 실적으로 정산한다. 여러 번 실행해도 결과가 같다 (기록을 고친 뒤 다시 실행 가능).

        - 그 달 합계가 기준 이상: 다음 달 말일까지 VIP (신규 부여 또는 유지)
        - 종료일이 지난 VIP: 회수
        - 그 달 실적으로 받은 VIP인데 기록을 고쳐 기준 미만이 된 경우: 회수
        """
        result = SettleResult(y, m)
        today = self.today()
        thr = self.threshold
        next_end = month_end(*add_months(y, m, 1))
        totals = self.month_totals(y, m)
        before = {v.user_id: v for v in self.vip_members()}

        if next_end >= today:  # 이미 지나간 기간의 VIP는 주지 않는다
            for user_id, total in sorted(totals.items()):
                if total < thr:
                    continue
                current = before.get(user_id)
                if current is None or current.vip_until < next_end:
                    self.set_vip(user_id, next_end, REASON_PERFORMANCE)
                until = max(next_end, current.vip_until) if current else next_end
                (result.kept if current else result.new).append(user_id)
                result.changes.append(RoleChange(user_id, True, f"{m}월 실적 {won(total)}", until))

        this_month_start = month_start(today.year, today.month)
        for v in self.vip_members():
            total = totals.get(v.user_id, 0)
            expired = v.vip_until < this_month_start
            invalid = (v.reason in (REASON_PERFORMANCE, REASON_EARLY) and v.vip_until == next_end
                       and total < thr)
            if expired or invalid:
                self.remove_vip(v.user_id)
                result.revoked.append((v.user_id, total))
                result.changes.append(RoleChange(v.user_id, False, f"{m}월 합계 {won(total)}"))

        last = self.get_setting("last_settled_month")
        if not last or parse_month_label(last) < (y, m):
            self.set_setting("last_settled_month", month_label(y, m))
        return result

    def pending_settlements(self) -> list[tuple[int, int]]:
        """아직 정산하지 않은 지난 달 목록 (봇이 꺼져 있어 놓친 정산 포함)."""
        today = self.today()
        prev = add_months(today.year, today.month, -1)
        last = self.get_setting("last_settled_month")
        if not last:  # 처음 켜진 경우: 도입 전 달은 정산하지 않는다
            self.set_setting("last_settled_month", month_label(*prev))
            return []
        months = []
        cur = add_months(*parse_month_label(last), 1)
        while cur <= prev:
            months.append(cur)
            cur = add_months(*cur, 1)
        return months

    # ---------------------------------------------------------- 현황
    def in_warn_period(self) -> bool:
        today = self.today()
        end = month_end(today.year, today.month)
        return today >= end - timedelta(days=self.warn_days)

    def will_be_revoked(self, v: VipMember, total: int) -> bool:
        """다음 1일 정산에서 회수될 VIP인지."""
        today = self.today()
        return v.vip_until <= month_end(today.year, today.month) and total < self.threshold

    def status_rows(self) -> list[StatusRow]:
        """이번 달 누적 현황: 이번 달 후원자 + 현재 VIP, 누적 금액 순."""
        today = self.today()
        totals = self.month_totals(today.year, today.month)
        vips = {v.user_id: v for v in self.vip_members()}
        thr = self.threshold
        warn_period = self.in_warn_period()
        rows = []
        for user_id in set(totals) | set(vips):
            total = totals.get(user_id, 0)
            v = vips.get(user_id)
            warn = False
            if v:
                label = f"VIP ({short_date(v.vip_until)}까지)"
                if warn_period and self.will_be_revoked(v, total):
                    warn = True
                    label += f" · 회수 예정, {won(thr - total)} 부족"
            elif total >= thr:
                label = "다음 달 VIP 예정"
            else:
                label = f"VIP까지 {won(thr - total)}"
            rows.append(StatusRow(user_id, total, v, label, warn))
        rows.sort(key=lambda r: (-r.total, r.user_id))
        return rows
