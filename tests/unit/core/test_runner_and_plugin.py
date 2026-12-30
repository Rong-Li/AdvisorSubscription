import logging
from datetime import datetime, timezone
from pathlib import Path

import pytest

from advisor_subscription.core.config import AdvisorSettings
from advisor_subscription.core.llm.base import LLMResponse, ToolCall, ToolResult, ToolSpec
from advisor_subscription.core.plugin import EmailAttachment, EmailPayload, PluginRegistry, RuntimeContext
from advisor_subscription.core.runner import RunnerTurnLimitError, SkillRunner, load_skill_markdown


class _FakeLLM:
    def __init__(self, responses: list[LLMResponse]):
        self._responses = list(responses)
        self.appended_results: list[list[ToolResult]] = []

    def start_conversation(self, system_prompt: str, user_prompt: str) -> list[dict]:
        return [{'role': 'user', 'content': user_prompt}]

    def generate(self, messages: list[dict], tools: list[ToolSpec], temperature: float = 0.2) -> LLMResponse:
        return self._responses.pop(0)

    def append_tool_results(self, messages: list[dict], response: LLMResponse, results: list[ToolResult]) -> list[dict]:
        self.appended_results.append(list(results))
        return [*messages, {'role': 'tool', 'results': [r.output for r in results]}]


def _settings() -> AdvisorSettings:
    return AdvisorSettings(
        llm_api_key='k',
        mongo_ro_uri='mongodb://ro',
        smtp_sender_email='bot@gmail.com',
        smtp_app_password='pw',
        recipient_emails='a@gmail.com',
        use_ssm=False,
    )


def test_load_skill_markdown_strips_yaml_frontmatter(tmp_path: Path):
    skill = tmp_path / 'SKILL.md'
    skill.write_text('---\nname: test\ndescription: demo\n---\n\n# Analyst Rules\nDo math via tools.\n')
    assert load_skill_markdown(skill) == '# Analyst Rules\nDo math via tools.'

    plain_skill = tmp_path / 'PLAIN.md'
    plain_skill.write_text('\n# Plain Rules\n\n---\n\nSection 2\n')
    assert load_skill_markdown(plain_skill) == '# Plain Rules\n\n---\n\nSection 2'


def test_skill_runner_enforces_turn_limit_and_redacts_tool_outputs_from_logs(caplog):
    caplog.set_level(logging.DEBUG)
    tool = ToolSpec(
        name='query_month_transactions',
        description='query',
        json_schema={'type': 'object', 'properties': {}},
        handler=lambda args: {'secret_merchant': 'SensitiveClinic', 'amount': 9876.54},
    )
    llm = _FakeLLM(
        [
            LLMResponse(text=None, tool_calls=[ToolCall('1', 'query_month_transactions', {})], raw_assistant_turn={}),
            LLMResponse(text='# Final Report', tool_calls=[], raw_assistant_turn={}),
        ]
    )
    output = SkillRunner(llm, max_turns=10).run('Rules', 'Run', [tool])
    assert output == '# Final Report'
    assert 'SensitiveClinic' not in caplog.text
    assert '9876.54' not in caplog.text
    assert 'query_month_transactions' in caplog.text

    infinite_llm = _FakeLLM([LLMResponse(text=None, tool_calls=[ToolCall(str(i), 'unknown_tool', {})], raw_assistant_turn={}) for i in range(4)])
    with pytest.raises(RunnerTurnLimitError):
        SkillRunner(infinite_llm, max_turns=3).run('Rules', 'Run', [tool])

    with pytest.raises(ValueError, match='max_turns'):
        SkillRunner(llm, max_turns=0)


def test_skill_runner_returns_error_tool_results_for_unknown_tool_and_bad_args(caplog):
    caplog.set_level(logging.DEBUG)

    def _validated_handler(args: dict) -> dict:
        if 'month' not in args:
            raise ValueError('month is required for SensitiveMerchant lookup')
        if not isinstance(args['month'], str):
            raise TypeError('month must be a string')
        return {'ok': True}

    tool = ToolSpec(
        name='get_monthly_overview',
        description='overview',
        json_schema={'type': 'object', 'properties': {'month': {'type': 'string'}}},
        handler=_validated_handler,
    )
    llm = _FakeLLM(
        [
            LLMResponse(
                text=None,
                tool_calls=[
                    ToolCall('c1', 'missing_tool', {}),
                    ToolCall('c2', 'get_monthly_overview', {}),
                    ToolCall('c3', 'get_monthly_overview', {'month': 123}),
                ],
                raw_assistant_turn={},
            ),
            LLMResponse(text='Recovered report', tool_calls=[], raw_assistant_turn={}),
        ]
    )

    output = SkillRunner(llm, max_turns=5).run('Rules', 'Run', [tool])
    assert output == 'Recovered report'
    assert len(llm.appended_results) == 1
    results = llm.appended_results[0]
    assert [r.call_id for r in results] == ['c1', 'c2', 'c3']
    assert 'error' in results[0].output
    assert 'error' in results[1].output
    assert 'error' in results[2].output
    assert 'SensitiveMerchant' not in caplog.text


def test_plugin_registry_registers_dispatches_and_validates_advisor_and_job():
    class _FakePlugin:
        name = 'expense_report'
        jobs = {'monthly_report', 'quarter_reminder'}

        def execute(self, job: str, payload: dict, ctx: RuntimeContext) -> EmailPayload:
            return EmailPayload(
                subject=f'{self.name}:{job}:{payload.get("target_month", "none")}',
                html_body='<p>ok</p>',
                text_body='ok',
                attachments=(EmailAttachment('sample.csv', b'a,b\n1,2\n'),),
            )

    registry = PluginRegistry()
    plugin = _FakePlugin()
    registry.register(plugin)

    ctx = RuntimeContext(settings=_settings(), llm=None, now_utc=datetime(2026, 7, 1, 14, 0, tzinfo=timezone.utc))
    email = registry.dispatch('expense_report', 'monthly_report', {'target_month': '2026-06'}, ctx)
    assert email.subject == 'expense_report:monthly_report:2026-06'
    assert email.attachments[0].filename == 'sample.csv'
    assert email.attachments[0].mime_type == 'text/csv'

    with pytest.raises(ValueError, match='already registered'):
        registry.register(plugin)

    with pytest.raises(ValueError, match='Unknown advisor'):
        registry.dispatch('unknown_advisor', 'monthly_report', {}, ctx)

    with pytest.raises(ValueError, match='Unsupported job'):
        registry.dispatch('expense_report', 'unknown_job', {}, ctx)


def test_skill_runner_raises_on_empty_or_whitespace_final_response(caplog):
    caplog.set_level(logging.ERROR)
    for bad_text in (None, '', '   \n\t  '):
        llm = _FakeLLM([LLMResponse(text=bad_text, tool_calls=[], raw_assistant_turn={})])
        with pytest.raises(ValueError, match='empty final response'):
            SkillRunner(llm, max_turns=3).run('Rules', 'Run', [])
    assert any(rec.levelname == 'ERROR' for rec in caplog.records)
