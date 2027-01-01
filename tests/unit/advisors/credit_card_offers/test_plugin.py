import json
import logging
import threading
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


class _FakeDebateLLM:
    """Thread-safe fake LLM simulating 2-agent research, cross-critique, and final JSON synthesis."""

    def __init__(
        self,
        final_json: str,
        *,
        trigger_tool_once: bool = False,
        fail_on_synthesis: bool = False,
    ) -> None:
        self._final_json = final_json
        self._trigger_tool_once = trigger_tool_once
        self._fail_on_synthesis = fail_on_synthesis
        self._tool_triggered = False
        self._lock = threading.Lock()
        self.user_prompts: list[str] = []
        self.system_prompts: list[str] = []

    def start_conversation(self, system_prompt: str, user_prompt: str) -> list[dict[str, Any]]:
        with self._lock:
            self.system_prompts.append(system_prompt)
            self.user_prompts.append(user_prompt)
        return [{'role': 'system', 'content': system_prompt}, {'role': 'user', 'content': user_prompt}]

    def generate(self, messages: list[dict[str, Any]], tools: list[ToolSpec], temperature: float = 0.2) -> LLMResponse:
        system_text = messages[0]['content']
        user_text = messages[1]['content']
        has_tool_results = any(msg.get('role') == 'tool' for msg in messages)

        # Stage 1: research agents (tools available)
        if tools:
            with self._lock:
                should_call_tool = self._trigger_tool_once and not self._tool_triggered and not has_tool_results
                if should_call_tool:
                    self._tool_triggered = True
            if should_call_tool:
                return LLMResponse(
                    text=None,
                    tool_calls=[ToolCall(call_id='c1', name='web_search', arguments={'query': 'best Canadian credit card offers'})],
                    raw_assistant_turn={'tool_call': 'web_search'},
                )
            if '顾问 A' in system_text:
                return LLMResponse(text='ANALYST_BRIEF: TD First Class + RBC Avion', tool_calls=[], raw_assistant_turn={})
            return LLMResponse(text='SKEPTIC_BRIEF: TD First Class + BMO Ascend Tier 1', tool_calls=[], raw_assistant_turn={})

        # Stage 2: cross-critique
        if '交叉质询' in user_text:
            if '顾问 B' in system_text:
                return LLMResponse(text='SKEPTIC_CRITIQUE: Cut Year-2 trap cards', tool_calls=[], raw_assistant_turn={})
            return LLMResponse(text='ANALYST_CRITIQUE: Keep RBC Avion for Avios', tool_calls=[], raw_assistant_turn={})

        # Stage 3: final synthesis
        if self._fail_on_synthesis:
            return LLMResponse(text=self._final_json, tool_calls=[], raw_assistant_turn={})
        return LLMResponse(text=self._final_json, tool_calls=[], raw_assistant_turn={})

    def append_tool_results(self, messages: list[dict[str, Any]], response: LLMResponse, results: list[ToolResult]) -> list[dict[str, Any]]:
        return [*messages, {'role': 'assistant', 'raw': response.raw_assistant_turn}, {'role': 'tool', 'results': [r.output for r in results]}]


def _valid_report_json(month: str = '2026-05') -> str:
    return json.dumps(
        {
            'month': month,
            'executive_summary': '本月精选加拿大信用卡开卡奖励。',
            'watchlist_alerts': [
                {
                    'card_name': 'CIBC Aventura Visa Infinite',
                    'is_elevated': False,
                    'current_offer': '45,000 Aventura points + FYF',
                    'historical_context': '常规水平',
                    'verdict': '继续观望',
                }
            ],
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


def test_registry_registers_credit_card_offers_and_runs_two_agent_debate():
    registry = build_default_registry()
    assert 'credit_card_offers' in registry._plugins

    llm = _FakeDebateLLM(_valid_report_json('2026-05'), trigger_tool_once=True)
    settings = AdvisorSettings(_env_file=None, tavily_api_key=SecretStr('tvly-mock-key'), timezone='America/Toronto')
    ctx = RuntimeContext(settings=settings, llm=llm, now_utc=datetime(2026, 5, 2, 13, 0, tzinfo=UTC))

    advisor = CreditCardOffersAdvisor(client_factory=lambda _s: _mock_tavily_client())
    email_payload = advisor.execute('monthly_deals', {}, ctx)

    assert '2026年5月' in email_payload.subject
    assert 'Fake Flight Card 1' in email_payload.html_body
    assert 'Fake Flight Card 6' in email_payload.html_body

    # 2 research + 2 cross-critique + 1 final synthesis = 5 conversations
    assert len(llm.user_prompts) == 5
    synthesis_prompt = llm.user_prompts[-1]
    assert '2026-05' in synthesis_prompt
    assert 'ANALYST_BRIEF: TD First Class + RBC Avion' in synthesis_prompt
    assert 'SKEPTIC_BRIEF: TD First Class + BMO Ascend Tier 1' in synthesis_prompt
    assert 'SKEPTIC_CRITIQUE: Cut Year-2 trap cards' in synthesis_prompt
    assert 'ANALYST_CRITIQUE: Keep RBC Avion for Avios' in synthesis_prompt


def test_plugin_honors_explicit_target_month_override():
    llm = _FakeDebateLLM(_valid_report_json('2026-06'))
    settings = AdvisorSettings(_env_file=None, tavily_api_key=SecretStr('tvly-mock-key'), timezone='America/Toronto')
    ctx = RuntimeContext(settings=settings, llm=llm, now_utc=datetime(2026, 5, 2, 13, 0, tzinfo=UTC))

    advisor = CreditCardOffersAdvisor(client_factory=lambda _s: _mock_tavily_client())
    email_payload = advisor.execute('monthly_deals', {'target_month': '2026-06'}, ctx)

    assert '2026-06' in llm.user_prompts[-1]
    assert '2026年6月' in email_payload.subject


def test_plugin_raises_and_logs_redacted_error_when_tavily_key_missing(caplog):
    settings = AdvisorSettings(_env_file=None, tavily_api_key=SecretStr(''), timezone='America/Toronto')
    llm = _FakeDebateLLM(_valid_report_json('2026-05'))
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
        llm=_FakeDebateLLM(raw_bad_body, fail_on_synthesis=True),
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
    fake_llm = _FakeDebateLLM(_valid_report_json('2026-05'))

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
