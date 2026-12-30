import logging
from datetime import date, datetime, timezone
from email import message_from_bytes
from unittest.mock import MagicMock, patch

import pytest

from advisor_subscription.advisors.expense_report.mongo_ro import CadExpense
from advisor_subscription.advisors.expense_report.templates import (
    build_expenses_csv_attachment,
    build_fallback_period_review_markdown,
    build_fallback_report_markdown,
    build_period_review_subject,
    build_quarter_reminder_email,
    build_report_subject,
)
from advisor_subscription.core.email import GmailSMTPSender, render_markdown_email


def test_csv_attachment_formats_toronto_dates_and_escapes_formulas():
    rows = [
        CadExpense(42.5, 'Dine Out', 'Debit', datetime(2026, 4, 1, 2, 30, tzinfo=timezone.utc), '=SUM(A1)', '+note', False),
        CadExpense(15.0, 'Shopping', 'Debit', datetime(2026, 5, 10, 14, 0, tzinfo=timezone.utc), '-1+1', '@cmd', True),
        CadExpense(8.25, 'Coffee', 'Debit', datetime(2026, 5, 11, 12, 0, tzinfo=timezone.utc), '\tTabCo', '\rCrDesc', False),
        CadExpense(100.0, 'Salary', 'Credit', datetime(2026, 5, 15, 13, 0, tzinfo=timezone.utc), None, None, False),
    ]
    att = build_expenses_csv_attachment(rows, 'expenses-2026-H1.csv', 'America/Toronto')
    assert att.mime_type == 'text/csv'
    assert att.content.startswith(b'\xef\xbb\xbf')
    text = att.content.decode('utf-8-sig')
    assert att.filename == 'expenses-2026-H1.csv'
    assert 'date_et,category,transaction_type,amount_cad,merchant,description,recurring_payment' in text
    assert '2026-03-31' in text  # 2026-04-01T02:30Z == 2026-03-31 22:30 EDT
    assert "'=SUM(A1)" in text
    assert "'+note" in text
    assert "'-1+1" in text
    assert "'@cmd" in text
    assert "'\tTabCo" in text
    assert "'\rCrDesc" in text
    assert '42.50' in text
    assert '100.00' in text


def test_csv_attachment_sorts_out_of_order_mixed_naive_and_aware_timestamps():
    rows = [
        CadExpense(30.0, 'Shopping', 'Debit', datetime(2026, 6, 15, 16, 0, tzinfo=timezone.utc), 'Third', None, False),
        CadExpense(10.0, 'Groceries', 'Debit', datetime(2026, 1, 5, 15, 0), 'First', None, False),
        CadExpense(20.0, 'Dine Out', 'Debit', datetime(2026, 3, 20, 12, 0, tzinfo=timezone.utc), 'Second', None, False),
    ]
    att = build_expenses_csv_attachment(rows, 'expenses-2026-H1.csv', 'America/Toronto')
    lines = att.content.decode('utf-8-sig').strip().splitlines()
    assert len(lines) == 4
    data_rows = lines[1:]
    assert data_rows[0].startswith('2026-01-05,') and ',First,' in data_rows[0]
    assert data_rows[1].startswith('2026-03-20,') and ',Second,' in data_rows[1]
    assert data_rows[2].startswith('2026-06-15,') and ',Third,' in data_rows[2]


def test_quarter_reminder_and_fallback_markdown():
    reminder = build_quarter_reminder_email(date(2026, 3, 30))
    assert 'Q1 2026' in reminder.subject
    assert '2026-03-31' in reminder.text_body
    assert '2026-03-31' in reminder.html_body
    assert reminder.attachments == ()

    q2_reminder = build_quarter_reminder_email(date(2026, 6, 29))
    assert 'Q2 2026' in q2_reminder.subject
    assert '2026-06-30' in q2_reminder.text_body

    q3_reminder = build_quarter_reminder_email(date(2026, 9, 29))
    assert 'Q3 2026' in q3_reminder.subject
    assert '2026-09-30' in q3_reminder.text_body

    q4_reminder = build_quarter_reminder_email(date(2026, 12, 30))
    assert 'Q4 2026' in q4_reminder.subject
    assert '2026-12-31' in q4_reminder.text_body

    md = build_fallback_report_markdown(
        '2026-03',
        overview={'net_earnings_cad': 6000.0, 'net_living_spending_cad': 2500.0, 'net_investment_cad': 1500.0, 'net_savings_rate': 0.5833},
        hygiene={'issues': []},
        reconciliation=None,
        goal=None,
    )
    assert 'AI analysis temporarily unavailable' in md
    assert '6,000.00' in md


def test_fallback_markdown_includes_hygiene_reconciliation_and_goal_sections():
    md = build_fallback_report_markdown(
        '2026-06',
        overview={
            'regular_earnings_cad': 6200.0,
            'windfall_earnings_cad': 300.0,
            'net_earnings_cad': 6500.0,
            'net_living_spending_cad': 2800.0,
            'fixed_spending_cad': 1800.0,
            'discretionary_spending_cad': 1000.0,
            'net_investment_cad': 1200.0,
            'net_cash_saved_cad': 3700.0,
            'net_savings_rate': 0.5692,
            'living_category_totals': {'Housing': 1800.0, 'Groceries': 600.0},
        },
        hygiene={
            'issues': [
                {'severity': 'high', 'message': 'Salary of $3100.00 was logged as Debit instead of Credit.'},
            ]
        },
        reconciliation={
            'balance_found': True,
            'baseline_found': True,
            'closing_cad_balance': 24500.0,
            'prior_cad_balance': 20000.0,
            'expected_cad_balance': 24400.0,
            'cad_difference': 100.0,
            'within_2pct_tolerance': True,
            'missed_prior_quarter': True,
            'span_days': 180.0,
        },
        goal={
            'annual_goal_cad': 50000.0,
            'ytd_total_saved_cad': 26000.0,
            'core_savings_cad': 25000.0,
            'windfall_earnings_cad': 1000.0,
            'ytd_net_investment_cad': 12000.0,
            'cad_balance_delta': 14000.0,
            'goal_progress_pct': 52.0,
            'remaining_to_goal_cad': 24000.0,
            'required_monthly_run_rate_cad': 4000.0,
            'used_transaction_fallback': False,
            'goal_met': False,
        },
    )
    assert 'Salary of $3100.00 was logged as Debit' in md
    assert 'Housing' in md
    assert '24,500.00' in md
    assert 'missed' in md.lower()
    assert '50,000.00' in md
    assert '26,000.00' in md

    no_bal_md = build_fallback_report_markdown(
        '2026-06',
        overview={'net_earnings_cad': 0.0, 'net_living_spending_cad': 0.0, 'net_investment_cad': 0.0, 'net_savings_rate': None},
        hygiene={'issues': []},
        reconciliation={'balance_found': False, 'baseline_found': False},
        goal={'annual_goal_cad': 50000.0, 'ytd_total_saved_cad': 10000.0, 'used_transaction_fallback': True},
    )
    assert 'No closing quarter-end CAD balance snapshot' in no_bal_md
    assert 'transaction-implied' in no_bal_md.lower()

    no_baseline_md = build_fallback_report_markdown(
        '2026-06',
        overview={'net_earnings_cad': 1000.0, 'net_living_spending_cad': 500.0, 'net_investment_cad': 0.0, 'net_savings_rate': 0.5},
        hygiene={'issues': []},
        reconciliation={'balance_found': True, 'baseline_found': False, 'closing_cad_balance': 12345.0},
        goal=None,
    )
    assert '12,345.00' in no_baseline_md
    assert 'no prior baseline' in no_baseline_md.lower()


def test_build_report_subject_formats_modes_and_degraded_flag():
    monthly_subj = build_report_subject('2026-02', ['monthly'])
    assert monthly_subj == 'HomeApp Financial Briefing — February 2026'
    assert 'Fallback' not in monthly_subj

    q_subj = build_report_subject('2026-03', ['monthly', 'quarterly_reconciliation'])
    assert 'March 2026' in q_subj
    assert 'Q1' in q_subj

    h1_subj = build_period_review_subject('2026-06')
    assert h1_subj == 'HomeApp Half-Year Review — 2026 H1'

    ye_subj = build_period_review_subject('2026-12', degraded=True)
    assert ye_subj == 'HomeApp Year-End Review — 2026 [Summary Fallback]'

    with pytest.raises(ValueError, match='-06 or -12'):
        build_period_review_subject('2026-03')

    review_md = build_fallback_period_review_markdown('2026-06', {'annual_goal_cad': 50000.0, 'ytd_total_saved_cad': 26000.0})
    assert 'Half-Year Savings Goal Review (2026 H1)' in review_md
    assert '50,000.00' in review_md


def test_render_markdown_email_wraps_responsive_inline_css_and_escapes_title():
    payload = render_markdown_email(
        subject='Test Subject',
        title='Report <2026>',
        markdown_body='# Heading\n\n| Cat | CAD |\n|---|---|\n| Food | 100.00 |\n',
    )
    assert 'Report &lt;2026&gt;' in payload.html_body
    assert 'max-width' in payload.html_body
    assert '<table style=' in payload.html_body
    assert '<th style=' in payload.html_body
    assert '<td style=' in payload.html_body
    assert payload.text_body.startswith('# Heading')


def test_gmail_smtp_sender_sends_multipart_mime_with_csv_attachment(caplog):
    caplog.set_level(logging.DEBUG)
    att = build_expenses_csv_attachment([], 'expenses-2026-H1.csv')
    payload = render_markdown_email('Test Subject', 'Monthly Report', '| Cat | CAD |\n|---|---|\n| Food | 100 |', attachments=(att,))
    assert '<table' in payload.html_body

    with patch('advisor_subscription.core.email.smtplib.SMTP_SSL') as mock_smtp_cls:
        mock_server = MagicMock()
        mock_smtp_cls.return_value.__enter__.return_value = mock_server

        sender = GmailSMTPSender(app_password='app-password-16')
        msg_id = sender.send(payload, 'bot@gmail.com', ['husband@gmail.com', 'wife@gmail.com'])

        mock_smtp_cls.assert_called_once_with('smtp.gmail.com', 465, timeout=30.0)
        mock_server.login.assert_called_once_with('bot@gmail.com', 'app-password-16')
        raw_msg = mock_server.send_message.call_args[0][0]
        parsed = message_from_bytes(raw_msg.as_bytes())
        assert parsed['From'] == 'bot@gmail.com'
        assert 'husband@gmail.com' in parsed['To'] and 'wife@gmail.com' in parsed['To']
        assert parsed['Subject'] == 'Test Subject'
        assert parsed['Message-ID'] == msg_id
        filenames = [part.get_filename() for part in parsed.walk() if part.get_filename()]
        assert filenames == ['expenses-2026-H1.csv']
        assert msg_id
        assert 'app-password-16' not in caplog.text
        assert 'Food' not in caplog.text
        assert 'date_et' not in caplog.text


def test_gmail_smtp_sender_validates_inputs():
    payload = render_markdown_email('Subj', 'Title', 'Body')
    with pytest.raises(ValueError, match='app_password'):
        GmailSMTPSender(app_password='')

    sender = GmailSMTPSender(app_password='secret-pw')
    with pytest.raises(ValueError, match='sender'):
        sender.send(payload, '', ['a@gmail.com'])
    with pytest.raises(ValueError, match='recipients'):
        sender.send(payload, 'bot@gmail.com', [])
