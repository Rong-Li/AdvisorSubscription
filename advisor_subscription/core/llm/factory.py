"""Factory for creating configured LLMProvider instances."""

import httpx

from advisor_subscription.core.config import AdvisorSettings
from advisor_subscription.core.llm.anthropic import AnthropicProvider
from advisor_subscription.core.llm.base import LLMProvider
from advisor_subscription.core.llm.gemini import GeminiProvider
from advisor_subscription.core.llm.openai_compat import OpenAICompatProvider


def create_llm_provider(settings: AdvisorSettings, http_client: httpx.Client | None = None) -> LLMProvider:
    """Instantiate the configured LLM HTTP adapter with the settings timeout."""
    client = http_client if http_client is not None else httpx.Client(timeout=settings.llm_http_timeout_seconds)
    api_key = settings.llm_api_key.get_secret_value()
    provider = settings.llm_provider.strip().lower()

    if provider == 'gemini':
        return GeminiProvider(api_key=api_key, model=settings.llm_model, http_client=client)
    if provider == 'anthropic':
        return AnthropicProvider(api_key=api_key, model=settings.llm_model, http_client=client)
    if provider == 'openai':
        return OpenAICompatProvider(api_key=api_key, model=settings.llm_model, http_client=client)

    raise ValueError(f'Unsupported LLM provider: {settings.llm_provider}')
