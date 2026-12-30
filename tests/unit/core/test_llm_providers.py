"""Unit tests for provider-agnostic LLM HTTP adapters and factory."""

import json

import httpx
import pytest

from advisor_subscription.core.config import AdvisorSettings
from advisor_subscription.core.llm.anthropic import AnthropicProvider
from advisor_subscription.core.llm.base import ToolResult, ToolSpec
from advisor_subscription.core.llm.factory import create_llm_provider
from advisor_subscription.core.llm.gemini import GeminiProvider
from advisor_subscription.core.llm.openai_compat import OpenAICompatProvider


def _dummy_tool() -> ToolSpec:
    return ToolSpec(
        name='get_monthly_overview',
        description='Fetch overview',
        json_schema={
            'type': 'object',
            'properties': {
                'month': {'type': 'string'},
                'limit': {'type': 'integer', 'minimum': 1, 'maximum': 50},
            },
            'required': ['month'],
            'additionalProperties': False,
        },
        handler=lambda args: {'ok': True},
    )


def _settings(provider: str) -> AdvisorSettings:
    return AdvisorSettings(
        llm_provider=provider,
        llm_model='test-model',
        llm_api_key='k',
        mongo_ro_uri='mongodb://ro',
        smtp_sender_email='bot@gmail.com',
        smtp_app_password='pw',
        recipient_emails='a@gmail.com',
        use_ssm=False,
    )


def test_gemini_provider_translates_tool_calls_thought_parts_and_headers():
    seen_requests: list[httpx.Request] = []
    responses = [
        {
            'candidates': [
                {
                    'content': {
                        'role': 'model',
                        'parts': [
                            {'thought': True, 'text': 'internal reasoning'},
                            {'functionCall': {'name': 'get_monthly_overview', 'args': {'month': '2026-03'}}, 'thoughtSignature': 'sig123'},
                        ],
                    }
                }
            ]
        },
        {
            'candidates': [
                {
                    'content': {
                        'role': 'model',
                        'parts': [{'thought': True, 'text': 'hidden'}, {'text': '# March Summary\nAll good.'}],
                    }
                }
            ]
        },
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        seen_requests.append(req)
        return httpx.Response(200, json=responses[len(seen_requests) - 1])

    client = httpx.Client(transport=httpx.MockTransport(handler), timeout=120.0)
    provider = GeminiProvider(api_key='secret-key', model='gemini-2.5-pro', http_client=client)
    msgs = provider.start_conversation('You are an analyst.', 'Analyze 2026-03')
    first = provider.generate(msgs, [_dummy_tool()])

    assert seen_requests[0].headers['x-goog-api-key'] == 'secret-key'
    assert 'secret-key' not in str(seen_requests[0].url)
    first_body = json.loads(seen_requests[0].content.decode())
    sent_params = first_body['tools'][0]['functionDeclarations'][0]['parameters']
    assert 'additionalProperties' not in sent_params
    assert 'minimum' not in sent_params['properties']['limit']
    assert 'maximum' not in sent_params['properties']['limit']
    assert len(first.tool_calls) == 1
    assert first.tool_calls[0].name == 'get_monthly_overview'
    assert first.tool_calls[0].arguments == {'month': '2026-03'}
    assert first.text is None

    msgs = provider.append_tool_results(msgs, first, [ToolResult('call_0', 'get_monthly_overview', {'net_living_spending_cad': 2400.0})])
    second = provider.generate(msgs, [_dummy_tool()])
    assert second.tool_calls == []
    assert second.text == '# March Summary\nAll good.'
    # Confirm thoughtSignature was preserved on assistant turn
    second_body = json.loads(seen_requests[1].content.decode())
    assert second_body['systemInstruction']['parts'][0]['text'] == 'You are an analyst.'
    assert second_body['contents'][1]['parts'][1]['thoughtSignature'] == 'sig123'
    assert second_body['contents'][2]['parts'][0]['functionResponse']['name'] == 'get_monthly_overview'
    assert second_body['contents'][2]['parts'][0]['functionResponse']['response'] == {'net_living_spending_cad': 2400.0}


def test_anthropic_provider_wire_format_and_tool_roundtrip():
    seen_requests: list[httpx.Request] = []
    responses = [
        {
            'role': 'assistant',
            'content': [
                {'type': 'text', 'text': 'Checking overview.'},
                {'type': 'tool_use', 'id': 'toolu_01', 'name': 'get_monthly_overview', 'input': {'month': '2026-03'}},
            ],
        },
        {
            'role': 'assistant',
            'content': [{'type': 'text', 'text': '# Final Anthropic Report'}],
        },
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        seen_requests.append(req)
        return httpx.Response(200, json=responses[len(seen_requests) - 1])

    client = httpx.Client(transport=httpx.MockTransport(handler), timeout=120.0)
    provider = AnthropicProvider(api_key='ant-secret', model='claude-sonnet-4-5', http_client=client)
    msgs = provider.start_conversation('System prompt.', 'User prompt.')
    first = provider.generate(msgs, [_dummy_tool()], temperature=0.1)

    req0 = seen_requests[0]
    assert req0.url.path == '/v1/messages'
    assert req0.headers['x-api-key'] == 'ant-secret'
    assert req0.headers['anthropic-version'] == '2023-06-01'
    body0 = json.loads(req0.content.decode())
    assert body0['model'] == 'claude-sonnet-4-5'
    assert body0['system'] == 'System prompt.'
    assert body0['temperature'] == 0.1
    assert body0['tools'][0]['input_schema']['required'] == ['month']
    assert len(first.tool_calls) == 1
    assert first.tool_calls[0].call_id == 'toolu_01'
    assert first.tool_calls[0].arguments == {'month': '2026-03'}
    assert first.text == 'Checking overview.'

    msgs = provider.append_tool_results(msgs, first, [ToolResult('toolu_01', 'get_monthly_overview', {'total': 100.0})])
    second = provider.generate(msgs, [_dummy_tool()])
    assert second.tool_calls == []
    assert second.text == '# Final Anthropic Report'
    body1 = json.loads(seen_requests[1].content.decode())
    assert body1['messages'][1]['role'] == 'assistant'
    assert body1['messages'][2]['content'][0]['type'] == 'tool_result'
    assert body1['messages'][2]['content'][0]['tool_use_id'] == 'toolu_01'
    assert json.loads(body1['messages'][2]['content'][0]['content']) == {'total': 100.0}


def test_openai_compat_provider_wire_format_and_tool_roundtrip():
    seen_requests: list[httpx.Request] = []
    responses = [
        {
            'choices': [
                {
                    'message': {
                        'role': 'assistant',
                        'content': None,
                        'tool_calls': [
                            {
                                'id': 'call_abc',
                                'type': 'function',
                                'function': {'name': 'get_monthly_overview', 'arguments': '{"month": "2026-03"}'},
                            }
                        ],
                    }
                }
            ]
        },
        {
            'choices': [
                {
                    'message': {
                        'role': 'assistant',
                        'content': '# Final OpenAI Report',
                    }
                }
            ]
        },
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        seen_requests.append(req)
        return httpx.Response(200, json=responses[len(seen_requests) - 1])

    client = httpx.Client(transport=httpx.MockTransport(handler), timeout=120.0)
    provider = OpenAICompatProvider(api_key='oa-secret', model='gpt-4.1', http_client=client)
    msgs = provider.start_conversation('System prompt.', 'User prompt.')
    first = provider.generate(msgs, [_dummy_tool()], temperature=0.3)

    req0 = seen_requests[0]
    assert req0.url.path == '/v1/chat/completions'
    assert req0.headers['authorization'] == 'Bearer oa-secret'
    body0 = json.loads(req0.content.decode())
    assert body0['model'] == 'gpt-4.1'
    assert body0['temperature'] == 0.3
    assert body0['tools'][0]['type'] == 'function'
    assert body0['tools'][0]['function']['name'] == 'get_monthly_overview'
    assert len(first.tool_calls) == 1
    assert first.tool_calls[0].call_id == 'call_abc'
    assert first.tool_calls[0].arguments == {'month': '2026-03'}
    assert first.text is None

    msgs = provider.append_tool_results(msgs, first, [ToolResult('call_abc', 'get_monthly_overview', {'total': 200.0})])
    second = provider.generate(msgs, [_dummy_tool()])
    assert second.tool_calls == []
    assert second.text == '# Final OpenAI Report'
    body1 = json.loads(seen_requests[1].content.decode())
    assert body1['messages'][2]['role'] == 'assistant'
    assert body1['messages'][3]['role'] == 'tool'
    assert body1['messages'][3]['tool_call_id'] == 'call_abc'
    assert json.loads(body1['messages'][3]['content']) == {'total': 200.0}


def test_factory_switches_between_gemini_anthropic_and_openai_with_120s_timeout():
    for name, expected_cls in [('gemini', 'GeminiProvider'), ('anthropic', 'AnthropicProvider'), ('openai', 'OpenAICompatProvider')]:
        provider = create_llm_provider(_settings(name))
        assert type(provider).__name__ == expected_cls
        assert provider.http_client.timeout.read == 120.0


def test_factory_raises_for_unknown_provider():
    with pytest.raises(ValueError, match='Unsupported LLM provider'):
        create_llm_provider(_settings('unknown-provider'))
