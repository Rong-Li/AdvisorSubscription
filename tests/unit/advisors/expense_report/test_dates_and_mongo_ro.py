"""Unit tests for America/Toronto calendar bounds and read-only CAD MongoDB store."""

from datetime import date, datetime, timezone
from unittest.mock import MagicMock, patch

import pytest

from advisor_subscription.advisors.expense_report.dates import (
    month_utc_bounds,
    previous_completed_month,
    quarter_closing_window_utc,
    same_month_last_year,
    trailing_month_keys,
    year_start_baseline_window_utc,
)
from advisor_subscription.advisors.expense_report.mongo_ro import ReadOnlyMongoStore
from advisor_subscription.core.config import AdvisorSettings


def test_month_utc_bounds_handles_toronto_evening_utc_rollover():
    start_utc, end_utc = month_utc_bounds('2026-03', 'America/Toronto')
    assert start_utc == datetime(2026, 3, 1, 5, 0, 0, tzinfo=timezone.utc)
    late_march_local_in_utc = datetime(2026, 4, 1, 2, 30, 0, tzinfo=timezone.utc)  # Mar 31 22:30 EDT
    april_first_local_in_utc = datetime(2026, 4, 1, 4, 0, 0, tzinfo=timezone.utc)  # Apr 1 00:00 EDT
    assert start_utc <= late_march_local_in_utc <= end_utc
    assert april_first_local_in_utc > end_utc


def test_month_utc_bounds_fall_dst_leap_year_and_validation():
    nov_start, nov_end = month_utc_bounds('2026-11', 'America/Toronto')
    assert nov_start == datetime(2026, 11, 1, 4, 0, 0, tzinfo=timezone.utc)  # EDT before Nov 1 2am fallback
    assert nov_end == datetime(2026, 12, 1, 4, 59, 59, 999999, tzinfo=timezone.utc)  # EST at Nov 30 end

    feb_start, feb_end = month_utc_bounds('2024-02', 'America/Toronto')
    assert feb_start == datetime(2024, 2, 1, 5, 0, 0, tzinfo=timezone.utc)
    assert datetime(2024, 2, 29, 23, 0, 0, tzinfo=timezone.utc) <= feb_end

    with pytest.raises(ValueError):
        month_utc_bounds('2026-13')
    with pytest.raises(ValueError):
        month_utc_bounds('2026/03')


def test_fixed_quarter_closing_window_and_year_start_window():
    run_utc = datetime(2026, 4, 1, 14, 0, 0, tzinfo=timezone.utc)  # Apr 1 10:00 EDT
    assert previous_completed_month(run_utc, 'America/Toronto') == '2026-03'
    w_start, w_end, target = quarter_closing_window_utc('2026-03', 'America/Toronto')
    assert w_start == datetime(2026, 3, 29, 4, 0, 0, tzinfo=timezone.utc)
    assert w_end == datetime(2026, 4, 1, 14, 0, 0, tzinfo=timezone.utc)  # Always Apr 1 10:00 AM EDT
    assert target == datetime(2026, 4, 1, 3, 59, 59, tzinfo=timezone.utc)  # Mar 31 23:59:59 EDT

    y_start, y_end, jan1 = year_start_baseline_window_utc(2026, 'America/Toronto')
    jan1_2026_utc = datetime(2026, 1, 1, 5, 0, 0, tzinfo=timezone.utc)
    assert y_start <= jan1_2026_utc <= y_end
    assert jan1 == jan1_2026_utc


def test_month_key_helpers_across_year_and_dst_boundaries():
    # 2026-04-01 03:30 UTC is 2026-03-31 23:30 EDT in Toronto -> previous completed month is 2026-02
    assert previous_completed_month(datetime(2026, 4, 1, 3, 30, 0, tzinfo=timezone.utc), 'America/Toronto') == '2026-02'
    # 2026-01-15 in Toronto -> previous completed month is 2025-12
    assert previous_completed_month(datetime(2026, 1, 15, 15, 0, 0, tzinfo=timezone.utc), 'America/Toronto') == '2025-12'

    assert trailing_month_keys('2026-03', 6) == ['2026-02', '2026-01', '2025-12', '2025-11', '2025-10', '2025-09']
    assert trailing_month_keys('2026-03', 0) == []
    assert same_month_last_year('2026-03') == '2025-03'

    with pytest.raises(ValueError):
        trailing_month_keys('2026-03', -1)
    with pytest.raises(ValueError):
        quarter_closing_window_utc('2026-04', 'America/Toronto')


def test_fetch_cad_expenses_normalizes_naive_datetimes_and_handles_missing_cash_doc():
    mock_db = MagicMock()
    mock_db.expense.find.return_value.sort.return_value = [
        {
            '_id': '65f0001',
            'amount': 85.4,
            'category': 'Groceries',
            'transaction_type': 'Debit',
            'created_at': datetime(2026, 3, 15, 18, 0, 0),  # Naive UTC from PyMongo
            'merchant': 'Costco',
            'postal_code': 'M5V 2H1',
            'receipt_id': 'rcpt_99',
        }
    ]
    mock_db.cash.find_one.return_value = None
    mock_db.cash.count_documents.return_value = 0

    store = ReadOnlyMongoStore(mock_db)
    start_utc, end_utc = month_utc_bounds('2026-03')
    rows = store.fetch_cad_expenses(start_utc, end_utc)
    cash = store.fetch_cash_status()

    query_passed = mock_db.expense.find.call_args[0][0]
    assert {'$or': [{'currency': 'CAD'}, {'currency': {'$exists': False}}]} in query_passed['$and']
    assert len(rows) == 1
    assert rows[0].created_at == datetime(2026, 3, 15, 18, 0, 0, tzinfo=timezone.utc)
    assert rows[0].recurring_payment is False
    assert not hasattr(rows[0], 'postal_code')
    assert not hasattr(rows[0], 'receipt_id')
    assert cash.balance == 0.0
    assert cash.last_updated_date is None
    assert cash.recent_transaction_count == 0


def test_fetch_balances_schedules_and_cash_status_ignore_rmb_and_expose_zero_mutations():
    mock_db = MagicMock()
    mock_db.balance.find.return_value.sort.return_value = [
        {
            '_id': 'bal_1',
            'cad_balance': 25000.5,
            'rmb_balance': 99999.0,
            'record_time': datetime(2026, 3, 31, 23, 0, 0),  # Naive UTC
            'note': 'Q1 close',
        }
    ]
    mock_db.payment_schedule.find.return_value.sort.return_value = [
        {
            '_id': 'sched_1',
            'name': 'Internet',
            'amount': 80,
            'category': 'Utilities',
            'merchant': 'Bell',
            'frequency': 'Monthly',
            'monthly_dates': [5],
            'start_date': datetime(2026, 1, 1, 0, 0, 0),
        }
    ]
    mock_db.cash.find_one.return_value = {
        'record_type': 'balance',
        'balance': 140.0,
        'last_updated_date': datetime(2026, 3, 20, 0, 0, 0),
    }
    mock_db.cash.count_documents.return_value = 3

    store = ReadOnlyMongoStore(mock_db)
    start_utc, end_utc = month_utc_bounds('2026-03')

    balances = store.fetch_balances()
    assert len(balances) == 1
    assert balances[0].cad_balance == 25000.5
    assert balances[0].record_time == datetime(2026, 3, 31, 23, 0, 0, tzinfo=timezone.utc)
    assert balances[0].note == 'Q1 close'
    assert not hasattr(balances[0], 'rmb_balance')

    schedules = store.fetch_active_cad_schedules(start_utc, end_utc)
    sched_query = mock_db.payment_schedule.find.call_args[0][0]
    assert {'$or': [{'currency': 'CAD'}, {'currency': {'$exists': False}}]} in sched_query['$and']
    assert len(schedules) == 1
    assert schedules[0].transaction_type == 'Debit'
    assert schedules[0].merchant == 'Bell'
    assert schedules[0].start_date == datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
    assert schedules[0].end_date is None

    cash = store.fetch_cash_status()
    assert cash.balance == 140.0
    assert cash.last_updated_date == date(2026, 3, 20)
    assert cash.recent_transaction_count == 3

    mutation_prefixes = ('insert', 'update', 'delete', 'replace', 'drop', 'write', 'bulk', 'save', 'remove')
    public_methods = [name for name in dir(store) if not name.startswith('_')]
    assert not any(name.startswith(mutation_prefixes) for name in public_methods)


def test_from_settings_close_and_date_string_normalizations():
    empty_settings = AdvisorSettings(mongo_ro_uri='')
    with pytest.raises(ValueError, match='mongo_ro_uri'):
        ReadOnlyMongoStore.from_settings(empty_settings)

    settings = AdvisorSettings(mongo_ro_uri='mongodb://ro:pw@localhost/homeapp', mongo_database='homeapp')
    with patch('advisor_subscription.advisors.expense_report.mongo_ro.MongoClient') as mock_client_cls:
        mock_client = MagicMock()
        mock_db = MagicMock()
        mock_client.__getitem__.return_value = mock_db
        mock_client_cls.return_value = mock_client

        mock_db.payment_schedule.find.return_value.sort.return_value = [
            {
                'name': 'Rent',
                'amount': 2400.0,
                'category': 'Housing',
                'frequency': 'Monthly',
                'monthly_dates': [1],
                'start_date': '2026-01-01T00:00:00+00:00',
                'end_date': date(2026, 12, 31),
            }
        ]
        mock_db.cash.find_one.return_value = {
            'record_type': 'balance',
            'balance': 50.0,
            'last_updated_date': '2026-03-29',
        }
        mock_db.cash.count_documents.return_value = 1

        store = ReadOnlyMongoStore.from_settings(settings)
        schedules = store.fetch_active_cad_schedules(
            datetime(2026, 3, 1, tzinfo=timezone.utc),
            datetime(2026, 3, 31, tzinfo=timezone.utc),
        )
        cash = store.fetch_cash_status()
        store.close()

        mock_client_cls.assert_called_once_with('mongodb://ro:pw@localhost/homeapp', tz_aware=True)
        mock_client.__getitem__.assert_called_once_with('homeapp')
        mock_client.close.assert_called_once()
        assert schedules[0].start_date == datetime(2026, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
        assert schedules[0].end_date == datetime(2026, 12, 31, 0, 0, 0, tzinfo=timezone.utc)
        assert cash.last_updated_date == date(2026, 3, 29)
