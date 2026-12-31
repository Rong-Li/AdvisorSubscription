import json
import logging

import httpx
import pytest

from advisor_subscription.advisors.credit_card_offers.tavily import TavilyClient
from advisor_subscription.advisors.credit_card_offers.tools import build_credit_card_offers_tools


def test_tavily_search_sends_bearer_auth_and_normalizes_results():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured['method'] = request.method
        captured['url'] = str(request.url)
        captured['auth'] = request.headers.get('authorization')
        captured['body'] = json.loads(request.content.decode('utf-8'))
        return httpx.Response(
            200,
            json={
                'query': captured['body']['query'],
                'results': [
                    {
                        'title': 'Best Offers Canada',
                        'url': 'https://example.com/offers',
                        'content': 'A' * 2500,
                        'score': 0.92,
                    }
                ],
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = TavilyClient(api_key='tvly-secret-test', http_client=http_client)
    result = client.search(
        query='best Canadian credit card offers',
        include_domains=['princeoftravel.com'],
        max_results=20,
        time_range='month',
    )

    assert captured['method'] == 'POST'
    assert captured['url'] == 'https://api.tavily.com/search'
    assert captured['auth'] == 'Bearer tvly-secret-test'
    assert captured['body']['include_domains'] == ['princeoftravel.com']
    assert captured['body']['max_results'] == 10
    assert captured['body']['time_range'] == 'month'
    assert captured['body']['search_depth'] == 'advanced'
    assert result['query'] == 'best Canadian credit card offers'
    assert len(result['results']) == 1
    assert result['results'][0]['title'] == 'Best Offers Canada'
    assert result['results'][0]['url'] == 'https://example.com/offers'
    assert len(result['results'][0]['content']) == 2000
    assert result['results'][0]['score'] == 0.92


def test_tavily_extract_truncates_oversized_content_and_keeps_failed_urls():
    long_text = 'X' * 20000

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get('authorization') == 'Bearer tvly-secret-test'
        assert str(request.url) == 'https://api.tavily.com/extract'
        return httpx.Response(
            200,
            json={
                'results': [{'url': 'https://example.com/ok', 'raw_content': long_text}],
                'failed_results': [{'url': 'https://example.com/fail', 'error': 'blocked'}],
            },
        )

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = TavilyClient(api_key='tvly-secret-test', http_client=http_client, max_extract_chars=12000)
    result = client.extract(['https://example.com/ok', 'https://example.com/fail'])

    assert len(result['results']) == 1
    item = result['results'][0]
    assert item['url'] == 'https://example.com/ok'
    assert len(item['content']) == 12000
    assert item['truncated'] is True
    assert result['failed_urls'] == ['https://example.com/fail']


def test_tavily_client_rejects_empty_api_key():
    with pytest.raises(ValueError, match='api_key'):
        TavilyClient(api_key='   ')


def test_tools_validate_arguments_and_log_no_secrets(caplog):
    secret_key = 'tvly-super-secret-value'
    secret_body = 'SENSITIVE_RAW_BODY_TOKEN'

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url).endswith('/search'):
            return httpx.Response(
                200, json={'query': 'test', 'results': [{'title': 'T', 'url': 'https://example.com', 'content': secret_body, 'score': 0.5}]}
            )
        return httpx.Response(200, json={'results': [{'url': 'https://example.com', 'raw_content': secret_body}], 'failed_results': []})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = TavilyClient(api_key=secret_key, http_client=http_client)
    tools = {t.name: t for t in build_credit_card_offers_tools(client)}
    assert list(tools) == ['web_search', 'extract_page']

    with pytest.raises(ValueError):
        tools['web_search'].handler({'query': '   '})
    with pytest.raises(ValueError):
        tools['extract_page'].handler({'urls': []})
    with pytest.raises(ValueError):
        tools['extract_page'].handler({'urls': [f'https://example.com/{i}' for i in range(6)]})
    with pytest.raises(ValueError):
        tools['extract_page'].handler({'urls': ['javascript:alert(1)']})

    with caplog.at_level(logging.DEBUG):
        tools['web_search'].handler({'query': 'canada credit cards'})
        tools['extract_page'].handler({'urls': ['https://example.com']})

    assert secret_key not in caplog.text
    assert secret_body not in caplog.text


def test_web_search_tool_omits_time_range_by_default():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured['body'] = json.loads(request.content.decode('utf-8'))
        return httpx.Response(200, json={'query': 'gcr rebates', 'results': []})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = TavilyClient(api_key='tvly-secret-test', http_client=http_client)
    tools = {t.name: t for t in build_credit_card_offers_tools(client)}

    tools['web_search'].handler({'query': 'great canadian rebates credit cards'})
    assert 'time_range' not in captured['body']


def test_tavily_search_retries_once_on_transient_503_and_fails_fast_on_401():
    attempts = {'count': 0}

    def flaky_handler(request: httpx.Request) -> httpx.Response:
        attempts['count'] += 1
        if attempts['count'] == 1:
            return httpx.Response(503, text='Service Unavailable')
        return httpx.Response(200, json={'query': 'ok', 'results': []})

    client = TavilyClient(api_key='tvly-secret-test', http_client=httpx.Client(transport=httpx.MockTransport(flaky_handler)))
    res = client.search('ok')
    assert attempts['count'] == 2
    assert res['results'] == []

    unauth_attempts = {'count': 0}

    def unauth_handler(request: httpx.Request) -> httpx.Response:
        unauth_attempts['count'] += 1
        return httpx.Response(401, text='Unauthorized')

    unauth_client = TavilyClient(api_key='tvly-secret-test', http_client=httpx.Client(transport=httpx.MockTransport(unauth_handler)))
    with pytest.raises(httpx.HTTPStatusError):
        unauth_client.search('ok')
    assert unauth_attempts['count'] == 1
