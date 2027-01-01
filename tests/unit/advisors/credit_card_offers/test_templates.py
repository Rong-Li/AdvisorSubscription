from pathlib import Path

from advisor_subscription.advisors.credit_card_offers.models import (
    BonusNonCardDeal,
    CreditCardDeal,
    CreditCardDealsReport,
    WatchlistAlert,
)
from advisor_subscription.advisors.credit_card_offers.templates import render_monthly_deals_email
from advisor_subscription.core.runner import load_skill_markdown


def _sample_report(non_card_deals: list[BonusNonCardDeal] | None = None) -> CreditCardDealsReport:
    cards = [
        CreditCardDeal(
            rank=i,
            card_name=f'Test Card {i}',
            issuer='Test Bank',
            welcome_bonus=f'{i * 10000} Aeroplan points',
            historical_status='all_time_high' if i == 1 else ('elevated' if i <= 3 else 'standard'),
            historical_context='高于常规 offer',
            rebate_summary=f'${i * 15} (Great Canadian Rebates)',
            annual_fee='$139 (FYF)',
            minimum_spend='$3,000 / 3 个月',
            reward_focus='航班里程',
            redemption_uses='可转 Cathay Pacific (Asia Miles) / BA Avios，适合兑换回国机票' if i == 1 else '可转 Aeroplan / Star Alliance 航司',
            why_ranked=f'推荐原因 {i}',
            caveats='注意首年免年费条件',
            source_urls=[f'https://example.com/card-{i}'],
        )
        for i in range(1, 7)
    ]
    return CreditCardDealsReport(
        month='2026-05',
        executive_summary='本月重点关注历史新高与可叠加返现的旅行卡。',
        credit_card_deals=cards,
        bonus_non_card_deals=(
            non_card_deals
            if non_card_deals is not None
            else [
                BonusNonCardDeal(
                    title='Example Brokerage Bonus',
                    provider='Example Broker',
                    offer_summary='转户 2% 返现',
                    why_notable='限期活动且无需 direct deposit',
                    source_url='https://example.com/broker',
                ),
            ]
        ),
    )


def test_render_email_has_top_3_plus_3_continuation_no_duplication_and_inline_sources():
    payload = render_monthly_deals_email(_sample_report())

    assert '2026年5月' in payload.subject
    assert '本月 Top 3 必看推荐' in payload.html_body
    # No duplicate full table or separate detail section
    assert '完整排行榜' not in payload.html_body
    assert '详细点评与来源' not in payload.html_body
    assert '完整排行榜' not in payload.text_body
    assert '详细点评与来源' not in payload.text_body

    # Each card 1..6 appears exactly once in HTML (no repetition between Top 3 and #4-#6)
    # and credit card source links are not rendered
    for i in range(1, 7):
        assert payload.html_body.count(f'Test Card {i}') == 1
        assert f'href="https://example.com/card-{i}"' not in payload.html_body

    # Distinct visual theme (emerald header, not expense_report's #0f172a)
    assert '#064e3b' in payload.html_body

    # Inline redemption_uses shown in both Top 3 and #4-#6
    assert '可转 Cathay Pacific (Asia Miles) / BA Avios，适合兑换回国机票' in payload.html_body
    assert '可转 Aeroplan / Star Alliance 航司' in payload.html_body
    assert '积分用途：可转 Cathay Pacific (Asia Miles) / BA Avios' in payload.text_body

    # #4-#6 stays compact: no verbose why_ranked / caveats lines duplicated below Top 3
    assert '推荐原因 1' in payload.html_body
    assert '推荐原因 4' not in payload.html_body
    assert '推荐原因 4' not in payload.text_body

    # #4 appears after #3 and before non-card footer
    assert payload.html_body.index('Test Card 3') < payload.html_body.index('Test Card 4')
    non_card_heading = '附：本月偶遇的站外非信用卡神单'
    assert non_card_heading in payload.html_body
    assert non_card_heading in payload.text_body
    assert payload.html_body.index('Test Card 6') < payload.html_body.index(non_card_heading)
    footer_chunk = payload.html_body[payload.html_body.index(non_card_heading) - 200 :]
    assert 'font-size:12px' in footer_chunk
    assert '#64748b' in footer_chunk


def test_render_email_omits_non_card_section_when_empty():
    payload = render_monthly_deals_email(_sample_report(non_card_deals=[]))

    assert '附：本月偶遇的站外非信用卡神单' not in payload.html_body
    assert '附：本月偶遇的站外非信用卡神单' not in payload.text_body


def test_render_email_escapes_html_and_drops_unsafe_urls():
    report = _sample_report(
        non_card_deals=[
            BonusNonCardDeal(
                title='<img src=x onerror=alert(1)>',
                provider='Bank',
                offer_summary='Deal',
                why_notable='Note',
                source_url='javascript:alert(1)',
            )
        ]
    )
    report.credit_card_deals[0] = report.credit_card_deals[0].model_copy(
        update={
            'card_name': '<script>alert(1)</script>',
            'source_urls': ['javascript:alert(1)', 'https://safe.example.com/offer'],
        }
    )

    payload = render_monthly_deals_email(report)
    assert '<script>alert(1)</script>' not in payload.html_body
    assert '&lt;script&gt;alert(1)&lt;/script&gt;' in payload.html_body
    assert 'href="javascript:' not in payload.html_body
    assert '<img src=x onerror=alert(1)>' not in payload.html_body


def test_render_email_shows_watchlist_banner_only_when_elevated():
    elevated_report = _sample_report(non_card_deals=[]).model_copy(
        update={
            'watchlist_alerts': [
                WatchlistAlert(
                    card_name='CIBC Aventura Visa Infinite',
                    is_elevated=True,
                    current_offer='60,000 Aventura points + FYF',
                    historical_context='高于常规 45,000 分',
                    verdict='历史高点，建议关注',
                )
            ]
        }
    )
    elevated_payload = render_monthly_deals_email(elevated_report)
    assert '长期关注卡片提醒（高于历史常规）' in elevated_payload.html_body
    assert 'CIBC Aventura Visa Infinite' in elevated_payload.html_body
    assert '60,000 Aventura points + FYF' in elevated_payload.html_body
    assert '【长期关注卡片提醒（高于历史常规）】' in elevated_payload.text_body
    assert 'CIBC Aventura Visa Infinite' in elevated_payload.text_body

    normal_report = _sample_report(non_card_deals=[]).model_copy(
        update={
            'watchlist_alerts': [
                WatchlistAlert(
                    card_name='CIBC Aventura Visa Infinite',
                    is_elevated=False,
                    current_offer='45,000 Aventura points + FYF',
                    historical_context='常规水平',
                    verdict='继续观望',
                )
            ]
        }
    )
    normal_payload = render_monthly_deals_email(normal_report)
    assert '长期关注卡片提醒' not in normal_payload.html_body
    assert '长期关注卡片提醒' not in normal_payload.text_body


def test_skill_markdown_loads_cleanly_and_contains_required_rules():
    skill_path = Path('advisor_subscription/advisors/credit_card_offers/SKILL.md')
    content = load_skill_markdown(skill_path)

    for required in (
        'princeoftravel.com',
        'frugalflyer.ca',
        'greatcanadianrebates.ca',
        'creditcardgenius.ca',
        'rewardscanada.ca',
        'forums.redflagdeals.com',
        'Scotiabank',
        'CIBC Aventura Visa Infinite',
        'watchlist_alerts',
        'Top 3',
        '3–6 张',
        'direct deposit',
        'bonus_non_card_deals',
        'credit_card_deals',
        'redemption_uses',
        'Cathay Pacific',
        'Avion points',
    ):
        assert required in content
