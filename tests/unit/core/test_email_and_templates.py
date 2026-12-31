import logging
from datetime import date, datetime, timezone
from email import message_from_bytes
from unittest.mock import MagicMock, patch

import pytest

from advisor_subscription.advisors.expense_report.mongo_ro import CadExpense
from advisor_subscription.advisors.expense_report.narrative import (
    MidYearNarrative,
    MonthlyNarrative,
    YearEndNarrative,
    parse_mid_year_narrative,
    parse_monthly_narrative,
    parse_year_end_narrative,
)
from advisor_subscription.advisors.expense_report.templates import (
    build_expenses_csv_attachment,
    build_fallback_period_review_markdown,
    build_fallback_report_markdown,
    build_period_review_subject,
    build_quarter_reminder_email,
    build_report_subject,
    render_mid_year_review_email,
    render_monthly_briefing_email,
    render_year_end_review_email,
)
from advisor_subscription.core.email import GmailSMTPSender, render_markdown_email


def test_csv_attachment_formats_toronto_dates_and_escapes_formulas():
    rows = [
        CadExpense(42.5, 'Dine Out', 'Debit', datetime(2026, 4, 1, 2, 30, tzinfo=timezone.utc), '=SUM(A1)', '+note', False, postal_code='M5V 2T6'),
        CadExpense(15.0, 'Shopping', 'Debit', datetime(2026, 5, 10, 14, 0, tzinfo=timezone.utc), '-1+1', '@cmd', True, postal_code='=M1A'),
        CadExpense(8.25, 'Coffee', 'Debit', datetime(2026, 5, 11, 12, 0, tzinfo=timezone.utc), '\tTabCo', '\rCrDesc', False),
        CadExpense(100.0, 'Salary', 'Credit', datetime(2026, 5, 15, 13, 0, tzinfo=timezone.utc), None, None, False),
    ]
    att = build_expenses_csv_attachment(rows, 'expenses-2026-H1.csv', 'America/Toronto')
    assert att.mime_type == 'text/csv'
    assert att.content.startswith(b'\xef\xbb\xbf')
    text = att.content.decode('utf-8-sig')
    assert att.filename == 'expenses-2026-H1.csv'
    assert 'date_local,timezone,category,transaction_type,amount_cad,merchant,description,postal_code,recurring_payment' in text
    assert '2026-03-31,America/Toronto' in text  # 2026-04-01T02:30Z == 2026-03-31 22:30 EDT
    assert 'M5V 2T6' in text
    assert "'=M1A" in text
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
    assert '2026 Q1' in reminder.subject
    assert 'Hello Janice' in reminder.text_body
    assert '2026-03-31' in reminder.text_body
    assert '2026-03-31' in reminder.html_body
    assert reminder.attachments == ()

    q2_reminder = build_quarter_reminder_email(date(2026, 6, 29))
    assert '2026 Q2' in q2_reminder.subject
    assert '2026-06-30' in q2_reminder.text_body

    q3_reminder = build_quarter_reminder_email(date(2026, 9, 29))
    assert '2026 Q3' in q3_reminder.subject
    assert '2026-09-30' in q3_reminder.text_body

    q4_reminder = build_quarter_reminder_email(date(2026, 12, 30))
    assert '2026 Q4' in q4_reminder.subject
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
    monthly_subj = build_report_subject('2026-11', ['monthly'])
    assert monthly_subj == 'HomeApp 月度财务简报 — 2026年11月'
    assert '基础汇总' not in monthly_subj

    q_subj = build_report_subject('2026-12', ['monthly', 'quarterly_reconciliation'])
    assert q_subj == 'Q4 季度对账 · HomeApp 财务简报 — 2026年12月'

    q_degraded = build_report_subject('2026-12', ['monthly', 'quarterly_reconciliation'], degraded=True)
    assert q_degraded.endswith(' [基础汇总]')

    h1_subj = build_period_review_subject('2026-06')
    assert h1_subj == 'HomeApp 半年财务回顾 — 2026 H1'

    ye_subj = build_period_review_subject('2026-12', degraded=True)
    assert ye_subj == 'HomeApp 年度财务回顾 — 2026 [基础汇总]'

    with pytest.raises(ValueError, match='-06 or -12'):
        build_period_review_subject('2026-03')

    review_md = build_fallback_period_review_markdown('2026-06', {'annual_goal_cad': 50000.0, 'ytd_total_saved_cad': 26000.0})
    assert '半年储蓄目标回顾 (2026 H1)' in review_md
    assert '50,000.00' in review_md


def test_parse_monthly_narrative_handles_fences_and_rejects_invalid_json():
    fenced = (
        '```json\n'
        '{"headline":"整体稳健。","top_expense_story":"Travel 机票为主。", '
        '"core_vs_oneoffs":"剔除一次性支出后接近均值。", '
        '"standout_notes":[{"category":"Travel","note":"机票"}], '
        '"extra_hygiene_alerts":["核查重复入账"]}\n'
        '```'
    )
    parsed = parse_monthly_narrative(fenced)
    assert parsed.headline == '整体稳健。'
    assert parsed.standout_notes[0].category == 'Travel'
    assert parsed.extra_hygiene_alerts == ['核查重复入账']

    with pytest.raises(ValueError):
        parse_monthly_narrative('not json at all')


def test_render_monthly_briefing_email_layout_escaping_yoy_toggle_and_no_net_earnings():
    overview = {'net_earnings_cad': 9876.54, 'net_living_spending_cad': 4500.0, 'net_investment_cad': 2000.0}
    highlights_no_yoy = {
        'variable_spending_cad': 2500.0,
        'variable_vs_6m_avg_delta_cad': 444.55,
        'variable_vs_6m_avg_pct': 21.6,
        'expense_to_salary_ratio_pct': 25.3,
        'has_yoy_data': False,
        'top_non_fixed_category': {
            'category': 'Travel',
            'net_cad': 900.0,
            'share_of_variable_pct': 36.0,
            'rolling_6m_avg_cad': 200.0,
            'vs_6m_avg_delta_cad': 700.0,
            'vs_6m_avg_pct': 350.0,
        },
        'standout_categories': [
            {
                'category': 'Travel',
                'current_net_cad': 900.0,
                'mom_delta_cad': 800.0,
                'mom_delta_pct': 800.0,
                'yoy_delta_cad': 900.0,
                'yoy_delta_pct': None,
                'rolling_6m_avg_cad': 200.0,
                'rolling_6m_delta_cad': 700.0,
                'rolling_6m_delta_pct': 350.0,
            }
        ],
        'six_month_variable_trend': [{'month': f'2026-0{i}', 'label': f'M{i}', 'amount_cad': 100.0 * i} for i in range(1, 7)],
    }
    narrative = MonthlyNarrative(
        headline='<script>alert(1)</script> 整体支出可控。',
        top_expense_story='Travel 主要是机票。',
        core_vs_oneoffs='日常消费稳定。',
        extra_hygiene_alerts=[],
    )
    email = render_monthly_briefing_email(
        target_month='2026-11',
        overview=overview,
        highlights=highlights_no_yoy,
        hygiene={'issues': []},
        reconciliation=None,
        narrative=narrative,
        degraded=False,
    )
    assert email.subject == 'HomeApp 月度财务简报 — 2026年11月'
    assert '生活总支出' in email.html_body
    assert '$2,500.00' in email.html_body
    assert '占工资比' in email.html_body
    assert '25.3%' in email.html_body
    assert '净投资' in email.html_body
    assert '净投资投入' not in email.html_body
    assert (
        email.html_body.index('生活总支出')
        < email.html_body.index('较近6月均值')
        < email.html_body.index('占工资比')
        < email.html_body.index('净投资')
    )
    assert '+$444.55' in email.html_body
    assert '(+21.6%)' in email.html_body
    assert '4,500.00' not in email.html_body
    assert '9,876.54' not in email.html_body
    assert '9,876.54' not in email.text_body
    assert '同比' not in email.html_body
    assert '全部正常' in email.html_body
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in email.html_body
    assert '<script>' not in email.html_body

    highlights_with_yoy = {
        **highlights_no_yoy,
        'has_yoy_data': True,
        'six_month_variable_trend': [{'month': '2026-12', 'label': 'Dec', 'amount_cad': 0.0}],
    }
    q_email = render_monthly_briefing_email(
        target_month='2026-12',
        overview=overview,
        highlights=highlights_with_yoy,
        hygiene={'issues': []},
        reconciliation={
            'balance_found': True,
            'baseline_found': True,
            'prior_cad_balance': 1000.0,
            'closing_cad_balance': 1500.0,
            'expected_cad_balance': 1490.0,
            'cad_difference': 10.0,
            'within_2pct_tolerance': True,
        },
        narrative=None,
        degraded=True,
    )
    assert q_email.subject == 'Q4 季度对账 · HomeApp 财务简报 — 2026年12月 [基础汇总]'
    assert '同比' in q_email.html_body
    assert 'AI 摘要暂不可用' in q_email.html_body
    assert '2026 Q4 季度余额对账' in q_email.html_body


def test_mid_year_and_year_end_renderers_and_parsers():
    mid = parse_mid_year_narrative('{"headline":"进度领先。","expense_and_saving_drivers":"投资稳健。","h2_suggestions":["保持节奏"]}')
    assert isinstance(mid, MidYearNarrative) and mid.h2_suggestions == ['保持节奏']

    ye = parse_year_end_narrative(
        '```json\n{"headline":"达成目标！","yoy_attribution":"投资大增。","surprises":["Dine Out 偏低"],"next_year_suggestions":["定投"]}\n```'
    )
    assert isinstance(ye, YearEndNarrative) and ye.surprises == ['Dine Out 偏低']

    goal = {
        'annual_goal_cad': 50000.0,
        'ytd_total_saved_cad': 28000.0,
        'core_savings_cad': 26000.0,
        'windfall_earnings_cad': 2000.0,
        'ytd_net_investment_cad': 20000.0,
        'cad_balance_delta': 8000.0,
        'goal_progress_pct': 56.0,
        'goal_met': False,
        'remaining_to_goal_cad': 22000.0,
        'required_monthly_run_rate_cad': 3666.67,
        'used_transaction_fallback': False,
    }
    summary_y1 = {
        'variable_spending_cad': 18000.0,
        'net_investment_cad': 20000.0,
        'monthly_avg_variable_cad': 3000.0,
        'monthly_median_variable_cad': 2850.0,
        'has_yoy_data': False,
        'top_categories': [{'category': 'Travel', 'net_cad': 4000.0, 'share_pct': 22.2, 'yoy_delta_cad': None, 'yoy_pct': None}],
        'monthly_breakdown': [{'month': f'2026-0{i}', 'label': f'M{i}', 'variable_cad': 1000.0 * i} for i in range(1, 7)],
        'h1_vs_h2': {'h1_variable_cad': 18000.0, 'h2_variable_cad': 16000.0, 'h1_investment_cad': 20000.0, 'h2_investment_cad': 25000.0},
        'superlatives': {
            'lightest_month': {'label': 'M1', 'amount_cad': 1000.0},
            'heaviest_month': {'label': 'M6', 'amount_cad': 6000.0},
            'largest_single_expense': {'category': 'Travel', 'amount_cad': 1200.0, 'date_local': '2026-06-01'},
            'total_transactions': 200,
        },
    }
    h1_email = render_mid_year_review_email('2026-06', goal, summary_y1, mid)
    assert h1_email.subject == 'HomeApp 半年财务回顾 — 2026 H1'
    assert '领先半年节奏线 (50%)' in h1_email.html_body
    assert '下半年冲刺建议' in h1_email.html_body

    ye_y1 = render_year_end_review_email('2026-12', goal, summary_y1, annual_cpi_pct=2.3, narrative=ye)
    assert ye_y1.subject == 'HomeApp 年度财务回顾 — 2026'
    assert '年度核心统计' in ye_y1.html_body
    assert '月均生活支出' in ye_y1.html_body
    assert '月度中位数' in ye_y1.html_body
    assert '$2,850.00' in ye_y1.html_body
    assert '最省钱月份' not in ye_y1.html_body
    assert '最高消费月份' not in ye_y1.html_body
    assert '单笔最大消费' not in ye_y1.html_body
    assert '年度意外发现' in ye_y1.html_body
    assert '扣通胀变化' not in ye_y1.html_body  # Year 1 suppresses YoY + CPI

    summary_y2 = {
        **summary_y1,
        'has_yoy_data': True,
        'top_categories': [{'category': 'Travel', 'net_cad': 4000.0, 'share_pct': 22.2, 'yoy_delta_cad': 500.0, 'yoy_pct': 14.3}],
    }
    ye_y2 = render_year_end_review_email('2026-12', {**goal, 'goal_met': True}, summary_y2, annual_cpi_pct=2.3, narrative=None, degraded=True)
    assert '扣通胀变化' in ye_y2.html_body
    assert '2.30%' in ye_y2.html_body
    assert 'AI 摘要暂不可用' in ye_y2.html_body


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
