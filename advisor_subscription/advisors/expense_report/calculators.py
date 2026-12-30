"""Pure-Python deterministic calculators for monthly expense analysis and hygiene audits."""

import calendar
from collections import defaultdict
from collections.abc import Callable
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from advisor_subscription.advisors.expense_report.dates import (
    month_utc_bounds,
    quarter_closing_window_utc,
    same_month_last_year,
    trailing_month_keys,
    year_start_baseline_window_utc,
)
from advisor_subscription.advisors.expense_report.mongo_ro import BalanceSnapshot, CadExpense, CashStatus, ScheduleRecord

REGULAR_EARNING_CATEGORIES = frozenset({'Salary'})
WINDFALL_EARNING_CATEGORIES = frozenset({'Tax Return', 'Cash Back'})
EARNING_CATEGORIES = REGULAR_EARNING_CATEGORIES | WINDFALL_EARNING_CATEGORIES

LIVING_EXPENSE_CATEGORIES = frozenset(
    {
        'Groceries',
        'Dine Out',
        'Shopping',
        'Car',
        'Entertainment',
        'Medical',
        'Transportation',
        'Personal Improvement',
        'Housing',
        'Home Improvement',
        'Utilities',
        'Gift',
        'Travel',
        'Pet',
        'Miscellaneous',
    }
)
INVESTMENT_CATEGORY = 'Investment'
FIXED_EXPENSE_CATEGORIES = frozenset({'Housing', 'Utilities'})

_DUPLICATE_WINDOW_SECONDS = 48 * 3600
_STALE_CASH_MAX_DAYS = 60
_NOTABLE_MIN_DELTA_CAD = 50.0
_NOTABLE_MIN_DELTA_PCT = 20.0
_MAX_RECON_LOOKBACK_DAYS = 210  # 2 quarters (2 * 105d buffer)
_MISSED_QUARTER_MAX_DAYS = 105
_RECONCILIATION_TOLERANCE_PCT = 0.02
_QUARTER_END_MONTHS = frozenset({3, 6, 9, 12})


def _ensure_utc(dt: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _parse_year_month(month: str) -> tuple[int, int]:
    """Validate YYYY-MM via dates helpers and return (year, month_num)."""
    same_month_last_year(month)
    return int(month[:4]), int(month[5:7])


def _signed_amount(exp: CadExpense) -> float:
    """Return natural signed CAD contribution (Credit-Debit for earnings, Debit-Credit for expenses)."""
    if exp.category in EARNING_CATEGORIES:
        return exp.amount if exp.transaction_type == 'Credit' else -exp.amount
    return exp.amount if exp.transaction_type == 'Debit' else -exp.amount


def _is_fixed_living_expense(exp: CadExpense) -> bool:
    """Return True when a living expense is recurring or in Housing/Utilities."""
    return exp.recurring_payment or exp.category in FIXED_EXPENSE_CATEGORIES


def _pct_delta(current: float, baseline: float | None) -> float | None:
    """Compute percentage delta rounded to 2 decimals, or None when baseline is unavailable/zero."""
    if baseline is None or baseline == 0.0:
        return None
    return round(((current - baseline) / abs(baseline)) * 100.0, 2)


def _is_notable_delta(delta_cad: float | None, delta_pct: float | None) -> bool:
    """Filter out low-dollar noise before flagging a category change as notable."""
    if delta_cad is None or abs(delta_cad) < _NOTABLE_MIN_DELTA_CAD:
        return False
    return delta_pct is None or abs(delta_pct) >= _NOTABLE_MIN_DELTA_PCT


def _aggregate_expense_flows(expenses: list[CadExpense]) -> dict:
    """Aggregate signed CAD earnings, living spending, investment, and raw debit/credit sums."""
    regular_earnings = 0.0
    windfall_earnings = 0.0
    net_living_spending = 0.0
    net_investment = 0.0
    fixed_spending = 0.0
    discretionary_spending = 0.0
    total_debits = 0.0
    total_credits = 0.0

    living_totals: dict[str, float] = defaultdict(float)
    earning_totals: dict[str, float] = defaultdict(float)

    for exp in expenses:
        if exp.transaction_type == 'Debit':
            total_debits += exp.amount
        elif exp.transaction_type == 'Credit':
            total_credits += exp.amount

        signed = _signed_amount(exp)
        if exp.category in REGULAR_EARNING_CATEGORIES:
            regular_earnings += signed
            earning_totals[exp.category] += signed
        elif exp.category in WINDFALL_EARNING_CATEGORIES:
            windfall_earnings += signed
            earning_totals[exp.category] += signed
        elif exp.category == INVESTMENT_CATEGORY:
            net_investment += signed
        elif exp.category in LIVING_EXPENSE_CATEGORIES:
            net_living_spending += signed
            living_totals[exp.category] += signed
            if _is_fixed_living_expense(exp):
                fixed_spending += signed
            else:
                discretionary_spending += signed

    return {
        'regular_earnings': regular_earnings,
        'windfall_earnings': windfall_earnings,
        'net_living_spending': net_living_spending,
        'net_investment': net_investment,
        'fixed_spending': fixed_spending,
        'discretionary_spending': discretionary_spending,
        'total_debits': total_debits,
        'total_credits': total_credits,
        'living_totals': living_totals,
        'earning_totals': earning_totals,
    }


def compute_monthly_overview(month: str, expenses: list[CadExpense]) -> dict:
    """Compute deterministic monthly CAD totals, fixed/discretionary split, and savings rate."""
    _parse_year_month(month)
    flows = _aggregate_expense_flows(expenses)

    regular_earnings = flows['regular_earnings']
    windfall_earnings = flows['windfall_earnings']
    net_living_spending = flows['net_living_spending']
    net_investment = flows['net_investment']
    fixed_spending = flows['fixed_spending']
    discretionary_spending = flows['discretionary_spending']
    total_debits = flows['total_debits']
    total_credits = flows['total_credits']
    living_totals = flows['living_totals']
    earning_totals = flows['earning_totals']

    net_earnings = regular_earnings + windfall_earnings
    net_cash_saved = net_earnings - net_living_spending
    net_savings_rate = round(net_cash_saved / net_earnings, 6) if net_earnings > 0.0 else None

    sorted_living = {cat: round(val, 2) for cat, val in sorted(living_totals.items(), key=lambda item: (-item[1], item[0]))}
    sorted_earnings = {cat: round(val, 2) for cat, val in sorted(earning_totals.items(), key=lambda item: (-item[1], item[0]))}

    return {
        'month': month,
        'transaction_count': len(expenses),
        'regular_earnings_cad': round(regular_earnings, 2),
        'windfall_earnings_cad': round(windfall_earnings, 2),
        'net_earnings_cad': round(net_earnings, 2),
        'net_living_spending_cad': round(net_living_spending, 2),
        'net_investment_cad': round(net_investment, 2),
        'fixed_spending_cad': round(fixed_spending, 2),
        'discretionary_spending_cad': round(discretionary_spending, 2),
        'net_cash_saved_cad': round(net_cash_saved, 2),
        'net_savings_rate': net_savings_rate,
        'total_debits_cad': round(total_debits, 2),
        'total_credits_cad': round(total_credits, 2),
        'living_category_totals': sorted_living,
        'earning_category_totals': sorted_earnings,
    }


def _category_net_map(expenses: list[CadExpense]) -> dict[str, float]:
    """Aggregate signed CAD totals per category for one month."""
    totals: dict[str, float] = defaultdict(float)
    for exp in expenses:
        totals[exp.category] += _signed_amount(exp)
    return dict(totals)


def compute_category_comparisons(month: str, expenses_by_month: dict[str, list[CadExpense]]) -> dict:
    """Compare target month category totals against prior month, YoY, and trailing 6-month average."""
    trailing_6 = trailing_month_keys(month, 6)
    prior_month = trailing_6[0]
    yoy_month = same_month_last_year(month)

    month_maps = {key: _category_net_map(rows) for key, rows in expenses_by_month.items()}
    current_map = month_maps.get(month, {})
    prior_map = month_maps.get(prior_month)
    yoy_map = month_maps.get(yoy_month)

    categories: set[str] = set(current_map)
    if prior_map is not None:
        categories.update(prior_map)
    if yoy_map is not None:
        categories.update(yoy_map)
    for key in trailing_6:
        if key in month_maps:
            categories.update(month_maps[key])

    results: dict[str, dict] = {}
    for category in sorted(categories, key=lambda cat: (-current_map.get(cat, 0.0), cat)):
        current_val = round(current_map.get(category, 0.0), 2)

        prior_val = round(prior_map.get(category, 0.0), 2) if prior_map is not None else None
        mom_delta = round(current_val - prior_val, 2) if prior_val is not None else None
        mom_pct = _pct_delta(current_val, prior_val)

        yoy_val = round(yoy_map.get(category, 0.0), 2) if yoy_map is not None else None
        yoy_delta = round(current_val - yoy_val, 2) if yoy_val is not None else None
        yoy_pct = _pct_delta(current_val, yoy_val)

        trailing_vals = [month_maps[k].get(category, 0.0) for k in trailing_6 if k in month_maps]
        rolling_6m_avg = round(sum(trailing_vals) / len(trailing_vals), 2) if trailing_vals else None
        rolling_6m_delta = round(current_val - rolling_6m_avg, 2) if rolling_6m_avg is not None else None
        rolling_6m_pct = _pct_delta(current_val, rolling_6m_avg)

        notable = any(
            [
                _is_notable_delta(mom_delta, mom_pct),
                _is_notable_delta(yoy_delta, yoy_pct),
                _is_notable_delta(rolling_6m_delta, rolling_6m_pct),
            ]
        )

        results[category] = {
            'current_net_cad': current_val,
            'prior_month_net_cad': prior_val,
            'mom_delta_cad': mom_delta,
            'mom_delta_pct': mom_pct,
            'yoy_net_cad': yoy_val,
            'yoy_delta_cad': yoy_delta,
            'yoy_delta_pct': yoy_pct,
            'rolling_6m_avg_cad': rolling_6m_avg,
            'rolling_6m_delta_cad': rolling_6m_delta,
            'rolling_6m_delta_pct': rolling_6m_pct,
            'is_notable_change': notable,
        }

    return {
        'month': month,
        'prior_month': prior_month,
        'yoy_month': yoy_month,
        'trailing_6_months': trailing_6,
        'categories': results,
    }


def expected_schedule_occurrences(schedule: ScheduleRecord, month: str) -> int:
    """Count expected occurrences of a ScheduleRecord in YYYY-MM matching LambdaApps rules."""
    year, month_num = _parse_year_month(month)
    days_in_month = calendar.monthrange(year, month_num)[1]

    start_d = schedule.start_date.astimezone(timezone.utc).date()
    end_d = schedule.end_date.astimezone(timezone.utc).date() if schedule.end_date is not None else None
    monthly_days = set(schedule.monthly_dates or [])

    count = 0
    for day_num in range(1, days_in_month + 1):
        current = date(year, month_num, day_num)
        if current < start_d:
            continue
        if end_d is not None and current > end_d:
            continue

        if schedule.frequency == 'Weekly':
            if (current - start_d).days % 7 == 0:
                count += 1
        elif schedule.frequency == 'Biweekly':
            if (current - start_d).days % 14 == 0:
                count += 1
        elif schedule.frequency == 'Monthly' and current.day in monthly_days:
            count += 1

    return count


def _schedule_matches_expense(schedule: ScheduleRecord, exp: CadExpense) -> bool:
    """Return True if a recurring expense matches a payment schedule's signature."""
    if not exp.recurring_payment:
        return False
    if exp.category != schedule.category or exp.transaction_type != schedule.transaction_type:
        return False
    if abs(exp.amount - schedule.amount) >= 0.01:
        return False
    sched_merchant = (schedule.merchant or '').strip().casefold()
    if sched_merchant:
        exp_merchant = (exp.merchant or '').strip().casefold()
        return exp_merchant == sched_merchant
    return True


def _detect_duplicates(month_expenses: list[CadExpense]) -> list[dict]:
    """Detect suspected duplicate entries within 48h, excluding Salary credits."""
    grouped: dict[tuple[str, str, float, str], list[CadExpense]] = defaultdict(list)
    for exp in month_expenses:
        if exp.category == 'Salary' and exp.transaction_type == 'Credit':
            continue
        norm_merchant = (exp.merchant or '').strip().casefold()
        key = (exp.category, exp.transaction_type, round(exp.amount, 2), norm_merchant)
        grouped[key].append(exp)

    issues: list[dict] = []
    for (category, txn_type, amount_cad, norm_merchant), items in grouped.items():
        if len(items) < 2:
            continue
        ordered = sorted(items, key=lambda item: item.created_at)
        for idx in range(1, len(ordered)):
            prev_exp = ordered[idx - 1]
            curr_exp = ordered[idx]
            delta_seconds = (curr_exp.created_at - prev_exp.created_at).total_seconds()
            if delta_seconds > _DUPLICATE_WINDOW_SECONDS:
                continue
            if not norm_merchant:
                prev_desc = (prev_exp.description or '').strip().casefold()
                curr_desc = (curr_exp.description or '').strip().casefold()
                if prev_desc and curr_desc and prev_desc != curr_desc:
                    continue
            issues.append(
                {
                    'type': 'suspected_duplicate',
                    'severity': 'medium',
                    'category': category,
                    'transaction_type': txn_type,
                    'amount_cad': amount_cad,
                    'merchant': curr_exp.merchant,
                    'hours_apart': round(delta_seconds / 3600.0, 2),
                    'first_at_utc': prev_exp.created_at.isoformat(),
                    'second_at_utc': curr_exp.created_at.isoformat(),
                    'message': f'Possible duplicate {category} {txn_type} of ${amount_cad:.2f} within {delta_seconds / 3600.0:.1f}h.',
                }
            )
    return issues


def audit_logging_and_hygiene(
    month: str,
    month_expenses: list[CadExpense],
    schedules: list[ScheduleRecord],
    cash: CashStatus,
    as_of_date: date,
    expected_min_monthly_paychecks: int = 4,
) -> dict:
    """Run deterministic logging-error and hygiene checks for the target month."""
    _parse_year_month(month)
    issues: list[dict] = []

    flipped_count = 0
    for exp in month_expenses:
        if exp.category in EARNING_CATEGORIES and exp.transaction_type == 'Debit':
            flipped_count += 1
            issues.append(
                {
                    'type': 'flipped_earning_debit',
                    'severity': 'high',
                    'category': exp.category,
                    'amount_cad': round(exp.amount, 2),
                    'merchant': exp.merchant,
                    'created_at_utc': exp.created_at.isoformat(),
                    'message': f'{exp.category} of ${exp.amount:.2f} was logged as Debit instead of Credit.',
                }
            )

    salary_entries = [exp for exp in month_expenses if exp.category == 'Salary']
    if len(salary_entries) < expected_min_monthly_paychecks:
        issues.append(
            {
                'type': 'missing_expected_salary',
                'severity': 'high',
                'salary_entry_count': len(salary_entries),
                'expected_min_monthly_paychecks': expected_min_monthly_paychecks,
                'message': f'Only {len(salary_entries)} Salary entries found in {month} (expected at least {expected_min_monthly_paychecks}).',
            }
        )

    for schedule in schedules:
        expected_count = expected_schedule_occurrences(schedule, month)
        if expected_count == 0:
            continue
        actual_count = sum(1 for exp in month_expenses if _schedule_matches_expense(schedule, exp))
        if actual_count < expected_count:
            issues.append(
                {
                    'type': 'missed_payment_schedule',
                    'severity': 'medium',
                    'schedule_name': schedule.name,
                    'category': schedule.category,
                    'transaction_type': schedule.transaction_type,
                    'amount_cad': round(schedule.amount, 2),
                    'merchant': schedule.merchant,
                    'expected_count': expected_count,
                    'actual_count': actual_count,
                    'message': f'Schedule "{schedule.name}" expected {expected_count} recurring entries in {month}, found {actual_count}.',
                }
            )

    issues.extend(_detect_duplicates(month_expenses))

    cash_days_stale: int | None = None
    if cash.last_updated_date is not None:
        cash_days_stale = (as_of_date - cash.last_updated_date).days

    if (cash.balance != 0.0 or cash.recent_transaction_count > 0) and (
        cash.last_updated_date is None or (cash_days_stale is not None and cash_days_stale > _STALE_CASH_MAX_DAYS)
    ):
        issues.append(
            {
                'type': 'stale_cash_balance',
                'severity': 'low',
                'cash_balance_cad': round(cash.balance, 2),
                'last_updated_date': cash.last_updated_date.isoformat() if cash.last_updated_date else None,
                'days_since_update': cash_days_stale,
                'message': f'Physical cash balance (${cash.balance:.2f}) has not been updated recently.',
            }
        )

    return {
        'month': month,
        'issue_count': len(issues),
        'issues': issues,
        'salary_entry_count': len(salary_entries),
        'expected_min_monthly_paychecks': expected_min_monthly_paychecks,
        'flipped_earning_count': flipped_count,
        'schedules_checked': len(schedules),
        'cash_status': {
            'balance_cad': round(cash.balance, 2),
            'last_updated_date': cash.last_updated_date.isoformat() if cash.last_updated_date else None,
            'recent_transaction_count': cash.recent_transaction_count,
            'days_since_update': cash_days_stale,
        },
    }


def _pick_closest_snapshot(snapshots: list[BalanceSnapshot], target_utc: datetime) -> BalanceSnapshot | None:
    """Return the snapshot closest in time to target_utc, tie-breaking on the latest timestamp."""
    if not snapshots:
        return None
    return min(
        snapshots,
        key=lambda snap: (
            abs((_ensure_utc(snap.record_time) - target_utc).total_seconds()),
            -_ensure_utc(snap.record_time).timestamp(),
        ),
    )


def _closing_window_for_month(month: str, tz_name: str) -> tuple[datetime, datetime, datetime]:
    """Return fixed closing-balance UTC window and target end UTC for month (or quarter)."""
    year, month_num = _parse_year_month(month)
    if month_num in _QUARTER_END_MONTHS:
        return quarter_closing_window_utc(month, tz_name)
    tz = ZoneInfo(tz_name)
    last_day = calendar.monthrange(year, month_num)[1]
    end_date = date(year, month_num, last_day)
    window_start_utc = datetime.combine(end_date - timedelta(days=2), time(0, 0, 0), tzinfo=tz).astimezone(timezone.utc)
    window_end_utc = datetime.combine(end_date + timedelta(days=1), time(10, 0, 0), tzinfo=tz).astimezone(timezone.utc)
    target_end_utc = datetime.combine(end_date, time(23, 59, 59), tzinfo=tz).astimezone(timezone.utc)
    return window_start_utc, window_end_utc, target_end_utc


def compute_quarterly_reconciliation(
    quarter_end_month: str,
    balances: list[BalanceSnapshot],
    fetch_expenses_fn: Callable[[datetime, datetime], list[CadExpense]],
    tz_name: str = 'America/Toronto',
) -> dict:
    """Reconcile a quarter-end CAD balance snapshot against the most recent prior snapshot."""
    window_start_utc, window_end_utc, target_quarter_end_utc = quarter_closing_window_utc(quarter_end_month, tz_name)
    closing_candidates = [snap for snap in balances if window_start_utc <= _ensure_utc(snap.record_time) <= window_end_utc]
    closing = _pick_closest_snapshot(closing_candidates, target_quarter_end_utc)
    if closing is None:
        return {
            'quarter_end_month': quarter_end_month,
            'balance_found': False,
            'baseline_found': False,
            'window_start_utc': window_start_utc.isoformat(),
            'window_end_utc': window_end_utc.isoformat(),
        }

    closing_utc = _ensure_utc(closing.record_time)
    prior_candidates = [
        snap
        for snap in balances
        if _ensure_utc(snap.record_time) < closing_utc and (closing_utc - _ensure_utc(snap.record_time)) <= timedelta(days=_MAX_RECON_LOOKBACK_DAYS)
    ]
    if not prior_candidates:
        return {
            'quarter_end_month': quarter_end_month,
            'balance_found': True,
            'baseline_found': False,
            'closing_cad_balance': round(closing.cad_balance, 2),
            'closing_record_time_utc': closing_utc.isoformat(),
            'closing_note': closing.note,
            'missed_prior_quarter': False,
            'expected_cad_balance': None,
            'cad_difference': None,
            'within_2pct_tolerance': None,
        }

    prev = max(prior_candidates, key=lambda snap: _ensure_utc(snap.record_time))
    prev_utc = _ensure_utc(prev.record_time)
    span = closing_utc - prev_utc
    missed_prior_quarter = span > timedelta(days=_MISSED_QUARTER_MAX_DAYS)

    expenses = fetch_expenses_fn(prev_utc, closing_utc)
    flows = _aggregate_expense_flows(expenses)
    cad_total_credits = flows['total_credits']
    cad_total_debits = flows['total_debits']

    raw_expected = prev.cad_balance + cad_total_credits - cad_total_debits
    expected_cad_balance = round(raw_expected, 2)
    cad_difference = round(closing.cad_balance - raw_expected, 2)
    within_2pct_tolerance = abs(cad_difference) / max(abs(expected_cad_balance), 1.0) <= _RECONCILIATION_TOLERANCE_PCT

    flipped_earnings = sum(1 for exp in expenses if exp.category in EARNING_CATEGORIES and exp.transaction_type == 'Debit')
    suspected_duplicates = len(_detect_duplicates(expenses))

    return {
        'quarter_end_month': quarter_end_month,
        'balance_found': True,
        'baseline_found': True,
        'closing_cad_balance': round(closing.cad_balance, 2),
        'closing_record_time_utc': closing_utc.isoformat(),
        'closing_note': closing.note,
        'prior_cad_balance': round(prev.cad_balance, 2),
        'prior_record_time_utc': prev_utc.isoformat(),
        'prior_note': prev.note,
        'span_days': round(span.total_seconds() / 86400.0, 2),
        'missed_prior_quarter': missed_prior_quarter,
        'transaction_count': len(expenses),
        'cad_total_credits': round(cad_total_credits, 2),
        'cad_total_debits': round(cad_total_debits, 2),
        'expected_cad_balance': expected_cad_balance,
        'cad_difference': cad_difference,
        'within_2pct_tolerance': within_2pct_tolerance,
        'flipped_earning_debit_count': flipped_earnings,
        'suspected_duplicate_count': suspected_duplicates,
    }


def compute_annual_savings_goal(
    as_of_month: str,
    ytd_expenses: list[CadExpense],
    balances: list[BalanceSnapshot],
    annual_goal_cad: float = 50000.0,
    tz_name: str = 'America/Toronto',
) -> dict:
    """Compute YTD progress toward the annual CAD savings goal using bank delta or transaction fallback."""
    year, month_num = _parse_year_month(as_of_month)
    flows = _aggregate_expense_flows(ytd_expenses)

    ytd_regular_earnings = flows['regular_earnings']
    ytd_windfall_earnings = flows['windfall_earnings']
    ytd_net_earnings = ytd_regular_earnings + ytd_windfall_earnings
    ytd_net_living_spending = flows['net_living_spending']
    ytd_net_investment = flows['net_investment']
    transaction_implied_savings = round(ytd_net_earnings - ytd_net_living_spending, 2)

    win_start, win_end, target_end = _closing_window_for_month(as_of_month, tz_name)
    closing_candidates = [snap for snap in balances if win_start <= _ensure_utc(snap.record_time) <= win_end]
    closing = _pick_closest_snapshot(closing_candidates, target_end)

    dec29_utc, jan5_end_utc, jan1_midnight_utc = year_start_baseline_window_utc(year, tz_name)
    baseline_candidates = [snap for snap in balances if dec29_utc <= _ensure_utc(snap.record_time) <= jan5_end_utc]
    baseline = _pick_closest_snapshot(baseline_candidates, jan1_midnight_utc)
    baseline_in_jan1_window = baseline is not None

    if baseline is None:
        _, as_of_end_utc = month_utc_bounds(as_of_month, tz_name)
        upper_bound = _ensure_utc(closing.record_time) if closing is not None else as_of_end_utc
        in_year_candidates = [snap for snap in balances if jan1_midnight_utc <= _ensure_utc(snap.record_time) < upper_bound]
        if in_year_candidates:
            baseline = min(in_year_candidates, key=lambda snap: _ensure_utc(snap.record_time))

    if closing is not None and baseline is not None and _ensure_utc(baseline.record_time) < _ensure_utc(closing.record_time):
        used_transaction_fallback = False
        cad_balance_delta: float | None = round(closing.cad_balance - baseline.cad_balance, 2)
        ytd_total_saved_cad = round(ytd_net_investment + cad_balance_delta, 2)
    else:
        used_transaction_fallback = True
        cad_balance_delta = None
        ytd_total_saved_cad = transaction_implied_savings

    months_remaining = 12 - month_num
    remaining_to_goal = round(max(annual_goal_cad - ytd_total_saved_cad, 0.0), 2)
    goal_progress_pct = round((ytd_total_saved_cad / annual_goal_cad) * 100.0, 2) if annual_goal_cad > 0.0 else None
    required_monthly_run_rate = round(remaining_to_goal / months_remaining, 2) if months_remaining > 0 else None

    return {
        'as_of_month': as_of_month,
        'year': year,
        'annual_goal_cad': round(annual_goal_cad, 2),
        'used_transaction_fallback': used_transaction_fallback,
        'ytd_regular_earnings_cad': round(ytd_regular_earnings, 2),
        'windfall_earnings_cad': round(ytd_windfall_earnings, 2),
        'ytd_net_earnings_cad': round(ytd_net_earnings, 2),
        'ytd_net_living_spending_cad': round(ytd_net_living_spending, 2),
        'ytd_net_investment_cad': round(ytd_net_investment, 2),
        'cad_balance_delta': cad_balance_delta,
        'ytd_total_saved_cad': ytd_total_saved_cad,
        'core_savings_cad': round(ytd_total_saved_cad - ytd_windfall_earnings, 2),
        'transaction_implied_savings_cad': transaction_implied_savings,
        'goal_progress_pct': goal_progress_pct,
        'goal_met': ytd_total_saved_cad >= annual_goal_cad,
        'remaining_to_goal_cad': remaining_to_goal,
        'months_elapsed': month_num,
        'months_remaining': months_remaining,
        'required_monthly_run_rate_cad': required_monthly_run_rate,
        'baseline_in_jan1_window': baseline_in_jan1_window,
        'baseline_cad_balance': round(baseline.cad_balance, 2) if baseline is not None else None,
        'baseline_record_time_utc': _ensure_utc(baseline.record_time).isoformat() if baseline is not None else None,
        'closing_cad_balance': round(closing.cad_balance, 2) if closing is not None else None,
        'closing_record_time_utc': _ensure_utc(closing.record_time).isoformat() if closing is not None else None,
    }
