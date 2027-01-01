"""Responsive inline-CSS HTML and plain-text email renderer for credit card deals reports."""

import html
from urllib.parse import urlparse

from advisor_subscription.advisors.credit_card_offers.models import (
    BonusNonCardDeal,
    CreditCardDeal,
    CreditCardDealsReport,
    HistoricalStatus,
    WatchlistAlert,
)
from advisor_subscription.core.plugin import EmailPayload

_STATUS_BADGES: dict[HistoricalStatus, tuple[str, str, str]] = {
    'all_time_high': ('历史新高', '#d1fae5', '#065f46'),
    'elevated': ('高于常规', '#fef3c7', '#92400e'),
    'standard': ('常规', '#f5f5f4', '#57534e'),
    'unknown': ('待确认', '#f5f5f4', '#78716c'),
}


def format_month_zh(month_key: str) -> str:
    """Format YYYY-MM into 'YYYY年M月', falling back to raw text if malformed."""
    parts = month_key.strip().split('-')
    if len(parts) == 2 and parts[0].isascii() and parts[0].isdigit() and parts[1].isascii() and parts[1].isdigit():
        month_num = int(parts[1])
        if 1 <= month_num <= 12:
            return f'{int(parts[0])}年{month_num}月'
    return month_key


def _safe_url(url: str) -> str | None:
    cleaned = url.strip()
    if not cleaned:
        return None
    parsed = urlparse(cleaned)
    if parsed.scheme in {'http', 'https'} and parsed.netloc:
        return cleaned
    return None


def _status_badge_html(status: HistoricalStatus, *, muted: bool = False) -> str:
    label, bg, fg = _STATUS_BADGES.get(status, _STATUS_BADGES['unknown'])
    if muted:
        bg, fg = '#f5f5f4', '#78716c'
    return (
        f'<span style="display:inline-block;padding:2px 8px;border-radius:999px;'
        f'background-color:{bg};color:{fg};font-size:11px;font-weight:600;white-space:nowrap;">'
        f'{html.escape(label)}</span>'
    )


def _render_top_pick_card(card: CreditCardDeal) -> str:
    is_first = card.rank == 1
    accent_color = '#d97706' if is_first else '#059669'
    rank_bg = '#fef3c7' if is_first else '#d1fae5'
    rank_fg = '#92400e' if is_first else '#065f46'
    card_bg = '#fffdf7' if is_first else '#ffffff'

    badge = _status_badge_html(card.historical_status)
    rebate_chip = (
        f'<td style="padding:4px 10px 4px 0;font-size:13px;color:#047857;font-weight:700;">返现：{html.escape(card.rebate_summary)}</td>'
        if card.rebate_summary.strip()
        else ''
    )
    uses_html = (
        f'<div style="font-size:12px;color:#065f46;background-color:#ecfdf5;border-radius:4px;'
        f'padding:5px 8px;margin-bottom:6px;line-height:1.45;">'
        f'<strong>积分用途：</strong>{html.escape(card.redemption_uses)}</div>'
        if card.redemption_uses.strip()
        else ''
    )
    caveat_inline = f' <span style="color:#b45309;">（注意：{html.escape(card.caveats)}）</span>' if card.caveats.strip() else ''

    return (
        f'<div style="border:1px solid #e7e5e4;border-left:4px solid {accent_color};border-radius:8px;'
        f'padding:13px 15px;margin:0 0 11px 0;background-color:{card_bg};">'
        f'<div style="font-size:15px;font-weight:700;color:#1c1917;margin-bottom:6px;">'
        f'<span style="display:inline-block;padding:1px 7px;border-radius:999px;'
        f'background-color:{rank_bg};color:{rank_fg};font-size:12px;margin-right:4px;">#{card.rank}</span>'
        f'{html.escape(card.card_name)} {badge} '
        f'<span style="font-size:12px;font-weight:400;color:#78716c;">{html.escape(card.reward_focus)}</span></div>'
        '<table role="presentation" cellpadding="0" cellspacing="0" style="border-collapse:collapse;margin-bottom:5px;"><tr>'
        f'<td style="padding:4px 12px 4px 0;font-size:14px;color:#1c1917;font-weight:700;">{html.escape(card.welcome_bonus)}</td>'
        f'{rebate_chip}'
        '</tr></table>'
        f'<div style="font-size:12px;color:#57534e;margin-bottom:6px;">'
        f'年费：<strong>{html.escape(card.annual_fee)}</strong> &nbsp;&middot;&nbsp; '
        f'消费：<strong>{html.escape(card.minimum_spend)}</strong></div>'
        f'{uses_html}'
        f'<div style="font-size:13px;color:#44403c;line-height:1.5;">'
        f'{html.escape(card.why_ranked)}{caveat_inline}</div>'
        '</div>'
    )


def _render_continuation_card(card: CreditCardDeal) -> str:
    badge = _status_badge_html(card.historical_status, muted=True)
    rebate_part = f' &nbsp;&middot;&nbsp; 返现 {html.escape(card.rebate_summary)}' if card.rebate_summary.strip() else ''
    uses_html = (
        f'<div style="font-size:12px;color:#78716c;margin-top:2px;">用途：{html.escape(card.redemption_uses)}</div>'
        if card.redemption_uses.strip()
        else ''
    )

    return (
        '<div style="padding:8px 13px;border-bottom:1px solid #e7e5e4;background-color:#fafaf9;">'
        f'<div style="font-size:13px;font-weight:600;color:#44403c;">'
        f'<span style="color:#78716c;">#{card.rank}</span> {html.escape(card.card_name)} {badge}</div>'
        f'<div style="font-size:12px;color:#57534e;margin-top:2px;">'
        f'<strong>{html.escape(card.welcome_bonus)}</strong>{rebate_part} &nbsp;&middot;&nbsp; '
        f'年费 {html.escape(card.annual_fee)} &nbsp;&middot;&nbsp; 消费 {html.escape(card.minimum_spend)}</div>'
        f'{uses_html}'
        '</div>'
    )


def _render_continuation_block(cards: list[CreditCardDeal]) -> str:
    if not cards:
        return ''
    rows = ''.join(_render_continuation_card(card) for card in cards)
    return (
        '<div style="margin-top:14px;border:1px solid #e7e5e4;border-radius:8px;overflow:hidden;">'
        '<div style="background-color:#f5f5f4;padding:6px 13px;border-bottom:1px solid #e7e5e4;'
        'font-size:12px;font-weight:600;color:#78716c;">更多备选（#4–#6）</div>'
        f'{rows}'
        '</div>'
    )


def _render_watchlist_banner_html(alerts: list[WatchlistAlert]) -> str:
    elevated = [alert for alert in alerts if alert.is_elevated and alert.card_name.strip()]
    if not elevated:
        return ''
    items_html: list[str] = []
    for alert in elevated:
        context_part = f'（{html.escape(alert.historical_context)}）' if alert.historical_context.strip() else ''
        verdict_part = f' — {html.escape(alert.verdict)}' if alert.verdict.strip() else ''
        items_html.append(
            '<li style="margin:0 0 6px 0;line-height:1.5;">'
            f'<strong>{html.escape(alert.card_name)}</strong>：{html.escape(alert.current_offer)}'
            f'{context_part}{verdict_part}</li>'
        )
    return (
        '<div style="background-color:#fffbeb;border:1px solid #fcd34d;border-left:4px solid #d97706;'
        'border-radius:8px;padding:12px 14px;margin:0 0 16px 0;font-size:13px;color:#78350f;">'
        '<div style="font-size:13px;font-weight:700;color:#92400e;margin-bottom:6px;">'
        '长期关注卡片提醒（高于历史常规）</div>'
        f'<ul style="margin:0;padding-left:18px;font-size:13px;color:#78350f;">{"".join(items_html)}</ul>'
        '</div>'
    )


def _render_non_card_footer_html(items: list[BonusNonCardDeal]) -> str:
    if not items:
        return ''
    rows: list[str] = []
    for item in items:
        safe = _safe_url(item.source_url)
        link_html = (
            f' &middot; <a href="{html.escape(safe, quote=True)}" style="color:#64748b;text-decoration:underline;">查看详情</a>' if safe else ''
        )
        rows.append(
            '<li style="margin:0 0 6px 0;line-height:1.5;">'
            f'<strong style="color:#475569;">{html.escape(item.title)}</strong>'
            f' ({html.escape(item.provider)}) &mdash; {html.escape(item.offer_summary)}。'
            f'{html.escape(item.why_notable)}{link_html}</li>'
        )
    return (
        '<hr style="border:none;border-top:1px dashed #d6d3d1;margin:24px 0 14px 0;">'
        '<div style="background-color:#f8fafc;border:1px solid #e2e8f0;border-radius:6px;'
        'padding:10px 14px;font-size:12px;color:#64748b;">'
        '<div style="font-size:12px;font-weight:600;color:#64748b;margin-bottom:6px;">'
        '附：本月偶遇的站外非信用卡神单（仅供参考）</div>'
        f'<ul style="margin:0;padding-left:18px;font-size:12px;color:#64748b;">{"".join(rows)}</ul>'
        '</div>'
    )


def _format_plain_card(card: CreditCardDeal, *, compact: bool = False) -> list[str]:
    label = _STATUS_BADGES.get(card.historical_status, _STATUS_BADGES['unknown'])[0]
    rebate_part = f' | 返现: {card.rebate_summary}' if card.rebate_summary.strip() else ''
    lines = [
        f'#{card.rank} {card.card_name} [{label}] — {card.welcome_bonus}{rebate_part}',
        f'   年费: {card.annual_fee} | 消费: {card.minimum_spend}',
    ]
    if card.redemption_uses.strip():
        lines.append(f'   积分用途：{card.redemption_uses}')
    if not compact:
        lines.append(f'   {card.why_ranked}' + (f'（注意：{card.caveats}）' if card.caveats.strip() else ''))
    return lines


def _render_plain_text(report: CreditCardDealsReport, month_label: str) -> str:
    lines = [
        f'加拿大信用卡开卡奖励月报 ({month_label})',
        '=' * 40,
        report.executive_summary,
    ]
    elevated_watchlist = [alert for alert in report.watchlist_alerts if alert.is_elevated and alert.card_name.strip()]
    if elevated_watchlist:
        lines.extend(['', '【长期关注卡片提醒（高于历史常规）】'])
        for alert in elevated_watchlist:
            context_part = f'（{alert.historical_context}）' if alert.historical_context.strip() else ''
            verdict_part = f' — {alert.verdict}' if alert.verdict.strip() else ''
            lines.append(f'- {alert.card_name}: {alert.current_offer}{context_part}{verdict_part}')
    lines.extend(['', '【本月 Top 3 必看推荐】'])
    for card in report.credit_card_deals[:3]:
        lines.extend(_format_plain_card(card))

    rest = report.credit_card_deals[3:]
    if rest:
        lines.extend(['', '【更多备选（#4–#6）】'])
        for card in rest:
            lines.extend(_format_plain_card(card, compact=True))

    if report.bonus_non_card_deals:
        lines.extend(['', '---', '附：本月偶遇的站外非信用卡神单（仅供参考）'])
        for item in report.bonus_non_card_deals:
            safe = _safe_url(item.source_url)
            suffix = f' ({safe})' if safe else ''
            lines.append(f'- {item.title} ({item.provider}): {item.offer_summary} — {item.why_notable}{suffix}')

    return '\n'.join(lines)


def render_monthly_deals_email(report: CreditCardDealsReport) -> EmailPayload:
    """Render a CreditCardDealsReport into an email-safe HTML and plain-text EmailPayload."""
    month_label = format_month_zh(report.month)
    subject = f'加拿大信用卡开卡奖励月报 ({month_label})'
    title = f'加拿大信用卡开卡奖励月报 · {month_label}'

    watchlist_html = _render_watchlist_banner_html(report.watchlist_alerts)
    top_picks_html = ''.join(_render_top_pick_card(card) for card in report.credit_card_deals[:3])
    continuation_html = _render_continuation_block(report.credit_card_deals[3:])
    non_card_footer_html = _render_non_card_footer_html(report.bonus_non_card_deals)

    html_doc = (
        '<!DOCTYPE html>\n'
        '<html lang="zh-CN">\n'
        '<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">\n'
        f'<title>{html.escape(subject)}</title>\n'
        '</head>\n'
        '<body style="margin:0;padding:0;background-color:#f5f3ef;'
        "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif;\">\n"
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="background-color:#f5f3ef;padding:20px 12px;">\n'
        '<tr><td align="center">\n'
        '<table role="presentation" width="100%" cellpadding="0" cellspacing="0" '
        'style="max-width:680px;width:100%;background-color:#ffffff;border:1px solid #e7e5e4;'
        'border-radius:10px;overflow:hidden;">\n'
        '<tr><td style="background-color:#064e3b;color:#ffffff;padding:22px 24px;'
        'border-bottom:3px solid #d97706;">\n'
        '<div style="font-size:11px;letter-spacing:1.2px;text-transform:uppercase;color:#a7f3d0;'
        'font-weight:600;margin-bottom:4px;">MONTHLY CARD DEALS &bull; CANADA</div>\n'
        f'<h1 style="margin:0;font-size:20px;line-height:1.3;font-weight:700;color:#ffffff;">{html.escape(title)}</h1>\n'
        '</td></tr>\n'
        '<tr><td style="padding:20px 24px;">\n'
        f'<p style="color:#44403c;font-size:14px;line-height:1.6;margin:0 0 16px 0;">{html.escape(report.executive_summary)}</p>\n'
        f'{watchlist_html}\n'
        '<h2 style="color:#064e3b;font-size:15px;margin:14px 0 10px 0;padding-bottom:5px;'
        'border-bottom:1px solid #d1fae5;font-weight:700;">本月 Top 3 必看推荐</h2>\n'
        f'{top_picks_html}\n'
        f'{continuation_html}\n'
        f'{non_card_footer_html}\n'
        '</td></tr>\n'
        '<tr><td style="background-color:#fafaf9;border-top:1px solid #e7e5e4;padding:12px 24px;'
        'color:#78716c;font-size:12px;line-height:1.5;">'
        'AdvisorSubscription &bull; Canadian Credit Card Deals &bull; America/Toronto.'
        '</td></tr>\n'
        '</table>\n'
        '</td></tr>\n'
        '</table>\n'
        '</body>\n'
        '</html>'
    )

    return EmailPayload(
        subject=subject,
        html_body=html_doc,
        text_body=_render_plain_text(report, month_label),
    )
