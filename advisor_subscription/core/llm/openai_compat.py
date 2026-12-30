"""OpenAI-compatible Chat Completions REST API adapter using httpx."""

import copy
import json
from typing import Any

import httpx

from advisor_subscription.core.llm.base import LLMResponse, ToolCall, ToolResult, ToolSpec

_DEFAULT_BASE_URL = 'https://api.openai.com/v1'


class OpenAICompatProvider:
    """OpenAI-compatible /chat/completions HTTP adapter."""

    def __init__(self, api_key: str, model: str, http_client: httpx.Client, base_url: str = _DEFAULT_BASE_URL) -> None:
        self.api_key = api_key
        self.model = model
        self.http_client = http_client
        self.base_url = base_url.rstrip('/')

    def start_conversation(self, system_prompt: str, user_prompt: str) -> list[dict[str, Any]]:
        """Initialize message history with system and user messages."""
        messages: list[dict[str, Any]] = []
        if system_prompt:
            messages.append({'role': 'system', 'content': system_prompt})
        messages.append({'role': 'user', 'content': user_prompt})
        return messages

    def generate(self, messages: list[dict[str, Any]], tools: list[ToolSpec], temperature: float = 0.2) -> LLMResponse:
        """Call OpenAI-compatible /chat/completions endpoint."""
        payload: dict[str, Any] = {
            'model': self.model,
            'temperature': temperature,
            'messages': messages,
        }
        if tools:
            payload['tools'] = [
                {
                    'type': 'function',
                    'function': {'name': tool.name, 'description': tool.description, 'parameters': tool.json_schema},
                }
                for tool in tools
            ]

        url = f'{self.base_url}/chat/completions'
        headers = {'Authorization': f'Bearer {self.api_key}', 'content-type': 'application/json'}
        resp = self.http_client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()

        choices = data.get('choices') or []
        if not choices:
            raise ValueError('OpenAI response did not contain any choices')

        message = choices[0].get('message') or {'role': 'assistant', 'content': None}
        raw_assistant_turn = copy.deepcopy(message)

        tool_calls: list[ToolCall] = []
        for tc in message.get('tool_calls') or []:
            fn = tc['function']
            raw_args = fn.get('arguments', '{}')
            args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
            tool_calls.append(ToolCall(call_id=tc['id'], name=fn['name'], arguments=args))

        text = message.get('content')
        return LLMResponse(text=text, tool_calls=tool_calls, raw_assistant_turn=raw_assistant_turn)

    def append_tool_results(self, messages: list[dict[str, Any]], response: LLMResponse, results: list[ToolResult]) -> list[dict[str, Any]]:
        """Append the raw assistant message and one tool role message per result."""
        tool_messages = [{'role': 'tool', 'tool_call_id': result.call_id, 'content': json.dumps(result.output)} for result in results]
        return [*messages, copy.deepcopy(response.raw_assistant_turn), *tool_messages]
