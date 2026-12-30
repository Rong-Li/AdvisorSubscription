"""ExpenseReportAdvisor plugin orchestrating read-only tools, SkillRunner, fallback, and CSV exports."""

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from advisor_subscription.advisors.expense_report.calculators import (
    audit_logging_and_hygiene,
    compute_annual_savings_goal,
    compute_monthly_overview,
    compute_quarterly_reconciliation,
)
from advisor_subscription.advisors.expense_report.dates import _parse_month, month_utc_bounds, previous_completed_month
from advisor_subscription.advisors.expense_report.mongo_ro import ReadOnlyMongoStore
from advisor_subscription.advisors.expense_report.templates import (
    build_expenses_csv_attachment,
    build_fallback_period_review_markdown,
    build_fallback_report_markdown,
    build_period_review_subject,
    build_quarter_reminder_email,
    build_report_subject,
)
from advisor_subscription.advisors.expense_report.tools import build_expense_report_tools
from advisor_subscription.core.config import AdvisorSettings
from advisor_subscription.core.email import render_markdown_email
from advisor_subscription.core.plugin import EmailAttachment, EmailPayload, RuntimeContext
from advisor_subscription.core.runner import SkillRunner, load_skill_markdown

logger = logging.getLogger(__name__)

_QUARTER_END_MONTHS = frozenset({3, 6, 9, 12})
_DEFAULT_SKILL_PATH = Path(__file__).with_name('SKILL.md')


def determine_report_modes(target_month: str) -> list[str]:
    """Determine active briefing modes for a YYYY-MM target month."""
    _, month_num = _parse_month(target_month)
    modes = ['monthly']
    if month_num in _QUARTER_END_MONTHS:
        modes.append('quarterly_reconciliation')
    if month_num == 6:
        modes.append('half_year_goal')
    elif month_num == 12:
        modes.append('year_end_goal')
    return modes


def _build_period_csv_attachments(
    store: ReadOnlyMongoStore,
    target_month: str,
    tz_name: str,
) -> tuple[EmailAttachment, ...]:
    """Deterministically build H1 (-06) or Full-Year (-12) CSV attachments without touching the LLM."""
    year, month_num = _parse_month(target_month)
    if month_num == 6:
        filename = f'expenses-{year:04d}-H1.csv'
    elif month_num == 12:
        filename = f'expenses-{year:04d}-full-year.csv'
    else:
        return ()

    start_utc, _ = month_utc_bounds(f'{year:04d}-01', tz_name)
    _, end_utc = month_utc_bounds(target_month, tz_name)
    expenses = store.fetch_cad_expenses(start_utc, end_utc)
    return (build_expenses_csv_attachment(expenses, filename=filename, tz_name=tz_name),)


def _build_fallback_markdown(
    store: ReadOnlyMongoStore,
    target_month: str,
    modes: list[str],
    settings: AdvisorSettings,
    ctx: RuntimeContext,
) -> str:
    """Compute deterministic fallback report Markdown without invoking any LLM."""
    tz_name = settings.timezone
    year, _ = _parse_month(target_month)
    start_utc, end_utc = month_utc_bounds(target_month, tz_name)
    month_expenses = store.fetch_cad_expenses(start_utc, end_utc)
    schedules = store.fetch_active_cad_schedules(start_utc, end_utc)
    cash = store.fetch_cash_status()
    as_of_date = ctx.now_utc.astimezone(ZoneInfo(tz_name)).date()

    overview = compute_monthly_overview(target_month, month_expenses)
    hygiene = audit_logging_and_hygiene(
        month=target_month,
        month_expenses=month_expenses,
        schedules=schedules,
        cash=cash,
        as_of_date=as_of_date,
        expected_min_monthly_paychecks=settings.expected_min_monthly_paychecks,
    )

    reconciliation: dict | None = None
    goal: dict | None = None
    if 'quarterly_reconciliation' in modes or 'half_year_goal' in modes or 'year_end_goal' in modes:
        balances = store.fetch_balances()
        if 'quarterly_reconciliation' in modes:
            reconciliation = compute_quarterly_reconciliation(
                quarter_end_month=target_month,
                balances=balances,
                fetch_expenses_fn=store.fetch_cad_expenses,
                tz_name=tz_name,
            )
        if 'half_year_goal' in modes or 'year_end_goal' in modes:
            ytd_start_utc, _ = month_utc_bounds(f'{year:04d}-01', tz_name)
            ytd_expenses = store.fetch_cad_expenses(ytd_start_utc, end_utc)
            goal = compute_annual_savings_goal(
                as_of_month=target_month,
                ytd_expenses=ytd_expenses,
                balances=balances,
                annual_goal_cad=settings.annual_savings_goal_cad,
                tz_name=tz_name,
            )

    return build_fallback_report_markdown(target_month, overview, hygiene, reconciliation, goal)


def _build_user_prompt(target_month: str, modes: list[str], settings: AdvisorSettings) -> str:
    """Build a concise user prompt containing only non-sensitive run parameters."""
    modes_label = ', '.join(modes)
    return (
        f'Generate the CAD financial briefing for target month {target_month}.\n'
        f'Active report modes: {modes_label}.\n'
        f'Timezone: {settings.timezone}.\n'
        f'Expected minimum monthly Salary entries: {settings.expected_min_monthly_paychecks}.\n'
        f'Annual savings goal (CAD): {settings.annual_savings_goal_cad:.2f}.\n'
        'Call the relevant tools first, cite only exact tool values, and format the final response as clean Markdown.'
    )


def _build_period_review_prompt(target_month: str, modes: list[str], settings: AdvisorSettings) -> str:
    """Build a concise user prompt for the standalone Half-Year (-06) or Year-End (-12) review email."""
    label = 'Half-Year (H1)' if 'half_year_goal' in modes else 'Year-End'
    return (
        f'Generate the standalone {label} CAD savings goal review for as-of month {target_month}.\n'
        f'Active report modes: {", ".join(modes)}.\n'
        f'Timezone: {settings.timezone}.\n'
        f'Annual savings goal (CAD): {settings.annual_savings_goal_cad:.2f}.\n'
        'Call get_annual_savings_goal_progress first (and optionally get_monthly_overview / query_month_transactions for context). '
        'Focus strictly on YTD progress toward the annual savings goal, core savings vs. windfalls, run-rate coaching, and key takeaways. '
        'Do not repeat the full monthly spending breakdown or quarterly reconciliation tables, as those are sent in a separate email. '
        'Cite only exact tool values and format the final response as clean Markdown.'
    )


def _build_fallback_goal_markdown(
    store: ReadOnlyMongoStore,
    target_month: str,
    settings: AdvisorSettings,
) -> str:
    """Compute deterministic fallback Markdown for the standalone Half-Year or Year-End review email."""
    tz_name = settings.timezone
    year, _ = _parse_month(target_month)
    ytd_start_utc, _ = month_utc_bounds(f'{year:04d}-01', tz_name)
    _, end_utc = month_utc_bounds(target_month, tz_name)
    ytd_expenses = store.fetch_cad_expenses(ytd_start_utc, end_utc)
    balances = store.fetch_balances()
    goal = compute_annual_savings_goal(
        as_of_month=target_month,
        ytd_expenses=ytd_expenses,
        balances=balances,
        annual_goal_cad=settings.annual_savings_goal_cad,
        tz_name=tz_name,
    )
    return build_fallback_period_review_markdown(target_month, goal)


class ExpenseReportAdvisor:
    """AdvisorPlugin generating monthly/quarterly/annual CAD briefings and quarter reminders."""

    name = 'expense_report'
    jobs = {'monthly_report', 'quarter_reminder'}

    def __init__(
        self,
        store_factory: Callable[[AdvisorSettings], ReadOnlyMongoStore] | None = None,
        skill_path: Path | None = None,
    ) -> None:
        self._store_factory = store_factory or ReadOnlyMongoStore.from_settings
        self._skill_path = skill_path or _DEFAULT_SKILL_PATH

    def execute(self, job: str, payload: dict[str, Any], ctx: RuntimeContext) -> EmailPayload | list[EmailPayload]:
        """Execute either quarter_reminder (zero-LLM) or monthly_report (AI + fallback; 2 emails on -06/-12)."""
        if job == 'quarter_reminder':
            reference_date = ctx.now_utc.astimezone(ZoneInfo(ctx.settings.timezone)).date()
            return build_quarter_reminder_email(reference_date)
        if job == 'monthly_report':
            return self._run_monthly_report(payload, ctx)
        raise ValueError(f'Unsupported job {job!r} for advisor {self.name!r}')

    def _run_monthly_report(self, payload: dict[str, Any], ctx: RuntimeContext) -> EmailPayload | list[EmailPayload]:
        """Run the AI briefing; on -06/-12 return a separate Half-Year/Year-End review email with CSV."""
        settings = ctx.settings
        target_month = payload.get('target_month') or previous_completed_month(ctx.now_utc, settings.timezone)
        modes = determine_report_modes(target_month)
        monthly_modes = [mode for mode in modes if mode not in {'half_year_goal', 'year_end_goal'}]
        period_modes = [mode for mode in modes if mode in {'half_year_goal', 'year_end_goal'}]
        as_of_date = ctx.now_utc.astimezone(ZoneInfo(settings.timezone)).date()

        store = self._store_factory(settings)
        degraded = False
        try:
            skill_markdown = load_skill_markdown(self._skill_path)
            try:
                if ctx.llm is None:
                    raise RuntimeError('LLM provider is not configured')
                tools = build_expense_report_tools(
                    store=store,
                    tz_name=settings.timezone,
                    default_goal_cad=settings.annual_savings_goal_cad,
                    expected_min_monthly_paychecks=settings.expected_min_monthly_paychecks,
                    as_of_date=as_of_date,
                )
                user_prompt = _build_user_prompt(target_month, monthly_modes, settings)
                markdown_body = SkillRunner(ctx.llm).run(skill_markdown, user_prompt, tools)
            except Exception as exc:
                degraded = True
                status_code = getattr(getattr(exc, 'response', None), 'status_code', None)
                logger.error(
                    'Advisor LLM run failed advisor=%s job=monthly_report target_month=%s error_type=%s status_code=%s',
                    self.name,
                    target_month,
                    type(exc).__name__,
                    status_code,
                )
                markdown_body = _build_fallback_markdown(store, target_month, monthly_modes, settings, ctx)

            subject = build_report_subject(target_month, monthly_modes, degraded=degraded)
            title = f'HomeApp Financial Briefing — {target_month}'
            monthly_email = render_markdown_email(subject=subject, title=title, markdown_body=markdown_body)

            if not period_modes:
                return monthly_email

            review_degraded = False
            try:
                if ctx.llm is None:
                    raise RuntimeError('LLM provider is not configured')
                review_tools = build_expense_report_tools(
                    store=store,
                    tz_name=settings.timezone,
                    default_goal_cad=settings.annual_savings_goal_cad,
                    expected_min_monthly_paychecks=settings.expected_min_monthly_paychecks,
                    as_of_date=as_of_date,
                )
                review_prompt = _build_period_review_prompt(target_month, period_modes, settings)
                review_markdown = SkillRunner(ctx.llm).run(skill_markdown, review_prompt, review_tools)
            except Exception as exc:
                review_degraded = True
                status_code = getattr(getattr(exc, 'response', None), 'status_code', None)
                logger.error(
                    'Advisor LLM run failed advisor=%s job=period_review target_month=%s error_type=%s status_code=%s',
                    self.name,
                    target_month,
                    type(exc).__name__,
                    status_code,
                )
                review_markdown = _build_fallback_goal_markdown(store, target_month, settings)

            attachments = _build_period_csv_attachments(store, target_month, settings.timezone)
            review_subject = build_period_review_subject(target_month, degraded=review_degraded)
            year, month_num = _parse_month(target_month)
            review_title = f'HomeApp Half-Year Review — {year} H1' if month_num == 6 else f'HomeApp Year-End Review — {year}'
            review_email = render_markdown_email(
                subject=review_subject,
                title=review_title,
                markdown_body=review_markdown,
                attachments=attachments,
            )
            return [monthly_email, review_email]
        finally:
            close_fn = getattr(store, 'close', None)
            if callable(close_fn):
                close_fn()
