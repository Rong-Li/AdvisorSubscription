"""America/Toronto calendar helpers and fixed period-boundary UTC windows."""

import calendar
import re
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

_MONTH_PATTERN = re.compile(r'(\d{4})-(\d{2})')
_QUARTER_END_MONTHS = frozenset({3, 6, 9, 12})


def _parse_month(month: str) -> tuple[int, int]:
    """Validate and parse a YYYY-MM string into (year, month_num)."""
    match = _MONTH_PATTERN.fullmatch(month)
    if not match:
        raise ValueError(f'Invalid month format (expected YYYY-MM): {month!r}')
    year = int(match.group(1))
    month_num = int(match.group(2))
    if not 1 <= month_num <= 12:
        raise ValueError(f'Month number out of range (01-12): {month!r}')
    return year, month_num


def month_utc_bounds(month: str, tz_name: str = 'America/Toronto') -> tuple[datetime, datetime]:
    """Return inclusive (start_utc, end_utc) covering the full calendar month in tz_name."""
    year, month_num = _parse_month(month)
    tz = ZoneInfo(tz_name)
    start_local = datetime(year, month_num, 1, 0, 0, 0, tzinfo=tz)
    next_year, next_month = (year + 1, 1) if month_num == 12 else (year, month_num + 1)
    next_start_utc = datetime(next_year, next_month, 1, 0, 0, 0, tzinfo=tz).astimezone(timezone.utc)
    return start_local.astimezone(timezone.utc), next_start_utc - timedelta(microseconds=1)


def previous_completed_month(now_utc: datetime, tz_name: str = 'America/Toronto') -> str:
    """Return the YYYY-MM key of the calendar month prior to now_utc in tz_name."""
    aware_utc = now_utc.replace(tzinfo=timezone.utc) if now_utc.tzinfo is None else now_utc.astimezone(timezone.utc)
    local_dt = aware_utc.astimezone(ZoneInfo(tz_name))
    prev_year, prev_month = (local_dt.year - 1, 12) if local_dt.month == 1 else (local_dt.year, local_dt.month - 1)
    return f'{prev_year:04d}-{prev_month:02d}'


def trailing_month_keys(month: str, count: int) -> list[str]:
    """Return the count YYYY-MM keys strictly preceding month, ordered most recent first."""
    if count < 0:
        raise ValueError(f'count must be non-negative, got {count}')
    year, month_num = _parse_month(month)
    keys: list[str] = []
    for _ in range(count):
        if month_num == 1:
            year -= 1
            month_num = 12
        else:
            month_num -= 1
        keys.append(f'{year:04d}-{month_num:02d}')
    return keys


def same_month_last_year(month: str) -> str:
    """Return the YYYY-MM key for the same calendar month one year earlier."""
    year, month_num = _parse_month(month)
    return f'{year - 1:04d}-{month_num:02d}'


def quarter_closing_window_utc(
    quarter_end_month: str,
    tz_name: str = 'America/Toronto',
) -> tuple[datetime, datetime, datetime]:
    """Return fixed UTC bounds [Q_end - 2d 00:00, Q_end + 1d 10:00:00] and target Q_end 23:59:59 in tz_name."""
    year, month_num = _parse_month(quarter_end_month)
    if month_num not in _QUARTER_END_MONTHS:
        raise ValueError(f'quarter_end_month must end in 03, 06, 09, or 12, got {quarter_end_month!r}')
    tz = ZoneInfo(tz_name)
    last_day = calendar.monthrange(year, month_num)[1]
    q_end_date = date(year, month_num, last_day)

    window_start_utc = datetime.combine(q_end_date - timedelta(days=2), time(0, 0, 0), tzinfo=tz).astimezone(timezone.utc)
    window_end_utc = datetime.combine(q_end_date + timedelta(days=1), time(10, 0, 0), tzinfo=tz).astimezone(timezone.utc)
    target_quarter_end_utc = datetime.combine(q_end_date, time(23, 59, 59), tzinfo=tz).astimezone(timezone.utc)
    return window_start_utc, window_end_utc, target_quarter_end_utc


def year_start_baseline_window_utc(
    year: int,
    tz_name: str = 'America/Toronto',
) -> tuple[datetime, datetime, datetime]:
    """Return (dec29_utc, jan5_end_utc, jan1_midnight_utc) for start-of-year baseline matching."""
    tz = ZoneInfo(tz_name)
    dec29_utc = datetime(year - 1, 12, 29, 0, 0, 0, tzinfo=tz).astimezone(timezone.utc)
    jan5_end_utc = datetime(year, 1, 6, 0, 0, 0, tzinfo=tz).astimezone(timezone.utc) - timedelta(microseconds=1)
    jan1_midnight_utc = datetime(year, 1, 1, 0, 0, 0, tzinfo=tz).astimezone(timezone.utc)
    return dec29_utc, jan5_end_utc, jan1_midnight_utc
