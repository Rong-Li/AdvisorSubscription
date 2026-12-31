import json
import logging
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from advisor_subscription import cli
from advisor_subscription.advisors import build_default_registry
from advisor_subscription.advisors.credit_card_offers.plugin import CreditCardOffersAdvisor
from advisor_subscription.advisors.credit_card_offers.tavily import TavilyClient
from advisor_subscription.core.config import AdvisorSettings
from advisor_subscription.core.llm.base import LLMResponse, ToolCall, ToolResult, ToolSpec
from advisor_subscription.core.plugin import RuntimeContext


class _FakeLLM:
    def __init__(self, responses: list[LLMResponse | Exception]) -> None:
        self._responses = list(responses)
        self.user_prompts: list[str] = []

    def start_conversation(self, system_prompt: str, user_prompt: str) -> list[dict[str, Any]]:
        self.user_prompts.append(user_prompt)
        return [{'role': 'system', 'content': system_prompt}, {'role': 'user', 'content': user_prompt}]

    def generate(self, messages: list[dict[str, Any]], tools: list[ToolSpec], temperature: float = 0.2) -> LLMResponse:
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def append_tool_results(self, messages: list[dict[str, Any]], response: LLMResponse, results: list[ToolResult]) -> list[dict[str, Any]]:
        return [*messages, {'role': 'assistant', 'raw': response.raw_assistant_turn}, {'role': 'tool', 'results': [r.output for r in results]}]


def _valid_report_json(month: str = '2026-05') -> str:
    return json.dumps(
        {
            'month': month,
            'executive_summary': '本月精选加拿大信用卡开卡奖励。',
            'credit_card_deals': [
                {
                    'rank': i,
                    'card_name': f'Fake Flight Card {i}',
                    'issuer': 'Fake Bank',
                    'welcome_bonus': f'{i * 10000} Avion points',
                    'historical_status': 'all_time_high' if i == 1 else 'elevated',
                    'historical_context': '高于常规',
                    'rebate_summary': '$100 (Great Canadian Rebates)',
                    'annual_fee': '$120 (FYF)',
                    'minimum_spend': '$3,000 / 3 个月',
                    'reward_focus': '航班里程',
                    'why_ranked': '综合性价比最高',
                    'caveats': '',
                    'source_urls': ['https://princeoftravel.com/fake'],
                }
                for i in range(1, 7)
            ],
            'bonus_non_card_deals': [],
        },
        ensure_ascii=False,
    )


def _mock_tavily_client() -> TavilyClient:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                'query': 'canada credit cards',
                'results': [
                    {
                        'title': 'Top Offers',
                        'url': 'https://princeoftravel.com/fake',
                        'content': 'Sample offer details',
                        'score': 0.9,
                    }
                ],
            },
        )

    return TavilyClient(api_key='tvly-mock-key', http_client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_registry_registers_credit_card_offers_and_dispatches_monthly_deals():
    registry = build_default_registry()
    assert 'credit_card_offers' in registry._plugins

    llm = _FakeLLM(
        [
            LLMResponse(
                text=None,
                tool_calls=[ToolCall(call_id='c1', name='web_search', arguments={'query': 'best Canadian credit card offers May 2026'})],
                raw_assistant_turn={'tool_call': 'web_search'},
            ),
            LLMResponse(text=_valid_report_json('2026-05'), tool_calls=[], raw_assistant_turn={}),
        ]
    )
    settings = AdvisorSettings(_env_file=None, tavily_api_key=SecretStr('tvly-mock-key'), timezone='America/Toronto')
    ctx = RuntimeContext(settings=settings, llm=llm, now_utc=datetime(2026, 5, 2, 13, 0, tzinfo=UTC))

    advisor = CreditCardOffersAdvisor(client_factory=lambda _s: _mock_tavily_client())
    email_payload = advisor.execute('monthly_deals', {}, ctx)

    assert '2026年5月' in email_payload.subject
    assert 'Fake Flight Card 1' in email_payload.html_body
    assert 'Fake Flight Card 6' in email_payload.html_body
    assert '2026-05' in llm.user_prompts[0]


def test_plugin_honors_explicit_target_month_override():
    llm = _FakeLLM([LLMResponse(text=_valid_report_json('2026-06'), tool_calls=[], raw_assistant_turn={})])
    settings = AdvisorSettings(_env_file=None, tavily_api_key=SecretStr('tvly-mock-key'), timezone='America/Toronto')
    ctx = RuntimeContext(settings=settings, llm=llm, now_utc=datetime(2026, 5, 2, 13, 0, tzinfo=UTC))

    advisor = CreditCardOffersAdvisor(client_factory=lambda _s: _mock_tavily_client())
    email_payload = advisor.execute('monthly_deals', {'target_month': '2026-06'}, ctx)

    assert '2026-06' in llm.user_prompts[0]
    assert '2026年6月' in email_payload.subject


def test_plugin_raises_and_logs_redacted_error_when_tavily_key_missing(caplog):
    settings = AdvisorSettings(_env_file=None, tavily_api_key=SecretStr(''), timezone='America/Toronto')
    llm = _FakeLLM([LLMResponse(text=_valid_report_json('2026-05'), tool_calls=[], raw_assistant_turn={})])
    ctx = RuntimeContext(settings=settings, llm=llm, now_utc=datetime(2026, 5, 2, 13, 0, tzinfo=UTC))

    advisor = CreditCardOffersAdvisor()
    with caplog.at_level(logging.ERROR), pytest.raises(ValueError, match='tavily_api_key'):
        advisor.execute('monthly_deals', {}, ctx)

    assert 'credit_card_offers' in caplog.text
    assert 'monthly_deals' in caplog.text
    assert '2026-05' in caplog.text


def test_plugin_raises_and_logs_redacted_error_on_llm_or_parse_failure(caplog):
    secret_key = 'tvly-never-log-this'
    raw_bad_body = 'RAW_SECRET_LLM_BODY_SHOULD_NOT_BE_LOGGED'
    settings = AdvisorSettings(_env_file=None, tavily_api_key=SecretStr(secret_key), timezone='America/Toronto')
    ctx_parse = RuntimeContext(
        settings=settings,
        llm=_FakeLLM([LLMResponse(text=raw_bad_body, tool_calls=[], raw_assistant_turn={})]),
        now_utc=datetime(2026, 5, 2, 13, 0, tzinfo=UTC),
    )

    advisor = CreditCardOffersAdvisor(client_factory=lambda _s: _mock_tavily_client())
    with caplog.at_level(logging.ERROR), pytest.raises(ValueError):
        advisor.execute('monthly_deals', {}, ctx_parse)

    assert 'credit_card_offers' in caplog.text
    assert 'monthly_deals' in caplog.text
    assert 'ValueError' in caplog.text
    assert secret_key not in caplog.text
    assert raw_bad_body not in caplog.text


def test_cli_preview_supports_credit_card_offers_without_sending_email(tmp_path, monkeypatch):
    out_file = tmp_path / 'deals.html'
    settings = AdvisorSettings(_env_file=None, tavily_api_key=SecretStr('tvly-mock-key'), timezone='America/Toronto')
    fake_llm = _FakeLLM([LLMResponse(text=_valid_report_json('2026-05'), tool_calls=[], raw_assistant_turn={})])

    monkeypatch.setattr(cli, 'get_settings', lambda: settings)
    monkeypatch.setattr(cli, 'create_llm_provider', lambda _s: fake_llm)
    monkeypatch.setattr(
        cli,
        'build_default_registry',
        lambda: _registry_with_mocked_tavily(),
    )

    exit_code = cli.main(
        ['preview', '--advisor', 'credit_card_offers', '--job', 'monthly_deals', '--target-month', '2026-05', '--output', str(out_file)]
    )
    assert exit_code == 0
    assert out_file.exists()
    html_text = out_file.read_text(encoding='utf-8')
    assert 'Fake Flight Card 1' in html_text


def _registry_with_mocked_tavily():
    from advisor_subscription.core.plugin import PluginRegistry

    reg = PluginRegistry()
    reg.register(CreditCardOffersAdvisor(client_factory=lambda _s: _mock_tavily_client()))
    return reg
