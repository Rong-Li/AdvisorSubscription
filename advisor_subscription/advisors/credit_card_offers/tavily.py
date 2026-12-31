"""Thin httpx client for Tavily REST /search and /extract endpoints."""

import logging
from typing import Any

import httpx

logger = logging.getLogger(__name__)

_DEFAULT_BASE_URL = 'https://api.tavily.com'
_MAX_SEARCH_RESULTS = 10
_MAX_SEARCH_CONTENT_CHARS = 2_000
_MAX_EXTRACT_URLS = 5
_DEFAULT_MAX_EXTRACT_CHARS = 12_000
_RETRYABLE_STATUS_CODES = frozenset({429, 500, 502, 503, 504})
_MAX_TRANSIENT_RETRIES = 1


class TavilyClient:
    """Minimal REST client for Tavily web search and page extraction with redacted logging."""

    def __init__(
        self,
        api_key: str,
        http_client: httpx.Client | None = None,
        timeout: float = 30.0,
        base_url: str = _DEFAULT_BASE_URL,
        max_extract_chars: int = _DEFAULT_MAX_EXTRACT_CHARS,
    ) -> None:
        cleaned_key = api_key.strip() if api_key else ''
        if not cleaned_key:
            raise ValueError('Tavily api_key must be non-empty')
        self._api_key = cleaned_key
        self._base_url = base_url.rstrip('/')
        self._max_extract_chars = max_extract_chars
        self._owns_client = http_client is None
        self._http_client = http_client if http_client is not None else httpx.Client(timeout=timeout)

    def _headers(self) -> dict[str, str]:
        return {
            'Authorization': f'Bearer {self._api_key}',
            'Content-Type': 'application/json',
        }

    def _post_with_retry(self, endpoint: str, payload: dict[str, Any]) -> dict[str, Any]:
        """POST to a Tavily endpoint with 1 retry on transient 429/5xx/timeouts; 401/403/4xx fail fast."""
        url = f'{self._base_url}/{endpoint}'
        for attempt in range(_MAX_TRANSIENT_RETRIES + 1):
            try:
                resp = self._http_client.post(url, headers=self._headers(), json=payload)
                resp.raise_for_status()
                return resp.json()
            except httpx.HTTPError as exc:
                status_code = getattr(getattr(exc, 'response', None), 'status_code', None)
                is_retryable = isinstance(exc, httpx.TimeoutException) or status_code in _RETRYABLE_STATUS_CODES
                if is_retryable and attempt < _MAX_TRANSIENT_RETRIES:
                    logger.warning(
                        'Tavily %s transient error retrying attempt=%d error_type=%s status_code=%s',
                        endpoint,
                        attempt + 1,
                        type(exc).__name__,
                        status_code,
                    )
                    continue
                logger.error('Tavily %s failed error_type=%s status_code=%s', endpoint, type(exc).__name__, status_code)
                raise
        raise RuntimeError(f'Tavily {endpoint} failed unexpectedly')  # pragma: no cover

    def search(
        self,
        query: str,
        include_domains: list[str] | None = None,
        max_results: int = 8,
        time_range: str | None = None,
        search_depth: str = 'advanced',
    ) -> dict[str, Any]:
        """Run a Tavily /search query and return normalized, bounded results."""
        cleaned_query = query.strip()
        if not cleaned_query:
            raise ValueError('search query must be non-empty')
        bounded_max = max(1, min(int(max_results), _MAX_SEARCH_RESULTS))
        payload: dict[str, Any] = {
            'query': cleaned_query,
            'max_results': bounded_max,
            'search_depth': search_depth,
        }
        if include_domains:
            payload['include_domains'] = [d.strip() for d in include_domains if d and d.strip()]
        if time_range:
            payload['time_range'] = time_range

        data = self._post_with_retry('search', payload)
        raw_results = data.get('results') or []
        results = [
            {
                'title': str(item.get('title') or ''),
                'url': str(item.get('url') or ''),
                'content': str(item.get('content') or '')[:_MAX_SEARCH_CONTENT_CHARS],
                'score': item.get('score'),
            }
            for item in raw_results
        ]
        logger.info('Tavily search completed result_count=%d', len(results))
        return {'query': str(data.get('query') or cleaned_query), 'results': results}

    def extract(self, urls: list[str]) -> dict[str, Any]:
        """Extract clean text content for up to 5 URLs via Tavily /extract."""
        clean_urls = [u.strip() for u in urls if isinstance(u, str) and u.strip()]
        if not clean_urls or len(clean_urls) > _MAX_EXTRACT_URLS:
            raise ValueError(f'urls must contain between 1 and {_MAX_EXTRACT_URLS} items')

        data = self._post_with_retry('extract', {'urls': clean_urls})
        results: list[dict[str, Any]] = []
        for item in data.get('results') or []:
            raw_content = str(item.get('raw_content') or item.get('content') or '')
            truncated = len(raw_content) > self._max_extract_chars
            results.append(
                {
                    'url': str(item.get('url') or ''),
                    'content': raw_content[: self._max_extract_chars],
                    'truncated': truncated,
                }
            )
        failed_urls = [str(item.get('url') or '') for item in (data.get('failed_results') or []) if item.get('url')]
        logger.info('Tavily extract completed extracted_count=%d failed_count=%d', len(results), len(failed_urls))
        return {'results': results, 'failed_urls': failed_urls}

    def close(self) -> None:
        """Close the underlying httpx.Client if owned by this instance."""
        if self._owns_client:
            self._http_client.close()
