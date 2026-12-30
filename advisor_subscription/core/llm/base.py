"""Provider-agnostic LLM protocol and tool-calling data models."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol


@dataclass(frozen=True)
class ToolSpec:
    """Declarative specification for a tool exposed to an LLM provider."""

    name: str
    description: str
    json_schema: dict[str, Any]
    handler: Callable[[dict[str, Any]], dict[str, Any]]


@dataclass(frozen=True)
class ToolCall:
    """Normalized tool invocation requested by an LLM."""

    call_id: str
    name: str
    arguments: dict[str, Any]


@dataclass(frozen=True)
class ToolResult:
    """Result returned by executing a ToolSpec handler."""

    call_id: str
    name: str
    output: dict[str, Any]


@dataclass(frozen=True)
class LLMResponse:
    """Normalized single-turn LLM response preserving the raw assistant turn."""

    text: str | None
    tool_calls: list[ToolCall]
    raw_assistant_turn: dict[str, Any]


class LLMProvider(Protocol):
    """Protocol implemented by all vendor-specific HTTP LLM adapters."""

    def start_conversation(self, system_prompt: str, user_prompt: str) -> list[dict[str, Any]]:
        """Initialize provider-formatted message history with system and user prompts."""
        ...

    def generate(self, messages: list[dict[str, Any]], tools: list[ToolSpec], temperature: float = 0.2) -> LLMResponse:
        """Send messages and tool definitions to the model and return a normalized response."""
        ...

    def append_tool_results(self, messages: list[dict[str, Any]], response: LLMResponse, results: list[ToolResult]) -> list[dict[str, Any]]:
        """Append the raw assistant turn and executed tool results, returning a new message list."""
        ...
