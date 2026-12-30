"""Deterministic email templates, fallback Markdown report, and CSV builder."""

import calendar
import csv
import io
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from advisor_subscription.advisors.expense_report.dates import _parse_month
from advisor_subscription.advisors.expense_report.mongo_ro import CadExpense
from advisor_subscription.core.email import render_markdown_email
from advisor_subscription.core.plugin import EmailAttachment, EmailPayload

_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')
_QUARTER_END_SPECS = ((1, 3, 31), (2, 6, 30), (3, 9, 30), (4, 12, 31))


def _fmt_cad(value: float | None) -> str:
    """Format a CAD dollar amount with commas and 2 decimals, or N/A."""
    if value is None:
        return 'N/A'
    return f'${value:,.2f}'


def _fmt_pct(value: float | None, already_percent: bool = False) -> str:
    """Format a percentage value or ratio cleanly."""
    if value is None:
        return 'N/A'
    pct = value if already_percent else value * 100.0
    return f'{pct:.1f}%'


def _escape_csv_cell(value: str | None) -> str:
    """Escape spreadsheet formula-injection prefixes on text cells."""
    if value is None:
        return ''
    if value and value[0] in _FORMULA_PREFIXES:
        return f"'{value}"
    return value


def build_quarter_reminder_email(reference_date: date) -> EmailPayload:
    """Build the deterministic pre-quarter-end CAD balance reminder email."""
    year = reference_date.year
    quarter_num = 4
    quarter_end = date(year, 12, 31)
    for q_num, month_num, day_num in _QUARTER_END_SPECS:
        candidate = date(year, month_num, day_num)
        if candidate >= reference_date:
            quarter_num = q_num
            quarter_end = candidate
            break

    quarter_label = f'Q{quarter_num} {year}'
    q_end_str = quarter_end.isoformat()
    subject = f'Reminder: Log Your {quarter_label} Closing CAD Balance ({q_end_str})'
    title = f'{quarter_label} Closing Balance Reminder'

    markdown_body = (
        f'Hi Janice,\n\n'
        f'**{quarter_label}** closes on **{q_end_str}** (`America/Toronto`).\n\n'
        f'Please log your closing **CAD bank balance** in **HomeApp** on **{q_end_str}** '
        f'(or by 10:00 AM ET on the following morning).\n\n'
        f'### What happens next\n'
        f'- On the 1st of the month, your monthly CAD briefing will automatically run the '
        f'**{quarter_label} balance reconciliation**.\n'
        f'- For Q2 and Q4, it also checks progress toward your **$50,000 CAD annual savings goal** '
        f'and attaches a full-period CSV export.\n'
    )
    return render_markdown_email(subject=subject, title=title, markdown_body=markdown_body)


def build_report_subject(target_month: str, modes: list[str], degraded: bool = False) -> str:
    """Build the email subject line for monthly and quarterly briefings."""
    year, month_num = _parse_month(target_month)
    month_name = calendar.month_name[month_num]
    quarter_num = (month_num - 1) // 3 + 1

    base = f'HomeApp Financial Briefing — {month_name} {year}'
    suffix = f' • Q{quarter_num} Reconciliation' if 'quarterly_reconciliation' in modes else ''

    degraded_tag = ' [Summary Fallback]' if degraded else ''
    return f'{base}{suffix}{degraded_tag}'


def build_period_review_subject(target_month: str, degraded: bool = False) -> str:
    """Build the email subject line for separate Half-Year (-06) and Year-End (-12) reviews."""
    year, month_num = _parse_month(target_month)
    if month_num == 6:
        base = f'HomeApp Half-Year Review — {year} H1'
    elif month_num == 12:
        base = f'HomeApp Year-End Review — {year}'
    else:
        raise ValueError(f'Period review is only supported for -06 or -12, got {target_month!r}')
    degraded_tag = ' [Summary Fallback]' if degraded else ''
    return f'{base}{degraded_tag}'


def _append_reconciliation_section(lines: list[str], reconciliation: dict) -> None:
    """Append quarterly balance reconciliation details to the fallback Markdown lines."""
    lines.extend(['', '## Quarterly Balance Reconciliation', ''])
    if not reconciliation.get('balance_found'):
        lines.append('- No closing quarter-end CAD balance snapshot was found in the closing window. Please log your balance in HomeApp.')
        return
    if not reconciliation.get('baseline_found'):
        lines.append(
            f'- Closing CAD balance: **{_fmt_cad(reconciliation.get("closing_cad_balance"))}** '
            '(no prior baseline balance snapshot found within the past 2 quarters / 210 days).'
        )
        return
    if reconciliation.get('missed_prior_quarter'):
        span_days = reconciliation.get('span_days')
        lines.append(f'- **Note:** Prior quarter balance snapshot was missed; reconciling across full **{span_days}**-day span.')
    within_tol = reconciliation.get('within_2pct_tolerance')
    tol_label = 'Within 2% tolerance' if within_tol else 'Exceeds 2% tolerance'
    lines.extend(
        [
            '| Field | Value |',
            '| --- | --- |',
            f'| Prior CAD Balance | {_fmt_cad(reconciliation.get("prior_cad_balance"))} |',
            f'| Expected CAD Balance | {_fmt_cad(reconciliation.get("expected_cad_balance"))} |',
            f'| Closing CAD Balance | {_fmt_cad(reconciliation.get("closing_cad_balance"))} |',
            f'| Difference (Actual - Expected) | {_fmt_cad(reconciliation.get("cad_difference"))} |',
            f'| Status | {tol_label} |',
        ]
    )


def _append_goal_section(lines: list[str], goal: dict) -> None:
    """Append annual CAD savings goal progress details to the fallback Markdown lines."""
    lines.extend(['', '## Annual Savings Goal Progress', ''])
    if goal.get('used_transaction_fallback'):
        lines.append(
            '- **Note:** A qualifying start-of-year or closing CAD balance snapshot was missing; '
            'showing unreconciled **transaction-implied savings** instead.'
        )
    lines.extend(
        [
            '| Metric | Value |',
            '| --- | --- |',
            f'| Annual Goal | {_fmt_cad(goal.get("annual_goal_cad"))} |',
            f'| YTD Total Saved | {_fmt_cad(goal.get("ytd_total_saved_cad"))} |',
            f'| Core Savings (excl. Windfalls) | {_fmt_cad(goal.get("core_savings_cad"))} |',
            f'| Windfall Earnings | {_fmt_cad(goal.get("windfall_earnings_cad"))} |',
            f'| YTD Net Investment | {_fmt_cad(goal.get("ytd_net_investment_cad"))} |',
            f'| Bank CAD Balance Delta | {_fmt_cad(goal.get("cad_balance_delta"))} |',
            f'| Goal Progress | {_fmt_pct(goal.get("goal_progress_pct"), already_percent=True)} |',
            f'| Remaining to Goal | {_fmt_cad(goal.get("remaining_to_goal_cad"))} |',
            f'| Required Monthly Run Rate | {_fmt_cad(goal.get("required_monthly_run_rate_cad"))} |',
        ]
    )


def build_fallback_report_markdown(
    target_month: str,
    overview: dict,
    hygiene: dict,
    reconciliation: dict | None,
    goal: dict | None,
) -> str:
    """Render deterministic fallback Markdown when AI analysis is unavailable."""
    lines: list[str] = [
        '> **Notice:** AI analysis temporarily unavailable — this report was generated from deterministic Python calculations.',
        '',
        f'# Monthly CAD Summary ({target_month})',
        '',
        '## Monthly Overview',
        '',
        '| Metric | CAD / Value |',
        '| --- | --- |',
        f'| Regular Earnings | {_fmt_cad(overview.get("regular_earnings_cad"))} |',
        f'| Windfall Earnings | {_fmt_cad(overview.get("windfall_earnings_cad"))} |',
        f'| Net Earnings | {_fmt_cad(overview.get("net_earnings_cad"))} |',
        f'| Net Living Spending | {_fmt_cad(overview.get("net_living_spending_cad"))} |',
        f'| Fixed Spending | {_fmt_cad(overview.get("fixed_spending_cad"))} |',
        f'| Discretionary Spending | {_fmt_cad(overview.get("discretionary_spending_cad"))} |',
        f'| Net Investment Contributions | {_fmt_cad(overview.get("net_investment_cad"))} |',
        f'| Net Cash Saved | {_fmt_cad(overview.get("net_cash_saved_cad"))} |',
        f'| Net Savings Rate | {_fmt_pct(overview.get("net_savings_rate"))} |',
    ]

    living_totals: dict = overview.get('living_category_totals') or {}
    if living_totals:
        lines.extend(['', '### Living Spending by Category', '', '| Category | Net CAD |', '| --- | --- |'])
        for category, amount in living_totals.items():
            lines.append(f'| {category} | {_fmt_cad(amount)} |')

    lines.extend(['', '## Logging & Hygiene Audit', ''])
    issues: list[dict] = hygiene.get('issues') or []
    if not issues:
        lines.append('- No logging or hygiene issues detected.')
    else:
        for issue in issues:
            severity = str(issue.get('severity', 'info')).upper()
            message = issue.get('message') or issue.get('type') or 'Issue detected'
            lines.append(f'- **[{severity}]** {message}')

    if reconciliation is not None:
        _append_reconciliation_section(lines, reconciliation)
    if goal is not None:
        _append_goal_section(lines, goal)

    return '\n'.join(lines) + '\n'


def build_fallback_period_review_markdown(target_month: str, goal: dict) -> str:
    """Render deterministic fallback Markdown for a separate Half-Year (-06) or Year-End (-12) review."""
    year, month_num = _parse_month(target_month)
    heading = f'Half-Year Savings Goal Review ({year} H1)' if month_num == 6 else f'Year-End Savings Goal Review ({year})'
    lines: list[str] = [
        '> **Notice:** AI analysis temporarily unavailable — this report was generated from deterministic Python calculations.',
        '',
        f'# {heading}',
    ]
    _append_goal_section(lines, goal)
    return '\n'.join(lines) + '\n'


def _created_at_utc(exp: CadExpense) -> datetime:
    """Normalize an expense timestamp to timezone-aware UTC (treating naive as UTC)."""
    if exp.created_at.tzinfo is None:
        return exp.created_at.replace(tzinfo=timezone.utc)
    return exp.created_at.astimezone(timezone.utc)


def build_expenses_csv_attachment(
    expenses: list[CadExpense],
    filename: str,
    tz_name: str = 'America/Toronto',
) -> EmailAttachment:
    """Serialize sanitized CAD expenses into a chronologically sorted UTF-8 BOM CSV attachment."""
    tz = ZoneInfo(tz_name)
    buf = io.StringIO(newline='')
    writer = csv.writer(buf, lineterminator='\n')
    writer.writerow(['date_et', 'category', 'transaction_type', 'amount_cad', 'merchant', 'description', 'recurring_payment'])

    for exp in sorted(expenses, key=_created_at_utc):
        local_date_str = _created_at_utc(exp).astimezone(tz).strftime('%Y-%m-%d')
        writer.writerow(
            [
                local_date_str,
                _escape_csv_cell(exp.category),
                _escape_csv_cell(exp.transaction_type),
                f'{exp.amount:.2f}',
                _escape_csv_cell(exp.merchant),
                _escape_csv_cell(exp.description),
                exp.recurring_payment,
            ]
        )

    return EmailAttachment(
        filename=filename,
        content=buf.getvalue().encode('utf-8-sig'),
        mime_type='text/csv',
    )
