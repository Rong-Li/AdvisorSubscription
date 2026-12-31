"""Bank of Canada Valet API helper for Canada's annual CPI inflation rate."""

import logging

import httpx

logger = logging.getLogger(__name__)

_BOC_CPI_URL = 'https://www.bankofcanada.ca/valet/observations/STATIC_TOTALCPICHANGE/json'


def fetch_canada_annual_cpi_pct(
    year: int,
    http_client: httpx.Client | None = None,
    timeout: float = 5.0,
) -> float | None:
    """Fetch average YoY Canada CPI inflation (%) for a calendar year from Bank of Canada Valet API.

    Returns None gracefully on network/HTTP/parse errors or when no observations exist.
    """
    params = {'start_date': f'{year:04d}-01-01', 'end_date': f'{year:04d}-12-31'}
    close_client = http_client is None
    client = http_client or httpx.Client(timeout=timeout)
    try:
        resp = client.get(_BOC_CPI_URL, params=params, headers={'Accept': 'application/json'})
        resp.raise_for_status()
        data = resp.json()
        values: list[float] = []
        for obs in data.get('observations') or []:
            raw = (obs.get('STATIC_TOTALCPICHANGE') or {}).get('v')
            if raw is None:
                continue
            try:
                values.append(float(raw))
            except (TypeError, ValueError):
                continue
        if not values:
            return None
        return round(sum(values) / len(values), 2)
    except Exception as exc:
        logger.warning('Failed to fetch Bank of Canada CPI year=%d error_type=%s', year, type(exc).__name__)
        return None
    finally:
        if close_client:
            client.close()
