# AdvisorSubscription Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build `AdvisorSubscription`, an extensible, AI-provider-independent personal advisor platform on AWS Lambda (`lambda-home-advisor-subscription`, `ca-central-1`) with its first advisor (`expense_report`) delivering monthly CAD expense/hygiene analysis, pre-quarter-end balance reminders, quarterly balance reconciliations, and half-year/year-end $50,000 CAD savings goal reviews + CSV exports via dedicated sender-only Gmail SMTP.

**Architecture:** A plugin-based Python 3.14 application where EventBridge Scheduler (10:00 AM `America/Toronto`) or a local preview-only CLI invokes `AdvisorPlugin` modules through a single router. Deterministic jobs (`quarter_reminder`) emit templated emails directly, while AI jobs (`monthly_report`) run a portable `SKILL.md` playbook through a bounded tool-calling loop (`SkillRunner`) over normalized `LLMProvider` HTTP adapters (`gemini`, `anthropic`, `openai`, 120s HTTP timeout) backed by database-enforced read-only MongoDB CAD queries, exact Python financial calculators, and a deterministic fallback email if the LLM fails.

**Tech Stack:** Python `>=3.14`, `uv`, `pydantic>=2.10`, `pydantic-settings>=2.0`, `pymongo>=4.6`, `httpx>=0.28`, `markdown>=3.7`, Python stdlib `smtplib`/`email`/`csv`, `boto3` (Lambda runtime + `dev` extra, lazily imported only when `USE_SSM=true`), `pytest`, `moto[ssm]`, `ruff`, GitHub Actions OIDC + AWS Lambda (`ca-central-1`, `600s` timeout).

**Spec:** `docs/superpowers/specs/2026-12-29-advisor-subscription-design.md`

## Global Constraints

- Python `>=3.14` managed exclusively with `uv` (`uv sync`, `uv run`, `uvx ruff`); never use `pip` or bare `python`.
- Prefix all shell commands with `rtk`; do not run `git commit` or `git push` unless explicitly requested by the user in the active session.
- Ruff style matching `LambdaApps`: 4-space indentation, single quotes, 150-character line length, isort enabled.
- AWS region `ca-central-1`, Lambda function `lambda-home-advisor-subscription` (`600s` timeout, `512 MB`), `httpx` LLM client timeout `120s`.
- All calendar month, quarter, and year boundaries evaluated in `America/Toronto` (`zoneinfo.ZoneInfo('America/Toronto')`) and converted to `timezone.utc` before querying MongoDB.
- Strict CAD-only expense filter on every `db.expense` query: `{'$or': [{'currency': 'CAD'}, {'currency': {'$exists': False}}]}`; ignore `db.reports` and `rmb_balance`.
- Strip `_id`, `receipt_id`, and `postal_code` before any transaction row can reach `ToolSpec` outputs or `LLMProvider`.
- Enforce read-only MongoDB access in code (`ReadOnlyMongoStore` exposes zero write/update/delete methods) on top of the dedicated MongoDB Atlas M0 read-only user.
- Zero vendor LLM SDK imports (`google.genai`, `anthropic`, `openai`) inside `advisor_subscription/advisors/`; all vendor wire formats stay isolated in `advisor_subscription/core/llm/`.
- Never log raw transaction rows, dollar amounts, merchant names, balances, SMTP passwords, or rendered email/CSV bodies in CloudWatch / Python logger output.

## Review Focus

1. **Late-evening `America/Toronto` transactions rolling into next UTC day:** A transaction at `2026-03-31 22:30:00` Toronto time is stored in MongoDB as `2026-04-01T02:30:00Z`; month/quarter UTC bounds must cover local `00:00:00` through `23:59:59.999999` `America/Toronto`. *(Tested in Task 2)*
2. **Legacy MongoDB records (naive UTC datetimes, missing optional fields) & missing `cash` doc:** PyMongo returns offset-naive UTC `datetime`s by default, legacy records omit `currency`/`recurring_payment`, and `db.cash` may have no balance doc yet; `ReadOnlyMongoStore` must normalize datetimes to `timezone.utc`, default `currency='CAD'`/`recurring_payment=False`, and return an empty `CashStatus` cleanly. *(Tested in Task 2)*
3. **Biweekly 2-earner salary math, zero-earning months & net-credit refunds:** Two biweekly earners get 4–6 paychecks/month; 4 `Salary` credits must never trigger `missing_expected_salary`, a flipped `Salary` `Debit` must not double-trigger `missing_expected_salary`, `Net Earnings == 0` must yield `net_savings_rate=None`, and net-credit refunds must reduce `net_living_spending`. *(Tested in Task 3)*
4. **Fixed quarter-end balance window during historical previews & missed-quarter catch-up:** Quarter-end closing window `[Q_end - 2d 00:00 ET, Q_end + 1d 10:00 AM ET]` must NEVER stretch to `datetime.now()` (so previewing Q2 in October never grabs Sep 30), while a logged Q2 balance with a missed Q1 balance must catch up cleanly from `Jan 1, 2026` with `missed_prior_quarter=True`. *(Tested in Task 4)*
5. **Runaway LLM tool calls, LLM failure fallback & PII log redaction:** Exceeding `MAX_TOOL_TURNS = 10` raises `RunnerTurnLimitError` without logging financial payloads, and any LLM/runner failure during `monthly_report` still returns a deterministic fallback `EmailPayload` (with CSV on H1/Year-End) while logging an `ERROR` for CloudWatch alerting. *(Tested in Tasks 6 & 8)*

---

## Planned File Map

- `pyproject.toml` — Package metadata (`advisor-subscription`), dependencies, `advisor` CLI script entry, pytest & Ruff config.
- `AGENTS.md` — Repo instructions, test/lint commands, security & read-only invariants.
- `.gitignore` — `.venv/`, `dist/`, `.env`, `__pycache__/`, `.pytest_cache/`, `.ruff_cache/`.
- `advisor_subscription/core/config.py` — `AdvisorSettings` (`pydantic-settings`) + lazy AWS SSM `SecureString` overlay (`mongo_ro_uri`, `llm_api_key`, `smtp_app_password`).
- `advisor_subscription/core/plugin.py` — `EmailAttachment`, `EmailPayload`, `RuntimeContext`, `AdvisorPlugin` protocol, `PluginRegistry`.
- `advisor_subscription/core/llm/base.py` — `ToolSpec`, `ToolCall`, `ToolResult`, `LLMResponse`, `LLMProvider` protocol.
- `advisor_subscription/core/llm/gemini.py` — `GeminiProvider` (`httpx`, 120s timeout, Gemini `generateContent` with function calling).
- `advisor_subscription/core/llm/anthropic.py` — `AnthropicProvider` (`httpx`, 120s timeout, `/v1/messages` tool use).
- `advisor_subscription/core/llm/openai_compat.py` — `OpenAICompatProvider` (`httpx`, 120s timeout, `/v1/chat/completions` tool calls).
- `advisor_subscription/core/llm/factory.py` — `create_llm_provider(settings: AdvisorSettings, http_client: httpx.Client | None = None) -> LLMProvider`.
- `advisor_subscription/core/runner.py` — `load_skill_markdown(path)` + `SkillRunner` (`MAX_TOOL_TURNS = 10`, redacted logging).
- `advisor_subscription/core/email.py` — `EmailSender` protocol, Markdown-to-HTML renderer, and `GmailSMTPSender` (`smtplib.SMTP_SSL('smtp.gmail.com', 465)` with MIME + CSV attachments).
- `advisor_subscription/advisors/expense_report/dates.py` — `America/Toronto` calendar & fixed period-boundary UTC window math.
- `advisor_subscription/advisors/expense_report/mongo_ro.py` — `CadExpense`, `BalanceSnapshot`, `ScheduleRecord`, `CashStatus`, and `ReadOnlyMongoStore`.
- `advisor_subscription/advisors/expense_report/calculators.py` — Pure-Python overview, MoM/YoY/6m comparison, biweekly salary/schedule/duplicate hygiene audit, quarterly reconciliation, and $50K goal calculators.
- `advisor_subscription/advisors/expense_report/tools.py` — Builds the 6 read-only `ToolSpec` definitions with explicit JSON schemas.
- `advisor_subscription/advisors/expense_report/templates.py` — Deterministic quarter reminder, deterministic LLM-fallback report, CSV builder with formula-injection escaping, and report subject builder.
- `advisor_subscription/advisors/expense_report/SKILL.md` — Portable financial analyst playbook.
- `advisor_subscription/advisors/expense_report/plugin.py` — `ExpenseReportAdvisor` (`monthly_report` with LLM fallback + H1/Year-End CSV, `quarter_reminder`).
- `advisor_subscription/advisors/__init__.py` — `build_default_registry()` registering `ExpenseReportAdvisor`.
- `advisor_subscription/handler.py` — AWS Lambda `handler(event, context)` (the only entrypoint that sends email via `GmailSMTPSender`).
- `advisor_subscription/cli.py` — Local preview-only CLI (`uv run advisor preview ...` — writes HTML + CSV previews locally, never touches SMTP).
- `.github/workflows/deploy.yml` — Unit tests, Ruff lint, zero-layer `uv` bundle, and AWS Lambda OIDC deploy to `lambda-home-advisor-subscription`.
- `README.md` — Concise repo overview, architecture summary, and local CLI commands.
- `docs/guides/setup-guide.md` — Click-by-click setup guide (MongoDB Atlas M0 read-only user, Gemini billed API key, dedicated sender Gmail + App Password, AWS SSM Parameter Store, Lambda + IAM role, CloudWatch Alarm, GitHub OIDC trust policy, 3 EventBridge schedules).

---

### Task 1: Project Scaffolding, Settings & Lazy SSM Secret Loader

**Files:**
- Create: `pyproject.toml`
- Create: `.gitignore`
- Create: `AGENTS.md`
- Create: `advisor_subscription/__init__.py`
- Create: `advisor_subscription/core/__init__.py`
- Create: `advisor_subscription/core/config.py`
- Test: `tests/unit/core/test_config.py`

**Interfaces:**
- Consumes: Env vars (`LLM_PROVIDER`, `LLM_MODEL`, `LLM_API_KEY`, `LLM_HTTP_TIMEOUT_SECONDS=120.0`, `MONGO_RO_URI`, `MONGO_DATABASE='homeapp'`, `SMTP_SENDER_EMAIL`, `SMTP_APP_PASSWORD`, `SMTP_HOST='smtp.gmail.com'`, `SMTP_PORT=465`, `RECIPIENT_EMAILS`, `ANNUAL_SAVINGS_GOAL_CAD=50000.0`, `EXPECTED_MIN_MONTHLY_PAYCHECKS=4`, `TIMEZONE='America/Toronto'`, `AWS_REGION='ca-central-1'`, `USE_SSM=False`, `SSM_PREFIX='/advisor-subscription'`), plus lazy `import boto3` only when `use_ssm=True`.
- Produces:
  - `class AdvisorSettings(BaseSettings)` with `.recipient_list: list[str]`
  - `@lru_cache def get_settings() -> AdvisorSettings`

- [ ] **Step 1: Scaffold `pyproject.toml`, `.gitignore`, `AGENTS.md`, package `__init__.py` files, and write failing settings tests**

In `pyproject.toml`, set `requires-python = ">=3.14"`, runtime dependencies `["pydantic>=2.10.0", "pydantic-settings>=2.0.0", "pymongo>=4.6.0", "httpx>=0.28.0", "markdown>=3.7"]`, optional `dev = ["pytest>=8.0.0", "pytest-cov>=4.1.0", "pytest-mock>=3.12.0", "moto[ssm]>=5.0.0", "boto3>=1.34.0"]`, `[project.scripts] advisor = "advisor_subscription.cli:main"`, and `[tool.ruff]` (`line-length = 150`, `indent-width = 4`, `target-version = "py314"`, `quote-style = "single"`).

In `tests/unit/core/test_config.py`:
```python
import boto3
from moto import mock_aws

from advisor_subscription.core.config import get_settings


def test_settings_from_env_parses_recipients_and_defaults(monkeypatch):
    get_settings.cache_clear()
    monkeypatch.setenv('MONGO_RO_URI', 'mongodb+srv://ro:secret@cluster.mongodb.net/homeapp')
    monkeypatch.setenv('LLM_API_KEY', 'test-gemini-key')
    monkeypatch.setenv('SMTP_SENDER_EMAIL', 'bot.advisor@gmail.com')
    monkeypatch.setenv('SMTP_APP_PASSWORD', 'abcd efgh ijkl mnop')
    monkeypatch.setenv('RECIPIENT_EMAILS', 'husband@gmail.com, wife@gmail.com ')
    monkeypatch.setenv('USE_SSM', 'false')

    settings = get_settings()
    assert settings.llm_provider == 'gemini'
    assert settings.llm_model == 'gemini-2.5-pro'
    assert settings.llm_http_timeout_seconds == 120.0
    assert settings.annual_savings_goal_cad == 50000.0
    assert settings.expected_min_monthly_paychecks == 4
    assert settings.timezone == 'America/Toronto'
    assert settings.aws_region == 'ca-central-1'
    assert settings.smtp_host == 'smtp.gmail.com'
    assert settings.smtp_port == 465
    assert settings.recipient_list == ['husband@gmail.com', 'wife@gmail.com']
    assert settings.mongo_ro_uri.get_secret_value().startswith('mongodb+srv://ro:')
    assert settings.smtp_app_password.get_secret_value() == 'abcd efgh ijkl mnop'


@mock_aws
def test_settings_loads_three_secrets_from_ssm_when_enabled(monkeypatch):
    get_settings.cache_clear()
    ssm = boto3.client('ssm', region_name='ca-central-1')
    ssm.put_parameter(Name='/advisor-subscription/mongo_ro_uri', Value='mongodb+srv://ssm_ro:pw@host/homeapp', Type='SecureString')
    ssm.put_parameter(Name='/advisor-subscription/llm_api_key', Value='ssm-gemini-key', Type='SecureString')
    ssm.put_parameter(Name='/advisor-subscription/smtp_app_password', Value='ssm-app-pw', Type='SecureString')

    monkeypatch.setenv('USE_SSM', 'true')
    monkeypatch.setenv('SSM_PREFIX', '/advisor-subscription')
    monkeypatch.setenv('SMTP_SENDER_EMAIL', 'bot.advisor@gmail.com')
    monkeypatch.setenv('RECIPIENT_EMAILS', 'a@gmail.com,b@gmail.com')
    for var in ('MONGO_RO_URI', 'LLM_API_KEY', 'SMTP_APP_PASSWORD'):
        monkeypatch.delenv(var, raising=False)

    settings = get_settings()
    assert settings.mongo_ro_uri.get_secret_value() == 'mongodb+srv://ssm_ro:pw@host/homeapp'
    assert settings.llm_api_key.get_secret_value() == 'ssm-gemini-key'
    assert settings.smtp_app_password.get_secret_value() == 'ssm-app-pw'
```

- [ ] **Step 2: Sync `uv` environment and run tests to verify failure**

Run: `rtk uv sync --all-extras && rtk uv run pytest tests/unit/core/test_config.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'advisor_subscription.core.config'`

- [ ] **Step 3: Implement `AdvisorSettings` and `get_settings()` in `advisor_subscription/core/config.py`**

Import `boto3` lazily inside `get_settings()` only when `settings.use_ssm` is `True` (so local CLI preview runs without needing `boto3` or AWS credentials). Overlay `/advisor-subscription/mongo_ro_uri`, `/advisor-subscription/llm_api_key`, and `/advisor-subscription/smtp_app_password` when `use_ssm=True`.

- [ ] **Step 4: Run tests and Ruff check**

Run: `rtk uv run pytest tests/unit/core/test_config.py -v && rtk uvx ruff check advisor_subscription tests`
Expected: PASS (2 passed) and zero Ruff errors.

- [ ] **Step 5: Commit checkpoint (only if user requested commits; otherwise leave uncommitted per global rules)**

---

### Task 2: `America/Toronto` Calendar Bounds & Read-Only CAD MongoDB Store

**Files:**
- Create: `advisor_subscription/advisors/__init__.py`
- Create: `advisor_subscription/advisors/expense_report/__init__.py`
- Create: `advisor_subscription/advisors/expense_report/dates.py`
- Create: `advisor_subscription/advisors/expense_report/mongo_ro.py`
- Test: `tests/unit/advisors/expense_report/test_dates_and_mongo_ro.py`

**Interfaces:**
- Consumes: `pymongo.database.Database` (or `MongoClient` built from `AdvisorSettings`).
- Produces:
  - `month_utc_bounds(month: str, tz_name: str = 'America/Toronto') -> tuple[datetime, datetime]`
  - `previous_completed_month(now_utc: datetime, tz_name: str = 'America/Toronto') -> str`
  - `trailing_month_keys(month: str, count: int) -> list[str]`
  - `same_month_last_year(month: str) -> str`
  - `quarter_closing_window_utc(quarter_end_month: str, tz_name: str = 'America/Toronto') -> tuple[datetime, datetime, datetime]` — fixed to `[Q_end - 2 days 00:00 ET, Q_end + 1 day 10:00:00 ET]`, completely independent of `datetime.now()`; returns `(window_start_utc, window_end_utc, target_quarter_end_utc)`.
  - `year_start_baseline_window_utc(year: int, tz_name: str = 'America/Toronto') -> tuple[datetime, datetime, datetime]` — returns `(dec29_utc, jan5_end_utc, jan1_midnight_utc)`.
  - `@dataclass(frozen=True)` value types (supporting positional & keyword construction):
    - `CadExpense(amount: float, category: str, transaction_type: str, created_at: datetime, merchant: str | None, description: str | None, recurring_payment: bool)` — excludes `_id`, `receipt_id`, `postal_code`.
    - `BalanceSnapshot(cad_balance: float, record_time: datetime, note: str | None)`
    - `ScheduleRecord(name: str, amount: float, transaction_type: str, category: str, merchant: str | None, frequency: str, monthly_dates: list[int] | None, start_date: datetime, end_date: datetime | None)`
    - `CashStatus(balance: float, last_updated_date: date | None, recent_transaction_count: int)`
  - `class ReadOnlyMongoStore`:
    - `fetch_cad_expenses(start_utc: datetime, end_utc: datetime) -> list[CadExpense]`
    - `fetch_balances() -> list[BalanceSnapshot]`
    - `fetch_active_cad_schedules(start_utc: datetime, end_utc: datetime) -> list[ScheduleRecord]`
    - `fetch_cash_status() -> CashStatus`

- [ ] **Step 1: Write failing tests covering Toronto DST rollover, fixed quarter window, naive PyMongo datetimes, legacy omitted fields, missing `cash` balance doc, and PII stripping**

In `tests/unit/advisors/expense_report/test_dates_and_mongo_ro.py`:
```python
from datetime import datetime, timezone
from unittest.mock import MagicMock

from advisor_subscription.advisors.expense_report.dates import (
    month_utc_bounds,
    previous_completed_month,
    quarter_closing_window_utc,
    year_start_baseline_window_utc,
)
from advisor_subscription.advisors.expense_report.mongo_ro import ReadOnlyMongoStore


def test_month_utc_bounds_handles_toronto_evening_utc_rollover():
    start_utc, end_utc = month_utc_bounds('2026-03', 'America/Toronto')
    assert start_utc == datetime(2026, 3, 1, 5, 0, 0, tzinfo=timezone.utc)
    late_march_local_in_utc = datetime(2026, 4, 1, 2, 30, 0, tzinfo=timezone.utc)  # Mar 31 22:30 EDT
    april_first_local_in_utc = datetime(2026, 4, 1, 4, 0, 0, tzinfo=timezone.utc)  # Apr 1 00:00 EDT
    assert start_utc <= late_march_local_in_utc <= end_utc
    assert april_first_local_in_utc > end_utc


def test_fixed_quarter_closing_window_and_year_start_window():
    run_utc = datetime(2026, 4, 1, 14, 0, 0, tzinfo=timezone.utc)  # Apr 1 10:00 EDT
    assert previous_completed_month(run_utc, 'America/Toronto') == '2026-03'
    w_start, w_end, target = quarter_closing_window_utc('2026-03', 'America/Toronto')
    assert w_start == datetime(2026, 3, 29, 4, 0, 0, tzinfo=timezone.utc)
    assert w_end == datetime(2026, 4, 1, 14, 0, 0, tzinfo=timezone.utc)  # Always Apr 1 10:00 AM EDT
    y_start, y_end, jan1 = year_start_baseline_window_utc(2026, 'America/Toronto')
    jan1_2026_utc = datetime(2026, 1, 1, 5, 0, 0, tzinfo=timezone.utc)
    assert y_start <= jan1_2026_utc <= y_end
    assert jan1 == jan1_2026_utc


def test_fetch_cad_expenses_normalizes_naive_datetimes_and_handles_missing_cash_doc():
    mock_db = MagicMock()
    mock_db.expense.find.return_value.sort.return_value = [
        {
            '_id': '65f0001',
            'amount': 85.4,
            'category': 'Groceries',
            'transaction_type': 'Debit',
            'created_at': datetime(2026, 3, 15, 18, 0, 0),  # Naive UTC from PyMongo
            'merchant': 'Costco',
            'postal_code': 'M5V 2H1',
            'receipt_id': 'rcpt_99',
        }
    ]
    mock_db.cash.find_one.return_value = None
    mock_db.cash.count_documents.return_value = 0

    store = ReadOnlyMongoStore(mock_db)
    start_utc, end_utc = month_utc_bounds('2026-03')
    rows = store.fetch_cad_expenses(start_utc, end_utc)
    cash = store.fetch_cash_status()

    query_passed = mock_db.expense.find.call_args[0][0]
    assert {'$or': [{'currency': 'CAD'}, {'currency': {'$exists': False}}]} in query_passed['$and']
    assert len(rows) == 1
    assert rows[0].created_at == datetime(2026, 3, 15, 18, 0, 0, tzinfo=timezone.utc)
    assert rows[0].recurring_payment is False
    assert not hasattr(rows[0], 'postal_code')
    assert not hasattr(rows[0], 'receipt_id')
    assert cash.balance == 0.0
    assert cash.last_updated_date is None
    assert cash.recent_transaction_count == 0
```

- [ ] **Step 2: Run pytest to verify failure**

Run: `rtk uv run pytest tests/unit/advisors/expense_report/test_dates_and_mongo_ro.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `dates.py` and `mongo_ro.py`**

In `dates.py`, compute `quarter_closing_window_utc` strictly from `quarter_end_month` (`[Q_end - 2 days 00:00 ET, Q_end + 1 day 10:00 AM ET]`). In `mongo_ro.py`, normalize naive datetimes to `timezone.utc`, include `merchant` on `ScheduleRecord`, handle `db.cash.find_one(...) is None` gracefully, ignore `rmb_balance`, and expose zero mutation methods.

- [ ] **Step 4: Run pytest and Ruff**

Run: `rtk uv run pytest tests/unit/advisors/expense_report/test_dates_and_mongo_ro.py -v && rtk uvx ruff check advisor_subscription tests`
Expected: PASS (3 passed) and zero Ruff warnings.

- [ ] **Step 5: Commit checkpoint (only if user requested commits)**

---

### Task 3: Monthly Overview, Category Comparisons & Logging-Hygiene Calculators

**Files:**
- Create: `advisor_subscription/advisors/expense_report/calculators.py`
- Test: `tests/unit/advisors/expense_report/test_calculators_monthly.py`

**Interfaces:**
- Consumes: `CadExpense`, `ScheduleRecord`, `CashStatus` from `mongo_ro.py`.
- Produces:
  - `compute_monthly_overview(month: str, expenses: list[CadExpense]) -> dict`
  - `compute_category_comparisons(month: str, expenses_by_month: dict[str, list[CadExpense]]) -> dict`
  - `expected_schedule_occurrences(schedule: ScheduleRecord, month: str) -> int`
  - `audit_logging_and_hygiene(month: str, month_expenses: list[CadExpense], schedules: list[ScheduleRecord], cash: CashStatus, as_of_date: date, expected_min_monthly_paychecks: int = 4) -> dict`

- [ ] **Step 1: Write failing tests for overview math (including zero-earning & refund edge cases), MoM/YoY/6m baselines, biweekly 4-paycheck salary rules (no double-flagging flipped Debit), schedule occurrence matching, and refined 48h duplicate detection**

In `tests/unit/advisors/expense_report/test_calculators_monthly.py`:
```python
from datetime import date, datetime, timezone

from advisor_subscription.advisors.expense_report.calculators import (
    audit_logging_and_hygiene,
    compute_category_comparisons,
    compute_monthly_overview,
    expected_schedule_occurrences,
)
from advisor_subscription.advisors.expense_report.mongo_ro import CadExpense, CashStatus, ScheduleRecord


def _exp(amount: float, category: str, txn_type: str = 'Debit', day: int = 10, recurring: bool = False, merchant: str | None = None) -> CadExpense:
    return CadExpense(
        amount=amount,
        category=category,
        transaction_type=txn_type,
        created_at=datetime(2026, 3, day, 15, 0, tzinfo=timezone.utc),
        merchant=merchant,
        description=None,
        recurring_payment=recurring,
    )


def test_monthly_overview_separates_investment_windfalls_and_fixed_vs_discretionary():
    expenses = [
        _exp(6000.0, 'Salary', 'Credit', day=15),
        _exp(500.0, 'Tax Return', 'Credit', day=20),
        _exp(2000.0, 'Housing', 'Debit', day=1, recurring=True),
        _exp(400.0, 'Dine Out', 'Debit', day=12, recurring=False),
        _exp(1500.0, 'Investment', 'Debit', day=25, recurring=False),
    ]
    res = compute_monthly_overview('2026-03', expenses)
    assert res['regular_earnings_cad'] == 6000.0
    assert res['windfall_earnings_cad'] == 500.0
    assert res['net_earnings_cad'] == 6500.0
    assert res['net_living_spending_cad'] == 2400.0
    assert res['net_investment_cad'] == 1500.0
    assert res['fixed_spending_cad'] == 2000.0
    assert res['discretionary_spending_cad'] == 400.0
    assert res['net_cash_saved_cad'] == 4100.0
    assert round(res['net_savings_rate'], 4) == round(4100.0 / 6500.0, 4)


def test_monthly_overview_zero_earnings_and_net_refund_category():
    expenses = [_exp(300.0, 'Groceries', 'Debit'), _exp(500.0, 'Travel', 'Credit')]
    res = compute_monthly_overview('2026-03', expenses)
    assert res['net_earnings_cad'] == 0.0
    assert res['net_savings_rate'] is None
    assert res['net_living_spending_cad'] == -200.0


def test_audit_biweekly_salary_does_not_false_alarm_on_4_paychecks_or_double_flag_flipped_debit():
    # 3 Credit + 1 flipped Debit = 4 salary entries total -> flag flipped_earning_debit ONLY, NOT missing_expected_salary
    month_expenses = [
        _exp(3100.0, 'Salary', 'Credit', day=6, merchant='EmployerA'),
        _exp(3100.0, 'Salary', 'Credit', day=6, merchant='EmployerB'),  # Same day & amount: must NOT flag duplicate!
        _exp(3150.0, 'Salary', 'Credit', day=20, merchant='EmployerA'),
        _exp(3100.0, 'Salary', 'Debit', day=20, merchant='EmployerB'),  # Flipped!
        _exp(65.0, 'Dine Out', 'Debit', day=10, merchant='SushiA'),
        _exp(65.0, 'Dine Out', 'Debit', day=11, merchant='SushiB'),  # Different merchant -> NOT duplicate
        _exp(65.0, 'Dine Out', 'Debit', day=11, merchant='SushiA'),  # Same merchant within 48h -> duplicate!
    ]
    schedules = [
        ScheduleRecord('Internet', 80.0, 'Debit', 'Utilities', 'Bell', 'Monthly', [5], datetime(2026, 1, 1, tzinfo=timezone.utc), None),
        ScheduleRecord('Gym', 50.0, 'Debit', 'Entertainment', 'GoodLife', 'Biweekly', None, datetime(2026, 3, 2, tzinfo=timezone.utc), None),
    ]
    # Mar 2, Mar 16, Mar 30 => 3 expected biweekly occurrences; 0 logged -> missed_payment_schedule
    assert expected_schedule_occurrences(schedules[1], '2026-03') == 3

    cash = CashStatus(balance=120.0, last_updated_date=date(2025, 12, 1), recent_transaction_count=0)
    audit = audit_logging_and_hygiene('2026-03', month_expenses, schedules, cash, date(2026, 4, 1))
    issue_types = {i['type'] for i in audit['issues']}
    assert 'flipped_earning_debit' in issue_types
    assert 'missing_expected_salary' not in issue_types
    assert 'missed_payment_schedule' in issue_types
    assert 'suspected_duplicate' in issue_types
    assert 'stale_cash_balance' in issue_types


def test_audit_flags_missing_salary_when_under_4_total_entries():
    month_expenses = [_exp(3100.0, 'Salary', 'Credit', day=6), _exp(3100.0, 'Salary', 'Credit', day=20)]
    cash = CashStatus(balance=0.0, last_updated_date=None, recent_transaction_count=0)
    audit = audit_logging_and_hygiene('2026-03', month_expenses, [], cash, date(2026, 4, 1))
    assert any(i['type'] == 'missing_expected_salary' for i in audit['issues'])


def test_category_comparisons_computes_mom_yoy_and_6m_average():
    by_month = {
        '2026-03': [_exp(600.0, 'Dine Out')],
        '2026-02': [_exp(400.0, 'Dine Out')],
        '2026-01': [_exp(300.0, 'Dine Out')],
        '2025-12': [_exp(300.0, 'Dine Out')],
        '2025-11': [_exp(300.0, 'Dine Out')],
        '2025-10': [_exp(200.0, 'Dine Out')],
        '2025-09': [_exp(300.0, 'Dine Out')],
        '2025-03': [_exp(250.0, 'Dine Out')],
    }
    comp = compute_category_comparisons('2026-03', by_month)
    dine = comp['categories']['Dine Out']
    assert dine['current_net_cad'] == 600.0
    assert dine['mom_delta_cad'] == 200.0
    assert dine['yoy_delta_cad'] == 350.0
    assert dine['rolling_6m_avg_cad'] == 300.0
    assert dine['rolling_6m_delta_cad'] == 300.0
```

- [ ] **Step 2: Run pytest to verify failure**

Run: `rtk uv run pytest tests/unit/advisors/expense_report/test_calculators_monthly.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `compute_monthly_overview`, `compute_category_comparisons`, `expected_schedule_occurrences`, and `audit_logging_and_hygiene` in `calculators.py`**

Implement `expected_schedule_occurrences` using the exact `LambdaApps` `Weekly` (every 7d from `start_date`), `Biweekly` (every 14d from `start_date`), and `Monthly` (`monthly_dates`) rules bounded by `start_date` and optional `end_date`. Match schedules against `month_expenses` where `recurring_payment is True`, `category`, `transaction_type`, and `amount` match (plus `merchant` when `schedule.merchant` is non-empty).

- [ ] **Step 4: Run pytest and Ruff**

Run: `rtk uv run pytest tests/unit/advisors/expense_report/test_calculators_monthly.py -v && rtk uvx ruff check advisor_subscription tests`
Expected: PASS (5 passed) and zero lint issues.

- [ ] **Step 5: Commit checkpoint (only if user requested commits)**

---

### Task 4: Quarterly Balance Reconciliation & $50K Annual Savings Goal Calculators

**Files:**
- Modify: `advisor_subscription/advisors/expense_report/calculators.py`
- Test: `tests/unit/advisors/expense_report/test_calculators_reconciliation_and_goal.py`

**Interfaces:**
- Consumes: `CadExpense`, `BalanceSnapshot` from `mongo_ro.py`; `quarter_closing_window_utc`, `year_start_baseline_window_utc` from `dates.py`.
- Produces:
  - `compute_quarterly_reconciliation(quarter_end_month: str, balances: list[BalanceSnapshot], fetch_expenses_fn: Callable[[datetime, datetime], list[CadExpense]], tz_name: str = 'America/Toronto') -> dict`
  - `compute_annual_savings_goal(as_of_month: str, ytd_expenses: list[CadExpense], balances: list[BalanceSnapshot], annual_goal_cad: float = 50000.0, tz_name: str = 'America/Toronto') -> dict`

- [ ] **Step 1: Write failing tests proving fixed quarter window (previewing Q2 in October ignores Sep 30), missed-prior-quarter catch-up from `Jan 1, 2026`, and $50K goal math**

In `tests/unit/advisors/expense_report/test_calculators_reconciliation_and_goal.py`:
```python
from datetime import datetime, timezone

from advisor_subscription.advisors.expense_report.calculators import (
    compute_annual_savings_goal,
    compute_quarterly_reconciliation,
)
from advisor_subscription.advisors.expense_report.mongo_ro import BalanceSnapshot, CadExpense


def test_quarterly_reconciliation_ignores_later_quarter_balance_and_catches_up_missed_prior_quarter():
    jan1 = BalanceSnapshot(20000.0, datetime(2026, 1, 1, 14, 0, tzinfo=timezone.utc), 'Start of 2026')
    sep30 = BalanceSnapshot(31000.0, datetime(2026, 9, 30, 22, 0, tzinfo=timezone.utc), 'Q3 close')

    # Previewing Q2 (2026-06) when Q2 was never logged, even though Sep 30 exists -> MUST return balance_found=False!
    q2_missing = compute_quarterly_reconciliation('2026-06', [sep30, jan1], lambda s, e: [])
    assert q2_missing['balance_found'] is False

    # Q2 logged on Jul 1 at 9:00 AM EDT (before 10:00 AM EDT cutoff), with Q1 missed -> reconciles Jan 1 -> Jul 1
    jul1 = BalanceSnapshot(26500.0, datetime(2026, 7, 1, 13, 0, tzinfo=timezone.utc), 'Mid-year balance')
    txns = [
        CadExpense(30000.0, 'Salary', 'Credit', datetime(2026, 3, 15, tzinfo=timezone.utc), None, None, False),
        CadExpense(15000.0, 'Housing', 'Debit', datetime(2026, 4, 1, tzinfo=timezone.utc), None, None, True),
        CadExpense(10000.0, 'Investment', 'Debit', datetime(2026, 5, 10, tzinfo=timezone.utc), None, None, False),
    ]
    q2_res = compute_quarterly_reconciliation('2026-06', [sep30, jul1, jan1], lambda s, e: txns)

    assert q2_res['balance_found'] is True
    assert q2_res['missed_prior_quarter'] is True
    assert q2_res['expected_cad_balance'] == 25000.0
    assert q2_res['cad_difference'] == 1500.0
    assert q2_res['within_2pct_tolerance'] is False


def test_annual_savings_goal_uses_jan1_bank_baseline_without_double_counting_investment():
    jan1 = BalanceSnapshot(20000.0, datetime(2026, 1, 1, 14, 0, tzinfo=timezone.utc), 'Jan 1 baseline')
    jul1 = BalanceSnapshot(28000.0, datetime(2026, 7, 1, 13, 0, tzinfo=timezone.utc), 'Q2 close')
    ytd_expenses = [
        CadExpense(45000.0, 'Salary', 'Credit', datetime(2026, 3, 15, tzinfo=timezone.utc), None, None, False),
        CadExpense(3000.0, 'Tax Return', 'Credit', datetime(2026, 4, 20, tzinfo=timezone.utc), None, None, False),
        CadExpense(22000.0, 'Housing', 'Debit', datetime(2026, 5, 1, tzinfo=timezone.utc), None, None, True),
        CadExpense(18000.0, 'Investment', 'Debit', datetime(2026, 6, 10, tzinfo=timezone.utc), None, None, False),
    ]
    goal = compute_annual_savings_goal('2026-06', ytd_expenses, [jul1, jan1], annual_goal_cad=50000.0)

    assert goal['used_transaction_fallback'] is False
    assert goal['ytd_net_investment_cad'] == 18000.0
    assert goal['cad_balance_delta'] == 8000.0
    assert goal['ytd_total_saved_cad'] == 26000.0
    assert goal['windfall_earnings_cad'] == 3000.0
    assert goal['goal_progress_pct'] == 52.0
    assert goal['months_remaining'] == 6
    assert goal['required_monthly_run_rate_cad'] == 4000.0


def test_annual_savings_goal_falls_back_to_transaction_estimate_when_closing_balance_missing():
    jan1 = BalanceSnapshot(20000.0, datetime(2026, 1, 1, 14, 0, tzinfo=timezone.utc), 'Jan 1')
    ytd_expenses = [
        CadExpense(40000.0, 'Salary', 'Credit', datetime(2026, 3, 15, tzinfo=timezone.utc), None, None, False),
        CadExpense(15000.0, 'Groceries', 'Debit', datetime(2026, 4, 1, tzinfo=timezone.utc), None, None, False),
        CadExpense(10000.0, 'Investment', 'Debit', datetime(2026, 5, 1, tzinfo=timezone.utc), None, None, False),
    ]
    goal = compute_annual_savings_goal('2026-06', ytd_expenses, [jan1], annual_goal_cad=50000.0)

    assert goal['used_transaction_fallback'] is True
    assert goal['ytd_total_saved_cad'] == 25000.0
```

- [ ] **Step 2: Run pytest to verify failure**

Run: `rtk uv run pytest tests/unit/advisors/expense_report/test_calculators_reconciliation_and_goal.py -v`
Expected: FAIL with `ImportError`

- [ ] **Step 3: Implement `compute_quarterly_reconciliation` and `compute_annual_savings_goal` in `calculators.py`**

Use `quarter_closing_window_utc(quarter_end_month, tz_name)` (fixed to `Q_end`) so historical previews never pick a later quarter's balance. Flag `missed_prior_quarter = (closing.record_time - prev.record_time) > timedelta(days=105)` within the 730-day `expense` TTL window.

- [ ] **Step 4: Run pytest and Ruff**

Run: `rtk uv run pytest tests/unit/advisors/expense_report/ -v && rtk uvx ruff check advisor_subscription tests`
Expected: PASS (all calculator & date/mongo tests green).

- [ ] **Step 5: Commit checkpoint (only if user requested commits)**

---

### Task 5: Provider-Agnostic LLM Adapter Layer (`Gemini`, `Anthropic`, `OpenAI`)

**Files:**
- Create: `advisor_subscription/core/llm/__init__.py`
- Create: `advisor_subscription/core/llm/base.py`
- Create: `advisor_subscription/core/llm/gemini.py`
- Create: `advisor_subscription/core/llm/anthropic.py`
- Create: `advisor_subscription/core/llm/openai_compat.py`
- Create: `advisor_subscription/core/llm/factory.py`
- Test: `tests/unit/core/test_llm_providers.py`

**Interfaces:**
- Consumes: `AdvisorSettings` (`llm_provider`, `llm_model`, `llm_api_key`, `llm_http_timeout_seconds`), `httpx.Client`.
- Produces:
  - `@dataclass(frozen=True) ToolSpec(name: str, description: str, json_schema: dict, handler: Callable[[dict], dict])`
  - `@dataclass(frozen=True) ToolCall(call_id: str, name: str, arguments: dict)`
  - `@dataclass(frozen=True) ToolResult(call_id: str, name: str, output: dict)`
  - `@dataclass(frozen=True) LLMResponse(text: str | None, tool_calls: list[ToolCall], raw_assistant_turn: dict)`
  - `class LLMProvider(Protocol)`:
    - `start_conversation(system_prompt: str, user_prompt: str) -> list[dict]`
    - `generate(messages: list[dict], tools: list[ToolSpec], temperature: float = 0.2) -> LLMResponse`
    - `append_tool_results(messages: list[dict], response: LLMResponse, results: list[ToolResult]) -> list[dict]`
  - `create_llm_provider(settings: AdvisorSettings, http_client: httpx.Client | None = None) -> LLMProvider`

- [ ] **Step 1: Write failing unit tests mocking `httpx.MockTransport` for Gemini, Anthropic, OpenAI, timeout wiring, and factory switching**

In `tests/unit/core/test_llm_providers.py`:
```python
import json
import httpx

from advisor_subscription.core.config import AdvisorSettings
from advisor_subscription.core.llm.base import ToolResult, ToolSpec
from advisor_subscription.core.llm.factory import create_llm_provider
from advisor_subscription.core.llm.gemini import GeminiProvider


def _dummy_tool() -> ToolSpec:
    return ToolSpec(
        name='get_monthly_overview',
        description='Fetch overview',
        json_schema={'type': 'object', 'properties': {'month': {'type': 'string'}}, 'required': ['month']},
        handler=lambda args: {'ok': True},
    )


def test_gemini_provider_translates_tool_calls_thought_parts_and_headers():
    seen_requests: list[httpx.Request] = []
    responses = [
        {
            'candidates': [{
                'content': {
                    'role': 'model',
                    'parts': [
                        {'thought': True, 'text': 'internal reasoning'},
                        {'functionCall': {'name': 'get_monthly_overview', 'args': {'month': '2026-03'}}, 'thoughtSignature': 'sig123'},
                    ],
                }
            }]
        },
        {
            'candidates': [{
                'content': {
                    'role': 'model',
                    'parts': [{'thought': True, 'text': 'hidden'}, {'text': '# March Summary\nAll good.'}],
                }
            }]
        },
    ]

    def handler(req: httpx.Request) -> httpx.Response:
        seen_requests.append(req)
        return httpx.Response(200, json=responses[len(seen_requests) - 1])

    client = httpx.Client(transport=httpx.MockTransport(handler), timeout=120.0)
    provider = GeminiProvider(api_key='secret-key', model='gemini-2.5-pro', http_client=client)
    msgs = provider.start_conversation('You are an analyst.', 'Analyze 2026-03')
    first = provider.generate(msgs, [_dummy_tool()])

    assert seen_requests[0].headers['x-goog-api-key'] == 'secret-key'
    assert 'secret-key' not in str(seen_requests[0].url)
    assert len(first.tool_calls) == 1
    assert first.tool_calls[0].name == 'get_monthly_overview'
    assert first.tool_calls[0].arguments == {'month': '2026-03'}

    msgs = provider.append_tool_results(msgs, first, [ToolResult('call_0', 'get_monthly_overview', {'net_living_spending_cad': 2400.0})])
    second = provider.generate(msgs, [_dummy_tool()])
    assert second.tool_calls == []
    assert second.text == '# March Summary\nAll good.'
    # Confirm thoughtSignature was preserved on assistant turn
    second_body = json.loads(seen_requests[1].content.decode())
    assert second_body['contents'][1]['parts'][1]['thoughtSignature'] == 'sig123'


def test_factory_switches_between_gemini_anthropic_and_openai_with_120s_timeout():
    for name, expected_cls in [('gemini', 'GeminiProvider'), ('anthropic', 'AnthropicProvider'), ('openai', 'OpenAICompatProvider')]:
        settings = AdvisorSettings(
            llm_provider=name,
            llm_model='test-model',
            llm_api_key='k',
            mongo_ro_uri='mongodb://ro',
            smtp_sender_email='bot@gmail.com',
            smtp_app_password='pw',
            recipient_emails='a@gmail.com',
            use_ssm=False,
        )
        provider = create_llm_provider(settings)
        assert type(provider).__name__ == expected_cls
        assert provider.http_client.timeout.read == 120.0
```

- [ ] **Step 2: Run pytest to verify failure**

Run: `rtk uv run pytest tests/unit/core/test_llm_providers.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `base.py`, `gemini.py`, `anthropic.py`, `openai_compat.py`, and `factory.py`**

Configure default `httpx.Client(timeout=settings.llm_http_timeout_seconds)` (`120.0s`) in `create_llm_provider`. In `gemini.py`, pass `x-goog-api-key` header (never query param), preserve `raw_assistant_turn` verbatim (including `thoughtSignature`), and ignore `part.get('thought') is True` when extracting final text. Implement standard tool-calling wire formats for `anthropic.py` (`/v1/messages`, `x-api-key`, `anthropic-version: 2023-06-01`) and `openai_compat.py` (`/v1/chat/completions`, `Authorization: Bearer ...`).

- [ ] **Step 4: Run pytest and Ruff**

Run: `rtk uv run pytest tests/unit/core/test_llm_providers.py -v && rtk uvx ruff check advisor_subscription tests`
Expected: PASS and zero Ruff issues.

- [ ] **Step 5: Commit checkpoint (only if user requested commits)**

---

### Task 6: Bounded `SKILL.md` Runner, Plugin Registry & Redacted Logging

**Files:**
- Create: `advisor_subscription/core/plugin.py`
- Create: `advisor_subscription/core/runner.py`
- Test: `tests/unit/core/test_runner_and_plugin.py`

**Interfaces:**
- Consumes: `LLMProvider`, `ToolSpec`, `ToolResult` from `advisor_subscription.core.llm.base`; `AdvisorSettings` from `config.py`.
- Produces:
  - `@dataclass(frozen=True) EmailAttachment(filename: str, content: bytes, mime_type: str = 'text/csv')`
  - `@dataclass(frozen=True) EmailPayload(subject: str, html_body: str, text_body: str, attachments: tuple[EmailAttachment, ...] = ())`
  - `@dataclass(frozen=True) RuntimeContext(settings: AdvisorSettings, llm: LLMProvider | None, now_utc: datetime)`
  - `class AdvisorPlugin(Protocol)` (`name: str`, `jobs: set[str]`, `execute(job: str, payload: dict, ctx: RuntimeContext) -> EmailPayload`)
  - `class PluginRegistry` (`register(plugin)`, `dispatch(advisor: str, job: str, payload: dict, ctx: RuntimeContext) -> EmailPayload`)
  - `load_skill_markdown(skill_path: Path) -> str`
  - `class RunnerTurnLimitError(RuntimeError)`
  - `class SkillRunner`: `__init__(self, llm: LLMProvider, max_turns: int = 10, temperature: float = 0.2)`, `run(self, skill_markdown: str, user_prompt: str, tools: list[ToolSpec]) -> str`

- [ ] **Step 1: Write failing tests for YAML frontmatter stripping, tool execution, turn-limit enforcement, unknown-tool recovery, and PII log redaction**

In `tests/unit/core/test_runner_and_plugin.py`:
```python
import logging
from pathlib import Path
import pytest

from advisor_subscription.core.llm.base import LLMResponse, ToolCall, ToolSpec
from advisor_subscription.core.runner import RunnerTurnLimitError, SkillRunner, load_skill_markdown


class _FakeLLM:
    def __init__(self, responses: list[LLMResponse]):
        self._responses = list(responses)

    def start_conversation(self, system_prompt: str, user_prompt: str) -> list[dict]:
        return [{'role': 'user', 'content': user_prompt}]

    def generate(self, messages: list[dict], tools: list[ToolSpec], temperature: float = 0.2) -> LLMResponse:
        return self._responses.pop(0)

    def append_tool_results(self, messages: list[dict], response: LLMResponse, results) -> list[dict]:
        return [*messages, {'role': 'tool', 'results': [r.output for r in results]}]


def test_load_skill_markdown_strips_yaml_frontmatter(tmp_path: Path):
    skill = tmp_path / 'SKILL.md'
    skill.write_text('---\nname: test\ndescription: demo\n---\n\n# Analyst Rules\nDo math via tools.\n')
    assert load_skill_markdown(skill) == '# Analyst Rules\nDo math via tools.'


def test_skill_runner_enforces_turn_limit_and_redacts_tool_outputs_from_logs(caplog):
    caplog.set_level(logging.DEBUG)
    tool = ToolSpec(
        name='query_month_transactions',
        description='query',
        json_schema={'type': 'object', 'properties': {}},
        handler=lambda args: {'secret_merchant': 'SensitiveClinic', 'amount': 9876.54},
    )
    llm = _FakeLLM([
        LLMResponse(text=None, tool_calls=[ToolCall('1', 'query_month_transactions', {})], raw_assistant_turn={}),
        LLMResponse(text='# Final Report', tool_calls=[], raw_assistant_turn={}),
    ])
    output = SkillRunner(llm, max_turns=10).run('Rules', 'Run', [tool])
    assert output == '# Final Report'
    assert 'SensitiveClinic' not in caplog.text
    assert '9876.54' not in caplog.text

    infinite_llm = _FakeLLM([
        LLMResponse(text=None, tool_calls=[ToolCall(str(i), 'unknown_tool', {})], raw_assistant_turn={})
        for i in range(4)
    ])
    with pytest.raises(RunnerTurnLimitError):
        SkillRunner(infinite_llm, max_turns=3).run('Rules', 'Run', [tool])
```

- [ ] **Step 2: Run pytest to verify failure**

Run: `rtk uv run pytest tests/unit/core/test_runner_and_plugin.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `plugin.py` and `runner.py`**

Strip leading `---\n...\n---\n` frontmatter in `load_skill_markdown`. In `SkillRunner.run`, execute up to `max_turns` (default `10`); return `{'error': ...}` as `ToolResult` on unknown tool names or `ValueError`/`TypeError`; log only `{turn, tool_name}`.

- [ ] **Step 4: Run pytest and Ruff**

Run: `rtk uv run pytest tests/unit/core/test_runner_and_plugin.py -v && rtk uvx ruff check advisor_subscription tests`
Expected: PASS and zero Ruff issues.

- [ ] **Step 5: Commit checkpoint (only if user requested commits)**

---

### Task 7: Responsive HTML Email Renderer, CSV Builder, Fallback Template & Dedicated Gmail SMTP Sender

**Files:**
- Create: `advisor_subscription/core/email.py`
- Create: `advisor_subscription/advisors/expense_report/templates.py`
- Test: `tests/unit/core/test_email_and_templates.py`

**Interfaces:**
- Consumes: `EmailAttachment`, `EmailPayload` from `advisor_subscription.core.plugin`; `CadExpense` from `mongo_ro.py`; `markdown` library (`tables` extension); Python stdlib `email.message.EmailMessage`, `smtplib.SMTP_SSL`, `csv`.
- Produces:
  - `class EmailSender(Protocol)`: `send(self, payload: EmailPayload, sender: str, recipients: list[str]) -> str`
  - `render_markdown_email(subject: str, title: str, markdown_body: str, attachments: tuple[EmailAttachment, ...] = ()) -> EmailPayload`
  - `class GmailSMTPSender`: `__init__(self, app_password: str, host: str = 'smtp.gmail.com', port: int = 465, timeout: float = 30.0)`, `send(payload, sender, recipients) -> str` (builds MIME `EmailMessage` with `Message-ID`, HTML alternative, and any attachments, logs in via `smtplib.SMTP_SSL(host, port, timeout=timeout)` and sends)
  - `build_quarter_reminder_email(reference_date: date) -> EmailPayload`
  - `build_report_subject(target_month: str, modes: list[str], degraded: bool = False) -> str`
  - `build_fallback_report_markdown(target_month: str, overview: dict, hygiene: dict, reconciliation: dict | None, goal: dict | None) -> str`
  - `build_expenses_csv_attachment(expenses: list[CadExpense], filename: str, tz_name: str = 'America/Toronto') -> EmailAttachment`

- [ ] **Step 1: Write failing tests for Markdown HTML rendering, CSV export with formula-injection escaping, deterministic quarter reminder, fallback report, and mocked `smtplib.SMTP_SSL` delivery with CSV attachment**

In `tests/unit/core/test_email_and_templates.py`:
```python
from datetime import date, datetime, timezone
from email import message_from_bytes
from unittest.mock import MagicMock, patch

from advisor_subscription.advisors.expense_report.mongo_ro import CadExpense
from advisor_subscription.advisors.expense_report.templates import (
    build_expenses_csv_attachment,
    build_fallback_report_markdown,
    build_quarter_reminder_email,
)
from advisor_subscription.core.email import GmailSMTPSender, render_markdown_email


def test_csv_attachment_formats_toronto_dates_and_escapes_formulas():
    rows = [
        CadExpense(42.5, 'Dine Out', 'Debit', datetime(2026, 4, 1, 2, 30, tzinfo=timezone.utc), '=SUM(A1)', '+note', False),
    ]
    att = build_expenses_csv_attachment(rows, 'expenses-2026-H1.csv', 'America/Toronto')
    text = att.content.decode('utf-8-sig')
    assert att.filename == 'expenses-2026-H1.csv'
    assert 'date_et,category,transaction_type,amount_cad,merchant,description,recurring_payment' in text
    assert '2026-03-31' in text  # 2026-04-01T02:30Z == 2026-03-31 22:30 EDT
    assert "'=SUM(A1)" in text
    assert "'+note" in text


def test_quarter_reminder_and_fallback_markdown():
    reminder = build_quarter_reminder_email(date(2026, 3, 30))
    assert 'Q1 2026' in reminder.subject
    assert '2026-03-31' in reminder.text_body

    md = build_fallback_report_markdown(
        '2026-03',
        overview={'net_earnings_cad': 6000.0, 'net_living_spending_cad': 2500.0, 'net_investment_cad': 1500.0, 'net_savings_rate': 0.5833},
        hygiene={'issues': []},
        reconciliation=None,
        goal=None,
    )
    assert 'AI analysis temporarily unavailable' in md
    assert '6,000.00' in md


def test_gmail_smtp_sender_sends_multipart_mime_with_csv_attachment():
    att = build_expenses_csv_attachment([], 'expenses-2026-H1.csv')
    payload = render_markdown_email('Test Subject', 'Monthly Report', '| Cat | CAD |\n|---|---|\n| Food | 100 |', attachments=(att,))
    assert '<table' in payload.html_body

    with patch('advisor_subscription.core.email.smtplib.SMTP_SSL') as mock_smtp_cls:
        mock_server = MagicMock()
        mock_smtp_cls.return_value.__enter__.return_value = mock_server

        sender = GmailSMTPSender(app_password='app-password-16')
        msg_id = sender.send(payload, 'bot@gmail.com', ['husband@gmail.com', 'wife@gmail.com'])

        mock_smtp_cls.assert_called_once_with('smtp.gmail.com', 465, timeout=30.0)
        mock_server.login.assert_called_once_with('bot@gmail.com', 'app-password-16')
        raw_msg = mock_server.send_message.call_args[0][0]
        parsed = message_from_bytes(raw_msg.as_bytes())
        assert parsed['From'] == 'bot@gmail.com'
        assert 'husband@gmail.com' in parsed['To'] and 'wife@gmail.com' in parsed['To']
        filenames = [part.get_filename() for part in parsed.walk() if part.get_filename()]
        assert filenames == ['expenses-2026-H1.csv']
        assert msg_id
```

- [ ] **Step 2: Run pytest to verify failure**

Run: `rtk uv run pytest tests/unit/core/test_email_and_templates.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `core/email.py` and `advisors/expense_report/templates.py`**

Use UTF-8 with BOM (`utf-8-sig`) for Excel/Numbers compatibility in `build_expenses_csv_attachment`, prefixing text cells starting with `=`, `+`, `-`, `@`, `\t`, `\r` with `'`. Wrap Markdown HTML in a clean inline-CSS single-column email template.

- [ ] **Step 4: Run pytest and Ruff**

Run: `rtk uv run pytest tests/unit/core/test_email_and_templates.py -v && rtk uvx ruff check advisor_subscription tests`
Expected: PASS and zero Ruff issues.

- [ ] **Step 5: Commit checkpoint (only if user requested commits)**

---

### Task 8: `ExpenseReportAdvisor` Plugin, 6 Read-Only Tools, LLM Fallback & `SKILL.md`

**Files:**
- Create: `advisor_subscription/advisors/expense_report/tools.py`
- Create: `advisor_subscription/advisors/expense_report/SKILL.md`
- Create: `advisor_subscription/advisors/expense_report/plugin.py`
- Modify: `advisor_subscription/advisors/__init__.py`
- Test: `tests/unit/advisors/expense_report/test_plugin_and_tools.py`

**Interfaces:**
- Consumes: `ReadOnlyMongoStore`, `calculators.py`, `dates.py`, `templates.py`, `SkillRunner`, `load_skill_markdown`, `PluginRegistry`.
- Produces:
  - `build_expense_report_tools(store: ReadOnlyMongoStore, tz_name: str = 'America/Toronto', default_goal_cad: float = 50000.0, expected_min_monthly_paychecks: int = 4) -> list[ToolSpec]` exposing exact tool names & JSON parameter schemas:
    1. `get_monthly_overview`: `{'month': 'YYYY-MM'}` (required: `['month']`)
    2. `get_category_comparisons`: `{'month': 'YYYY-MM'}` (required: `['month']`)
    3. `audit_logging_and_hygiene`: `{'month': 'YYYY-MM'}` (required: `['month']`)
    4. `query_month_transactions`: `{'month': 'YYYY-MM', 'category': optional str, 'sort_by': 'amount_desc'|'date_asc', 'limit': int <= 50}` (required: `['month']`)
    5. `get_quarterly_reconciliation`: `{'quarter_end_month': 'YYYY-MM'}` (required: `['quarter_end_month']`)
    6. `get_annual_savings_goal_progress`: `{'as_of_month': 'YYYY-MM', 'annual_goal_cad': optional number}` (required: `['as_of_month']`)
  - `determine_report_modes(target_month: str) -> list[str]`
  - `class ExpenseReportAdvisor` (`name = 'expense_report'`, `jobs = {'monthly_report', 'quarter_reminder'}`)
  - `build_default_registry(store_factory: Callable[[AdvisorSettings], ReadOnlyMongoStore] | None = None) -> PluginRegistry`

- [ ] **Step 1: Write failing tests covering mode detection, zero-LLM reminder, H1/Year-End CSV attachment, LLM failure fallback email, and zero vendor imports**

In `tests/unit/advisors/expense_report/test_plugin_and_tools.py`:
```python
import ast
from datetime import date, datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock

from advisor_subscription.advisors.expense_report.mongo_ro import BalanceSnapshot, CadExpense, CashStatus
from advisor_subscription.advisors.expense_report.plugin import ExpenseReportAdvisor, determine_report_modes
from advisor_subscription.core.config import AdvisorSettings
from advisor_subscription.core.llm.base import LLMResponse
from advisor_subscription.core.plugin import RuntimeContext


def _ctx(llm=None) -> RuntimeContext:
    settings = AdvisorSettings(
        llm_api_key='k',
        mongo_ro_uri='mongodb://ro',
        smtp_sender_email='bot@gmail.com',
        smtp_app_password='pw',
        recipient_emails='a@gmail.com',
        use_ssm=False,
    )
    return RuntimeContext(settings=settings, llm=llm, now_utc=datetime(2026, 7, 1, 14, 0, tzinfo=timezone.utc))


def _mock_store() -> MagicMock:
    store = MagicMock()
    store.fetch_cad_expenses.return_value = [
        CadExpense(3000.0, 'Salary', 'Credit', datetime(2026, 6, 15, tzinfo=timezone.utc), 'Employer', None, False),
    ]
    store.fetch_balances.return_value = [BalanceSnapshot(20000.0, datetime(2026, 1, 1, 14, 0, tzinfo=timezone.utc), None)]
    store.fetch_active_cad_schedules.return_value = []
    store.fetch_cash_status.return_value = CashStatus(0.0, date(2026, 6, 1), 0)
    return store


def test_determine_report_modes_and_zero_llm_quarter_reminder():
    assert determine_report_modes('2026-02') == ['monthly']
    assert determine_report_modes('2026-03') == ['monthly', 'quarterly_reconciliation']
    assert determine_report_modes('2026-06') == ['monthly', 'quarterly_reconciliation', 'half_year_goal']
    assert determine_report_modes('2026-12') == ['monthly', 'quarterly_reconciliation', 'year_end_goal']

    advisor = ExpenseReportAdvisor(store_factory=lambda _: _mock_store())
    email = advisor.execute('quarter_reminder', {}, _ctx(llm=None))
    assert 'Q' in email.subject and email.attachments == ()


def test_monthly_report_attaches_h1_csv_and_falls_back_cleanly_on_llm_error(caplog):
    class _FailingLLM:
        def start_conversation(self, s, u): return []
        def generate(self, m, t, temperature=0.2): raise RuntimeError('Gemini 503')
        def append_tool_results(self, m, r, res): return m

    advisor = ExpenseReportAdvisor(store_factory=lambda _: _mock_store())
    email = advisor.execute('monthly_report', {'target_month': '2026-06'}, _ctx(llm=_FailingLLM()))
    assert 'AI analysis temporarily unavailable' in email.text_body
    assert [a.filename for a in email.attachments] == ['expenses-2026-H1.csv']
    assert any(rec.levelname == 'ERROR' for rec in caplog.records)

    class _OkLLM:
        def start_conversation(self, s, u): return []
        def generate(self, m, t, temperature=0.2): return LLMResponse('# June Report', [], {})
        def append_tool_results(self, m, r, res): return m

    ok_email = advisor.execute('monthly_report', {'target_month': '2026-02'}, _ctx(llm=_OkLLM()))
    assert ok_email.attachments == ()


def test_expense_report_module_has_zero_vendor_llm_imports():
    advisor_dir = Path('advisor_subscription/advisors/expense_report')
    forbidden = {'google', 'anthropic', 'openai'}
    for py_file in advisor_dir.glob('*.py'):
        tree = ast.parse(py_file.read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not ({alias.name.split('.')[0] for alias in node.names} & forbidden)
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split('.')[0] not in forbidden
```

- [ ] **Step 2: Run pytest to verify failure**

Run: `rtk uv run pytest tests/unit/advisors/expense_report/test_plugin_and_tools.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Author `SKILL.md` and implement `tools.py`, `plugin.py`, and `advisors/__init__.py`**

In `plugin.py`, wrap `SkillRunner.run(...)` in `try/except Exception` so any LLM/network/turn-limit error logs an `ERROR` (without financial data) and renders `build_fallback_report_markdown(...)` while still attaching `expenses-YYYY-H1.csv` (for `-06`) or `expenses-YYYY-full-year.csv` (for `-12`).

- [ ] **Step 4: Run pytest and Ruff**

Run: `rtk uv run pytest tests/unit/advisors/expense_report/test_plugin_and_tools.py -v && rtk uvx ruff check advisor_subscription tests`
Expected: PASS and zero Ruff issues.

- [ ] **Step 5: Commit checkpoint (only if user requested commits)**

---

### Task 9: AWS Lambda Handler, Local Preview CLI, Zero-Layer CI/CD & Setup Guide

**Files:**
- Create: `advisor_subscription/handler.py`
- Create: `advisor_subscription/cli.py`
- Create: `.github/workflows/deploy.yml`
- Create: `README.md`
- Create: `docs/guides/setup-guide.md`
- Test: `tests/unit/test_handler_and_cli.py`

**Interfaces:**
- Consumes: `get_settings()`, `create_llm_provider()`, `build_default_registry()`, `GmailSMTPSender` (`handler.py` only; `cli.py` never imports or invokes `GmailSMTPSender`).
- Produces:
  - `handler(event: dict, context: Any) -> dict` (`{'statusCode': 200, 'body': {'advisor': ..., 'job': ..., 'sent': bool, 'message_id': str | None, 'subject': str, 'attachments': list[str]}}`)
  - `main(argv: list[str] | None = None) -> int` (`uv run advisor preview --advisor expense_report --job monthly_report [--target-month YYYY-MM] [--output path.html]`)

- [ ] **Step 1: Write failing tests for Lambda `handler` (quarter reminder skips LLM, monthly report sends via `GmailSMTPSender`, `dry_run=True` skips SMTP) and `cli.main` (writes HTML + CSV locally, never touches SMTP)**

In `tests/unit/test_handler_and_cli.py`:
```python
from pathlib import Path
from unittest.mock import MagicMock, patch

from advisor_subscription import cli, handler
from advisor_subscription.core.config import AdvisorSettings
from advisor_subscription.core.plugin import EmailAttachment, EmailPayload


def _settings() -> AdvisorSettings:
    return AdvisorSettings(
        llm_api_key='k',
        mongo_ro_uri='mongodb://ro',
        smtp_sender_email='bot@gmail.com',
        smtp_app_password='pw',
        recipient_emails='a@gmail.com,b@gmail.com',
        use_ssm=False,
    )


def test_lambda_handler_sends_email_and_skips_llm_for_quarter_reminder():
    payload = EmailPayload('Q1 Reminder', '<p>Log balance</p>', 'Log balance')
    registry = MagicMock()
    registry.dispatch.return_value = payload

    with (
        patch('advisor_subscription.handler.get_settings', return_value=_settings()),
        patch('advisor_subscription.handler.build_default_registry', return_value=registry),
        patch('advisor_subscription.handler.create_llm_provider') as mock_llm_factory,
        patch('advisor_subscription.handler.GmailSMTPSender') as mock_smtp_cls,
    ):
        mock_smtp_cls.return_value.send.return_value = '<msg-1@gmail.com>'
        res = handler.handler({'advisor': 'expense_report', 'job': 'quarter_reminder'}, None)

    mock_llm_factory.assert_not_called()
    mock_smtp_cls.return_value.send.assert_called_once()
    assert res['statusCode'] == 200
    assert res['body']['sent'] is True
    assert res['body']['message_id'] == '<msg-1@gmail.com>'
    assert 'html_body' not in res['body']


def test_cli_preview_writes_html_and_csv_without_sending_email(tmp_path: Path):
    out_html = tmp_path / 'preview.html'
    att = EmailAttachment('expenses-2026-H1.csv', b'date_et,amount_cad\n2026-06-01,10.00\n')
    payload = EmailPayload('H1 Report', '<h1>H1</h1>', 'H1', attachments=(att,))
    registry = MagicMock()
    registry.dispatch.return_value = payload

    with (
        patch('advisor_subscription.cli.get_settings', return_value=_settings()),
        patch('advisor_subscription.cli.build_default_registry', return_value=registry),
        patch('advisor_subscription.cli.create_llm_provider', return_value=MagicMock()),
        patch('advisor_subscription.core.email.smtplib.SMTP_SSL') as mock_smtp,
    ):
        code = cli.main(['preview', '--advisor', 'expense_report', '--job', 'monthly_report', '--target-month', '2026-06', '--output', str(out_html)])

    assert code == 0
    assert out_html.read_text() == '<h1>H1</h1>'
    assert (tmp_path / 'expenses-2026-H1.csv').exists()
    mock_smtp.assert_not_called()
```

- [ ] **Step 2: Run pytest to verify failure**

Run: `rtk uv run pytest tests/unit/test_handler_and_cli.py -v`
Expected: FAIL with `ModuleNotFoundError`

- [ ] **Step 3: Implement `handler.py`, `cli.py`, `.github/workflows/deploy.yml`, `README.md`, and `docs/guides/setup-guide.md`**

In `.github/workflows/deploy.yml`:
- `test` job: `uv sync --all-extras`, `uv run pytest tests/unit/ -v --cov=advisor_subscription --cov-report=term-missing`, `uvx ruff check advisor_subscription tests`.
- `deploy` job (`ca-central-1`, Python `3.14`, OIDC `secrets.AWS_ROLE_ARN`): bundle locked dependencies into `dist/` using `uv export --frozen --no-dev --no-emit-project -o requirements.txt` + `uv pip install --no-cache --only-binary=:all: --python-platform x86_64-manylinux_2_28 --python-version 3.14 --target dist -r requirements.txt` + `cp -r advisor_subscription dist/`, then deploy to **`lambda-home-advisor-subscription`** (`handler: advisor_subscription.handler.handler`, `x86_64`) via `aws-actions/aws-lambda-deploy@v1` — zero Lambda layers.

In `docs/guides/setup-guide.md`, write a clear, click-by-click guide for first-time AWS SSM/EventBridge setup:
1. Creating the MongoDB Atlas M0 read-only database user (`Only read any database` / `read` on `homeapp`).
2. Creating a billed/credited Google AI Studio Gemini API key (excluding prompts from training).
3. Creating the free dedicated sender-only Gmail account, enabling 2-Step Verification, and generating its 16-character App Password.
4. Storing the 3 `SecureString` parameters in **AWS Systems Manager → Parameter Store** (`ca-central-1`, Standard tier = $0/month): `/advisor-subscription/mongo_ro_uri`, `/advisor-subscription/llm_api_key`, `/advisor-subscription/smtp_app_password`.
5. Creating the Lambda execution IAM role (with exact copy-paste JSON policy for CloudWatch Logs + `ssm:GetParameters` on `/advisor-subscription/*`) and creating `lambda-home-advisor-subscription` (`python3.14`, `x86_64`, **timeout `600s`**, memory `512 MB`, non-secret env vars).
6. Updating your existing `GitHubActions-HomeApp` OIDC role trust policy to add `repo:<YOUR_USERNAME>/AdvisorSubscription:*` (no Lambda policy change needed since `lambda-home-advisor-subscription` matches `lambda-home-*`) and adding `AWS_ROLE_ARN` secret to the new GitHub repo.
7. Creating the 3 **EventBridge Scheduler** schedules in `America/Toronto` at **10:00 AM ET** (`cron(0 10 1 * ? *)`, `cron(0 10 30 3,12 ? *)`, `cron(0 10 29 6,9 ? *)`) + setting up a CloudWatch Logs Metric Filter Alarm on `ERROR` and Lambda `Errors >= 1`.

- [ ] **Step 4: Run full test suite with coverage and Ruff lint/format check**

Run: `rtk uv run pytest tests/unit/ -v --cov=advisor_subscription --cov-report=term-missing && rtk uvx ruff check advisor_subscription tests && rtk uvx ruff format --check advisor_subscription tests`
Expected: PASS across all unit tests with zero Ruff lint or formatting errors.

- [ ] **Step 5: Commit checkpoint (only if user requested commits)**
