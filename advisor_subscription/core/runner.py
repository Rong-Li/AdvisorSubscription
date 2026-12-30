"""Bounded SKILL.md loader and provider-agnostic tool-calling runner."""

import logging
import re
from pathlib import Path

from advisor_subscription.core.llm.base import LLMProvider, ToolCall, ToolResult, ToolSpec

logger = logging.getLogger(__name__)

MAX_TOOL_TURNS = 10
_FRONTMATTER_RE = re.compile(r'\A---\r?\n(?:.*?\r?\n)?---(?:\r?\n|\Z)', re.DOTALL)


class RunnerTurnLimitError(RuntimeError):
    """Raised when SkillRunner reaches max_turns without a final text response."""


def load_skill_markdown(skill_path: Path) -> str:
    """Load SKILL.md text and strip any leading YAML frontmatter block."""
    raw = skill_path.read_text(encoding='utf-8')
    return _FRONTMATTER_RE.sub('', raw, count=1).strip()


class SkillRunner:
    """Execute a bounded multi-turn LLM conversation with registered tools."""

    def __init__(self, llm: LLMProvider, max_turns: int = MAX_TOOL_TURNS, temperature: float = 0.2) -> None:
        if max_turns < 1:
            raise ValueError('max_turns must be >= 1')
        self._llm = llm
        self._max_turns = max_turns
        self._temperature = temperature

    def run(self, skill_markdown: str, user_prompt: str, tools: list[ToolSpec]) -> str:
        """Run the tool-calling loop until final text is returned or max_turns is exceeded."""
        tool_map = {tool.name: tool for tool in tools}
        messages = self._llm.start_conversation(skill_markdown, user_prompt)

        for turn in range(1, self._max_turns + 1):
            response = self._llm.generate(messages, tools, temperature=self._temperature)
            if not response.tool_calls:
                text = (response.text or '').strip()
                if not text:
                    logger.error('Runner received empty final response turn=%d', turn)
                    raise ValueError('LLM returned empty final response')
                logger.info('Runner completed turn=%d', turn)
                return text

            results = [self._execute_tool(turn, call, tool_map) for call in response.tool_calls]
            messages = self._llm.append_tool_results(messages, response, results)

        logger.error('Runner exceeded turn limit max_turns=%d', self._max_turns)
        raise RunnerTurnLimitError(f'SkillRunner exceeded max_turns={self._max_turns}')

    def _execute_tool(self, turn: int, call: ToolCall, tool_map: dict[str, ToolSpec]) -> ToolResult:
        """Execute one tool call, logging only safe metadata and returning structured errors."""
        logger.info('Executing tool turn=%d tool_name=%s', turn, call.name)
        tool = tool_map.get(call.name)
        if tool is None:
            logger.warning('Unknown tool requested turn=%d tool_name=%s', turn, call.name)
            return ToolResult(call_id=call.call_id, name=call.name, output={'error': f'Unknown tool: {call.name}'})

        try:
            output = tool.handler(call.arguments)
        except (ValueError, TypeError) as exc:
            logger.warning('Tool call error turn=%d tool_name=%s error_type=%s', turn, call.name, type(exc).__name__)
            output = {'error': f'{type(exc).__name__}: {exc}'}

        return ToolResult(call_id=call.call_id, name=call.name, output=output)
