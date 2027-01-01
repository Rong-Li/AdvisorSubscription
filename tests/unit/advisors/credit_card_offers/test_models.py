import json

import pytest

from advisor_subscription.advisors.credit_card_offers.models import parse_credit_card_deals_report


def _make_card(rank: int) -> dict:
    return {
        'rank': rank,
        'card_name': f'Sample Card {rank}',
        'issuer': 'Sample Bank',
        'welcome_bonus': f'{rank * 10000} points',
        'historical_status': 'all_time_high' if rank == 1 else 'elevated',
        'historical_context': '高于过去一年常规 offer',
        'rebate_summary': f'${rank * 20} (Great Canadian Rebates)',
        'annual_fee': '$120 (FYF)',
        'minimum_spend': '$3,000 / 3 个月',
        'reward_focus': '航班里程',
        'why_ranked': f'排名第 {rank} 的理由',
        'caveats': '需满足新户条件',
        'source_urls': [f'  https://example.com/card-{rank}  ', ''],
    }


def _make_non_card(idx: int) -> dict:
    return {
        'title': f'Chequing Promo {idx}',
        'provider': 'Example Bank',
        'offer_summary': f'${idx * 300} 现金奖励',
        'why_notable': '历史少见高额开户奖励',
        'source_url': f'  https://example.com/promo-{idx}  ',
    }


def test_parse_report_strips_code_fences_and_validates_fields():
    payload = {
        'month': '2026-05',
        'executive_summary': '本月加拿大信用卡开卡奖励整体走强。',
        'credit_card_deals': [_make_card(i) for i in range(1, 7)],
        'bonus_non_card_deals': [_make_non_card(1), _make_non_card(2)],
    }
    raw = f'以下是报告：\n```json\n{json.dumps(payload, ensure_ascii=False)}\n```\n'

    report = parse_credit_card_deals_report(raw)
    assert report.month == '2026-05'
    assert report.executive_summary == '本月加拿大信用卡开卡奖励整体走强。'
    assert len(report.credit_card_deals) == 6
    assert report.credit_card_deals[0].source_urls == ['https://example.com/card-1']
    assert len(report.bonus_non_card_deals) == 2
    assert report.bonus_non_card_deals[0].source_url == 'https://example.com/promo-1'


def test_parse_report_enforces_max_6_credit_cards_and_max_3_non_card_deals():
    cards = [_make_card(r) for r in [5, 2, 11, 1, 9, 3, 7, 4, 8, 6, 10]]
    payload = {
        'month': '2026-05',
        'executive_summary': '测试上限截断',
        'credit_card_deals': cards,
        'bonus_non_card_deals': [_make_non_card(i) for i in range(1, 6)],
    }

    report = parse_credit_card_deals_report(json.dumps(payload, ensure_ascii=False))
    assert len(report.credit_card_deals) == 6
    assert [c.rank for c in report.credit_card_deals] == [1, 2, 3, 4, 5, 6]
    assert [c.card_name for c in report.credit_card_deals[:3]] == ['Sample Card 1', 'Sample Card 2', 'Sample Card 3']
    assert len(report.bonus_non_card_deals) == 3


def test_parse_report_raises_on_empty_credit_cards_or_invalid_json():
    empty_payload = {
        'month': '2026-05',
        'executive_summary': '无结果',
        'credit_card_deals': [],
        'bonus_non_card_deals': [],
    }
    with pytest.raises(ValueError, match='credit_card_deals'):
        parse_credit_card_deals_report(json.dumps(empty_payload))

    with pytest.raises(ValueError, match='JSON object'):
        parse_credit_card_deals_report('not json at all')


def test_parse_report_filters_blank_cards_and_non_card_entries_before_slicing():
    blank_card = _make_card(1)
    blank_card['card_name'] = '   '
    valid_cards = [_make_card(i) for i in range(2, 10)]

    blank_non_card = _make_non_card(1)
    blank_non_card['title'] = '   '
    valid_non_cards = [_make_non_card(i) for i in range(2, 6)]

    payload = {
        'month': '2026-05',
        'executive_summary': '过滤空白项测试',
        'credit_card_deals': [blank_card, *valid_cards],
        'bonus_non_card_deals': [blank_non_card, *valid_non_cards],
    }
    report = parse_credit_card_deals_report(json.dumps(payload, ensure_ascii=False))
    assert len(report.credit_card_deals) == 6
    assert report.credit_card_deals[0].card_name == 'Sample Card 2'
    assert report.credit_card_deals[0].rank == 1
    assert len(report.bonus_non_card_deals) == 3
    assert [d.title for d in report.bonus_non_card_deals] == ['Chequing Promo 2', 'Chequing Promo 3', 'Chequing Promo 4']

    only_blank_cards = {
        'month': '2026-05',
        'executive_summary': '全空卡片测试',
        'credit_card_deals': [blank_card],
        'bonus_non_card_deals': [],
    }
    with pytest.raises(ValueError, match='credit_card_deals'):
        parse_credit_card_deals_report(json.dumps(only_blank_cards, ensure_ascii=False))


def test_parse_report_excludes_scotiabank_and_tangerine_and_normalizes_watchlist():
    scotia_card = {
        **_make_card(1),
        'card_name': 'Scotiabank Passport Visa Infinite',
        'issuer': 'Scotiabank',
    }
    tangerine_card = {
        **_make_card(2),
        'card_name': 'Tangerine World Mastercard',
        'issuer': 'Tangerine',
    }
    kept_card = _make_card(3)
    payload = {
        'month': '2027-01',
        'executive_summary': '排除 Scotiabank 测试',
        'watchlist_alerts': [
            {
                'card_name': '  CIBC Aventura Visa Infinite  ',
                'is_elevated': True,
                'current_offer': '  60,000 Aventura points + FYF  ',
                'historical_context': '  高于 45k 常规水平  ',
                'verdict': '  值得入手  ',
            },
            {
                'card_name': '   ',
                'is_elevated': True,
                'current_offer': 'blank',
            },
        ],
        'credit_card_deals': [scotia_card, tangerine_card, kept_card],
        'bonus_non_card_deals': [],
    }
    report = parse_credit_card_deals_report(json.dumps(payload, ensure_ascii=False))
    assert len(report.credit_card_deals) == 1
    assert report.credit_card_deals[0].rank == 1
    assert report.credit_card_deals[0].card_name == 'Sample Card 3'
    assert len(report.watchlist_alerts) == 1
    assert report.watchlist_alerts[0].card_name == 'CIBC Aventura Visa Infinite'
    assert report.watchlist_alerts[0].is_elevated is True
    assert report.watchlist_alerts[0].current_offer == '60,000 Aventura points + FYF'
