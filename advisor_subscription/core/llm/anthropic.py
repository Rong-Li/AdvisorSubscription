"""Anthropic Messages REST API adapter using httpx."""

import copy
import json
from typing import Any

import httpx

from advisor_subscription.core.llm.base import LLMResponse, ToolCall, ToolResult, ToolSpec

_DEFAULT_BASE_URL = 'https://api.anthropic.com'
_ANTHROPIC_VERSION = '2023-06-01'
_DEFAULT_MAX_TOKENS = 4096


class AnthropicProvider:
    """Anthropic /v1/messages HTTP adapter."""

    def __init__(
        self,
        api_key: str,
        model: str,
        http_client: httpx.Client,
        base_url: str = _DEFAULT_BASE_URL,
        max_tokens: int = _DEFAULT_MAX_TOKENS,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.http_client = http_client
        self.base_url = base_url.rstrip('/')
        self.max_tokens = max_tokens

    def start_conversation(self, system_prompt: str, user_prompt: str) -> list[dict[str, Any]]:
        """Initialize message history with system prompt and initial user turn."""
        messages: list[dict[str, Any]] = []
        if system_prompt:
            messages.append({'role': 'system', 'content': system_prompt})
        messages.append({'role': 'user', 'content': user_prompt})
        return messages

    def generate(self, messages: list[dict[str, Any]], tools: list[ToolSpec], temperature: float = 0.2) -> LLMResponse:
        """Call Anthropic /v1/messages endpoint."""
        system_chunks: list[str] = []
        chat_messages: list[dict[str, Any]] = []
        for msg in messages:
            if msg.get('role') == 'system':
                content = msg.get('content', '')
                if content:
                    system_chunks.append(content)
            else:
                chat_messages.append(msg)

        payload: dict[str, Any] = {
            'model': self.model,
            'max_tokens': self.max_tokens,
            'temperature': temperature,
            'messages': chat_messages,
        }
        if system_chunks:
            payload['system'] = '\n\n'.join(system_chunks)
        if tools:
            payload['tools'] = [{'name': tool.name, 'description': tool.description, 'input_schema': tool.json_schema} for tool in tools]

        url = f'{self.base_url}/v1/messages'
        headers = {
            'x-api-key': self.api_key,
            'anthropic-version': _ANTHROPIC_VERSION,
            'content-type': 'application/json',
        }
        resp = self.http_client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()

        content_blocks = data.get('content') or []
        raw_assistant_turn = {'role': data.get('role', 'assistant'), 'content': copy.deepcopy(content_blocks)}

        tool_calls: list[ToolCall] = []
        text_parts: list[str] = []
        for block in content_blocks:
            block_type = block.get('type')
            if block_type == 'tool_use':
                tool_calls.append(ToolCall(call_id=block['id'], name=block['name'], arguments=dict(block.get('input') or {})))
            elif block_type == 'text' and isinstance(block.get('text'), str):
                text_parts.append(block['text'])

        text = '\n'.join(text_parts) if text_parts else None
        return LLMResponse(text=text, tool_calls=tool_calls, raw_assistant_turn=raw_assistant_turn)

    def append_tool_results(self, messages: list[dict[str, Any]], response: LLMResponse, results: list[ToolResult]) -> list[dict[str, Any]]:
        """Append the raw assistant turn and Anthropic tool_result content blocks."""
        tool_turn = {
            'role': 'user',
            'content': [{'type': 'tool_result', 'tool_use_id': result.call_id, 'content': json.dumps(result.output)} for result in results],
        }
        return [*messages, copy.deepcopy(response.raw_assistant_turn), tool_turn]
