# AdvisorSubscription — Design Specification

**Date:** 2026-12-29
**Status:** Approved
**Target Repository:** `AdvisorSubscription` (standalone private repository)

---

## 1. Intent and Why

You and your wife track personal expenses, earnings, recurring payment schedules, cash, and bank balances in **HomeApp** (backed by `LambdaApps` and MongoDB Atlas). Checking raw charts and manually reconciling balances every month is too much friction, and existing `LambdaApps` reports only store static category sums without currency filtering, logging-error detection, discrepancy diagnosis, or annual savings coaching.

**`AdvisorSubscription`** is an automated, extensible personal AI advisor platform that emails high-signal briefings on a schedule:

1. **First advisor (`expense_report`):** Uses an AI skill (`SKILL.md` + read-only data and deterministic math tools) powered initially by **Gemini Pro** to flag monthly logging mistakes, compare CAD spending across MoM / YoY / 6-month baselines, celebrate wins (like higher investing), send pre-quarter-end balance reminders, reconcile quarterly balances with root-cause hypotheses, and coach toward your **$50,000 CAD annual savings goal** at half-year and year-end (with full-period CSV attachments).
2. **Built for provider independence and future advisors:**
   - **AI-provider-independent:** The skill playbook and tools have zero dependency on Gemini SDK types so switching to Claude, OpenAI, or another model next year is a configuration swap.
   - **Extensible multi-advisor hub:** Built around a plugin boundary so future periodic advisors — specifically your planned **monthly Credit Card Offering Scraper & Rewards Advisor** — plug into the same scheduler router, LLM runner, and email pipeline as independent modules.

---

## 2. Scope & Project Roadmap

**Work size:** **A project**.

Because credit card offer scraping has its own external targets and rules, the work is ordered as two distinct projects:

1. **Project 1 (covered by this design):**
   - `AdvisorSubscription` core (`AdvisorPlugin` contract, EventBridge/CLI router, provider-agnostic LLM + tool loop, dedicated Gmail SMTP email sender, AWS SSM configuration, GitHub Actions OIDC CI/CD, click-by-click setup guide under `docs/guides/setup-guide.md`).
   - **Advisor #1 (`expense_report`):** Personal Expense, Quarterly Reconciliation & $50K Savings Goal Advisor.
2. **Project 2 (future, brainstormed separately when ready):**
   - **Advisor #2 (`credit_card_offers`):** Monthly credit card offer scraper and personalized rewards advisor plugging into `AdvisorPlugin`.

---

## 3. Architecture Overview

```mermaid
flowchart LR
    EB1["EventBridge Scheduler (1st of Month, 10am ET)"] --> L["Lambda: lambda-home-advisor-subscription"]
    EB2["EventBridge Scheduler (1 Day Pre-Quarter-End, 10am ET)"] --> L
    CLI["Local Preview CLI (uv run advisor preview — No Email Sent)"] -.-> P1

    L --> R["Plugin Router"]
    R --> P1["Advisor #1: expense_report"]
    R -.-> P2["Future Advisor #2: credit_card_offers"]

    P1 --> SK["SKILL.md + Deterministic Calculators + Fallback"]
    SK <--> LLM["LLMProvider Adapter (Gemini Pro / Claude / OpenAI)"]
    SK --> MRO["MongoDB Atlas M0 (Read-Only User, CAD Only)"]
    SSM["AWS SSM Parameter Store (SecureString)"] --> L
    L --> SMTP["Dedicated Sender Gmail SMTP (Reports, Reminders, CSVs)"]
```

---

## 4. Goals, Non-Goals, and Anti-Goals

### Goals
- **Monthly CAD financial briefing** emailed on the **1st of every month at 10:00 AM `America/Toronto`** to both you and your wife:
  - **Logging-error & hygiene audit:** Flagging flipped transaction types (such as `Salary` logged as `Debit` instead of `Credit`), missing expected salary (accounting for two biweekly earners — flagging only when fewer than 4 salary entries exist for the month, never false-alarming on 2-paycheck-per-person months or double-flagging a flipped `Debit` salary), missed active scheduled bills (`payment_schedule` matched by category, amount, transaction type, and merchant against expected monthly occurrence count), suspected duplicate entries within 48h (excluding `Salary` credits and requiring matching `merchant` when set), and stale cash balances.
  - **Spending & saving analysis:** MoM, YoY (same month last year), and 6-month rolling average comparisons; fixed vs. discretionary split; net monthly savings rate; top merchant/one-off movers; subscription creep; and positive shout-outs (such as higher `Investment` contributions).
  - **Graceful LLM failure fallback:** If the AI provider fails or times out, still email a deterministic HTML report containing all exact Python-computed tables, hygiene findings, reconciliation, and goal progress (plus CSV on Half-Year/Year-End) with a banner noting that AI commentary was unavailable, and log an `ERROR` for CloudWatch alerting.
- **Pre-quarter-end balance reminder** emailed **1 day before each quarter ends at 10:00 AM `America/Toronto`** (Mar 30, Jun 29, Sep 29, Dec 30) reminding both of you to log your CAD balance in HomeApp at quarter-end.
- **Quarterly balance reconciliation** embedded in the **Apr (Q1), Jul (Q2), Oct (Q3), and Jan (Q4)** monthly reports:
  - If a quarter-end balance snapshot exists, reconcile CAD transactions since the prior balance snapshot and diagnose likely causes of any gap (e.g., missed paycheck, duplicate recurring entry).
  - If the immediately preceding quarter's balance was missed, explicitly note that gap and reconcile across the full span from the **last available balance snapshot** up to the current closing snapshot.
  - If no closing balance snapshot exists for the current quarter, skip reconciliation cleanly and remind both of you to log a balance and run manual reconciliation.
- **Half-Year (Jul) and Year-End (Jan) $50,000 CAD savings goal reviews & CSV export:**
  - Track progress toward **$50,000 CAD saved per calendar year** (`Net Investment Contributions + CAD Bank Balance Growth`), separating `Tax Return` and `Cash Back` windfalls from repeatable monthly savings.
  - **Half-Year (Jul, covering Jan–Jun):** Progress to date, required monthly savings run-rate for Jul–Dec, realistic likelihood assessment, concrete suggestions to reach $50K, plus attached `expenses-YYYY-H1.csv` covering all Jan–Jun CAD records.
  - **Year-End (Jan, covering prior Jan–Dec):** Final verdict on whether the $50K goal was met, full-year retrospective, plus attached `expenses-YYYY-full-year.csv` covering all Jan–Dec CAD records.
- **Database-enforced read-only security** via a dedicated MongoDB Atlas M0 user (`Only read any database` / `read` on `homeapp`).
- **Provider-agnostic AI execution & local preview portability** (runnable on AWS Lambda and locally via preview-only `uv run advisor preview` CLI).
- **Extensible advisor plugin structure** ready for future advisors.

### Non-Goals (Project 1)
- RMB expense or RMB balance analysis (**CAD only**).
- Writing reconciliation statuses, aggregated reports, or fixes back to MongoDB.
- Modifying `LambdaApps` API endpoints or `HomeApp` Swift code.
- Implementing the credit card scraping logic in Project 1 (only the plugin boundary is built now).

### Anti-Goals (Failure Conditions Even If "Working")
- **Hallucinated arithmetic:** The LLM must never compute sums, deltas, percentages, or reconciliation math mentally; deterministic Python tools compute all numbers, and the LLM interprets and investigates them.
- **Any mutation path to financial data:** `AdvisorSubscription` must never hold write-capable MongoDB credentials or `LambdaApps` write tokens.
- **Model training on personal financial data:** Never run on unpaid free-tier LLM API keys that permit prompt training; require billed/credited enterprise-privacy API tiers and strip unnecessary PII fields.
- **Leaking financial data in logs:** Never log raw transaction rows, dollar amounts, merchant names, balances, or rendered email/CSV bodies to CloudWatch or CI stdout.
- **Vendor lock-in inside advisor plugins:** Advisor skills and tools must not import vendor-specific LLM SDK types.

---

## 5. Constraints & Existing `LambdaApps` Data Realities

### Technical & Operational Constraints
- **Python & tooling:** Python `>=3.14`, managed strictly with `uv`. Code style matches `LambdaApps` *(Designer call: 4 spaces, single quotes, 150-char lines, Ruff lint/format)*.
- **AWS Region & Timezone:** `ca-central-1`; all calendar boundaries and schedules operate in **`America/Toronto`** and convert to UTC (`timezone.utc`) when querying MongoDB timestamps.
- **Email delivery:** **Dedicated sender-only Gmail account via SMTP (`smtp.gmail.com:465`, SSL)** using a Google App Password stored encrypted in AWS SSM Parameter Store (`SecureString`). Cost is **$0/year**, requires zero AWS SES setup or custom domain, passes SPF/DKIM/DMARC natively with no Gmail spam warnings, supports multipart HTML + CSV attachments via Python's built-in `email.message` + `smtplib`, and isolates blast radius completely from your personal Gmail inbox.

### MongoDB (`homeapp` Database) Schema & Accounting Rules
1. **`expense` collection (2-year TTL):**
   - `LambdaApps` sets a 24-month TTL on `created_at`, providing full raw history for MoM, 6-month rolling baseline, full Year-End (12 months), and YoY comparisons.
   - **Strict CAD filter:** Every query filters `{'$or': [{'currency': 'CAD'}, {'currency': {'$exists': False}}]}` (matching `LambdaApps`'s default currency rule). `db.reports` is bypassed because it sums `CAD` and `RMB` together.
   - **Privacy stripping *(Designer call)*:** `_id`, `receipt_id`, and `postal_code` are stripped before any transaction row can reach the LLM.

2. **Category, Paycheck & Savings Rate Math:**
   - **Earning categories (`CategoryEarning`):** `Salary` (Regular Earnings) and `Tax Return`, `Cash Back` (Windfalls). `Net Earnings = earning_credits - earning_debits`. Any `Debit` on `Salary` is flagged as `flipped_earning_debit`.
   - **Biweekly salary expectation:** Both partners are paid biweekly (2–3 paychecks each per month, varying with CPP/EI deductions, logged manually). Flag `missing_expected_salary` only when total `Salary` entries (`Credit` + flagged flipped `Debit`) are fewer than `EXPECTED_MIN_MONTHLY_PAYCHECKS` (default `4`).
   - **Expense categories (`CategoryExpense`):** 16 categories including `Investment`.
     - *(Designer call)* Separate **Net Living Spending** (the 15 non-Investment expense categories: `debits - credits`) from **Net Investment Contributions** (`Investment debits - Investment credits`) so investing is treated as wealth-building rather than lifestyle spending.
     - **Net Monthly Savings Rate *(Designer call)*:** `(Net Earnings - Net Living Spending) / Net Earnings` when `Net Earnings > 0`, else `None`.
     - **Fixed vs. Discretionary split *(Designer call)*:** *Fixed* = `recurring_payment == True` or `Housing` / `Utilities`; *Discretionary* = non-recurring transactions across remaining living categories.

3. **Quarterly Balance Reconciliation (`balance` collection):**
   - **Fixed quarter-end snapshot window:** Balance records may be dated either at the end of the closing period (`Mar 31`, `Dec 31`) **or** at the start of the next period (`Jan 1`, `Apr 1`). For quarter-end date `Q_end` (Mar 31, Jun 30, Sep 30, Dec 31 in `America/Toronto`), the qualifying window is anchored strictly to `Q_end` — **`[Q_end - 2 days 00:00 ET, Q_end + 1 day 10:00 AM ET]`** (picking the record closest to `Q_end 23:59:59 ET` if multiple exist). Because the window is independent of `datetime.now()`, previewing a past quarter months later never mistakenly matches a later quarter's balance.
   - **Baseline balance & missed-quarter catch-up:** Use the most recent `balance` record strictly prior to the closing snapshot (within the 24-month `expense` TTL window). If the immediately preceding quarter's balance wasn't logged (gap > 105 days), explicitly note that last quarter's balance was missed and reconcile across the full span from the **last available balance snapshot** up to the current closing snapshot.
   - **Formula (read-only mirror of `LambdaApps`):**
     - `expected_cad_balance = prev_balance.cad_balance + cad_total_credits - cad_total_debits` across `[prev_balance.record_time, closing_balance.record_time]`.
     - `cad_difference = round(closing_balance.cad_balance - expected_cad_balance, 2)`
     - `within_2pct_tolerance = abs(cad_difference) / max(abs(expected_cad_balance), 1.0) <= 0.02`

4. **`$50,000 CAD` Annual Savings Goal Formula:**
   - **Confirmed:** `cad_balance` in HomeApp tracks **bank accounts only** (investment accounts are completely separate). Because transfers to investments are logged as `Category: Investment` (`Debit`), they already reduce bank `cad_balance`, so combining them avoids double counting:
     $$\text{YTD Total Saved (CAD)} = \text{YTD Net Investment Contributions} + (\text{Closing CAD Balance} - \text{Start-of-Year Baseline CAD Balance})$$
   - **Start-of-Year Baseline CAD Balance:** Matches a boundary snapshot dated either late Dec of the prior year or early Jan of the current year (window `[Dec 29 (prior year), Jan 5 (current year)]`, closest to `Jan 1 00:00 ET` — so e.g. `Jan 1, 2026` matches directly as the 2026 start-of-year baseline), falling back to the earliest available balance snapshot in the year if none exists in that window.
   - **Missing-balance fallback *(Designer call)*:** If no qualifying start-of-year or closing (Jun 30 / Jul 1, or Dec 31 / Jan 1) balance snapshot exists when the Half-Year or Year-End report runs, compute **Transaction-Implied Savings** (`YTD Net Earnings - YTD Net Living Spending`), label it clearly as an unreconciled transaction estimate, and remind both recipients to log their balance snapshot.

5. **`payment_schedule` and `cash` collections:**
   - `payment_schedule`: Load active CAD schedules (`name`, `amount`, `transaction_type`, `category`, `merchant`, `frequency`, `monthly_dates`, `start_date`, `end_date`), calculate exact expected occurrences in the target month (mirroring `LambdaApps`'s `Weekly` / `Biweekly` / `Monthly` rules), and match against `expense` rows with `recurring_payment == True` (`category`, `transaction_type`, `amount`, and `merchant` if present).
   - `cash`: Read `record_type == 'balance'` and recent transactions; if no balance doc exists yet, return an empty `CashStatus` cleanly without crashing.

---

## 6. Approaches Considered

| Approach | Summary | Tradeoffs | Verdict |
| --- | --- | --- | --- |
| **1. Dedicated Private Repo (`AdvisorSubscription`) + AWS Lambda + EventBridge Scheduler + Dedicated Gmail SMTP** | Standalone repo deployed via GitHub OIDC to `lambda-home-advisor-subscription` (`ca-central-1`), scheduled in `America/Toronto` via EventBridge Scheduler, secrets in AWS SSM, emails via dedicated sender Gmail SMTP. | **Pros:** Best security (financial data & secrets stay inside AWS; dedicated sender Gmail isolates personal inbox), $0/yr email with native SPF/DKIM/DMARC, exact timezone scheduling, decoupled from `LambdaApps` layers, clean multi-advisor home for future credit card scraper, local preview CLI. **Cons:** Small one-time AWS setup (covered by `docs/guides/setup-guide.md`). | **Selected** |
| **2. Extend `LambdaApps` Monorepo (3rd Lambda)** | Add `service/advisor/` inside `LambdaApps` and deploy a 3rd function in `deploy.yml`. | **Pros:** Direct model reuse. **Cons:** Couples AI/scraping dependency updates and prompt tweaks to mobile API layer builds, and mixes non-HomeApp advisors into `LambdaApps`. | Rejected |
| **3. Dedicated Repo + GitHub Actions Cron** | Run scheduled workflows on GitHub-hosted runners using GitHub Secrets. | **Pros:** Zero AWS setup. **Cons:** Financial data transits ephemeral CI runners, cron lags 15–60 min, and GitHub disables scheduled workflows after 60 days without commits. | Rejected |

---

## 7. Detailed Component Design

### 7.1 Repository Layout

```text
AdvisorSubscription/
├── pyproject.toml
├── uv.lock
├── README.md
├── AGENTS.md
├── docs/
│   ├── guides/
│   │   └── setup-guide.md            # Step-by-step MongoDB, Gemini, Gmail, SSM, Lambda & EventBridge guide
│   └── superpowers/
│       ├── specs/
│       │   └── 2026-12-29-advisor-subscription-design.md
│       └── plans/
│           └── 2026-12-29-advisor-subscription.md
├── .github/
│   └── workflows/
│       └── deploy.yml                # pytest + ruff + uv bundle + OIDC deploy to Lambda
├── advisor_subscription/
│   ├── handler.py                    # AWS Lambda entrypoint (routes EventBridge & sends email)
│   ├── cli.py                        # Local preview CLI (`uv run advisor preview ...` — never sends email)
│   ├── core/
│   │   ├── config.py                 # Pydantic Settings + lazy AWS SSM SecureString loader
│   │   ├── plugin.py                 # EmailAttachment, EmailPayload, AdvisorPlugin & PluginRegistry
│   │   ├── runner.py                 # SKILL.md loader + bounded LLM tool-calling loop
│   │   ├── email.py                  # EmailSender protocol + GmailSMTPSender (MIME + attachments)
│   │   └── llm/
│   │       ├── base.py               # LLMProvider protocol, ToolSpec, normalized messages
│   │       ├── gemini.py             # Gemini Pro adapter (Year 1 default)
│   │       ├── anthropic.py          # Claude adapter
│   │       ├── openai_compat.py      # OpenAI / OpenAI-compatible adapter
│   │       └── factory.py            # Provider factory (`create_llm_provider`)
│   └── advisors/
│       └── expense_report/
│           ├── plugin.py             # ExpenseReportAdvisor (`monthly_report`, `quarter_reminder`, LLM fallback)
│           ├── SKILL.md              # Portable AI financial analyst playbook
│           ├── dates.py              # America/Toronto calendar & fixed period-boundary UTC windows
│           ├── mongo_ro.py           # Read-only PyMongo client & CAD query helpers
│           ├── calculators.py        # Pure-Python deterministic finance, anomaly, recon & goal math
│           ├── tools.py              # ToolSpec wrappers exposed to the LLM
│           └── templates.py          # Deterministic reminder, fallback report, CSV builder & HTML shell
└── tests/
    └── unit/
```

### 7.2 Multi-Advisor Plugin Contract & Jobs

- EventBridge invokes `lambda-home-advisor-subscription` with `{"advisor": "<name>", "job": "<job_name>"}` (plus optional `"target_month": "YYYY-MM"` for backfills/testing).
- *(Designer call)* `quarter_reminder` runs **deterministically without calling the LLM**, whereas `monthly_report` invokes `SkillRunner` with `advisors/expense_report/SKILL.md` and its read-only tools (falling back to a deterministic summary email if the LLM fails).
- `monthly_report` inspects the just-completed month $T$ in `America/Toronto` time:
  - Always activates **Monthly Analysis** (logging-error audit + MoM / YoY / 6m rolling + fixed/discretionary + top movers + shout-outs).
  - Activates **Quarterly Reconciliation** when $T \in \{\text{Mar}, \text{Jun}, \text{Sep}, \text{Dec}\}$.
  - Activates **Half-Year $50K Goal Review + `expenses-YYYY-H1.csv` attachment** when $T = \text{Jun}$ (CSV generated deterministically in Python after the LLM finishes — columns `date_et, category, transaction_type, amount_cad, merchant, description, recurring_payment` with spreadsheet-formula escaping).
  - Activates **Year-End $50K Goal Review + `expenses-YYYY-full-year.csv` attachment** when $T = \text{Dec}$.

### 7.3 Read-Only Tools Exposed to `SKILL.md`

1. `get_monthly_overview(month)` — Exact CAD earnings (`Salary` vs. windfalls), net living spending, net `Investment` contributions, net savings rate, fixed vs. discretionary split, and counts.
2. `get_category_comparisons(month)` — Per-category CAD net totals and `$` / `%` deltas vs. prior month (MoM), same month last year (YoY), and trailing 6-month average.
3. `audit_logging_and_hygiene(month)` — Deterministic scan for `Salary` logged as `Debit`, missing salary (`< 4` total salary entries for two biweekly earners), active CAD `payment_schedule` items with fewer logged recurring entries than expected, suspected duplicate charges within 48h (excluding `Salary` credits and requiring matching `merchant` when set), and stale `cash` balance.
4. `query_month_transactions(month, category=None, sort_by='amount_desc', limit=25)` — Sanitized CAD rows (`date`, `category`, `transaction_type`, `amount`, `merchant`, `description`, `recurring_payment`) so the AI cites real drivers of spikes or subscription creep.
5. `get_quarterly_reconciliation(quarter_end_month)` — Checks for a qualifying quarter-end balance snapshot in the fixed `[Q_end - 2d, Q_end + 1d 10:00 AM ET]` window, reconciles against the last available prior balance (flagging `missed_prior_quarter` when >105 days), and returns candidate explanations for `cad_difference` (or `balance_found: False`).
6. `get_annual_savings_goal_progress(as_of_month, annual_goal_cad=50000.0)` — Computes YTD `Investment` + CAD bank balance delta (or transaction-implied fallback), windfall vs. core savings split, % of $50K reached, and required monthly savings run-rate for remaining months.

### 7.4 Scheduling, Secrets, Timeouts & CI/CD

- **Lambda function:** `lambda-home-advisor-subscription` (`python3.14`, `x86_64`, **timeout `600s`**, memory `512 MB`; `httpx` LLM client timeout `120s`). Naming it `lambda-home-*` automatically matches your existing `GitHubActions-HomeApp` Lambda deploy policy (`arn:aws:lambda:ca-central-1:*:function:lambda-home-*`), so only the OIDC repo trust condition needs updating.
- **EventBridge Scheduler (`ca-central-1`, timezone `America/Toronto`, `MaximumRetryAttempts: 1` at 10:00 AM ET):**
  1. `advisor-expense-monthly`: `cron(0 10 1 * ? *)` → 1st of every month at 10:00 AM ET → `{"advisor": "expense_report", "job": "monthly_report"}`.
  2. `advisor-quarter-reminder-31d`: `cron(0 10 30 3,12 ? *)` → Mar 30 & Dec 30 at 10:00 AM ET (1 day before Mar 31 & Dec 31) → `{"advisor": "expense_report", "job": "quarter_reminder"}`.
  3. `advisor-quarter-reminder-30d`: `cron(0 10 29 6,9 ? *)` → Jun 29 & Sep 29 at 10:00 AM ET (1 day before Jun 30 & Sep 30) → `{"advisor": "expense_report", "job": "quarter_reminder"}`.
- **Local CLI (`cli.py`):** Strictly local preview & verification only — renders reports/reminders and CSV attachments locally and **never connects to SMTP or sends emails**.
- **Secrets *(Designer call)*:** Stored in **AWS SSM Parameter Store** (`SecureString`, standard tier = **$0/month**) under:
  - `/advisor-subscription/mongo_ro_uri`
  - `/advisor-subscription/llm_api_key`
  - `/advisor-subscription/smtp_app_password`
- **Lambda Execution IAM Role:** Least-privilege policy granting only CloudWatch Logs (`logs:CreateLogGroup`, `logs:CreateLogStream`, `logs:PutLogEvents`) and `ssm:GetParameters` on `arn:aws:ssm:ca-central-1:*:parameter/advisor-subscription/*`, paired with a CloudWatch Logs metric alarm on `ERROR` entries and Lambda `Errors >= 1`.
- **CI/CD Packaging — No Lambda Layer Needed *(Designer call)*:** `.github/workflows/deploy.yml` bundles `advisor_subscription/` and locked `uv.lock` packages directly into one deployment artifact on every push to `main` via GitHub OIDC (`lambda-home-advisor-subscription`).

---

## 8. Left to the Builder

- Responsive inline-CSS HTML email styling for desktop and mobile mail clients (Gmail / Apple Mail).
- Exact noise-filtering thresholds in `calculators.py` (e.g., minimum dollar delta before flagging a category percentage jump, bounded tool-loop turn cap `MAX_TOOL_TURNS = 10`).
- Exact section prose and prompt wording inside `advisors/expense_report/SKILL.md`.
