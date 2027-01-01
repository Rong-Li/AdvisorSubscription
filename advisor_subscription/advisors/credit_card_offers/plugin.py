"""CreditCardOffersAdvisor plugin orchestrating Tavily web tools, 2-agent debate, and email rendering."""

import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from advisor_subscription.advisors.credit_card_offers.debate import run_two_agent_debate
from advisor_subscription.advisors.credit_card_offers.models import parse_credit_card_deals_report
from advisor_subscription.advisors.credit_card_offers.tavily import TavilyClient
from advisor_subscription.advisors.credit_card_offers.templates import render_monthly_deals_email
from advisor_subscription.advisors.credit_card_offers.tools import build_credit_card_offers_tools
from advisor_subscription.core.config import AdvisorSettings
from advisor_subscription.core.plugin import EmailPayload, RuntimeContext
from advisor_subscription.core.runner import load_skill_markdown

logger = logging.getLogger(__name__)

_DEFAULT_SKILL_PATH = Path(__file__).with_name('SKILL.md')
_MONTH_KEY_RE = re.compile(r'^\d{4}-(0[1-9]|1[0-2])$')


def _default_tavily_client_factory(settings: AdvisorSettings) -> TavilyClient:
    api_key = settings.tavily_api_key.get_secret_value().strip()
    if not api_key:
        raise ValueError('tavily_api_key is required for credit_card_offers')
    return TavilyClient(api_key=api_key, timeout=settings.tavily_http_timeout_seconds)


def _resolve_target_month(payload: dict[str, Any], ctx: RuntimeContext) -> str:
    override = payload.get('target_month')
    if override is not None:
        cleaned = str(override).strip()
        if not _MONTH_KEY_RE.match(cleaned):
            raise ValueError(f'Invalid target_month format: {cleaned!r} (expected YYYY-MM)')
        return cleaned
    return ctx.now_utc.astimezone(ZoneInfo(ctx.settings.timezone)).strftime('%Y-%m')


class CreditCardOffersAdvisor:
    """AdvisorPlugin generating monthly ranked Canadian credit card welcome bonus & rebate reports."""

    name = 'credit_card_offers'
    jobs = {'monthly_deals'}

    def __init__(
        self,
        client_factory: Callable[[AdvisorSettings], TavilyClient] | None = None,
        skill_path: Path | None = None,
    ) -> None:
        self._client_factory = client_factory or _default_tavily_client_factory
        self._skill_path = skill_path or _DEFAULT_SKILL_PATH

    def execute(self, job: str, payload: dict[str, Any], ctx: RuntimeContext) -> EmailPayload:
        """Execute monthly_deals via 2-agent research + cross-critique + synthesis; re-raise on failure."""
        if job != 'monthly_deals':
            raise ValueError(f'Unsupported job {job!r} for advisor {self.name!r}')

        target_month = _resolve_target_month(payload, ctx)
        client: TavilyClient | None = None
        try:
            if ctx.llm is None:
                raise RuntimeError('LLM provider is not configured')
            client = self._client_factory(ctx.settings)
            skill_markdown = load_skill_markdown(self._skill_path)
            tools = build_credit_card_offers_tools(client)
            raw_response = run_two_agent_debate(
                llm=ctx.llm,
                skill_markdown=skill_markdown,
                tools=tools,
                target_month=target_month,
                tz_name=ctx.settings.timezone,
            )
            report = parse_credit_card_deals_report(raw_response)
            return render_monthly_deals_email(report)
        except Exception as exc:
            status_code = getattr(getattr(exc, 'response', None), 'status_code', None)
            logger.error(
                'Advisor run failed advisor=%s job=%s target_month=%s error_type=%s status_code=%s',
                self.name,
                job,
                target_month,
                type(exc).__name__,
                status_code,
            )
            raise
        finally:
            if client is not None:
                client.close()
