"""Unit tests for ExpenseReportAdvisor plugin, 6 read-only tools, and vendor isolation."""

import ast
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from advisor_subscription.advisors import build_default_registry
from advisor_subscription.advisors.expense_report.mongo_ro import BalanceSnapshot, CadExpense, CashStatus, ScheduleRecord
from advisor_subscription.advisors.expense_report.plugin import ExpenseReportAdvisor, determine_report_modes
from advisor_subscription.advisors.expense_report.tools import build_expense_report_tools
from advisor_subscription.core.config import AdvisorSettings
from advisor_subscription.core.llm.base import LLMResponse
from advisor_subscription.core.plugin import RuntimeContext


def _ctx(llm=None, now_utc: datetime | None = None) -> RuntimeContext:
    settings = AdvisorSettings(
        llm_api_key='k',
        mongo_ro_uri='mongodb://ro',
        smtp_sender_email='bot@gmail.com',
        smtp_app_password='pw',
        recipient_emails='a@gmail.com',
        use_ssm=False,
    )
    return RuntimeContext(
        settings=settings,
        llm=llm,
        now_utc=now_utc or datetime(2026, 7, 1, 14, 0, tzinfo=timezone.utc),
    )


def _mock_store() -> MagicMock:
    store = MagicMock()
    store.fetch_cad_expenses.return_value = [
        CadExpense(3000.0, 'Salary', 'Credit', datetime(2026, 6, 15, tzinfo=timezone.utc), 'Employer', None, False),
        CadExpense(120.5, 'Groceries', 'Debit', datetime(2026, 6, 10, 15, 0, tzinfo=timezone.utc), 'FreshCo', 'Weekly shop', False),
        CadExpense(45.0, 'Dine Out', 'Debit', datetime(2026, 6, 12, 20, 0, tzinfo=timezone.utc), 'Bistro', 'Dinner', False),
    ]
    store.fetch_balances.return_value = [
        BalanceSnapshot(25000.0, datetime(2026, 6, 30, 20, 0, tzinfo=timezone.utc), 'Q2 close'),
        BalanceSnapshot(20000.0, datetime(2026, 1, 1, 14, 0, tzinfo=timezone.utc), 'Start'),
    ]
    store.fetch_active_cad_schedules.return_value = [
        ScheduleRecord(
            name='Internet',
            amount=80.0,
            transaction_type='Debit',
            category='Utilities',
            merchant='ISP',
            frequency='Monthly',
            monthly_dates=[1],
            start_date=datetime(2026, 1, 1, tzinfo=timezone.utc),
            end_date=None,
        )
    ]
    store.fetch_cash_status.return_value = CashStatus(0.0, date(2026, 6, 1), 0)
    return store


def test_determine_report_modes_and_zero_llm_quarter_reminder():
    assert determine_report_modes('2026-02') == ['monthly']
    assert determine_report_modes('2026-03') == ['monthly', 'quarterly_reconciliation']
    assert determine_report_modes('2026-06') == ['monthly', 'quarterly_reconciliation', 'half_year_goal']
    assert determine_report_modes('2026-09') == ['monthly', 'quarterly_reconciliation']
    assert determine_report_modes('2026-12') == ['monthly', 'quarterly_reconciliation', 'year_end_goal']

    store = _mock_store()
    advisor = ExpenseReportAdvisor(store_factory=lambda _: store)
    email = advisor.execute('quarter_reminder', {}, _ctx(llm=None))
    assert 'Q' in email.subject and email.attachments == ()
    store.fetch_cad_expenses.assert_not_called()


def test_monthly_report_attaches_h1_csv_and_falls_back_cleanly_on_llm_error(caplog):
    class _FailingLLM:
        def start_conversation(self, s, u):
            return []

        def generate(self, m, t, temperature=0.2):
            raise RuntimeError('Gemini 503')

        def append_tool_results(self, m, r, res):
            return m

    advisor = ExpenseReportAdvisor(store_factory=lambda _: _mock_store(), cpi_fetcher=lambda _: None)
    emails = advisor.execute('monthly_report', {'target_month': '2026-06'}, _ctx(llm=_FailingLLM()))
    assert isinstance(emails, list) and len(emails) == 2
    monthly_email, review_email = emails
    assert 'AI 摘要暂不可用' in monthly_email.html_body
    assert monthly_email.attachments == ()
    assert monthly_email.subject.startswith('Q2 季度对账')
    assert '[基础汇总]' in monthly_email.subject
    assert 'AI 摘要暂不可用' in review_email.html_body
    assert '半年财务回顾' in review_email.subject
    assert [a.filename for a in review_email.attachments] == ['expenses-2026-H1.csv']
    assert any(rec.levelname == 'ERROR' for rec in caplog.records)
    log_text = '\n'.join(rec.getMessage() for rec in caplog.records)
    assert 'FreshCo' not in log_text
    assert '3000' not in log_text
    assert '25000' not in log_text

    class _BadJsonLLM:
        def start_conversation(self, s, u):
            return []

        def generate(self, m, t, temperature=0.2):
            return LLMResponse('not valid json', [], {})

        def append_tool_results(self, m, r, res):
            return m

    bad_json_email = advisor.execute('monthly_report', {'target_month': '2026-02'}, _ctx(llm=_BadJsonLLM()))
    assert '[基础汇总]' in bad_json_email.subject
    assert 'AI 摘要暂不可用' in bad_json_email.html_body

    class _OkLLM:
        def start_conversation(self, s, u):
            return []

        def generate(self, m, t, temperature=0.2):
            return LLMResponse(
                '{"headline":"二月支出整体稳健。","top_expense_story":"Groceries 为主。","core_vs_oneoffs":"日常消费平稳。"}',
                [],
                {},
            )

        def append_tool_results(self, m, r, res):
            return m

    ok_email = advisor.execute('monthly_report', {'target_month': '2026-02'}, _ctx(llm=_OkLLM()))
    assert ok_email.attachments == ()
    assert ok_email.subject == 'HomeApp 月度财务简报 — 2026年2月'
    assert '二月支出整体稳健。' in ok_email.html_body


def test_monthly_report_attaches_full_year_csv_for_december():
    class _OkLLM:
        def __init__(self) -> None:
            self.calls = 0

        def start_conversation(self, s, u):
            return []

        def generate(self, m, t, temperature=0.2):
            self.calls += 1
            if self.calls == 1:
                return LLMResponse(
                    '{"headline":"十二月支出受控。","top_expense_story":"Groceries 为主。","core_vs_oneoffs":"无明显爬升。"}',
                    [],
                    {},
                )
            return LLMResponse(
                '{"headline":"全年达成目标。","yoy_attribution":"稳健投资。","surprises":["外食克制"],"next_year_suggestions":["继续定投"]}',
                [],
                {},
            )

        def append_tool_results(self, m, r, res):
            return m

    advisor = ExpenseReportAdvisor(store_factory=lambda _: _mock_store(), cpi_fetcher=lambda _: 2.3)
    emails = advisor.execute('monthly_report', {'target_month': '2026-12'}, _ctx(llm=_OkLLM()))
    assert isinstance(emails, list) and len(emails) == 2
    monthly_email, review_email = emails
    assert monthly_email.attachments == ()
    assert monthly_email.subject.startswith('Q4 季度对账')
    assert [a.filename for a in review_email.attachments] == ['expenses-2026-full-year.csv']
    assert '年度财务回顾' in review_email.subject
    assert '基础汇总' not in review_email.subject
    assert '全年达成目标。' in review_email.html_body


def test_monthly_report_rejects_unknown_job():
    advisor = ExpenseReportAdvisor(store_factory=lambda _: _mock_store())
    with pytest.raises(ValueError, match='Unsupported job'):
        advisor.execute('unknown_job', {}, _ctx(llm=None))


def test_build_expense_report_tools_schemas_and_pii_stripping():
    store = _mock_store()
    tools = build_expense_report_tools(store, tz_name='America/Toronto', default_goal_cad=50000.0, expected_min_monthly_paychecks=4)
    by_name = {tool.name: tool for tool in tools}

    assert set(by_name) == {
        'get_monthly_overview',
        'get_category_comparisons',
        'audit_logging_and_hygiene',
        'query_month_transactions',
        'get_quarterly_reconciliation',
        'get_annual_savings_goal_progress',
    }
    assert by_name['get_monthly_overview'].json_schema['required'] == ['month']
    assert by_name['get_category_comparisons'].json_schema['required'] == ['month']
    assert by_name['audit_logging_and_hygiene'].json_schema['required'] == ['month']
    assert by_name['query_month_transactions'].json_schema['required'] == ['month']
    assert by_name['get_quarterly_reconciliation'].json_schema['required'] == ['quarter_end_month']
    assert by_name['get_annual_savings_goal_progress'].json_schema['required'] == ['as_of_month']

    overview = by_name['get_monthly_overview'].handler({'month': '2026-06'})
    assert overview['month'] == '2026-06'
    assert overview['regular_earnings_cad'] == 3000.0

    comparisons = by_name['get_category_comparisons'].handler({'month': '2026-06'})
    assert comparisons['month'] == '2026-06'
    assert 'categories' in comparisons

    hygiene = by_name['audit_logging_and_hygiene'].handler({'month': '2026-06'})
    assert hygiene['month'] == '2026-06'
    assert hygiene['schedules_checked'] == 1

    txns = by_name['query_month_transactions'].handler({'month': '2026-06', 'category': 'Groceries', 'sort_by': 'amount_desc', 'limit': 10})
    assert txns['count'] == 1
    row = txns['transactions'][0]
    assert row['merchant'] == 'FreshCo'
    assert not ({'_id', 'receipt_id', 'postal_code'} & set(row))

    recon = by_name['get_quarterly_reconciliation'].handler({'quarter_end_month': '2026-06'})
    assert recon['quarter_end_month'] == '2026-06'
    assert recon['balance_found'] is True

    goal = by_name['get_annual_savings_goal_progress'].handler({'as_of_month': '2026-06', 'annual_goal_cad': 40000.0})
    assert goal['as_of_month'] == '2026-06'
    assert goal['annual_goal_cad'] == 40000.0


def test_build_default_registry_dispatches_expense_report():
    registry = build_default_registry(store_factory=lambda _: _mock_store())
    email = registry.dispatch('expense_report', 'quarter_reminder', {}, _ctx(llm=None))
    assert '提醒：' in email.subject


def test_expense_report_module_has_zero_vendor_llm_imports():
    advisor_dir = Path('advisor_subscription/advisors/expense_report')
    forbidden = {'google', 'anthropic', 'openai'}
    for py_file in advisor_dir.glob('*.py'):
        tree = ast.parse(py_file.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not ({alias.name.split('.')[0] for alias in node.names} & forbidden)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split('.')[0] not in forbidden
