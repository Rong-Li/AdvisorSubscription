from datetime import date, datetime, timezone

from advisor_subscription.advisors.expense_report.calculators import (
    audit_logging_and_hygiene,
    compute_category_comparisons,
    compute_monthly_highlights,
    compute_monthly_overview,
    expected_schedule_occurrences,
)
from advisor_subscription.advisors.expense_report.mongo_ro import CadExpense, CashStatus, ScheduleRecord


def _exp(amount: float, category: str, txn_type: str = 'Debit', day: int = 10, recurring: bool = False, merchant: str | None = None) -> CadExpense:
    return CadExpense(
        amount=amount,
        category=category,
        transaction_type=txn_type,
        created_at=datetime(2026, 3, day, 15, 0, tzinfo=timezone.utc),
        merchant=merchant,
        description=None,
        recurring_payment=recurring,
    )


def test_monthly_overview_separates_investment_windfalls_and_fixed_vs_discretionary():
    expenses = [
        _exp(6000.0, 'Salary', 'Credit', day=15),
        _exp(500.0, 'Tax Return', 'Credit', day=20),
        _exp(2000.0, 'Housing', 'Debit', day=1, recurring=True),
        _exp(400.0, 'Dine Out', 'Debit', day=12, recurring=False),
        _exp(1500.0, 'Investment', 'Debit', day=25, recurring=False),
    ]
    res = compute_monthly_overview('2026-03', expenses)
    assert res['regular_earnings_cad'] == 6000.0
    assert res['windfall_earnings_cad'] == 500.0
    assert res['net_earnings_cad'] == 6500.0
    assert res['net_living_spending_cad'] == 2400.0
    assert res['net_investment_cad'] == 1500.0
    assert res['fixed_spending_cad'] == 2000.0
    assert res['discretionary_spending_cad'] == 400.0
    assert res['net_cash_saved_cad'] == 4100.0
    assert round(res['net_savings_rate'], 4) == round(4100.0 / 6500.0, 4)


def test_monthly_overview_zero_earnings_and_net_refund_category():
    expenses = [_exp(300.0, 'Groceries', 'Debit'), _exp(500.0, 'Travel', 'Credit')]
    res = compute_monthly_overview('2026-03', expenses)
    assert res['net_earnings_cad'] == 0.0
    assert res['net_savings_rate'] is None
    assert res['net_living_spending_cad'] == -200.0


def test_audit_biweekly_salary_does_not_false_alarm_on_4_paychecks_or_double_flag_flipped_debit():
    # 3 Credit + 1 flipped Debit = 4 salary entries total -> flag flipped_earning_debit ONLY, NOT missing_expected_salary
    month_expenses = [
        _exp(3100.0, 'Salary', 'Credit', day=6, merchant='EmployerA'),
        _exp(3100.0, 'Salary', 'Credit', day=6, merchant='EmployerB'),  # Same day & amount: must NOT flag duplicate!
        _exp(3150.0, 'Salary', 'Credit', day=20, merchant='EmployerA'),
        _exp(3100.0, 'Salary', 'Debit', day=20, merchant='EmployerB'),  # Flipped!
        _exp(65.0, 'Dine Out', 'Debit', day=10, merchant='SushiA'),
        _exp(65.0, 'Dine Out', 'Debit', day=11, merchant='SushiB'),  # Different merchant -> NOT duplicate
        _exp(65.0, 'Dine Out', 'Debit', day=11, merchant='SushiA'),  # Same merchant within 48h -> duplicate!
    ]
    schedules = [
        ScheduleRecord('Internet', 80.0, 'Debit', 'Utilities', 'Bell', 'Monthly', [5], datetime(2026, 1, 1, tzinfo=timezone.utc), None),
        ScheduleRecord('Gym', 50.0, 'Debit', 'Entertainment', 'GoodLife', 'Biweekly', None, datetime(2026, 3, 2, tzinfo=timezone.utc), None),
    ]
    # Mar 2, Mar 16, Mar 30 => 3 expected biweekly occurrences; 0 logged -> missed_payment_schedule
    assert expected_schedule_occurrences(schedules[1], '2026-03') == 3

    cash = CashStatus(balance=120.0, last_updated_date=date(2025, 12, 1), recent_transaction_count=0)
    audit = audit_logging_and_hygiene('2026-03', month_expenses, schedules, cash, date(2026, 4, 1))
    issue_types = {i['type'] for i in audit['issues']}
    assert 'flipped_earning_debit' in issue_types
    assert 'missing_expected_salary' not in issue_types
    assert 'missed_payment_schedule' in issue_types
    assert 'suspected_duplicate' in issue_types
    assert 'stale_cash_balance' in issue_types


def test_audit_flags_missing_salary_when_under_4_total_entries():
    month_expenses = [_exp(3100.0, 'Salary', 'Credit', day=6), _exp(3100.0, 'Salary', 'Credit', day=20)]
    cash = CashStatus(balance=0.0, last_updated_date=None, recent_transaction_count=0)
    audit = audit_logging_and_hygiene('2026-03', month_expenses, [], cash, date(2026, 4, 1))
    assert any(i['type'] == 'missing_expected_salary' for i in audit['issues'])
    assert not any(i['type'] == 'stale_cash_balance' for i in audit['issues'])


def test_category_comparisons_computes_mom_yoy_and_6m_average():
    by_month = {
        '2026-03': [_exp(600.0, 'Dine Out')],
        '2026-02': [_exp(400.0, 'Dine Out')],
        '2026-01': [_exp(300.0, 'Dine Out')],
        '2025-12': [_exp(300.0, 'Dine Out')],
        '2025-11': [_exp(300.0, 'Dine Out')],
        '2025-10': [_exp(200.0, 'Dine Out')],
        '2025-09': [_exp(300.0, 'Dine Out')],
        '2025-03': [_exp(250.0, 'Dine Out')],
    }
    comp = compute_category_comparisons('2026-03', by_month)
    dine = comp['categories']['Dine Out']
    assert dine['current_net_cad'] == 600.0
    assert dine['mom_delta_cad'] == 200.0
    assert dine['yoy_delta_cad'] == 350.0
    assert dine['rolling_6m_avg_cad'] == 300.0
    assert dine['rolling_6m_delta_cad'] == 300.0


def test_expected_schedule_occurrences_weekly_and_bounded_monthly():
    weekly = ScheduleRecord('Transit', 30.0, 'Debit', 'Transportation', 'Presto', 'Weekly', None, datetime(2026, 3, 1, tzinfo=timezone.utc), None)
    # Mar 1, 8, 15, 22, 29 => 5 occurrences
    assert expected_schedule_occurrences(weekly, '2026-03') == 5

    bounded_monthly = ScheduleRecord(
        'Phone',
        60.0,
        'Debit',
        'Utilities',
        'Rogers',
        'Monthly',
        [5, 20],
        datetime(2026, 3, 10, tzinfo=timezone.utc),
        datetime(2026, 3, 25, tzinfo=timezone.utc),
    )
    # Only day 20 falls within [Mar 10, Mar 25]
    assert expected_schedule_occurrences(bounded_monthly, '2026-03') == 1


def test_audit_matched_schedule_and_over_48h_not_flagged():
    month_expenses = [
        _exp(3100.0, 'Salary', 'Credit', day=1, merchant='EmpA'),
        _exp(3100.0, 'Salary', 'Credit', day=1, merchant='EmpB'),
        _exp(3100.0, 'Salary', 'Credit', day=15, merchant='EmpA'),
        _exp(3100.0, 'Salary', 'Credit', day=15, merchant='EmpB'),
        _exp(80.0, 'Utilities', 'Debit', day=5, recurring=True, merchant='Bell'),
        _exp(65.0, 'Dine Out', 'Debit', day=10, merchant='SushiA'),
        _exp(65.0, 'Dine Out', 'Debit', day=13, merchant='SushiA'),  # 72h apart -> not duplicate
    ]
    schedules = [
        ScheduleRecord('Internet', 80.0, 'Debit', 'Utilities', 'Bell', 'Monthly', [5], datetime(2026, 1, 1, tzinfo=timezone.utc), None),
    ]
    cash = CashStatus(balance=120.0, last_updated_date=date(2026, 3, 20), recent_transaction_count=1)
    audit = audit_logging_and_hygiene('2026-03', month_expenses, schedules, cash, date(2026, 4, 1))
    assert audit['issues'] == []


def test_audit_stale_cash_balance_60_day_boundary():
    as_of = date(2026, 4, 1)
    salary_entries = [
        _exp(3100.0, 'Salary', 'Credit', day=1),
        _exp(3100.0, 'Salary', 'Credit', day=2),
        _exp(3100.0, 'Salary', 'Credit', day=15),
        _exp(3100.0, 'Salary', 'Credit', day=16),
    ]

    exactly_60_days = CashStatus(balance=120.0, last_updated_date=date(2026, 1, 31), recent_transaction_count=0)
    assert (as_of - date(2026, 1, 31)).days == 60
    audit_60 = audit_logging_and_hygiene('2026-03', salary_entries, [], exactly_60_days, as_of)
    assert not any(i['type'] == 'stale_cash_balance' for i in audit_60['issues'])

    at_61_days = CashStatus(balance=120.0, last_updated_date=date(2026, 1, 30), recent_transaction_count=0)
    assert (as_of - date(2026, 1, 30)).days == 61
    audit_61 = audit_logging_and_hygiene('2026-03', salary_entries, [], at_61_days, as_of)
    assert any(i['type'] == 'stale_cash_balance' for i in audit_61['issues'])


def test_compute_monthly_highlights_excludes_housing_investment_and_detects_yoy():
    expenses_by_month = {
        '2026-06': [
            CadExpense(5000.0, 'Salary', 'Credit', datetime(2026, 6, 1, tzinfo=timezone.utc), None, None, False),
            CadExpense(3000.0, 'Investment', 'Debit', datetime(2026, 6, 2, tzinfo=timezone.utc), None, None, False),
            CadExpense(2000.0, 'Housing', 'Debit', datetime(2026, 6, 3, tzinfo=timezone.utc), None, None, True),
            CadExpense(900.0, 'Travel', 'Debit', datetime(2026, 6, 4, tzinfo=timezone.utc), None, None, False),
            CadExpense(300.0, 'Groceries', 'Debit', datetime(2026, 6, 5, tzinfo=timezone.utc), None, None, False),
        ],
        '2026-05': [
            CadExpense(2000.0, 'Housing', 'Debit', datetime(2026, 5, 3, tzinfo=timezone.utc), None, None, True),
            CadExpense(100.0, 'Travel', 'Debit', datetime(2026, 5, 4, tzinfo=timezone.utc), None, None, False),
            CadExpense(280.0, 'Groceries', 'Debit', datetime(2026, 5, 5, tzinfo=timezone.utc), None, None, False),
        ],
        '2025-06': [],
    }
    res = compute_monthly_highlights('2026-06', expenses_by_month)
    assert res['variable_spending_cad'] == 1200.0
    assert res['variable_vs_6m_avg_delta_cad'] == 820.0
    assert res['variable_vs_6m_avg_pct'] == round((820.0 / 380.0) * 100.0, 2)
    assert res['expense_to_salary_ratio_pct'] == 24.0
    assert res['has_yoy_data'] is False
    assert res['top_non_fixed_category']['category'] == 'Travel'
    assert res['top_non_fixed_category']['net_cad'] == 900.0
    assert res['top_non_fixed_category']['share_of_variable_pct'] == 75.0
    assert [row['category'] for row in res['standout_categories']] == ['Travel', 'Groceries']
    assert len(res['six_month_variable_trend']) == 6
    assert res['six_month_variable_trend'][-1] == {'month': '2026-06', 'label': 'Jun', 'amount_cad': 1200.0}
    assert res['six_month_variable_trend'][-2] == {'month': '2026-05', 'label': 'May', 'amount_cad': 380.0}


def test_compute_monthly_highlights_handles_zero_and_negative_variable_month():
    expenses_by_month = {
        '2026-06': [CadExpense(100.0, 'Gift', 'Credit', datetime(2026, 6, 5, tzinfo=timezone.utc), None, None, False)],
        '2025-06': [CadExpense(50.0, 'Groceries', 'Debit', datetime(2025, 6, 5, tzinfo=timezone.utc), None, None, False)],
    }
    res = compute_monthly_highlights('2026-06', expenses_by_month)
    assert res['variable_spending_cad'] == -100.0
    assert res['expense_to_salary_ratio_pct'] is None
    assert res['top_non_fixed_category'] is None
    assert res['has_yoy_data'] is True
