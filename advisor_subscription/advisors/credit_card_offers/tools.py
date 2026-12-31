"""Provider-agnostic web_search and extract_page ToolSpec builders backed by TavilyClient."""

from typing import Any
from urllib.parse import urlparse

from advisor_subscription.advisors.credit_card_offers.tavily import TavilyClient
from advisor_subscription.core.llm.base import ToolSpec

_VALID_TIME_RANGES = frozenset({'day', 'week', 'month', 'year'})
_MAX_EXTRACT_URLS = 5


def _is_safe_http_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in {'http', 'https'} and bool(parsed.netloc)


def _run_web_search(client: TavilyClient, args: dict[str, Any]) -> dict[str, Any]:
    query = args.get('query')
    if not isinstance(query, str) or not query.strip():
        raise ValueError("Argument 'query' must be a non-empty string")

    raw_domains = args.get('include_domains')
    include_domains: list[str] | None = None
    if raw_domains is not None:
        if not isinstance(raw_domains, list) or not all(isinstance(d, str) for d in raw_domains):
            raise ValueError("Argument 'include_domains' must be a list of strings")
        include_domains = [d.strip() for d in raw_domains if d.strip()]

    raw_max = args.get('max_results', 8)
    if not isinstance(raw_max, int) or isinstance(raw_max, bool) or raw_max < 1:
        raise ValueError("Argument 'max_results' must be a positive integer")

    time_range = args.get('time_range')
    if time_range is not None and time_range not in _VALID_TIME_RANGES:
        raise ValueError(f"Argument 'time_range' must be one of {sorted(_VALID_TIME_RANGES)}")

    return client.search(
        query=query.strip(),
        include_domains=include_domains,
        max_results=raw_max,
        time_range=time_range,
    )


def _run_extract_page(client: TavilyClient, args: dict[str, Any]) -> dict[str, Any]:
    raw_urls = args.get('urls')
    if not isinstance(raw_urls, list) or not raw_urls or len(raw_urls) > _MAX_EXTRACT_URLS:
        raise ValueError(f"Argument 'urls' must be a list of 1 to {_MAX_EXTRACT_URLS} HTTP(S) URLs")

    clean_urls: list[str] = []
    for item in raw_urls:
        if not isinstance(item, str) or not _is_safe_http_url(item.strip()):
            raise ValueError("All entries in 'urls' must be valid http:// or https:// URLs")
        clean_urls.append(item.strip())

    return client.extract(clean_urls)


def build_credit_card_offers_tools(client: TavilyClient) -> list[ToolSpec]:
    """Build the generic web_search and extract_page ToolSpec definitions."""
    return [
        ToolSpec(
            name='web_search',
            description='Search the web for current Canadian credit card welcome offers, historical highs, and rebate portals.',
            json_schema={
                'type': 'object',
                'properties': {
                    'query': {'type': 'string', 'description': 'Search query string.'},
                    'include_domains': {
                        'type': 'array',
                        'items': {'type': 'string'},
                        'description': 'Optional list of domains to restrict search results (e.g. ["princeoftravel.com"]).',
                    },
                    'max_results': {'type': 'integer', 'minimum': 1, 'maximum': 10, 'description': 'Maximum results to return (1-10).'},
                    'time_range': {
                        'type': 'string',
                        'enum': ['day', 'week', 'month', 'year'],
                        'description': (
                            'Optional recency filter (defaults to omitted/no filter so evergreen rebate hubs are not hidden; '
                            'pass "month" for monthly roundup posts).'
                        ),
                    },
                },
                'required': ['query'],
                'additionalProperties': False,
            },
            handler=lambda args: _run_web_search(client, args),
        ),
        ToolSpec(
            name='extract_page',
            description='Extract clean text/markdown content from 1 to 5 live http:// or https:// URLs.',
            json_schema={
                'type': 'object',
                'properties': {
                    'urls': {
                        'type': 'array',
                        'items': {'type': 'string'},
                        'description': 'List of 1 to 5 http:// or https:// URLs to extract.',
                    },
                },
                'required': ['urls'],
                'additionalProperties': False,
            },
            handler=lambda args: _run_extract_page(client, args),
        ),
    ]
