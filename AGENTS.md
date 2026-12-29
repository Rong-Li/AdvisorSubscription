# AdvisorSubscription

Extensible, AI-provider-independent personal financial advisor platform deployed on AWS Lambda (`lambda-home-advisor-subscription`, `ca-central-1`), triggered by EventBridge Scheduler (`America/Toronto`) and previewable locally via CLI.

> **Public Repository Notice:** This repository is **PUBLIC**. Never commit `.env` files, real email addresses, MongoDB URIs, API keys, app passwords, or personal financial figures anywhere in code, tests, docs, or commit messages. Use clearly synthetic placeholders in examples and unit tests.

## Repository Layout & Code Map

See `docs/superpowers/specs/2026-12-29-advisor-subscription-design.md` and `docs/superpowers/plans/2026-12-29-advisor-subscription.md` for the full architecture and implementation plan.

| Location | Responsibility |
| --- | --- |
| `pyproject.toml` | Package metadata (`advisor-subscription`), runtime/dev dependencies, `advisor` CLI entry point, pytest & Ruff config |
| `advisor_subscription/core/config.py` | `AdvisorSettings` (`pydantic-settings`), `.recipient_list`, and cached `get_settings()` with lazy AWS SSM `SecureString` overlay |
| `advisor_subscription/core/plugin.py` | `EmailAttachment`, `EmailPayload`, `RuntimeContext`, `AdvisorPlugin` protocol, and `PluginRegistry` *(planned)* |
| `advisor_subscription/core/llm/` | Provider-agnostic `LLMProvider` protocol (`base.py`), `httpx` adapters (`gemini.py`, `anthropic.py`, `openai_compat.py`), and `factory.py` *(planned)* |
| `advisor_subscription/core/runner.py` | `SKILL.md` loader and bounded tool-calling loop (`MAX_TOOL_TURNS = 10`) with redacted logging *(planned)* |
| `advisor_subscription/core/email.py` | `EmailSender` protocol, Markdown-to-HTML rendering, and `GmailSMTPSender` (`smtp.gmail.com:465`) *(planned)* |
| `advisor_subscription/advisors/__init__.py` | `build_default_registry()` registering active advisor plugins *(planned)* |
| `advisor_subscription/advisors/expense_report/` | Advisor #1: `dates.py`, `mongo_ro.py`, `calculators.py`, `tools.py`, `templates.py`, `SKILL.md`, and `plugin.py` *(planned)* |
| `advisor_subscription/handler.py` | AWS Lambda entrypoint (`handler(event, context)`); the only entrypoint permitted to send emails *(planned)* |
| `advisor_subscription/cli.py` | Local preview CLI (`uv run advisor preview ...`); writes local HTML/CSV previews and never sends emails *(planned)* |
| `tests/unit/` | Unit tests mirroring `advisor_subscription/` using `pytest`, `moto[ssm]`, `httpx.MockTransport`, and mocks |
| `docs/superpowers/` | Design specification and step-by-step implementation plan |

## Python, `uv`, and Ruff Conventions

- **Python & Package Manager:** Require Python `>=3.14` and manage all environments and tools exclusively with `uv` (`uv sync`, `uv run`, `uvx`). Never use `pip`, `pip install`, or bare `python`.
- **Shell Prefix:** Prefix shell commands with `rtk` (e.g., `rtk uv run pytest ...`, `rtk git status`).
- **Keep `boto3` Lazy:** `boto3` is pre-installed in AWS Lambda and listed only under `[project.optional-dependencies].dev`, not core `dependencies`. Import `boto3` lazily inside `get_settings()` only when `settings.use_ssm` is `True` so local CLI runs work without `boto3` or AWS credentials.
- **Formatting & Linting (`pyproject.toml`):** 4-space indentation, single quotes (`quote-style = 'single'`), 150-character line length, Ruff rules `E, W, F, I, C, B` (isort enabled). Keep `uv.lock` synchronized when dependencies change.
- **Tests:** Clear `get_settings.cache_clear()` in any test that mutates environment variables or SSM mocks. Never hit live MongoDB, LLM APIs, Gmail SMTP, or AWS from unit tests.

## Development & Check Commands

From the repository root:

```sh
rtk uv sync --all-extras
rtk uv run pytest tests/unit/ -v
rtk uv run pytest tests/unit/ -v --cov=advisor_subscription --cov-report=term-missing
rtk uvx ruff check advisor_subscription tests
rtk uvx ruff format --check advisor_subscription tests
```

## Architectural & Security Invariants

1. **Strict CAD-Only Filtering:** Every `db.expense` query must filter `{'$or': [{'currency': 'CAD'}, {'currency': {'$exists': False}}]}` (matching `LambdaApps` default currency semantics). Never read `db.reports` (it mixes CAD and RMB) or `rmb_balance`.
2. **Read-Only MongoDB Access:** `ReadOnlyMongoStore` must expose zero write, update, or delete methods and connect only using the dedicated read-only MongoDB Atlas user (`MONGO_RO_URI`). Never store `LambdaApps` write tokens or read-write URIs.
3. **PII Stripping Before LLM Exposure:** Strip `_id`, `receipt_id`, and `postal_code` from every transaction record before returning data from `ToolSpec` handlers or passing messages to `LLMProvider`.
4. **Deterministic Math Only:** Never ask the LLM to compute sums, percentages, deltas, hygiene checks, or balance reconciliations mentally. Pure-Python calculators compute all numbers deterministically; the LLM interprets tool outputs.
5. **Provider-Agnostic LLM Layer:** All vendor HTTP wire formats, headers, and message schemas belong exclusively in `advisor_subscription/core/llm/` using `httpx` with `llm_http_timeout_seconds` (default `120.0s`). Modules under `advisor_subscription/advisors/` must never import vendor SDKs (`google.genai`, `anthropic`, `openai`) or vendor types.
6. **Timezones & Fixed Boundary Windows:** Evaluate all calendar month, quarter, and year boundaries in `America/Toronto` (`ZoneInfo('America/Toronto')`) before converting to `timezone.utc` for MongoDB queries. Quarter-end balance windows (`[Q_end - 2d 00:00 ET, Q_end + 1d 10:00 ET]`) must never depend on `datetime.now()`.
7. **No Email Sending from CLI:** `advisor_subscription/cli.py` is strictly for local preview and verification. It must never import or invoke `GmailSMTPSender` or open SMTP connections; only `advisor_subscription/handler.py` sends email.
8. **Redacted Logging:** Never log raw transaction rows, dollar amounts, merchant names, account balances, `SecretStr` values, SMTP credentials, or rendered email/CSV bodies to Python loggers, CloudWatch, or CI output. Log only non-sensitive metadata (advisor name, job name, month key, turn count, status/error class).
9. **Graceful LLM Fallback:** If an AI job (`monthly_report`) fails due to LLM timeout, HTTP error, or exceeding `MAX_TOOL_TURNS = 10`, log an `ERROR` (for CloudWatch alerting) and fall back to sending a deterministic HTML summary report (plus CSV attachments when applicable).

## Adding a New `AdvisorPlugin`

Future periodic advisors (such as a monthly `credit_card_offers` scraper/advisor) plug into the shared core without modifying the runner, LLM adapters, or email sender:

1. **Create a package:** Add `advisor_subscription/advisors/<advisor_name>/` with `plugin.py` (plus domain modules, `SKILL.md` if AI-backed, `tools.py`, and `templates.py`).
2. **Implement `AdvisorPlugin`:** Define a class with `name: str` and `run(self, job: str, ctx: RuntimeContext, target_month: str | None = None) -> EmailPayload`. Keep deterministic jobs free of LLM calls and give AI-backed jobs a deterministic fallback `EmailPayload` on LLM errors.
3. **Define isolated tools:** Expose domain operations as `ToolSpec` definitions with explicit JSON schemas and sanitized, PII-free dictionary outputs. Do not import vendor LLM SDKs.
4. **Register the plugin:** Add the new plugin instance inside `build_default_registry()` in `advisor_subscription/advisors/__init__.py`.
5. **Verify locally & test:** Add unit tests under `tests/unit/advisors/<advisor_name>/` covering deterministic math, tool outputs, fallback behavior, and PII/log redaction, then preview output locally via `uv run advisor preview` without sending emails.
6. **Schedule (only if approved):** Add an EventBridge Scheduler rule targeting `lambda-home-advisor-subscription` with payload `{"advisor": "<advisor_name>", "job": "<job_name>"}` after user approval for infrastructure changes.
