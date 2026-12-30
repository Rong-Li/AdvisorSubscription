"""Advisor plugin contract, payload models, and dispatch registry."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from advisor_subscription.core.config import AdvisorSettings
from advisor_subscription.core.llm.base import LLMProvider


@dataclass(frozen=True)
class EmailAttachment:
    """Binary email attachment produced by an advisor plugin."""

    filename: str
    content: bytes
    mime_type: str = 'text/csv'


@dataclass(frozen=True)
class EmailPayload:
    """Rendered email subject, body variants, and optional attachments."""

    subject: str
    html_body: str
    text_body: str
    attachments: tuple[EmailAttachment, ...] = ()


@dataclass(frozen=True)
class RuntimeContext:
    """Shared execution context passed to advisor plugins."""

    settings: AdvisorSettings
    llm: LLMProvider | None
    now_utc: datetime


class AdvisorPlugin(Protocol):
    """Protocol implemented by all periodic financial advisor plugins."""

    name: str
    jobs: set[str]

    def execute(self, job: str, payload: dict[str, Any], ctx: RuntimeContext) -> EmailPayload | list[EmailPayload]:
        """Execute a supported advisor job and return one or more email payloads."""
        ...


class PluginRegistry:
    """Registry that validates and dispatches advisor plugin jobs."""

    def __init__(self) -> None:
        self._plugins: dict[str, AdvisorPlugin] = {}

    def register(self, plugin: AdvisorPlugin) -> None:
        """Register an advisor plugin by its unique name."""
        if plugin.name in self._plugins:
            raise ValueError(f'Advisor plugin already registered: {plugin.name}')
        self._plugins[plugin.name] = plugin

    def dispatch(self, advisor: str, job: str, payload: dict[str, Any], ctx: RuntimeContext) -> EmailPayload | list[EmailPayload]:
        """Dispatch a job to a registered advisor plugin after validating name and job."""
        plugin = self._plugins.get(advisor)
        if plugin is None:
            raise ValueError(f'Unknown advisor: {advisor}')
        if job not in plugin.jobs:
            raise ValueError(f'Unsupported job {job!r} for advisor {advisor!r}')
        return plugin.execute(job, payload, ctx)
