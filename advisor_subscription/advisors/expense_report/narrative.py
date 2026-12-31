"""Structured JSON narrative schemas and parsers for monthly, mid-year, and year-end briefings."""

import re

from pydantic import BaseModel, Field

_CODE_FENCE_RE = re.compile(r'```(?:json)?\s*(.*?)\s*```', re.DOTALL | re.IGNORECASE)
_MAX_STANDOUT_NOTES = 3
_MAX_EXTRA_ALERTS = 3
_MAX_LIST_ITEMS = 3


class StandoutNote(BaseModel):
    """Short Simplified Chinese explanation anchored to a standout category."""

    category: str
    note: str


class MonthlyNarrative(BaseModel):
    """Bounded Simplified Chinese narrative slots for monthly briefings."""

    headline: str
    top_expense_story: str | None = None
    core_vs_oneoffs: str
    standout_notes: list[StandoutNote] = Field(default_factory=list)
    extra_hygiene_alerts: list[str] = Field(default_factory=list)
    reconciliation_note: str | None = None


class MidYearNarrative(BaseModel):
    """Bounded Simplified Chinese narrative slots for Mid-Year (H1) checkpoint reviews."""

    headline: str
    expense_and_saving_drivers: str
    h2_suggestions: list[str] = Field(default_factory=list)


class YearEndNarrative(BaseModel):
    """Bounded Simplified Chinese narrative slots for Year-End annual reviews."""

    headline: str
    yoy_attribution: str
    surprises: list[str] = Field(default_factory=list)
    next_year_suggestions: list[str] = Field(default_factory=list)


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


def _clean_bullets(items: list[str], limit: int = _MAX_LIST_ITEMS) -> list[str]:
    return [item.strip() for item in items if item.strip()][:limit]


def parse_monthly_narrative(raw_text: str) -> MonthlyNarrative:
    """Extract and validate a MonthlyNarrative JSON object from an LLM response."""
    narrative = MonthlyNarrative.model_validate_json(_extract_json_object(raw_text))
    return narrative.model_copy(
        update={
            'standout_notes': narrative.standout_notes[:_MAX_STANDOUT_NOTES],
            'extra_hygiene_alerts': _clean_bullets(narrative.extra_hygiene_alerts, _MAX_EXTRA_ALERTS),
        }
    )


def parse_mid_year_narrative(raw_text: str) -> MidYearNarrative:
    """Extract and validate a MidYearNarrative JSON object from an LLM response."""
    narrative = MidYearNarrative.model_validate_json(_extract_json_object(raw_text))
    return narrative.model_copy(update={'h2_suggestions': _clean_bullets(narrative.h2_suggestions)})


def parse_year_end_narrative(raw_text: str) -> YearEndNarrative:
    """Extract and validate a YearEndNarrative JSON object from an LLM response."""
    narrative = YearEndNarrative.model_validate_json(_extract_json_object(raw_text))
    return narrative.model_copy(
        update={
            'surprises': _clean_bullets(narrative.surprises),
            'next_year_suggestions': _clean_bullets(narrative.next_year_suggestions),
        }
    )
