"""Structured JSON schemas and parser for monthly Canadian credit card deals reports."""

import re
from typing import Literal

from pydantic import BaseModel, Field

HistoricalStatus = Literal['all_time_high', 'elevated', 'standard', 'unknown']

_CODE_FENCE_RE = re.compile(r'```(?:json)?\s*(.*?)\s*```', re.DOTALL | re.IGNORECASE)
_MAX_CREDIT_CARD_DEALS = 6
_MAX_BONUS_NON_CARD_DEALS = 3


class CreditCardDeal(BaseModel):
    """Single ranked Canadian credit card welcome bonus / rebate deal."""

    rank: int
    card_name: str
    issuer: str
    welcome_bonus: str
    historical_status: HistoricalStatus
    historical_context: str
    rebate_summary: str
    annual_fee: str
    minimum_spend: str
    reward_focus: str
    redemption_uses: str = ''
    why_ranked: str
    caveats: str = ''
    source_urls: list[str] = Field(default_factory=list)


class BonusNonCardDeal(BaseModel):
    """Standout non-credit-card deal discovered incidentally during research."""

    title: str
    provider: str
    offer_summary: str
    why_notable: str
    source_url: str = ''


class CreditCardDealsReport(BaseModel):
    """Validated monthly credit card deals report payload produced by the LLM."""

    month: str
    executive_summary: str
    credit_card_deals: list[CreditCardDeal]
    bonus_non_card_deals: list[BonusNonCardDeal] = Field(default_factory=list)


def _extract_json_object(raw_text: str) -> str:
    """Strip optional markdown code fences and return the outermost JSON object substring."""
    text = raw_text.strip()
    fence_match = _CODE_FENCE_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()
    start = text.find('{')
    end = text.rfind('}')
    if start == -1 or end == -1 or end < start:
        raise ValueError('LLM response did not contain a JSON object')
    return text[start : end + 1]


def parse_credit_card_deals_report(raw_text: str) -> CreditCardDealsReport:
    """Extract, validate, normalize, and bound a CreditCardDealsReport JSON object."""
    report = CreditCardDealsReport.model_validate_json(_extract_json_object(raw_text))
    valid_cards = [card for card in report.credit_card_deals if card.card_name.strip()]
    if not valid_cards:
        raise ValueError('credit_card_deals must contain at least one deal')

    ordered_cards = sorted(valid_cards, key=lambda card: card.rank)[:_MAX_CREDIT_CARD_DEALS]
    normalized_cards = [
        card.model_copy(
            update={
                'rank': idx,
                'card_name': card.card_name.strip(),
                'source_urls': [url.strip() for url in card.source_urls if url and url.strip()],
            }
        )
        for idx, card in enumerate(ordered_cards, start=1)
    ]

    valid_non_cards = [item for item in report.bonus_non_card_deals if item.title.strip()]
    normalized_non_cards = [
        item.model_copy(update={'title': item.title.strip(), 'source_url': item.source_url.strip()})
        for item in valid_non_cards[:_MAX_BONUS_NON_CARD_DEALS]
    ]

    return report.model_copy(
        update={
            'month': report.month.strip(),
            'executive_summary': report.executive_summary.strip(),
            'credit_card_deals': normalized_cards,
            'bonus_non_card_deals': normalized_non_cards,
        }
    )
