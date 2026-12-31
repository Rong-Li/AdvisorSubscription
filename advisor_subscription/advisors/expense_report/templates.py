"""Email templates, Chinese subject builders, deterministic HTML renderer, and CSV export helpers."""

import csv
import html
import io
from datetime import date, datetime, timezone
from zoneinfo import ZoneInfo

from advisor_subscription.advisors.expense_report.dates import _parse_month
from advisor_subscription.advisors.expense_report.mongo_ro import CadExpense
from advisor_subscription.advisors.expense_report.narrative import MidYearNarrative, MonthlyNarrative, YearEndNarrative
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

    quarter_label = f'{year} Q{quarter_num}'
    q_end_str = quarter_end.isoformat()
    subject = f'提醒：请记录 {quarter_label} 期末 CAD 余额 ({q_end_str})'
    title = f'{quarter_label} 期末余额记录提醒'

    markdown_body = (
        f'Hello Janice,\n\n'
        f'**{quarter_label}** 将于 **{q_end_str}** (`America/Toronto`) 结束。\n\n'
        f'请在 **{q_end_str}** 当天（或次日上午 10:00 ET 前）在 **HomeApp** 中记录期末 **CAD 银行余额**。\n\n'
        f'### 接下来会自动发生什么\n'
        f'- 下月 1 日上午 10:00 ET，月度财务简报将自动执行 **{quarter_label} 季度余额对账**。\n'
        f'- 在 Q2 和 Q4，系统还会额外发送独立的半年/年度财务回顾邮件（含 **$50,000 CAD** 年度储蓄目标进度及 CSV 账单附件）。\n'
    )
    return render_markdown_email(subject=subject, title=title, markdown_body=markdown_body)


def build_report_subject(target_month: str, modes: list[str], degraded: bool = False) -> str:
    """Build Simplified Chinese email subject line, placing quarter-end wording first without bolding."""
    year, month_num = _parse_month(target_month)
    quarter_num = (month_num - 1) // 3 + 1

    if 'quarterly_reconciliation' in modes:
        base = f'Q{quarter_num} 季度对账 · HomeApp 财务简报 — {year}年{month_num}月'
    else:
        base = f'HomeApp 月度财务简报 — {year}年{month_num}月'

    degraded_tag = ' [基础汇总]' if degraded else ''
    return f'{base}{degraded_tag}'


def build_period_review_subject(target_month: str, degraded: bool = False) -> str:
    """Build Simplified Chinese email subject line for standalone Half-Year (-06) and Year-End (-12) reviews."""
    year, month_num = _parse_month(target_month)
    if month_num == 6:
        base = f'HomeApp 半年财务回顾 — {year} H1'
    elif month_num == 12:
        base = f'HomeApp 年度财务回顾 — {year}'
    else:
        raise ValueError(f'Period review is only supported for -06 or -12, got {target_month!r}')
    degraded_tag = ' [基础汇总]' if degraded else ''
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
    """Render deterministic Simplified Chinese fallback Markdown for a standalone Half-Year (-06) or Year-End (-12) review."""
    year, month_num = _parse_month(target_month)
    heading = f'半年储蓄目标回顾 ({year} H1)' if month_num == 6 else f'年度储蓄目标回顾 ({year})'
    lines: list[str] = [
        '> **提示：** AI 摘要暂不可用，以下为基于账单数据的自动汇总。',
        '',
        f'# {heading}',
        '',
        '## 年度储蓄目标进度',
        '',
    ]
    if goal.get('used_transaction_fallback'):
        lines.append('- **说明：** 缺少年初或期末 CAD 余额快照，以下显示基于流水估算的储蓄进度。')
    lines.extend(
        [
            '| 指标 | 金额 / 进度 |',
            '| --- | --- |',
            f'| 年度目标 | {_fmt_cad(goal.get("annual_goal_cad"))} |',
            f'| 年内累计储蓄 | {_fmt_cad(goal.get("ytd_total_saved_cad"))} |',
            f'| 核心储蓄（不含意外收入） | {_fmt_cad(goal.get("core_savings_cad"))} |',
            f'| 意外收入 | {_fmt_cad(goal.get("windfall_earnings_cad"))} |',
            f'| 年内净投资 | {_fmt_cad(goal.get("ytd_net_investment_cad"))} |',
            f'| 银行 CAD 余额变化 | {_fmt_cad(goal.get("cad_balance_delta"))} |',
            f'| 目标完成率 | {_fmt_pct(goal.get("goal_progress_pct"), already_percent=True)} |',
            f'| 距目标差额 | {_fmt_cad(goal.get("remaining_to_goal_cad"))} |',
            f'| 剩余月份需月均储蓄 | {_fmt_cad(goal.get("required_monthly_run_rate_cad"))} |',
        ]
    )
    return '\n'.join(lines) + '\n'


def _fmt_signed_delta(delta: float | None, pct: float | None) -> str:
    """Format a signed CAD delta with optional percentage."""
    if delta is None:
        return '—'
    sign = '+' if delta > 0 else ('-' if delta < 0 else '')
    val = f'{sign}${abs(delta):,.2f}'
    if pct is None:
        return val
    pct_sign = '+' if pct > 0 else ('-' if pct < 0 else '')
    return f'{val} ({pct_sign}{abs(pct):.1f}%)'


def _delta_color(delta: float | None) -> str:
    """Return subtle email-safe text color for spending delta."""
    if delta is None or abs(delta) < 0.01:
        return '#64748b'
    return '#b91c1c' if delta > 0 else '#15803d'


def _render_reconciliation_card(target_month: str, reconciliation: dict, note: str | None) -> str:
    """Render the visually emphasized Quarter-End Reconciliation card."""
    year, month_num = _parse_month(target_month)
    quarter_num = (month_num - 1) // 3 + 1
    header = html.escape(f'{year} Q{quarter_num} 季度余额对账')

    if not reconciliation.get('balance_found'):
        body_html = (
            '<p style="margin:6px 0 0;font-size:14px;color:#334155;">期末窗口内未找到 CAD 银行余额快照，请在 HomeApp 补录后再查看完整对账。</p>'
        )
    elif not reconciliation.get('baseline_found'):
        closing = html.escape(_fmt_cad(reconciliation.get('closing_cad_balance')))
        body_html = (
            f'<p style="margin:6px 0 0;font-size:14px;color:#334155;">'
            f'期末 CAD 余额：<strong>{closing}</strong>（近 2 个季度 / 210 天内未找到更早的基线快照）。'
            f'</p>'
        )
    else:
        within_tol = reconciliation.get('within_2pct_tolerance')
        badge_bg = '#dcfce7' if within_tol else '#fee2e2'
        badge_fg = '#166534' if within_tol else '#991b1b'
        badge_text = '2% 容差内 · 对账一致' if within_tol else '超出 2% 容差 · 建议核查'
        missed_html = ''
        if reconciliation.get('missed_prior_quarter'):
            span_days = html.escape(str(reconciliation.get('span_days')))
            missed_html = (
                f'<p style="margin:6px 0 0;font-size:12px;color:#92400e;">注：上季度末缺少余额快照，本次自动回溯最近快照（跨度 {span_days} 天）。</p>'
            )
        rows = [
            ('基线余额', _fmt_cad(reconciliation.get('prior_cad_balance'))),
            ('期末实际余额', _fmt_cad(reconciliation.get('closing_cad_balance'))),
            ('账面预期余额', _fmt_cad(reconciliation.get('expected_cad_balance'))),
            ('差额（实际 − 预期）', _fmt_cad(reconciliation.get('cad_difference'))),
        ]
        tr_html = ''.join(
            f'<tr>'
            f'<td style="padding:4px 0;font-size:13px;color:#475569;">{html.escape(label)}</td>'
            f'<td style="padding:4px 0;font-size:13px;font-weight:600;color:#0f172a;text-align:right;">{html.escape(val)}</td>'
            f'</tr>'
            for label, val in rows
        )
        body_html = (
            f'<span style="display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:600;'
            f'background:{badge_bg};color:{badge_fg};margin-top:6px;">{html.escape(badge_text)}</span>'
            f'{missed_html}'
            f'<table role="presentation" style="width:100%;border-collapse:collapse;margin-top:10px;">{tr_html}</table>'
        )

    note_html = (
        f'<p style="margin:10px 0 0;padding-top:8px;border-top:1px solid #bfdbfe;font-size:13px;color:#1e3a5f;line-height:1.5;">'
        f'{html.escape(note)}'
        f'</p>'
        if note
        else ''
    )
    return (
        '<div style="background:#eff6ff;border-left:4px solid #2563eb;border-radius:6px;padding:14px 16px;margin:20px 0;">'
        f'<div style="font-size:15px;font-weight:700;color:#1e3a8a;">{header}</div>'
        f'{body_html}{note_html}'
        '</div>'
    )


def _render_hygiene_section(hygiene: dict, extra_alerts: list[str]) -> str:
    """Render compact green all-clear row or severity-badged alert list."""
    issues: list[dict] = hygiene.get('issues') or []
    section_title = '<h2 style="font-size:15px;color:#0f172a;margin:22px 0 10px;">记账与异常检查</h2>'
    if not issues and not extra_alerts:
        return (
            f'{section_title}'
            '<div style="background:#f0fdf4;border:1px solid #bbf7d0;border-radius:6px;padding:10px 12px;font-size:13px;color:#166534;">'
            '全部正常：未发现漏记、收支方向错误或重复入账。'
            '</div>'
        )

    items_html: list[str] = []
    for issue in issues[:5]:
        sev = str(issue.get('severity', 'info')).upper()
        badge_bg = '#fee2e2' if sev == 'HIGH' else '#fef3c7'
        badge_fg = '#991b1b' if sev == 'HIGH' else '#92400e'
        msg = html.escape(str(issue.get('message') or issue.get('type') or '异常项'))
        items_html.append(
            f'<li style="margin:6px 0;font-size:13px;color:#1e293b;line-height:1.45;">'
            f'<span style="display:inline-block;padding:1px 6px;border-radius:4px;font-size:11px;font-weight:600;'
            f'background:{badge_bg};color:{badge_fg};margin-right:6px;">{html.escape(sev)}</span>{msg}</li>'
        )
    for alert in extra_alerts[:3]:
        items_html.append(
            f'<li style="margin:6px 0;font-size:13px;color:#1e293b;line-height:1.45;">'
            f'<span style="display:inline-block;padding:1px 6px;border-radius:4px;font-size:11px;font-weight:600;'
            f'background:#e0f2fe;color:#075985;margin-right:6px;">AI 提示</span>{html.escape(alert)}</li>'
        )
    return f'{section_title}<ul style="margin:0;padding-left:18px;">{"".join(items_html)}</ul>'


def _render_standout_table(highlights: dict, notes_by_cat: dict[str, str]) -> str:
    """Render standout living-category shifts table with inline CSS bars and auto-hidden YoY column."""
    rows: list[dict] = highlights.get('standout_categories') or []
    has_yoy = bool(highlights.get('has_yoy_data'))
    section_title = '<h2 style="font-size:15px;color:#0f172a;margin:22px 0 10px;">显著波动分类</h2>'
    if not rows:
        return f'{section_title}<p style="font-size:13px;color:#64748b;margin:0;">本月各消费分类均接近常态水平，无显著波动。</p>'

    max_abs_delta = max((abs(row.get('rolling_6m_delta_cad') or row.get('mom_delta_cad') or 0.0) for row in rows), default=1.0) or 1.0
    yoy_th = '<th style="padding:8px 6px;text-align:right;font-size:12px;color:#475569;border-bottom:1px solid #cbd5e1;">同比</th>' if has_yoy else ''

    tr_parts: list[str] = []
    for row in rows:
        cat = str(row.get('category', ''))
        cur = _fmt_cad(row.get('current_net_cad'))
        mom_str = _fmt_signed_delta(row.get('mom_delta_cad'), row.get('mom_delta_pct'))
        mom_color = _delta_color(row.get('mom_delta_cad'))
        avg_delta = row.get('rolling_6m_delta_cad')
        avg_str = _fmt_signed_delta(avg_delta, row.get('rolling_6m_delta_pct'))
        avg_color = _delta_color(avg_delta)
        bar_width = min(100, int(round((abs(avg_delta or 0.0) / max_abs_delta) * 100))) if avg_delta is not None else 0
        bar_color = '#ef4444' if (avg_delta or 0.0) > 0 else '#22c55e'

        yoy_td = ''
        if has_yoy:
            yoy_str = _fmt_signed_delta(row.get('yoy_delta_cad'), row.get('yoy_delta_pct'))
            yoy_color = _delta_color(row.get('yoy_delta_cad'))
            yoy_td = f'<td style="padding:8px 6px;text-align:right;font-size:12px;color:{yoy_color};border-bottom:1px solid #e2e8f0;">{html.escape(yoy_str)}</td>'

        tr_parts.append(
            f'<tr>'
            f'<td style="padding:8px 6px;font-size:13px;font-weight:600;color:#0f172a;border-bottom:1px solid #e2e8f0;">{html.escape(cat)}</td>'
            f'<td style="padding:8px 6px;text-align:right;font-size:13px;color:#0f172a;border-bottom:1px solid #e2e8f0;">{html.escape(cur)}</td>'
            f'<td style="padding:8px 6px;text-align:right;font-size:12px;color:{mom_color};border-bottom:1px solid #e2e8f0;">{html.escape(mom_str)}</td>'
            f'{yoy_td}'
            f'<td style="padding:8px 6px;text-align:right;font-size:12px;color:{avg_color};border-bottom:1px solid #e2e8f0;">'
            f'{html.escape(avg_str)}'
            f'<div style="background:#f1f5f9;height:4px;border-radius:2px;margin-top:3px;width:100%;">'
            f'<div style="background:{bar_color};height:4px;border-radius:2px;width:{bar_width}%;"></div>'
            f'</div></td></tr>'
        )

    notes_html = ''
    if notes_by_cat:
        note_items = ''.join(
            f'<li style="margin:4px 0;font-size:13px;color:#334155;"><strong>{html.escape(cat)}：</strong>{html.escape(note)}</li>'
            for cat, note in notes_by_cat.items()
        )
        notes_html = f'<ul style="margin:10px 0 0;padding-left:18px;">{note_items}</ul>'

    return (
        f'{section_title}'
        '<table role="presentation" style="width:100%;border-collapse:collapse;">'
        '<thead><tr>'
        '<th style="padding:8px 6px;text-align:left;font-size:12px;color:#475569;border-bottom:1px solid #cbd5e1;">分类</th>'
        '<th style="padding:8px 6px;text-align:right;font-size:12px;color:#475569;border-bottom:1px solid #cbd5e1;">本月</th>'
        '<th style="padding:8px 6px;text-align:right;font-size:12px;color:#475569;border-bottom:1px solid #cbd5e1;">环比</th>'
        f'{yoy_th}'
        '<th style="padding:8px 6px;text-align:right;font-size:12px;color:#475569;border-bottom:1px solid #cbd5e1;">vs 近6月均值</th>'
        '</tr></thead>'
        f'<tbody>{"".join(tr_parts)}</tbody></table>{notes_html}'
    )


def _render_trend_chart(trend: list[dict]) -> str:
    """Render email-safe inline HTML vertical bar chart for 6-month variable spending."""
    if not trend:
        return ''
    max_val = max((max(float(item.get('amount_cad', 0.0)), 0.0) for item in trend), default=0.0)
    cols: list[str] = []
    last_idx = len(trend) - 1
    for idx, item in enumerate(trend):
        amt = float(item.get('amount_cad', 0.0))
        bar_h = int(round((max(amt, 0.0) / max_val) * 64)) if max_val > 0 else 2
        bar_h = max(bar_h, 2)
        bar_color = '#0f172a' if idx == last_idx else '#94a3b8'
        label = html.escape(str(item.get('label', '')))
        amt_label = html.escape(f'${amt:,.0f}')
        cols.append(
            f'<td style="width:16.6%;text-align:center;vertical-align:bottom;padding:0 4px;">'
            f'<div style="font-size:11px;color:#475569;margin-bottom:4px;">{amt_label}</div>'
            f'<div style="background:{bar_color};height:{bar_h}px;border-radius:3px 3px 0 0;margin:0 auto;width:68%;"></div>'
            f'<div style="font-size:11px;color:#64748b;margin-top:4px;">{label}</div>'
            f'</td>'
        )
    return (
        '<table role="presentation" style="width:100%;border-collapse:collapse;background:#f8fafc;'
        'border:1px solid #e2e8f0;border-radius:6px;padding:10px 6px;margin-top:8px;">'
        f'<tr>{"".join(cols)}</tr></table>'
    )


def render_monthly_briefing_email(
    target_month: str,
    overview: dict,
    highlights: dict,
    hygiene: dict,
    reconciliation: dict | None,
    narrative: MonthlyNarrative | None,
    degraded: bool = False,
) -> EmailPayload:
    """Render the deterministic Simplified Chinese monthly executive HTML briefing (without Net Earnings)."""
    year, month_num = _parse_month(target_month)
    modes = ['monthly', 'quarterly_reconciliation'] if reconciliation is not None else ['monthly']
    subject = build_report_subject(target_month, modes, degraded=degraded)
    header_title = f'HomeApp 财务简报 — {year}年{month_num}月'
    if reconciliation is not None:
        quarter_num = (month_num - 1) // 3 + 1
        header_title = f'Q{quarter_num} 季度对账 · {header_title}'

    fallback_banner = (
        '<div style="background:#fef3c7;border:1px solid #fcd34d;border-radius:6px;padding:10px 12px;'
        'font-size:13px;color:#92400e;margin-bottom:16px;">'
        'AI 摘要暂不可用，以下为基于账单数据的自动汇总。'
        '</div>'
        if degraded or narrative is None
        else ''
    )

    variable_cad = _fmt_cad(highlights.get('variable_spending_cad'))
    ratio_val = highlights.get('expense_to_salary_ratio_pct')
    ratio_str = f'{ratio_val:.1f}%' if ratio_val is not None else '—'
    invest_cad = _fmt_cad(overview.get('net_investment_cad'))
    vs_6m_delta = highlights.get('variable_vs_6m_avg_delta_cad')
    vs_6m_pct = highlights.get('variable_vs_6m_avg_pct')
    if vs_6m_delta is None:
        vs_6m_main = '—'
        vs_6m_sub = ''
        vs_6m_color = '#64748b'
    else:
        sign = '+' if vs_6m_delta > 0 else ('-' if vs_6m_delta < 0 else '')
        vs_6m_main = f'{sign}${abs(vs_6m_delta):,.2f}'
        pct_sign = '+' if (vs_6m_pct or 0.0) > 0 else ('-' if (vs_6m_pct or 0.0) < 0 else '')
        vs_6m_sub = f'({pct_sign}{abs(vs_6m_pct):.1f}%)' if vs_6m_pct is not None else ''
        vs_6m_color = _delta_color(vs_6m_delta)

    vs_6m_sub_html = f'<div style="font-size:11px;color:{vs_6m_color};margin-top:2px;">{html.escape(vs_6m_sub)}</div>' if vs_6m_sub else ''
    kpi_html = (
        '<table role="presentation" style="width:100%;border-collapse:separate;border-spacing:8px 0;margin:0 -8px;">'
        '<tr>'
        '<td style="width:25%;background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:11px 10px;vertical-align:top;">'
        '<div style="font-size:11px;color:#64748b;">生活总支出</div>'
        f'<div style="font-size:16px;font-weight:700;color:#0f172a;margin-top:4px;">{html.escape(variable_cad)}</div></td>'
        '<td style="width:25%;background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:11px 10px;vertical-align:top;">'
        '<div style="font-size:11px;color:#64748b;">较近6月均值</div>'
        f'<div style="font-size:15px;font-weight:700;color:{vs_6m_color};margin-top:4px;">{html.escape(vs_6m_main)}</div>'
        f'{vs_6m_sub_html}</td>'
        '<td style="width:25%;background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:11px 10px;vertical-align:top;">'
        '<div style="font-size:11px;color:#64748b;">占工资比</div>'
        f'<div style="font-size:16px;font-weight:700;color:#0f172a;margin-top:4px;">{html.escape(ratio_str)}</div></td>'
        '<td style="width:25%;background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:11px 10px;vertical-align:top;">'
        '<div style="font-size:11px;color:#64748b;">净投资</div>'
        f'<div style="font-size:16px;font-weight:700;color:#0f172a;margin-top:4px;">{html.escape(invest_cad)}</div></td>'
        '</tr></table>'
    )

    headline_html = (
        f'<p style="font-size:14px;color:#1e293b;line-height:1.55;margin:14px 0 0;">{html.escape(narrative.headline)}</p>'
        if narrative and narrative.headline
        else ''
    )

    recon_html = (
        _render_reconciliation_card(target_month, reconciliation, narrative.reconciliation_note if narrative else None)
        if reconciliation is not None
        else ''
    )

    hygiene_html = _render_hygiene_section(hygiene, narrative.extra_hygiene_alerts if narrative else [])

    top_cat = highlights.get('top_non_fixed_category')
    if top_cat:
        share_text = f'占生活总支出 {top_cat["share_of_variable_pct"]:.1f}%' if top_cat.get('share_of_variable_pct') is not None else ''
        delta_text = f'vs 近6月均值 {_fmt_signed_delta(top_cat.get("vs_6m_avg_delta_cad"), top_cat.get("vs_6m_avg_pct"))}'
        meta = ' · '.join(part for part in (share_text, delta_text) if part)
        story_html = (
            f'<p style="margin:6px 0 0;font-size:13px;color:#334155;line-height:1.5;">{html.escape(narrative.top_expense_story)}</p>'
            if narrative and narrative.top_expense_story
            else ''
        )
        top_html = (
            '<h2 style="font-size:15px;color:#0f172a;margin:22px 0 10px;">本月最高非固定支出</h2>'
            '<div style="background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:12px 14px;">'
            f'<div style="font-size:15px;font-weight:700;color:#0f172a;">'
            f'{html.escape(str(top_cat["category"]))} — {html.escape(_fmt_cad(top_cat["net_cad"]))}</div>'
            f'<div style="font-size:12px;color:#64748b;margin-top:2px;">{html.escape(meta)}</div>'
            f'{story_html}</div>'
        )
    else:
        top_html = (
            '<h2 style="font-size:15px;color:#0f172a;margin:22px 0 10px;">本月最高非固定支出</h2>'
            '<p style="font-size:13px;color:#64748b;margin:0;">本月无正向非固定支出记录。</p>'
        )

    notes_by_cat = {item.category: item.note for item in narrative.standout_notes} if narrative else {}
    standout_html = _render_standout_table(highlights, notes_by_cat)

    trend_html = _render_trend_chart(highlights.get('six_month_variable_trend') or [])
    core_note_html = (
        f'<p style="margin:10px 0 0;font-size:13px;color:#334155;line-height:1.55;">{html.escape(narrative.core_vs_oneoffs)}</p>'
        if narrative and narrative.core_vs_oneoffs
        else ''
    )
    trend_section = f'<h2 style="font-size:15px;color:#0f172a;margin:22px 0 6px;">近6个月非固定支出趋势</h2>{trend_html}{core_note_html}'

    html_body = (
        '<!doctype html><html><body style="margin:0;padding:0;background:#f8fafc;'
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'PingFang SC','Microsoft YaHei',sans-serif;\">"
        '<div style="max-width:660px;margin:24px auto;background:#ffffff;border:1px solid #e2e8f0;'
        'border-radius:10px;overflow:hidden;">'
        f'<div style="background:#0f172a;color:#ffffff;padding:18px 24px;">'
        f'<h1 style="margin:0;font-size:19px;font-weight:600;">{html.escape(header_title)}</h1></div>'
        f'<div style="padding:20px 24px;">'
        f'{fallback_banner}{kpi_html}{headline_html}{recon_html}{hygiene_html}{top_html}{standout_html}{trend_section}'
        '</div>'
        '<div style="padding:12px 24px;border-top:1px solid #e2e8f0;background:#f8fafc;font-size:12px;color:#64748b;">'
        '由 AdvisorSubscription 自动生成（仅 CAD · America/Toronto）。</div>'
        '</div></body></html>'
    )

    text_lines = [
        header_title,
        f'生活总支出: {variable_cad} | 占工资比: {ratio_str} | 净投资: {invest_cad}',
    ]
    if degraded or narrative is None:
        text_lines.insert(1, 'AI 摘要暂不可用，以下为基于账单数据的自动汇总。')
    elif narrative.headline:
        text_lines.append(narrative.headline)
    if top_cat:
        text_lines.append(f'最高非固定支出: {top_cat["category"]} {_fmt_cad(top_cat["net_cad"])}')
    if narrative and narrative.core_vs_oneoffs:
        text_lines.append(narrative.core_vs_oneoffs)

    return EmailPayload(subject=subject, html_body=html_body, text_body='\n\n'.join(text_lines))


def _fmt_compact_cad(amount: float) -> str:
    """Format CAD compactly for narrow multi-month bar labels ($4.4k or $850)."""
    abs_val = abs(amount)
    sign = '-' if amount < 0 else ''
    if abs_val >= 1000.0:
        return f'{sign}${abs_val / 1000.0:.1f}k'
    return f'{sign}${abs_val:,.0f}'


def _render_goal_progress_bar(progress_pct: float | None, show_halfway_note: bool = False) -> str:
    """Render an email-safe table-based progress bar with optional 50% halfway pace indicator."""
    pct = max(0.0, float(progress_pct or 0.0))
    fill = min(100, int(round(pct)))
    bar_color = '#16a34a' if pct >= (50.0 if show_halfway_note else 100.0) else '#2563eb'
    pace_html = ''
    if show_halfway_note and progress_pct is not None:
        diff = round(progress_pct - 50.0, 1)
        pace_label = f'领先半年节奏线 (50%) +{diff:.1f}%' if diff >= 0 else f'落后半年节奏线 (50%) {diff:.1f}%'
        pace_color = '#166534' if diff >= 0 else '#92400e'
        pace_html = f'<div style="font-size:12px;color:{pace_color};margin-top:6px;">{html.escape(pace_label)}</div>'
    return (
        '<div style="background:#e2e8f0;height:10px;border-radius:999px;overflow:hidden;margin-top:10px;width:100%;">'
        f'<div style="background:{bar_color};height:10px;border-radius:999px;width:{fill}%;"></div>'
        f'</div>{pace_html}'
    )


def _render_period_bar_chart(monthly_breakdown: list[dict], compact_labels: bool = False) -> str:
    """Render 6-month or 12-month inline HTML bar chart highlighting lightest (green) and heaviest (red) months."""
    if not monthly_breakdown:
        return ''
    positive_vals = [float(item.get('variable_cad', 0.0)) for item in monthly_breakdown if float(item.get('variable_cad', 0.0)) > 0]
    max_val = max(positive_vals, default=0.0)
    min_pos = min(positive_vals, default=0.0) if len(positive_vals) > 1 else None
    col_w = f'{100.0 / len(monthly_breakdown):.2f}%'
    pad = '0 2px' if compact_labels else '0 4px'
    font_sz = '10px' if compact_labels else '11px'

    cols: list[str] = []
    for item in monthly_breakdown:
        amt = float(item.get('variable_cad', 0.0))
        bar_h = max(2, int(round((max(amt, 0.0) / max_val) * 64))) if max_val > 0 else 2
        if max_val > 0 and amt == max_val:
            bar_color = '#dc2626'
        elif min_pos is not None and amt == min_pos:
            bar_color = '#16a34a'
        else:
            bar_color = '#64748b'
        label = html.escape(str(item.get('label', '')))
        amt_str = html.escape(_fmt_compact_cad(amt) if compact_labels else f'${amt:,.0f}')
        cols.append(
            f'<td style="width:{col_w};text-align:center;vertical-align:bottom;padding:{pad};">'
            f'<div style="font-size:{font_sz};color:#475569;margin-bottom:3px;">{amt_str}</div>'
            f'<div style="background:{bar_color};height:{bar_h}px;border-radius:3px 3px 0 0;margin:0 auto;width:72%;"></div>'
            f'<div style="font-size:{font_sz};color:#64748b;margin-top:4px;">{label}</div>'
            f'</td>'
        )
    return (
        '<table role="presentation" style="width:100%;border-collapse:collapse;background:#f8fafc;'
        'border:1px solid #e2e8f0;border-radius:6px;padding:10px 4px;margin-top:8px;">'
        f'<tr>{"".join(cols)}</tr></table>'
    )


def _render_bullet_card(title: str, items: list[str], accent_bg: str = '#f8fafc', border_color: str = '#e2e8f0') -> str:
    """Render a clean, scannable bulleted callout card."""
    if not items:
        return ''
    li_html = ''.join(f'<li style="margin:6px 0;font-size:13px;color:#1e293b;line-height:1.55;">{html.escape(item)}</li>' for item in items)
    return (
        f'<h2 style="font-size:15px;color:#0f172a;margin:22px 0 8px;">{html.escape(title)}</h2>'
        f'<div style="background:{accent_bg};border:1px solid {border_color};border-radius:6px;padding:10px 14px;">'
        f'<ul style="margin:0;padding-left:18px;">{li_html}</ul></div>'
    )


def _wrap_period_email_shell(header_title: str, inner_html: str) -> str:
    """Wrap period review sections in the shared responsive email shell."""
    return (
        '<!doctype html><html><body style="margin:0;padding:0;background:#f8fafc;'
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,'PingFang SC','Microsoft YaHei',sans-serif;\">"
        '<div style="max-width:660px;margin:24px auto;background:#ffffff;border:1px solid #e2e8f0;'
        'border-radius:10px;overflow:hidden;">'
        f'<div style="background:#0f172a;color:#ffffff;padding:18px 24px;">'
        f'<h1 style="margin:0;font-size:19px;font-weight:600;">{html.escape(header_title)}</h1></div>'
        f'<div style="padding:20px 24px;">{inner_html}</div>'
        '<div style="padding:12px 24px;border-top:1px solid #e2e8f0;background:#f8fafc;font-size:12px;color:#64748b;">'
        '由 AdvisorSubscription 自动生成（仅 CAD · America/Toronto · 附完整 CSV 明细）。</div>'
        '</div></body></html>'
    )


def render_mid_year_review_email(
    target_month: str,
    goal: dict,
    summary: dict,
    narrative: MidYearNarrative | None,
    attachments: tuple[EmailAttachment, ...] = (),
    degraded: bool = False,
) -> EmailPayload:
    """Render the standalone Simplified Chinese Mid-Year (H1) checkpoint HTML email."""
    year, _ = _parse_month(target_month)
    subject = build_period_review_subject(target_month, degraded=degraded)
    header_title = f'HomeApp 半年财务回顾 — {year} H1'

    fallback_banner = (
        '<div style="background:#fef3c7;border:1px solid #fcd34d;border-radius:6px;padding:10px 12px;'
        'font-size:13px;color:#92400e;margin-bottom:16px;">AI 摘要暂不可用，以下为基于账单数据的自动汇总。</div>'
        if degraded or narrative is None
        else ''
    )

    progress_pct = goal.get('goal_progress_pct')
    pct_str = _fmt_pct(progress_pct, already_percent=True)
    saved_str = _fmt_cad(goal.get('ytd_total_saved_cad'))
    goal_str = _fmt_cad(goal.get('annual_goal_cad'))
    rem_str = _fmt_cad(goal.get('remaining_to_goal_cad'))
    run_rate_str = _fmt_cad(goal.get('required_monthly_run_rate_cad'))
    core_str = _fmt_cad(goal.get('core_savings_cad'))
    windfall_str = _fmt_cad(goal.get('windfall_earnings_cad'))
    fallback_note = (
        '<p style="margin:8px 0 0;font-size:12px;color:#92400e;">注：缺少年初或期中银行余额快照，当前进度基于交易流水估算。</p>'
        if goal.get('used_transaction_fallback')
        else ''
    )

    prepay_val = float(goal.get('ytd_mortgage_prepayment_cad') or 0.0)
    prepay_row_html = (
        f'<tr><td style="font-size:12px;color:#475569;padding:3px 0;">提前还贷（计入储蓄）</td>'
        f'<td style="font-size:12px;font-weight:600;color:#0f172a;text-align:right;padding:3px 0;">'
        f'{html.escape(_fmt_cad(prepay_val))}</td></tr>'
        if prepay_val > 0
        else ''
    )

    goal_card = (
        '<div style="background:#eff6ff;border-left:4px solid #2563eb;border-radius:6px;padding:14px 16px;">'
        f'<div style="font-size:12px;color:#1e40af;font-weight:600;">年度储蓄目标进度 ({html.escape(goal_str)})</div>'
        f'<div style="font-size:24px;font-weight:700;color:#0f172a;margin-top:4px;">{html.escape(pct_str)}'
        f' <span style="font-size:14px;font-weight:500;color:#475569;">({html.escape(saved_str)} / {html.escape(goal_str)})</span></div>'
        f'{_render_goal_progress_bar(progress_pct, show_halfway_note=True)}'
        '<table role="presentation" style="width:100%;border-collapse:collapse;margin-top:10px;">'
        f'<tr><td style="font-size:12px;color:#475569;padding:3px 0;">距目标差额 / 下半年月均需储蓄</td>'
        f'<td style="font-size:12px;font-weight:600;color:#0f172a;text-align:right;padding:3px 0;">'
        f'{html.escape(rem_str)} · {html.escape(run_rate_str)}/月</td></tr>'
        f'<tr><td style="font-size:12px;color:#475569;padding:3px 0;">核心储蓄 / 意外收入</td>'
        f'<td style="font-size:12px;font-weight:600;color:#0f172a;text-align:right;padding:3px 0;">'
        f'{html.escape(core_str)} · {html.escape(windfall_str)}</td></tr>'
        f'{prepay_row_html}'
        f'</table>{fallback_note}</div>'
    )

    headline_html = (
        f'<p style="font-size:14px;color:#1e293b;line-height:1.55;margin:14px 0 0;">{html.escape(narrative.headline)}</p>'
        if narrative and narrative.headline
        else ''
    )

    has_yoy = bool(summary.get('has_yoy_data'))
    h1_var = _fmt_cad(summary.get('variable_spending_cad'))
    h1_avg = _fmt_cad(summary.get('monthly_avg_variable_cad'))
    h1_inv = _fmt_cad(summary.get('net_investment_cad'))
    yoy_sub = (
        f'同比 {_fmt_signed_delta(summary.get("variable_yoy_delta_cad"), summary.get("variable_yoy_pct"))}'
        if has_yoy
        else '首个完整上半年（明年起开启同比）'
    )
    inv_yoy_sub = (
        f'同比 {_fmt_signed_delta(summary.get("investment_yoy_delta_cad"), summary.get("investment_yoy_pct"))}'
        if has_yoy
        else f'月均生活支出 {h1_avg}'
    )
    kpi_row = (
        '<table role="presentation" style="width:100%;border-collapse:separate;border-spacing:8px 0;margin:16px -8px 0;">'
        '<tr>'
        '<td style="width:50%;background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:12px;">'
        '<div style="font-size:11px;color:#64748b;">上半年生活总支出（不含房贷与投资）</div>'
        f'<div style="font-size:18px;font-weight:700;color:#0f172a;margin-top:4px;">{html.escape(h1_var)}</div>'
        f'<div style="font-size:11px;color:#64748b;margin-top:2px;">{html.escape(yoy_sub)}</div></td>'
        '<td style="width:50%;background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:12px;">'
        '<div style="font-size:11px;color:#64748b;">上半年净投资</div>'
        f'<div style="font-size:18px;font-weight:700;color:#0f172a;margin-top:4px;">{html.escape(h1_inv)}</div>'
        f'<div style="font-size:11px;color:#64748b;margin-top:2px;">{html.escape(inv_yoy_sub)}</div></td>'
        '</tr></table>'
    )

    chart_section = (
        '<h2 style="font-size:15px;color:#0f172a;margin:22px 0 6px;">1–6 月生活支出分布</h2>'
        f'{_render_period_bar_chart(summary.get("monthly_breakdown") or [], compact_labels=False)}'
    )

    top_cats = summary.get('top_categories') or []
    yoy_th = '<th style="padding:8px 6px;text-align:right;font-size:12px;color:#475569;border-bottom:1px solid #cbd5e1;">同比</th>' if has_yoy else ''
    cat_trs: list[str] = []
    for row in top_cats:
        share_str = f'{row["share_pct"]:.1f}%' if row.get('share_pct') is not None else '—'
        yoy_td = ''
        if has_yoy:
            y_str = _fmt_signed_delta(row.get('yoy_delta_cad'), row.get('yoy_pct'))
            y_col = _delta_color(row.get('yoy_delta_cad'))
            yoy_td = f'<td style="padding:8px 6px;text-align:right;font-size:12px;color:{y_col};border-bottom:1px solid #e2e8f0;">{html.escape(y_str)}</td>'
        cat_trs.append(
            '<tr>'
            f'<td style="padding:8px 6px;font-size:13px;font-weight:600;color:#0f172a;border-bottom:1px solid #e2e8f0;">{html.escape(str(row["category"]))}</td>'
            f'<td style="padding:8px 6px;text-align:right;font-size:13px;color:#0f172a;border-bottom:1px solid #e2e8f0;">{html.escape(_fmt_cad(row["net_cad"]))}</td>'
            f'<td style="padding:8px 6px;text-align:right;font-size:12px;color:#475569;border-bottom:1px solid #e2e8f0;">{html.escape(share_str)}</td>'
            f'{yoy_td}</tr>'
        )
    top_table = (
        '<h2 style="font-size:15px;color:#0f172a;margin:22px 0 8px;">上半年 Top 5 消费分类</h2>'
        '<table role="presentation" style="width:100%;border-collapse:collapse;">'
        '<thead><tr>'
        '<th style="padding:8px 6px;text-align:left;font-size:12px;color:#475569;border-bottom:1px solid #cbd5e1;">分类</th>'
        '<th style="padding:8px 6px;text-align:right;font-size:12px;color:#475569;border-bottom:1px solid #cbd5e1;">累计</th>'
        '<th style="padding:8px 6px;text-align:right;font-size:12px;color:#475569;border-bottom:1px solid #cbd5e1;">占比</th>'
        f'{yoy_th}</tr></thead><tbody>{"".join(cat_trs)}</tbody></table>'
        if cat_trs
        else ''
    )

    drivers_html = (
        '<h2 style="font-size:15px;color:#0f172a;margin:22px 0 8px;">支出与储蓄核心驱动</h2>'
        f'<p style="margin:0;font-size:13px;color:#334155;line-height:1.6;">{html.escape(narrative.expense_and_saving_drivers)}</p>'
        if narrative and narrative.expense_and_saving_drivers
        else ''
    )
    h2_card = _render_bullet_card('下半年冲刺建议', narrative.h2_suggestions if narrative else [], accent_bg='#f0fdf4', border_color='#bbf7d0')

    inner = f'{fallback_banner}{goal_card}{headline_html}{kpi_row}{chart_section}{top_table}{drivers_html}{h2_card}'
    html_body = _wrap_period_email_shell(header_title, inner)

    text_lines = [header_title, f'年度目标进度: {pct_str} ({saved_str} / {goal_str})', f'上半年生活总支出: {h1_var} | 净投资: {h1_inv}']
    if degraded or narrative is None:
        text_lines.insert(1, 'AI 摘要暂不可用，以下为基于账单数据的自动汇总。')
    elif narrative.headline:
        text_lines.append(narrative.headline)
    return EmailPayload(subject=subject, html_body=html_body, text_body='\n\n'.join(text_lines), attachments=attachments)


def render_year_end_review_email(
    target_month: str,
    goal: dict,
    summary: dict,
    annual_cpi_pct: float | None,
    narrative: YearEndNarrative | None,
    attachments: tuple[EmailAttachment, ...] = (),
    degraded: bool = False,
) -> EmailPayload:
    """Render the standalone Simplified Chinese Year-End annual wrap-up HTML email."""
    year, _ = _parse_month(target_month)
    subject = build_period_review_subject(target_month, degraded=degraded)
    header_title = f'HomeApp 年度财务回顾 — {year}'

    fallback_banner = (
        '<div style="background:#fef3c7;border:1px solid #fcd34d;border-radius:6px;padding:10px 12px;'
        'font-size:13px;color:#92400e;margin-bottom:16px;">AI 摘要暂不可用，以下为基于账单数据的自动汇总。</div>'
        if degraded or narrative is None
        else ''
    )

    goal_met = bool(goal.get('goal_met'))
    badge_bg = '#dcfce7' if goal_met else '#fef3c7'
    badge_fg = '#166534' if goal_met else '#92400e'
    badge_text = '年度储蓄目标已达成' if goal_met else f'距目标差额 {_fmt_cad(goal.get("remaining_to_goal_cad"))}'
    saved_str = _fmt_cad(goal.get('ytd_total_saved_cad'))
    goal_str = _fmt_cad(goal.get('annual_goal_cad'))
    pct_str = _fmt_pct(goal.get('goal_progress_pct'), already_percent=True)
    inv_str = _fmt_cad(goal.get('ytd_net_investment_cad'))
    bank_delta_str = _fmt_cad(goal.get('cad_balance_delta'))
    core_str = _fmt_cad(goal.get('core_savings_cad'))
    windfall_str = _fmt_cad(goal.get('windfall_earnings_cad'))
    prepay_val = float(goal.get('ytd_mortgage_prepayment_cad') or 0.0)
    prepay_part = f' + 提前还贷 {_fmt_cad(prepay_val)}' if prepay_val > 0 else ''
    formula_note = (
        f'注：缺少年初或年末银行余额快照，以下总储蓄基于全年流水估算{f"（含提前还贷 {_fmt_cad(prepay_val)}）" if prepay_val > 0 else ""}。'
        if goal.get('used_transaction_fallback')
        else f'构成：银行余额变化 {bank_delta_str} + 全年净投资 {inv_str}{prepay_part}（核心储蓄 {core_str} · 意外收入 {windfall_str}）'
    )

    hero_card = (
        '<div style="background:#eff6ff;border-left:4px solid #2563eb;border-radius:6px;padding:16px;">'
        f'<span style="display:inline-block;padding:2px 9px;border-radius:999px;font-size:12px;font-weight:600;'
        f'background:{badge_bg};color:{badge_fg};">{html.escape(badge_text)}</span>'
        f'<div style="font-size:24px;font-weight:700;color:#0f172a;margin-top:8px;">{html.escape(saved_str)}'
        f' <span style="font-size:14px;font-weight:500;color:#475569;">({html.escape(pct_str)} · 目标 {html.escape(goal_str)})</span></div>'
        f'{_render_goal_progress_bar(goal.get("goal_progress_pct"), show_halfway_note=False)}'
        f'<p style="margin:8px 0 0;font-size:12px;color:#334155;">{html.escape(formula_note)}</p>'
        '</div>'
    )

    headline_html = (
        f'<p style="font-size:14px;color:#1e293b;line-height:1.55;margin:14px 0 0;">{html.escape(narrative.headline)}</p>'
        if narrative and narrative.headline
        else ''
    )

    sup = summary.get('superlatives') or {}
    tiles = [
        ('月均生活支出（不含房贷与投资）', _fmt_cad(summary.get('monthly_avg_variable_cad'))),
        ('月度中位数（不含房贷与投资）', _fmt_cad(summary.get('monthly_median_variable_cad'))),
        ('全年记账笔数', f'{sup.get("total_transactions", 0)} 笔'),
    ]
    sup_tds = ''.join(
        '<td style="width:33.3%;background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:10px 10px;vertical-align:top;">'
        f'<div style="font-size:11px;color:#64748b;">{html.escape(k)}</div>'
        f'<div style="font-size:15px;font-weight:700;color:#0f172a;margin-top:4px;">{html.escape(v)}</div></td>'
        for k, v in tiles
    )
    superlatives_section = (
        '<h2 style="font-size:15px;color:#0f172a;margin:22px 0 8px;">年度核心统计</h2>'
        '<table role="presentation" style="width:100%;border-collapse:separate;border-spacing:8px 0;margin:0 -8px;">'
        f'<tr>{sup_tds}</tr></table>'
    )

    chart_section = (
        '<h2 style="font-size:15px;color:#0f172a;margin:22px 0 6px;">全年 12 个月生活支出节奏</h2>'
        f'{_render_period_bar_chart(summary.get("monthly_breakdown") or [], compact_labels=True)}'
    )

    h12 = summary.get('h1_vs_h2')
    h12_html = ''
    if h12:
        h12_html = (
            '<table role="presentation" style="width:100%;border-collapse:separate;border-spacing:8px 0;margin:12px -8px 0;">'
            '<tr>'
            '<td style="width:50%;background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:10px 12px;">'
            '<div style="font-size:11px;color:#64748b;">上半年 (H1) 生活支出 / 净投资</div>'
            f'<div style="font-size:14px;font-weight:700;color:#0f172a;margin-top:3px;">'
            f'{html.escape(_fmt_cad(h12["h1_variable_cad"]))} · {html.escape(_fmt_cad(h12["h1_investment_cad"]))}</div></td>'
            '<td style="width:50%;background:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;padding:10px 12px;">'
            '<div style="font-size:11px;color:#64748b;">下半年 (H2) 生活支出 / 净投资</div>'
            f'<div style="font-size:14px;font-weight:700;color:#0f172a;margin-top:3px;">'
            f'{html.escape(_fmt_cad(h12["h2_variable_cad"]))} · {html.escape(_fmt_cad(h12["h2_investment_cad"]))}</div></td>'
            '</tr></table>'
        )

    has_yoy = bool(summary.get('has_yoy_data'))
    show_cpi = has_yoy and annual_cpi_pct is not None
    if not has_yoy:
        yoy_banner = (
            '<p style="margin:0 0 8px;font-size:12px;color:#64748b;">今年为首个完整记账年度，明年起将自动开启年度同比及加拿大 CPI 通胀对比。</p>'
        )
    elif show_cpi:
        yoy_banner = (
            f'<div style="display:inline-block;background:#f1f5f9;border-radius:4px;padding:4px 8px;margin-bottom:8px;'
            f'font-size:12px;color:#334155;">参考基准：{year} 加拿大年度平均 CPI 通胀约 <strong>{annual_cpi_pct:.2f}%</strong>'
            '（来源：Bank of Canada）</div>'
        )
    else:
        yoy_banner = ''

    top_cats = summary.get('top_categories') or []
    yoy_th = '<th style="padding:8px 6px;text-align:right;font-size:12px;color:#475569;border-bottom:1px solid #cbd5e1;">同比</th>' if has_yoy else ''
    cpi_th = (
        '<th style="padding:8px 6px;text-align:right;font-size:12px;color:#475569;border-bottom:1px solid #cbd5e1;">扣通胀变化</th>'
        if show_cpi
        else ''
    )
    share_th = (
        '<th style="padding:8px 6px;text-align:right;font-size:12px;color:#475569;border-bottom:1px solid #cbd5e1;">占比</th>' if not has_yoy else ''
    )

    cat_trs: list[str] = []
    for row in top_cats:
        yoy_td = ''
        cpi_td = ''
        share_td = ''
        if not has_yoy:
            share_val = row.get('share_pct')
            share_str = f'{share_val:.1f}%' if share_val is not None else '—'
            share_td = f'<td style="padding:8px 6px;text-align:right;font-size:12px;color:#475569;border-bottom:1px solid #e2e8f0;">{html.escape(share_str)}</td>'
        else:
            y_str = _fmt_signed_delta(row.get('yoy_delta_cad'), row.get('yoy_pct'))
            y_col = _delta_color(row.get('yoy_delta_cad'))
            yoy_td = f'<td style="padding:8px 6px;text-align:right;font-size:12px;color:{y_col};border-bottom:1px solid #e2e8f0;">{html.escape(y_str)}</td>'
            if show_cpi:
                yoy_pct = row.get('yoy_pct')
                if yoy_pct is not None and annual_cpi_pct is not None:
                    real_pct = round(yoy_pct - annual_cpi_pct, 1)
                    r_sign = '+' if real_pct > 0 else ('-' if real_pct < 0 else '')
                    r_str = f'{r_sign}{abs(real_pct):.1f}%'
                    r_col = '#b91c1c' if real_pct > 0 else '#15803d'
                else:
                    r_str = '—'
                    r_col = '#64748b'
                cpi_td = f'<td style="padding:8px 6px;text-align:right;font-size:12px;color:{r_col};border-bottom:1px solid #e2e8f0;">{html.escape(r_str)}</td>'

        cat_trs.append(
            '<tr>'
            f'<td style="padding:8px 6px;font-size:13px;font-weight:600;color:#0f172a;border-bottom:1px solid #e2e8f0;">{html.escape(str(row["category"]))}</td>'
            f'<td style="padding:8px 6px;text-align:right;font-size:13px;color:#0f172a;border-bottom:1px solid #e2e8f0;">{html.escape(_fmt_cad(row["net_cad"]))}</td>'
            f'{share_td}{yoy_td}{cpi_td}</tr>'
        )

    top_table = (
        '<h2 style="font-size:15px;color:#0f172a;margin:22px 0 8px;">年度 Top 消费分类</h2>'
        f'{yoy_banner}'
        '<table role="presentation" style="width:100%;border-collapse:collapse;">'
        '<thead><tr>'
        '<th style="padding:8px 6px;text-align:left;font-size:12px;color:#475569;border-bottom:1px solid #cbd5e1;">分类</th>'
        '<th style="padding:8px 6px;text-align:right;font-size:12px;color:#475569;border-bottom:1px solid #cbd5e1;">全年</th>'
        f'{share_th}{yoy_th}{cpi_th}</tr></thead><tbody>{"".join(cat_trs)}</tbody></table>'
        if cat_trs
        else ''
    )

    attribution_html = (
        '<h2 style="font-size:15px;color:#0f172a;margin:22px 0 8px;">支出与储蓄归因</h2>'
        f'<p style="margin:0;font-size:13px;color:#334155;line-height:1.6;">{html.escape(narrative.yoy_attribution)}</p>'
        if narrative and narrative.yoy_attribution
        else ''
    )
    surprises_card = _render_bullet_card('年度意外发现', narrative.surprises if narrative else [], accent_bg='#fefce8', border_color='#fde68a')
    next_year_card = _render_bullet_card(
        '明年储蓄建议', narrative.next_year_suggestions if narrative else [], accent_bg='#f0fdf4', border_color='#bbf7d0'
    )

    inner = (
        f'{fallback_banner}{hero_card}{headline_html}{superlatives_section}{chart_section}{h12_html}'
        f'{top_table}{attribution_html}{surprises_card}{next_year_card}'
    )
    html_body = _wrap_period_email_shell(header_title, inner)

    text_lines = [header_title, f'年度总储蓄: {saved_str} ({pct_str} · 目标 {goal_str})', formula_note]
    if degraded or narrative is None:
        text_lines.insert(1, 'AI 摘要暂不可用，以下为基于账单数据的自动汇总。')
    elif narrative.headline:
        text_lines.append(narrative.headline)
    return EmailPayload(subject=subject, html_body=html_body, text_body='\n\n'.join(text_lines), attachments=attachments)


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
    """Serialize CAD expenses into a chronologically sorted UTF-8 BOM CSV with postal_code and explicit timezone."""
    tz = ZoneInfo(tz_name)
    buf = io.StringIO(newline='')
    writer = csv.writer(buf, lineterminator='\n')
    writer.writerow(
        ['date_local', 'timezone', 'category', 'transaction_type', 'amount_cad', 'merchant', 'description', 'postal_code', 'recurring_payment']
    )

    for exp in sorted(expenses, key=_created_at_utc):
        local_date_str = _created_at_utc(exp).astimezone(tz).strftime('%Y-%m-%d')
        writer.writerow(
            [
                local_date_str,
                tz_name,
                _escape_csv_cell(exp.category),
                _escape_csv_cell(exp.transaction_type),
                f'{exp.amount:.2f}',
                _escape_csv_cell(exp.merchant),
                _escape_csv_cell(exp.description),
                _escape_csv_cell(exp.postal_code),
                exp.recurring_payment,
            ]
        )

    return EmailAttachment(
        filename=filename,
        content=buf.getvalue().encode('utf-8-sig'),
        mime_type='text/csv',
    )
