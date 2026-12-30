"""Google Gemini REST API adapter using httpx."""

import copy
from typing import Any

import httpx

from advisor_subscription.core.llm.base import LLMResponse, ToolCall, ToolResult, ToolSpec

_DEFAULT_BASE_URL = 'https://generativelanguage.googleapis.com/v1beta'
_UNSUPPORTED_SCHEMA_KEYS = frozenset({'additionalProperties', '$schema', '$defs', '$ref', 'minimum', 'maximum'})


def _sanitize_gemini_schema(node: Any) -> Any:
    """Recursively remove JSON Schema keywords rejected by Gemini v1beta functionDeclarations."""
    if isinstance(node, dict):
        return {k: _sanitize_gemini_schema(v) for k, v in node.items() if k not in _UNSUPPORTED_SCHEMA_KEYS}
    if isinstance(node, list):
        return [_sanitize_gemini_schema(item) for item in node]
    return node


class GeminiProvider:
    """Gemini generateContent HTTP adapter preserving raw thought signatures."""

    def __init__(self, api_key: str, model: str, http_client: httpx.Client, base_url: str = _DEFAULT_BASE_URL) -> None:
        self.api_key = api_key
        self.model = model
        self.http_client = http_client
        self.base_url = base_url.rstrip('/')

    def start_conversation(self, system_prompt: str, user_prompt: str) -> list[dict[str, Any]]:
        """Initialize message history with system instruction and initial user turn."""
        messages: list[dict[str, Any]] = []
        if system_prompt:
            messages.append({'role': 'system', 'parts': [{'text': system_prompt}]})
        messages.append({'role': 'user', 'parts': [{'text': user_prompt}]})
        return messages

    def generate(self, messages: list[dict[str, Any]], tools: list[ToolSpec], temperature: float = 0.2) -> LLMResponse:
        """Call Gemini generateContent endpoint with API key passed strictly via header."""
        system_parts: list[dict[str, Any]] = []
        contents: list[dict[str, Any]] = []
        for msg in messages:
            if msg.get('role') == 'system':
                system_parts.extend(msg.get('parts', []))
            else:
                contents.append(msg)

        payload: dict[str, Any] = {
            'contents': contents,
            'generationConfig': {'temperature': temperature},
        }
        if system_parts:
            payload['systemInstruction'] = {'parts': system_parts}
        if tools:
            payload['tools'] = [
                {
                    'functionDeclarations': [
                        {'name': tool.name, 'description': tool.description, 'parameters': _sanitize_gemini_schema(tool.json_schema)}
                        for tool in tools
                    ]
                }
            ]

        url = f'{self.base_url}/models/{self.model}:generateContent'
        headers = {'x-goog-api-key': self.api_key, 'content-type': 'application/json'}
        resp = self.http_client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()

        candidates = data.get('candidates') or []
        if not candidates:
            raise ValueError('Gemini response did not contain any candidates')

        content = candidates[0].get('content') or {'role': 'model', 'parts': []}
        raw_assistant_turn = copy.deepcopy(content)
        parts = content.get('parts') or []

        tool_calls: list[ToolCall] = []
        text_parts: list[str] = []
        for part in parts:
            if 'functionCall' in part:
                fc = part['functionCall']
                call_id = fc.get('id') or f'call_{len(tool_calls)}'
                tool_calls.append(ToolCall(call_id=call_id, name=fc['name'], arguments=dict(fc.get('args') or {})))
            elif part.get('thought') is not True and isinstance(part.get('text'), str):
                text_parts.append(part['text'])

        text = '\n'.join(text_parts) if text_parts else None
        return LLMResponse(text=text, tool_calls=tool_calls, raw_assistant_turn=raw_assistant_turn)

    def append_tool_results(self, messages: list[dict[str, Any]], response: LLMResponse, results: list[ToolResult]) -> list[dict[str, Any]]:
        """Append the verbatim model turn and Gemini functionResponse parts."""
        tool_turn = {
            'role': 'user',
            'parts': [{'functionResponse': {'name': result.name, 'response': result.output}} for result in results],
        }
        return [*messages, copy.deepcopy(response.raw_assistant_turn), tool_turn]
