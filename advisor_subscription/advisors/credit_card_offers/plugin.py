"""CreditCardOffersAdvisor plugin orchestrating Tavily web tools, SkillRunner, and email rendering."""

import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from advisor_subscription.advisors.credit_card_offers.models import parse_credit_card_deals_report
from advisor_subscription.advisors.credit_card_offers.tavily import TavilyClient
from advisor_subscription.advisors.credit_card_offers.templates import render_monthly_deals_email
from advisor_subscription.advisors.credit_card_offers.tools import build_credit_card_offers_tools
from advisor_subscription.core.config import AdvisorSettings
from advisor_subscription.core.plugin import EmailPayload, RuntimeContext
from advisor_subscription.core.runner import SkillRunner, load_skill_markdown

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


def _build_user_prompt(target_month: str, tz_name: str) -> str:
    return (
        f'请调研并生成 {target_month}（时区: {tz_name}）的加拿大信用卡开卡奖励与返现月度排行榜 JSON。\n'
        '请按 SKILL.md 流程批量使用 web_search 和 extract_page 核验当月最新 offer 与第三方现金返现'
        '（Great Canadian Rebates、Frugal Flyer FlyerFunds、CreditCardGenius GeniusCash、Prince of Travel、Rewards Canada）。\n'
        f'最终严格只返回一个合法的 JSON 对象，其中 "month" 为 "{target_month}"，'
        'credit_card_deals 严格只含 6 张信用卡（Top 3 + 3 张次优，按 rank 1–6 排序，点评精炼扼要），'
        '另可最多用 1 次搜索补充加拿大零售/金融非信用卡神单（严禁包含需要 direct deposit 的优惠），最多 3 条放入 bonus_non_card_deals（没有则返回 []）。'
    )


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
        """Execute monthly_deals using Tavily tools + SkillRunner; re-raise on failure after redacted logging."""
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
            user_prompt = _build_user_prompt(target_month, ctx.settings.timezone)
            raw_response = SkillRunner(ctx.llm).run(skill_markdown, user_prompt, tools)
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
