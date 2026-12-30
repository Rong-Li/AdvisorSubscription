# AdvisorSubscription

Extensible, AI-provider-independent personal financial advisor platform running on AWS Lambda (`lambda-home-advisor-subscription`, `ca-central-1`), triggered by EventBridge Scheduler (`America/Toronto`), and previewable locally via CLI without sending emails.

> **Public Repository Notice:** All examples and tests use synthetic placeholder values. Never commit `.env` files, real emails, MongoDB URIs, API keys, SMTP app passwords, or personal financial figures.

For step-by-step, click-by-click AWS, MongoDB Atlas, Gemini, Gmail, and GitHub Actions setup instructions, see the **[AWS Setup Guide](docs/guides/setup-guide.md)**.

## Architecture

```mermaid
flowchart LR
    EB["EventBridge Scheduler<br/>(America/Toronto, 10:00 AM ET)"] --> L["AWS Lambda<br/>lambda-home-advisor-subscription"]
    CLI["Local Preview CLI<br/>uv run advisor preview"] --> R["PluginRegistry"]
    L --> SSM["AWS SSM Parameter Store<br/>(SecureString, lazy boto3)"]
    L --> R
    R --> EP["ExpenseReportAdvisor<br/>(CAD-only, deterministic math)"]
    EP --> M["ReadOnlyMongoStore<br/>(MongoDB Atlas RO user)"]
    EP --> SR["SkillRunner<br/>(SKILL.md + bounded tool loop)"]
    SR --> LLM["LLMProvider (httpx)<br/>Gemini / Anthropic / OpenAI"]
    EP -.->|"HTML + CSV fallback on error"| L
    L --> SMTP["GmailSMTPSender<br/>(smtp.gmail.com:465)"]
    SMTP --> INBOX["Recipients"]
    CLI --> LOCAL["Local HTML + CSV files<br/>(never sends email)"]
```

## Report Schedule & Contents

All schedules run at **10:00 AM `America/Toronto`**.

| When | Report / Job | Contents |
| --- | --- | --- |
| **Mar 30, Jun 29, Sep 29, Dec 30** | `quarter_reminder` *(zero-LLM)* | Short reminder to log the quarter-end CAD bank balance in HomeApp before the closing cutoff (`Q_end + 1d 10:00 AM ET`). |
| **1st of every month** | `monthly_report` *(previous month)* | CAD cash-flow overview (regular vs. windfall earnings, fixed vs. discretionary living spend, net investments, savings rate), category comparisons (MoM, YoY, trailing 6-month avg), and logging/hygiene checks (flipped earning debits, missing paychecks, missed recurring schedules, 48h duplicates, stale cash balance). |
| **Apr 1, Jul 1, Oct 1, Jan 1** | `monthly_report` *(+ quarterly reconciliation)* | Everything above, plus **quarter-end balance reconciliation** comparing the closing snapshot (`[Q_end - 2d 00:00 ET, Q_end + 1d 10:00 AM ET]`) against `prior + credits - debits` (2% tolerance). If the prior quarter-end balance is missing, it notes the missed quarter and falls back to the **latest balance within the past 2 quarters (210 days)**; if none exists within 2 quarters, it reports no baseline found. |
| **Jul 1 (`-06`) & Jan 1 (`-12`)** | `monthly_report` *(2 separate emails, same schedule)* | Sends the monthly + Q2/Q4 reconciliation briefing above **and a separate Half-Year / Year-End Review email** (`HomeApp Half-Year Review — YYYY H1` or `HomeApp Year-End Review — YYYY`) covering the annual savings goal (`$50,000 CAD` default; bank delta + net investments, with transaction-implied fallback if the closing balance is missing) plus the attached CSV export (`expenses-YYYY-H1.csv` or `expenses-YYYY-full-year.csv`). |

## Features: `expense_report` Advisor

| Schedule (`America/Toronto`) | Job | LLM Used? | What It Sends |
| --- | --- | --- | --- |
| **1st of every month, 10:00 AM ET** | `monthly_report` | Yes (with deterministic fallback) | Monthly CAD cash-flow overview, category breakdown, logging/hygiene checks |
| **Mar 30 & Dec 30, 10:00 AM ET** | `quarter_reminder` | No (zero-LLM) | Pre-quarter-end reminder to log account balances |
| **Jun 29 & Sep 29, 10:00 AM ET** | `quarter_reminder` | No (zero-LLM) | Pre-quarter-end reminder to log account balances |
| **Apr 1, Jul 1, Oct 1, Jan 1** | `monthly_report` (quarter-end month) | Yes + fallback | Monthly report **plus** quarterly balance reconciliation with missed-quarter catch-up |
| **Jul 1 (`-06`) & Jan 1 (`-12`)** | `monthly_report` (H1 / Year-End) | Yes + fallback | All of the above **plus** H1 / Year-End annual savings goal review (`$50,000 CAD` default) and attached CSV transaction export |

All math (totals, deltas, hygiene checks, reconciliations, and savings goal progress) is computed deterministically in pure Python. The LLM only interprets sanitized tool outputs.

## Configuration Reference

Settings are loaded from environment variables (or a local `.env` file) via `AdvisorSettings`. When `USE_SSM=true`, the three secrets are fetched lazily from AWS SSM Parameter Store using `boto3`.

| Env Var | Default | Secret? | Description |
| --- | --- | --- | --- |
| `LLM_PROVIDER` | `gemini` | No | `gemini`, `anthropic`, or `openai` |
| `LLM_MODEL` | `gemini-4-neon` | No | Model identifier for the selected provider |
| `LLM_API_KEY` | `""` | **Yes** (SSM) | Provider API key (`/advisor-subscription/llm_api_key`) |
| `LLM_HTTP_TIMEOUT_SECONDS` | `120.0` | No | HTTP request timeout for LLM API calls |
| `MONGO_RO_URI` | `""` | **Yes** (SSM) | Read-only MongoDB Atlas URI (`/advisor-subscription/mongo_ro_uri`) |
| `MONGO_DATABASE` | `homeapp` | No | MongoDB database name |
| `SMTP_SENDER_EMAIL` | `""` | No | Dedicated sender Gmail address (e.g., `yourname.homeadvisor@gmail.com`) |
| `SMTP_APP_PASSWORD` | `""` | **Yes** (SSM) | 16-char Gmail App Password (`/advisor-subscription/smtp_app_password`) |
| `SMTP_HOST` | `smtp.gmail.com` | No | SMTP server hostname |
| `SMTP_PORT` | `465` | No | SMTP-over-SSL port |
| `RECIPIENT_EMAILS` | `""` | No | Comma-separated recipient email addresses |
| `ANNUAL_SAVINGS_GOAL_CAD` | `50000.0` | No | Annual savings target used in H1 and Year-End reviews |
| `EXPECTED_MIN_MONTHLY_PAYCHECKS` | `4` | No | Minimum expected monthly Salary entries for hygiene checks |
| `TIMEZONE` | `America/Toronto` | No | IANA timezone for month, quarter, and year boundaries |
| `AWS_REGION` | `ca-central-1` | No | AWS region for SSM parameter lookup *(auto-injected in AWS Lambda — do not set manually)* |
| `USE_SSM` | `false` | No | Set `true` in AWS Lambda to load secrets from SSM |
| `SSM_PREFIX` | `/advisor-subscription` | No | Prefix for the three `SecureString` SSM parameters |

## Local Preview CLI

The CLI writes HTML and any CSV attachments locally and **never** imports or invokes `GmailSMTPSender`.

```sh
# Install dependencies (Python >= 3.14, uv required)
rtk uv sync --all-extras

# Preview the previous completed month's report
rtk uv run advisor preview --advisor expense_report --job monthly_report --output preview.html

# Preview a specific H1 or year-end month (also writes CSV attachment alongside preview.html)
rtk uv run advisor preview --advisor expense_report --job monthly_report --target-month 2026-06 --output out/h1.html

# Preview the zero-LLM quarter-end balance reminder
rtk uv run advisor preview --advisor expense_report --job quarter_reminder --output out/reminder.html
```

## Switching LLM Providers

All vendor HTTP protocols live inside `advisor_subscription/core/llm/` using `httpx` (zero vendor SDK dependencies). Switch providers purely with environment variables and an updated SSM secret:

| Provider | `LLM_PROVIDER` | Example `LLM_MODEL` |
| --- | --- | --- |
| Google Gemini | `gemini` | `gemini-4-neon` |
| Anthropic Claude | `anthropic` | `claude-sonnet-4-20250514` |
| OpenAI (or compatible) | `openai` | `gpt-4.1` |

## Adding a New `AdvisorPlugin`

Future periodic advisors (for example, a monthly `credit_card_offers` digest) plug into the shared core without modifying the runner, LLM layer, or email sender:

1. Create `advisor_subscription/advisors/<advisor_name>/` with `plugin.py` (plus domain modules, `SKILL.md` if AI-backed, `tools.py`, and `templates.py`).
2. Implement `AdvisorPlugin` (`name: str`, `jobs: set[str]`, and `execute(self, job, payload, ctx) -> EmailPayload`). Keep deterministic jobs free of LLM calls and provide a deterministic fallback for AI-backed jobs.
3. Define isolated `ToolSpec` tools with explicit JSON schemas and PII-free dictionary outputs. Never import vendor LLM SDKs.
4. Register your plugin in `build_default_registry()` inside [advisor_subscription/advisors/__init__.py](advisor_subscription/advisors/__init__.py).
5. Add unit tests under `tests/unit/advisors/<advisor_name>/` and preview locally with `uv run advisor preview`.
6. (Optional, after approval) Add an EventBridge Scheduler rule targeting `lambda-home-advisor-subscription` with payload `{"advisor": "<advisor_name>", "job": "<job_name>"}`.

## Testing & Linting

```sh
rtk uv run pytest tests/unit/ -v
rtk uv run pytest tests/unit/ -v --cov=advisor_subscription --cov-report=term-missing
rtk uvx ruff check advisor_subscription tests
rtk uvx ruff format --check advisor_subscription tests
```

## Security Guarantees

- **CAD-only filtering:** Every `db.expense` query filters `{'$or': [{'currency': 'CAD'}, {'currency': {'$exists': False}}]}` — `db.reports` and `rmb_balance` are never read.
- **Read-only MongoDB:** `ReadOnlyMongoStore` exposes zero write/update/delete methods and connects using a dedicated read-only Atlas user.
- **PII stripping:** `_id`, `receipt_id`, and `postal_code` are stripped from transaction records before any `ToolSpec` result reaches the LLM.
- **No SMTP from CLI:** Only [advisor_subscription/handler.py](advisor_subscription/handler.py) imports or uses `GmailSMTPSender`; the CLI only writes local files.
- **Redacted logging:** Transaction rows, dollar amounts, merchant names, balances, credentials, and rendered email/CSV bodies are never logged or returned in Lambda responses.
- **Graceful fallback:** On LLM timeout, HTTP error, or exceeding `MAX_TOOL_TURNS = 10`, the advisor logs `ERROR` (for CloudWatch alerting) and sends a deterministic HTML/CSV summary.
- **Zero Lambda layers:** CI/CD bundles locked wheels directly into `dist/` and deploys via OIDC with no long-lived AWS access keys.

## Documentation

- [AWS Setup Guide (click-by-click)](docs/guides/setup-guide.md)
- [Design Specification](docs/superpowers/specs/2026-12-29-advisor-subscription-design.md)
- [Implementation Plan](docs/superpowers/plans/2026-12-29-advisor-subscription.md)
