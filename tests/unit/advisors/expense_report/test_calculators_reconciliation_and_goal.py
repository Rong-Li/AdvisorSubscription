from datetime import datetime, timezone

import httpx
import pytest

from advisor_subscription.advisors.expense_report.calculators import (
    compute_annual_savings_goal,
    compute_period_summary,
    compute_quarterly_reconciliation,
)
from advisor_subscription.advisors.expense_report.inflation import fetch_canada_annual_cpi_pct
from advisor_subscription.advisors.expense_report.mongo_ro import BalanceSnapshot, CadExpense


def test_quarterly_reconciliation_ignores_later_quarter_balance_and_catches_up_missed_prior_quarter():
    jan1 = BalanceSnapshot(20000.0, datetime(2026, 1, 1, 14, 0, tzinfo=timezone.utc), 'Start of 2026')
    sep30 = BalanceSnapshot(31000.0, datetime(2026, 9, 30, 22, 0, tzinfo=timezone.utc), 'Q3 close')

    # Previewing Q2 (2026-06) when Q2 was never logged, even though Sep 30 exists -> MUST return balance_found=False!
    q2_missing = compute_quarterly_reconciliation('2026-06', [sep30, jan1], lambda s, e: [])
    assert q2_missing['balance_found'] is False

    # Q2 logged on Jul 1 at 9:00 AM EDT (before 10:00 AM EDT cutoff), with Q1 missed -> reconciles Jan 1 -> Jul 1
    jul1 = BalanceSnapshot(26500.0, datetime(2026, 7, 1, 13, 0, tzinfo=timezone.utc), 'Mid-year balance')
    txns = [
        CadExpense(30000.0, 'Salary', 'Credit', datetime(2026, 3, 15, tzinfo=timezone.utc), None, None, False),
        CadExpense(15000.0, 'Housing', 'Debit', datetime(2026, 4, 1, tzinfo=timezone.utc), None, None, True),
        CadExpense(10000.0, 'Investment', 'Debit', datetime(2026, 5, 10, tzinfo=timezone.utc), None, None, False),
    ]
    q2_res = compute_quarterly_reconciliation('2026-06', [sep30, jul1, jan1], lambda s, e: txns)

    assert q2_res['balance_found'] is True
    assert q2_res['missed_prior_quarter'] is True
    assert q2_res['expected_cad_balance'] == 25000.0
    assert q2_res['cad_difference'] == 1500.0
    assert q2_res['within_2pct_tolerance'] is False


def test_annual_savings_goal_uses_jan1_bank_baseline_without_double_counting_investment():
    jan1 = BalanceSnapshot(20000.0, datetime(2026, 1, 1, 14, 0, tzinfo=timezone.utc), 'Jan 1 baseline')
    jul1 = BalanceSnapshot(28000.0, datetime(2026, 7, 1, 13, 0, tzinfo=timezone.utc), 'Q2 close')
    ytd_expenses = [
        CadExpense(45000.0, 'Salary', 'Credit', datetime(2026, 3, 15, tzinfo=timezone.utc), None, None, False),
        CadExpense(3000.0, 'Tax Return', 'Credit', datetime(2026, 4, 20, tzinfo=timezone.utc), None, None, False),
        CadExpense(22000.0, 'Housing', 'Debit', datetime(2026, 5, 1, tzinfo=timezone.utc), None, None, True),
        CadExpense(18000.0, 'Investment', 'Debit', datetime(2026, 6, 10, tzinfo=timezone.utc), None, None, False),
    ]
    goal = compute_annual_savings_goal('2026-06', ytd_expenses, [jul1, jan1], annual_goal_cad=50000.0)

    assert goal['used_transaction_fallback'] is False
    assert goal['ytd_net_investment_cad'] == 18000.0
    assert goal['cad_balance_delta'] == 8000.0
    assert goal['ytd_total_saved_cad'] == 26000.0
    assert goal['windfall_earnings_cad'] == 3000.0
    assert goal['goal_progress_pct'] == 52.0
    assert goal['months_remaining'] == 6
    assert goal['required_monthly_run_rate_cad'] == 4000.0


def test_annual_savings_goal_falls_back_to_transaction_estimate_when_closing_balance_missing():
    jan1 = BalanceSnapshot(20000.0, datetime(2026, 1, 1, 14, 0, tzinfo=timezone.utc), 'Jan 1')
    ytd_expenses = [
        CadExpense(40000.0, 'Salary', 'Credit', datetime(2026, 3, 15, tzinfo=timezone.utc), None, None, False),
        CadExpense(15000.0, 'Groceries', 'Debit', datetime(2026, 4, 1, tzinfo=timezone.utc), None, None, False),
        CadExpense(10000.0, 'Investment', 'Debit', datetime(2026, 5, 1, tzinfo=timezone.utc), None, None, False),
    ]
    goal = compute_annual_savings_goal('2026-06', ytd_expenses, [jan1], annual_goal_cad=50000.0)

    assert goal['used_transaction_fallback'] is True
    assert goal['ytd_total_saved_cad'] == 25000.0


def test_quarterly_reconciliation_picks_closest_snapshot_and_checks_105d_and_2pct_boundaries():
    # Q1 closing window for 2026-03 (EDT = UTC-4):
    # target_quarter_end = 2026-03-31 23:59:59 EDT = 2026-04-01 03:59:59 UTC
    # window_end = 2026-04-01 10:00:00 EDT = 2026-04-01 14:00:00 UTC
    prior = BalanceSnapshot(10000.0, datetime(2025, 12, 17, 4, 0, tzinfo=timezone.utc), '105 days before Apr 1 04:00Z')
    far_snap = BalanceSnapshot(99999.0, datetime(2026, 3, 29, 12, 0, tzinfo=timezone.utc), 'Earlier in window')
    close_snap = BalanceSnapshot(12240.0, datetime(2026, 4, 1, 3, 0, tzinfo=timezone.utc), 'Closest to Q1 end')
    too_late = BalanceSnapshot(88888.0, datetime(2026, 4, 1, 14, 0, 1, tzinfo=timezone.utc), 'After 10am EDT cutoff')

    # Multiple snapshots inside closing window -> picks closest to Q_end 23:59:59 ET
    closest_res = compute_quarterly_reconciliation('2026-03', [too_late, far_snap, close_snap, prior], lambda s, e: [])
    assert closest_res['closing_cad_balance'] == 12240.0

    # Single closing snapshot + prior 104d23h earlier -> checks bounds, 105d flag, and exact 2% boundary
    captured_bounds: list[tuple[datetime, datetime]] = []

    def fetch_fn(start: datetime, end: datetime) -> list[CadExpense]:
        captured_bounds.append((start, end))
        return [CadExpense(2000.0, 'Salary', 'Credit', datetime(2026, 2, 1, tzinfo=timezone.utc), None, None, False)]

    res = compute_quarterly_reconciliation('2026-03', [too_late, close_snap, prior], fetch_fn)

    assert captured_bounds == [(prior.record_time, close_snap.record_time)]
    assert res['balance_found'] is True
    assert res['baseline_found'] is True
    assert res['closing_cad_balance'] == 12240.0
    assert res['missed_prior_quarter'] is False  # < 105 days (104d 23h)
    assert res['expected_cad_balance'] == 12000.0
    assert res['cad_difference'] == 240.0
    assert res['within_2pct_tolerance'] is True  # 240 / 12000 == 0.02


def test_quarterly_reconciliation_handles_missing_or_expired_prior_balance_and_invalid_quarter():
    mar31 = BalanceSnapshot(15000.0, datetime(2026, 3, 31, 20, 0, tzinfo=timezone.utc), 'Q1 close')
    too_old = BalanceSnapshot(5000.0, datetime(2025, 9, 1, 20, 0, tzinfo=timezone.utc), '211 days old (> 2 quarters)')

    res = compute_quarterly_reconciliation('2026-03', [mar31, too_old], lambda s, e: [])
    assert res['balance_found'] is True
    assert res['baseline_found'] is False
    assert res['expected_cad_balance'] is None
    assert res['cad_difference'] is None

    with pytest.raises(ValueError):
        compute_quarterly_reconciliation('2026-04', [mar31], lambda s, e: [])


def test_annual_savings_goal_year_end_fallback_and_earliest_in_year_baseline():
    # No Jan 1 snapshot; falls back to earliest in-year snapshot (Feb 15) and Dec 31 closing snapshot
    feb15 = BalanceSnapshot(22000.0, datetime(2026, 2, 15, 15, 0, tzinfo=timezone.utc), 'First logged in 2026')
    dec31 = BalanceSnapshot(47000.0, datetime(2026, 12, 31, 22, 0, tzinfo=timezone.utc), 'Year end')
    ytd_expenses = [
        CadExpense(90000.0, 'Salary', 'Credit', datetime(2026, 6, 1, tzinfo=timezone.utc), None, None, False),
        CadExpense(30000.0, 'Investment', 'Debit', datetime(2026, 8, 1, tzinfo=timezone.utc), None, None, False),
    ]
    goal = compute_annual_savings_goal('2026-12', ytd_expenses, [dec31, feb15], annual_goal_cad=50000.0)

    assert goal['used_transaction_fallback'] is False
    assert goal['baseline_in_jan1_window'] is False
    assert goal['cad_balance_delta'] == 25000.0
    assert goal['ytd_total_saved_cad'] == 55000.0
    assert goal['goal_progress_pct'] == 110.0
    assert goal['goal_met'] is True
    assert goal['remaining_to_goal_cad'] == 0.0
    assert goal['months_remaining'] == 0
    assert goal['required_monthly_run_rate_cad'] is None


def test_fetch_canada_annual_cpi_pct_parses_and_handles_failures():
    ok_payload = {
        'observations': [
            {'d': '2026-01-01', 'STATIC_TOTALCPICHANGE': {'v': '2.1'}},
            {'d': '2026-02-01', 'STATIC_TOTALCPICHANGE': {'v': '2.5'}},
        ]
    }
    ok_client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=ok_payload)))
    assert fetch_canada_annual_cpi_pct(2026, http_client=ok_client) == 2.3

    empty_client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={'observations': []})))
    assert fetch_canada_annual_cpi_pct(2026, http_client=empty_client) is None

    err_client = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(500)))
    assert fetch_canada_annual_cpi_pct(2026, http_client=err_client) is None


def test_compute_period_summary_h1_and_year_end_with_superlatives_and_yoy():
    cur_expenses = [
        CadExpense(2000.0, 'Housing', 'Debit', datetime(2026, 2, 1, 15, 0, tzinfo=timezone.utc), None, None, True),
        CadExpense(3000.0, 'Investment', 'Debit', datetime(2026, 2, 5, 15, 0, tzinfo=timezone.utc), None, None, False),
        CadExpense(400.0, 'Groceries', 'Debit', datetime(2026, 2, 10, 15, 0, tzinfo=timezone.utc), None, None, False),
        CadExpense(1500.0, 'Travel', 'Debit', datetime(2026, 8, 12, 15, 0, tzinfo=timezone.utc), None, None, False),
        CadExpense(5000.0, 'Investment', 'Debit', datetime(2026, 9, 15, 15, 0, tzinfo=timezone.utc), None, None, False),
    ]
    prior_expenses = [
        CadExpense(1000.0, 'Travel', 'Debit', datetime(2025, 8, 12, 15, 0, tzinfo=timezone.utc), None, None, False),
    ]
    h1_first_year = compute_period_summary('2026-06', cur_expenses[:3], [])
    assert h1_first_year['period_type'] == 'half_year'
    assert h1_first_year['has_yoy_data'] is False
    assert h1_first_year['variable_spending_cad'] == 400.0
    assert len(h1_first_year['monthly_breakdown']) == 6

    ye = compute_period_summary('2026-12', cur_expenses, prior_expenses)
    assert ye['period_type'] == 'year_end'
    assert ye['has_yoy_data'] is True
    assert ye['variable_spending_cad'] == 1900.0
    assert ye['variable_yoy_delta_cad'] == 900.0
    assert ye['h1_vs_h2'] == {
        'h1_variable_cad': 400.0,
        'h2_variable_cad': 1500.0,
        'h1_investment_cad': 3000.0,
        'h2_investment_cad': 5000.0,
    }
    assert ye['superlatives']['lightest_month'] == {'label': 'Feb', 'amount_cad': 400.0}
    assert ye['superlatives']['heaviest_month'] == {'label': 'Aug', 'amount_cad': 1500.0}
    assert ye['superlatives']['largest_single_expense']['category'] == 'Travel'
    assert ye['superlatives']['largest_single_expense']['amount_cad'] == 1500.0
    assert ye['superlatives']['total_transactions'] == 5
    assert ye['monthly_median_variable_cad'] == 0.0


def test_annual_savings_goal_counts_explicit_mortgage_prepayment_in_both_modes():
    jan1 = BalanceSnapshot(30000.0, datetime(2026, 1, 1, 14, 0, tzinfo=timezone.utc), 'Jan 1')
    dec31 = BalanceSnapshot(0.0, datetime(2026, 12, 31, 20, 0, tzinfo=timezone.utc), 'Dec 31')
    ytd = [
        CadExpense(100000.0, 'Salary', 'Credit', datetime(2026, 6, 1, tzinfo=timezone.utc), None, None, False),
        CadExpense(3000.0, 'Housing', 'Debit', datetime(2026, 1, 1, tzinfo=timezone.utc), None, 'Mortgage payment', True),
        CadExpense(12000.0, 'Housing', 'Debit', datetime(2026, 1, 16, tzinfo=timezone.utc), None, 'Mortgage prepayment', False),
        CadExpense(500.0, 'Housing', 'Debit', datetime(2026, 3, 15, tzinfo=timezone.utc), None, 'Property Tax', False),
        CadExpense(65000.0, 'Investment', 'Debit', datetime(2026, 8, 1, tzinfo=timezone.utc), None, None, False),
    ]
    reconciled = compute_annual_savings_goal('2026-12', ytd, [jan1, dec31], annual_goal_cad=50000.0)
    assert reconciled['used_transaction_fallback'] is False
    assert reconciled['ytd_mortgage_prepayment_cad'] == 12000.0
    assert reconciled['ytd_total_saved_cad'] == 47000.0  # (0 - 30000) + 65000 + 12000

    fallback = compute_annual_savings_goal('2026-12', ytd, [jan1], annual_goal_cad=50000.0)
    assert fallback['used_transaction_fallback'] is True
    assert fallback['ytd_mortgage_prepayment_cad'] == 12000.0
    assert fallback['ytd_total_saved_cad'] == 96500.0  # 100000 - 15500 + 12000
