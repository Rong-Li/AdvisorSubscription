"""ExpenseReportAdvisor plugin orchestrating read-only tools, SkillRunner, fallback, and CSV exports."""

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from advisor_subscription.advisors.expense_report.calculators import (
    audit_logging_and_hygiene,
    compute_annual_savings_goal,
    compute_monthly_highlights,
    compute_monthly_overview,
    compute_period_summary,
    compute_quarterly_reconciliation,
)
from advisor_subscription.advisors.expense_report.dates import (
    _parse_month,
    month_utc_bounds,
    previous_completed_month,
    same_month_last_year,
    trailing_month_keys,
)
from advisor_subscription.advisors.expense_report.inflation import fetch_canada_annual_cpi_pct
from advisor_subscription.advisors.expense_report.mongo_ro import CadExpense, ReadOnlyMongoStore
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
    build_quarter_reminder_email,
    render_mid_year_review_email,
    render_monthly_briefing_email,
    render_year_end_review_email,
)
from advisor_subscription.advisors.expense_report.tools import build_expense_report_tools
from advisor_subscription.core.config import AdvisorSettings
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


def _build_monthly_context(
    store: ReadOnlyMongoStore,
    target_month: str,
    modes: list[str],
    settings: AdvisorSettings,
    ctx: RuntimeContext,
) -> tuple[dict, dict, dict, dict | None]:
    """Deterministically compute overview, highlights, hygiene audit, and optional reconciliation."""
    tz_name = settings.timezone
    start_utc, end_utc = month_utc_bounds(target_month, tz_name)
    keys = [target_month, *trailing_month_keys(target_month, 6), same_month_last_year(target_month)]
    expenses_by_month: dict[str, list[CadExpense]] = {}
    for key in dict.fromkeys(keys):
        k_start, k_end = month_utc_bounds(key, tz_name)
        expenses_by_month[key] = store.fetch_cad_expenses(k_start, k_end)

    month_expenses = expenses_by_month[target_month]
    schedules = store.fetch_active_cad_schedules(start_utc, end_utc)
    cash = store.fetch_cash_status()
    as_of_date = ctx.now_utc.astimezone(ZoneInfo(tz_name)).date()

    overview = compute_monthly_overview(target_month, month_expenses)
    highlights = compute_monthly_highlights(target_month, expenses_by_month)
    hygiene = audit_logging_and_hygiene(
        month=target_month,
        month_expenses=month_expenses,
        schedules=schedules,
        cash=cash,
        as_of_date=as_of_date,
        expected_min_monthly_paychecks=settings.expected_min_monthly_paychecks,
    )

    reconciliation: dict | None = None
    if 'quarterly_reconciliation' in modes:
        balances = store.fetch_balances()
        reconciliation = compute_quarterly_reconciliation(
            quarter_end_month=target_month,
            balances=balances,
            fetch_expenses_fn=store.fetch_cad_expenses,
            tz_name=tz_name,
        )
    return overview, highlights, hygiene, reconciliation


def _build_user_prompt(target_month: str, modes: list[str], settings: AdvisorSettings, highlights: dict) -> str:
    """Build a concise user prompt requesting strict MonthlyNarrative JSON in Simplified Chinese."""
    top_cat = highlights.get('top_non_fixed_category')
    top_cat_hint = top_cat['category'] if top_cat else 'None'
    standout_cats = ', '.join(row['category'] for row in (highlights.get('standout_categories') or [])) or 'None'
    return (
        f'请生成 {target_month} 的月度财务简报 JSON（模式一）。\n'
        f'激活模式: {", ".join(modes)}。\n'
        f'时区: {settings.timezone}。\n'
        f'最高非固定支出分类（不含 Investment/Housing）: {top_cat_hint}。\n'
        f'显著波动分类: {standout_cats}。\n'
        '请先调用相关工具（包括按需调用 query_month_transactions 核查原因与疑似记账错误），'
        '然后严格只返回一个符合 MonthlyNarrative 结构的简体中文 JSON 对象，保留英文分类/商户/描述。'
    )


def _build_period_review_prompt(
    target_month: str,
    modes: list[str],
    settings: AdvisorSettings,
    summary: dict,
    annual_cpi_pct: float | None,
) -> str:
    """Build a concise Simplified Chinese JSON prompt for Mid-Year (-06) or Year-End (-12) reviews."""
    is_h1 = 'half_year_goal' in modes
    top_cats = ', '.join(f'{r["category"]} (${r["net_cad"]:,.0f})' for r in (summary.get('top_categories') or [])[:5]) or 'None'
    yoy_note = '去年同期有数据（has_yoy_data=true）' if summary.get('has_yoy_data') else '首个完整周期（无去年同比数据）'
    cpi_note = f'加拿大当年平均 CPI 通胀率约 {annual_cpi_pct:.2f}%。' if annual_cpi_pct is not None else ''
    if is_h1:
        return (
            f'请生成截至 {target_month} 的独立半年（H1）回顾 JSON（模式二 A）。\n'
            f'年度储蓄目标 (CAD): {settings.annual_savings_goal_cad:.2f}。\n'
            f'上半年生活总支出（不含房贷与投资）: ${summary["variable_spending_cad"]:,.2f}，净投资: ${summary["net_investment_cad"]:,.2f}。\n'
            f'Top 消费分类: {top_cats}。{yoy_note}。\n'
            '请先调用 get_annual_savings_goal_progress，然后严格只返回一个符合 MidYearNarrative 结构的简体中文 JSON 对象，保留英文分类/商户/描述。'
        )
    sup = summary.get('superlatives') or {}
    h12 = summary.get('h1_vs_h2') or {}
    monthly_hints = ', '.join(f'{m["month"]}=${m["variable_cad"]:,.0f}' for m in (summary.get('monthly_breakdown') or []) if m['variable_cad'] > 0)
    return (
        f'请生成截至 {target_month} 的独立年度回顾 JSON（模式二 B）。\n'
        f'年度储蓄目标 (CAD): {settings.annual_savings_goal_cad:.2f}。\n'
        f'全年生活总支出（不含房贷与投资）: ${summary["variable_spending_cad"]:,.2f}，净投资: ${summary["net_investment_cad"]:,.2f}。\n'
        f'月均生活支出: ${summary["monthly_avg_variable_cad"]:,.2f}，月度中位数: ${summary.get("monthly_median_variable_cad", 0.0):,.2f}。\n'
        f'各月生活支出: {monthly_hints or "None"}。\n'
        f'H1 vs H2 生活支出: ${h12.get("h1_variable_cad", 0.0):,.2f} vs ${h12.get("h2_variable_cad", 0.0):,.2f}。\n'
        f'Top 消费分类: {top_cats}。{yoy_note}。{cpi_note}\n'
        f'最低/最高月份提示（供核查原因）: {sup.get("lightest_month")} / {sup.get("heaviest_month")}。\n'
        '请先调用 get_annual_savings_goal_progress，并对 1–2 个异常偏低或偏高的月份调用 get_monthly_overview / query_month_transactions，'
        '查明具体分类金额、Credit 退款/AA 分账及笔数变化，再严格只返回一个符合 YearEndNarrative 结构的简体中文 JSON 对象（保留英文分类/商户/描述）。'
    )


def _build_period_context(
    store: ReadOnlyMongoStore,
    target_month: str,
    settings: AdvisorSettings,
) -> tuple[dict, dict, tuple[EmailAttachment, ...]]:
    """Deterministically compute YTD goal, period summary (with prior-year YoY), and CSV attachment."""
    tz_name = settings.timezone
    year, month_num = _parse_month(target_month)
    ytd_start_utc, _ = month_utc_bounds(f'{year:04d}-01', tz_name)
    _, ytd_end_utc = month_utc_bounds(target_month, tz_name)
    ytd_expenses = store.fetch_cad_expenses(ytd_start_utc, ytd_end_utc)

    prior_start_utc, _ = month_utc_bounds(f'{year - 1:04d}-01', tz_name)
    _, prior_end_utc = month_utc_bounds(f'{year - 1:04d}-{month_num:02d}', tz_name)
    prior_expenses = store.fetch_cad_expenses(prior_start_utc, prior_end_utc)

    balances = store.fetch_balances()
    goal = compute_annual_savings_goal(
        as_of_month=target_month,
        ytd_expenses=ytd_expenses,
        balances=balances,
        annual_goal_cad=settings.annual_savings_goal_cad,
        tz_name=tz_name,
    )
    summary = compute_period_summary(target_month, ytd_expenses, prior_expenses, tz_name=tz_name)
    filename = f'expenses-{year:04d}-H1.csv' if month_num == 6 else f'expenses-{year:04d}-full-year.csv'
    attachments = (build_expenses_csv_attachment(ytd_expenses, filename=filename, tz_name=tz_name),)
    return goal, summary, attachments


class ExpenseReportAdvisor:
    """AdvisorPlugin generating monthly/quarterly/annual CAD briefings and quarter reminders."""

    name = 'expense_report'
    jobs = {'monthly_report', 'quarter_reminder'}

    def __init__(
        self,
        store_factory: Callable[[AdvisorSettings], ReadOnlyMongoStore] | None = None,
        skill_path: Path | None = None,
        cpi_fetcher: Callable[[int], float | None] | None = None,
    ) -> None:
        self._store_factory = store_factory or ReadOnlyMongoStore.from_settings
        self._skill_path = skill_path or _DEFAULT_SKILL_PATH
        self._cpi_fetcher = cpi_fetcher or fetch_canada_annual_cpi_pct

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
        narrative: MonthlyNarrative | None = None
        try:
            overview, highlights, hygiene, reconciliation = _build_monthly_context(store, target_month, monthly_modes, settings, ctx)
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
                user_prompt = _build_user_prompt(target_month, monthly_modes, settings, highlights)
                raw_response = SkillRunner(ctx.llm).run(skill_markdown, user_prompt, tools)
                narrative = parse_monthly_narrative(raw_response)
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

            monthly_email = render_monthly_briefing_email(
                target_month=target_month,
                overview=overview,
                highlights=highlights,
                hygiene=hygiene,
                reconciliation=reconciliation,
                narrative=narrative,
                degraded=degraded,
            )

            if not period_modes:
                return monthly_email

            goal, period_summary, attachments = _build_period_context(store, target_month, settings)
            year, month_num = _parse_month(target_month)
            annual_cpi_pct: float | None = self._cpi_fetcher(year) if (month_num == 12 and period_summary.get('has_yoy_data')) else None

            review_degraded = False
            mid_narrative: MidYearNarrative | None = None
            year_narrative: YearEndNarrative | None = None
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
                review_prompt = _build_period_review_prompt(target_month, period_modes, settings, period_summary, annual_cpi_pct)
                raw_review = SkillRunner(ctx.llm).run(skill_markdown, review_prompt, review_tools)
                if month_num == 6:
                    mid_narrative = parse_mid_year_narrative(raw_review)
                else:
                    year_narrative = parse_year_end_narrative(raw_review)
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

            if month_num == 6:
                review_email = render_mid_year_review_email(
                    target_month=target_month,
                    goal=goal,
                    summary=period_summary,
                    narrative=mid_narrative,
                    attachments=attachments,
                    degraded=review_degraded,
                )
            else:
                review_email = render_year_end_review_email(
                    target_month=target_month,
                    goal=goal,
                    summary=period_summary,
                    annual_cpi_pct=annual_cpi_pct,
                    narrative=year_narrative,
                    attachments=attachments,
                    degraded=review_degraded,
                )
            return [monthly_email, review_email]
        finally:
            close_fn = getattr(store, 'close', None)
            if callable(close_fn):
                close_fn()
