from __future__ import annotations

import csv
import datetime as dt
import hashlib
import hmac
import io
import re
import secrets
from collections.abc import Collection, Iterator, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.modules.orgs.receipts import escape_csv_cell

DEFAULT_TIMEZONE = "Asia/Shanghai"


class AttendanceSessionStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class AttendanceRecordStatus(StrEnum):
    PRESENT = "present"
    LATE = "late"
    EXCUSED = "excused"
    ABSENT = "absent"


class FortuneLevel(StrEnum):
    DA_JI = "大吉"
    ZHONG_JI = "中吉"
    XIAO_JI = "小吉"
    PING = "平"
    XIAO_XIONG = "小凶"
    DA_XIONG = "大凶"


FORTUNE_LEVELS: tuple[FortuneLevel, ...] = (
    FortuneLevel.DA_JI,
    FortuneLevel.ZHONG_JI,
    FortuneLevel.XIAO_JI,
    FortuneLevel.PING,
    FortuneLevel.XIAO_XIONG,
    FortuneLevel.DA_XIONG,
)


@dataclass(frozen=True)
class FortuneAdviceItem:
    title: str
    detail: str


@dataclass(frozen=True)
class DailyFortune:
    level: FortuneLevel
    good: tuple[FortuneAdviceItem, FortuneAdviceItem]
    bad: tuple[FortuneAdviceItem, FortuneAdviceItem]


GOOD_ADVICE_POOL: tuple[FortuneAdviceItem, ...] = (
    FortuneAdviceItem("写线段树", "区间修改与懒标记一次写对"),
    FortuneAdviceItem("刷图论题", "最短路与拓扑排序思路清晰"),
    FortuneAdviceItem("写动态规划", "状态转移方程一眼看穿"),
    FortuneAdviceItem("对拍查错", "随机数据三秒定位边界反例"),
    FortuneAdviceItem("手算样例", "从最小数据发现关键单调性"),
    FortuneAdviceItem("复习二分答案", "上下界与 check 函数稳妥收敛"),
    FortuneAdviceItem("优化时间复杂度", "果断降维从 TLE 变 AC"),
    FortuneAdviceItem("检查数组范围", "提前避开越界与 RE 陷阱"),
    FortuneAdviceItem("整理错题笔记", "同类数据结构题不再返工"),
    FortuneAdviceItem("细读题目约束", "顺手抓住 n=1 与零值特判"),
    FortuneAdviceItem("练习模拟赛", "前两题节奏稳健拿满部分分"),
    FortuneAdviceItem("使用快速读入", "大数据读入耗时大幅下降"),
)

BAD_ADVICE_POOL: tuple[FortuneAdviceItem, ...] = (
    FortuneAdviceItem("盲目提交", "未测边界样例直接交题容易吃罚时"),
    FortuneAdviceItem("忽视 long long", "中间乘法悄悄溢出导致 WA"),
    FortuneAdviceItem("多测不清空", "上一组残留状态污染后续答案"),
    FortuneAdviceItem("死磕单一思路", "卡壳超过二十分钟仍不换角度"),
    FortuneAdviceItem("跳过复杂度估算", "写完才发现 O(n^2) 必然超时"),
    FortuneAdviceItem("轻视最小特判", "空集合与单元素用例容易翻车"),
    FortuneAdviceItem("全局变量重名", "局部遮蔽让调试方向南辕北辙"),
    FortuneAdviceItem("忘记负数取模", "减法后未加模数输出负值"),
    FortuneAdviceItem("忽略空间限制", "二维数组直接超限触发 MLE"),
    FortuneAdviceItem("硬编码样例输出", "评测隐藏数据覆盖全面无处藏身"),
    FortuneAdviceItem("熬夜赶题", "疲劳下把小于号写成大于号"),
    FortuneAdviceItem("不测极端数据", "链状树或全零序列轻松卡掉递归"),
)


def resolve_timezone(timezone_name: str | None) -> tuple[str, ZoneInfo]:
    candidate = (timezone_name or "").strip() or DEFAULT_TIMEZONE
    try:
        return candidate, ZoneInfo(candidate)
    except ZoneInfoNotFoundError:
        return DEFAULT_TIMEZONE, ZoneInfo(DEFAULT_TIMEZONE)


def as_aware_utc(value: dt.datetime) -> dt.datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=dt.timezone.utc)
    return value.astimezone(dt.timezone.utc)


def resolve_local_date(now_utc: dt.datetime, timezone_name: str | None = None) -> dt.date:
    _, tz = resolve_timezone(timezone_name)
    return as_aware_utc(now_utc).astimezone(tz).date()


def local_day_bounds_utc(
    local_date: dt.date,
    timezone_name: str | None = None,
) -> tuple[dt.datetime, dt.datetime]:
    _, tz = resolve_timezone(timezone_name)
    start_local = dt.datetime.combine(local_date, dt.time.min, tzinfo=tz)
    end_local = dt.datetime.combine(local_date + dt.timedelta(days=1), dt.time.min, tzinfo=tz)
    start_utc = start_local.astimezone(dt.timezone.utc).replace(tzinfo=None)
    end_utc = end_local.astimezone(dt.timezone.utc).replace(tzinfo=None)
    return start_utc, end_utc


def compute_daily_checkin_streak(
    checkin_dates: Collection[dt.date],
    today: dt.date,
) -> tuple[int, bool]:
    date_set = set(checkin_dates)
    checked_in_today = today in date_set
    if checked_in_today:
        cursor = today
    elif (today - dt.timedelta(days=1)) in date_set:
        cursor = today - dt.timedelta(days=1)
    else:
        return 0, False

    streak = 0
    while cursor in date_set:
        streak += 1
        cursor -= dt.timedelta(days=1)
    return streak, checked_in_today


def _pick_two_distinct(
    pool: Sequence[FortuneAdviceItem],
    seed_a: int,
    seed_b: int,
) -> tuple[FortuneAdviceItem, FortuneAdviceItem]:
    n = len(pool)
    first_idx = seed_a % n
    second_idx = seed_b % (n - 1)
    if second_idx >= first_idx:
        second_idx += 1
    return pool[first_idx], pool[second_idx]


def compute_daily_fortune(
    user_id: int,
    local_date: dt.date,
    secret_salt: str,
) -> DailyFortune:
    message = f"daily-fortune:v1:{user_id}:{local_date.isoformat()}".encode("utf-8")
    digest = hmac.new(secret_salt.encode("utf-8"), message, hashlib.sha256).digest()

    level_seed = int.from_bytes(digest[0:4], "big")
    good_a = int.from_bytes(digest[4:8], "big")
    good_b = int.from_bytes(digest[8:12], "big")
    bad_a = int.from_bytes(digest[12:16], "big")
    bad_b = int.from_bytes(digest[16:20], "big")

    level = FORTUNE_LEVELS[level_seed % len(FORTUNE_LEVELS)]
    good = _pick_two_distinct(GOOD_ADVICE_POOL, good_a, good_b)
    bad = _pick_two_distinct(BAD_ADVICE_POOL, bad_a, bad_b)
    return DailyFortune(level=level, good=good, bad=bad)


def compute_attendance_rate(
    *,
    present: int,
    late: int,
    excused: int,
    absent: int,
) -> float | None:
    total_sessions = present + late + excused + absent
    denominator = total_sessions - excused
    if denominator <= 0:
        return None
    return (present + late) / denominator


CHECKIN_CODE_PATTERN = re.compile(r"^[0-9]{4,6}$", re.ASCII)


def validate_checkin_code(raw: str) -> str:
    cleaned = raw.strip()
    if not CHECKIN_CODE_PATTERN.fullmatch(cleaned):
        raise ValueError("Check-in code must be 4 to 6 ASCII digits")
    return cleaned


def generate_checkin_code(length: int = 6) -> str:
    if not (4 <= length <= 6):
        raise ValueError("checkin code length must be between 4 and 6 digits")
    return "".join(secrets.choice("0123456789") for _ in range(length))


def verify_checkin_code(provided: str, expected: str) -> bool:
    clean_provided = provided.strip()
    clean_expected = expected.strip()
    if not CHECKIN_CODE_PATTERN.fullmatch(clean_provided) or not CHECKIN_CODE_PATTERN.fullmatch(
        clean_expected
    ):
        return False
    return hmac.compare_digest(
        clean_provided.encode("utf-8"),
        clean_expected.encode("utf-8"),
    )


def format_attendance_rate_csv(rate: float | None) -> str:
    if rate is None:
        return "—"
    return f"{rate * 100:.1f}%"


@dataclass(frozen=True)
class CsvSessionColumn:
    session_id: int
    header_label: str


@dataclass(frozen=True)
class CsvStudentAttendanceRow:
    student_id: int
    username: str
    display_name: str
    present: int
    late: int
    excused: int
    absent: int
    total_sessions: int
    attendance_rate: float | None
    statuses_by_session: Mapping[int, str]


def iter_attendance_matrix_csv(
    sessions: Sequence[CsvSessionColumn],
    rows: Sequence[CsvStudentAttendanceRow],
) -> Iterator[str]:
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n", quoting=csv.QUOTE_MINIMAL)

    def _flush_row(values: Sequence[object]) -> str:
        writer.writerow(values)
        line = buffer.getvalue()
        buffer.seek(0)
        buffer.truncate(0)
        return line

    header = [
        "student_id",
        "username",
        "display_name",
        "present",
        "late",
        "excused",
        "absent",
        "total_sessions",
        "attendance_rate",
        *[escape_csv_cell(col.header_label) for col in sessions],
    ]
    yield _flush_row(header)

    for row in rows:
        cells: list[object] = [
            row.student_id,
            escape_csv_cell(row.username),
            escape_csv_cell(row.display_name),
            row.present,
            row.late,
            row.excused,
            row.absent,
            row.total_sessions,
            format_attendance_rate_csv(row.attendance_rate),
        ]
        for col in sessions:
            cell_status = row.statuses_by_session.get(col.session_id)
            cells.append(escape_csv_cell(cell_status) if cell_status is not None else "—")
        yield _flush_row(cells)
