# Half-Year & Year-End Reviews Redesign + CSV & Monthly KPI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build distinct Simplified Chinese Approach-A HTML templates and strict JSON narratives for Half-Year (`H1`) and Year-End (`全年`) reviews (with Bank of Canada CPI inflation benchmarking), add the 4th monthly KPI card (`较近6月均值`), and add `postal_code` + explicit `timezone` to CSV exports while keeping `postal_code` strictly stripped from LLM tools.

**Architecture:** Python computes period summaries (`compute_period_summary`), fetches Canada CPI via a resilient `httpx` helper (`fetch_canada_annual_cpi_pct`), and renders email-safe inline-CSS HTML for Mid-Year (`-06`) and Year-End (`-12`). Gemini returns strict `MidYearNarrative` / `YearEndNarrative` JSON objects; any LLM or JSON error falls back cleanly to the same HTML layout with CSV attached.

**Tech Stack:** Python 3.14, `uv`, Pydantic v2, `httpx`, `pytest`, Ruff.

**Spec:** [docs/superpowers/specs/2026-12-30-period-reviews-design.md](docs/superpowers/specs/2026-12-30-period-reviews-design.md)

## Global Constraints

- Python `>=3.14`; use `rtk uv run ...` and `rtk uvx ruff ...`.
- Ruff: 4-space indent, single quotes, 150-char line length, rules `E, W, F, I, C, B`.
- All reports, subjects, headings, labels, and fallbacks in **Simplified Chinese**; preserve MongoDB `category`, `merchant`, and `description` in **English**.
- **PII boundary:** `postal_code` MUST be included in deterministic CSV exports and MUST remain stripped from `_serialize_transaction` / all `ToolSpec` outputs.
- Never hit live MongoDB, LLM APIs, Gmail SMTP, or Bank of Canada API from unit tests (mock `httpx.MockTransport` for CPI tests).
- Never commit secrets or real financial figures.

## Review Focus

1. **PII boundary regression:** Adding `postal_code` to `CadExpense` must never leak `postal_code` into `query_month_transactions` tool results or logs.
2. **Year-1 edge case (`has_yoy_data == False`):** Both Mid-Year and Year-End templates must omit YoY and CPI inflation columns cleanly when prior year has `$0`, and show a helpful first-year note.
3. **Bank of Canada API failure/timeout:** `fetch_canada_annual_cpi_pct` must catch all `httpx.HTTPError` / parse errors and return `None`, allowing Year-End to render cleanly without inflation deltas.
4. **Zero-expense or partial-year data:** 6-month / 12-month bar charts, progress bars (`goal <= 0` or `> 100%`), and annual superlatives (`lightest_month`, `heaviest_month`, `largest_single_expense`) must never divide by zero or crash on empty lists.
5. **Malformed JSON from Gemini on period reviews:** `parse_mid_year_narrative` and `parse_year_end_narrative` must handle fenced JSON and raise `ValueError` on invalid output so `ExpenseReportAdvisor` falls back cleanly with the CSV still attached.

---

## File Structure

| File | Responsibility |
| --- | --- |
| `advisor_subscription/advisors/expense_report/mongo_ro.py` | Add optional `postal_code: str | None = None` to `CadExpense` and populate in `fetch_cad_expenses`. |
| `advisor_subscription/advisors/expense_report/inflation.py` *(new)* | Implement `fetch_canada_annual_cpi_pct(year, http_client, timeout)` querying Bank of Canada Valet API `STATIC_TOTALCPICHANGE` with graceful `None` fallback. |
| `advisor_subscription/advisors/expense_report/calculators.py` | Add `variable_vs_6m_avg_delta_cad` & `variable_vs_6m_avg_pct` to `compute_monthly_highlights`; add `compute_period_summary(target_month, current_expenses, prior_year_expenses, tz_name)` for H1/Year-End breakdowns, YoY, H1 vs H2 split, and annual superlatives. |
| `advisor_subscription/advisors/expense_report/narrative.py` | Add `MidYearNarrative`, `YearEndNarrative`, `parse_mid_year_narrative()`, and `parse_year_end_narrative()`. |
| `advisor_subscription/advisors/expense_report/templates.py` | Add 4th monthly KPI card (`较近6月均值`); add `postal_code` + `timezone` to `build_expenses_csv_attachment`; add `render_mid_year_review_email()` and `render_year_end_review_email()`. |
| `advisor_subscription/advisors/expense_report/SKILL.md` | Document strict JSON contracts for Mode 2a (`MidYearNarrative`) and Mode 2b (`YearEndNarrative`) with concise synthetic examples. |
| `advisor_subscription/advisors/expense_report/plugin.py` | Wire `compute_period_summary`, `fetch_canada_annual_cpi_pct` (Year-End when `has_yoy_data`), `parse_mid_year_narrative` / `parse_year_end_narrative`, and new HTML renderers with fallback + CSV attachment. |
| `README.md` | Update `Report Schedule & Contents` to describe the 4-card monthly KPI strip, distinct Mid-Year & Year-End reports, Bank of Canada CPI benchmark, and CSV fields. |

---

### Task 1: CSV `postal_code` + Explicit Timezone & Monthly 4th KPI Card

**Files:**
- Modify: `advisor_subscription/advisors/expense_report/mongo_ro.py`
- Modify: `advisor_subscription/advisors/expense_report/calculators.py`
- Modify: `advisor_subscription/advisors/expense_report/templates.py`
- Test: `tests/unit/advisors/expense_report/test_calculators_monthly.py`, `tests/unit/core/test_email_and_templates.py`, `tests/unit/advisors/expense_report/test_plugin_and_tools.py`

**Interfaces:**
- Produces:
  - `CadExpense.postal_code: str | None = None` (default `None` so existing positional/keyword calls remain compatible)
  - `compute_monthly_highlights` adds `'variable_vs_6m_avg_delta_cad': float | None` and `'variable_vs_6m_avg_pct': float | None`
  - `build_expenses_csv_attachment` header: `['date_local', 'timezone', 'category', 'transaction_type', 'amount_cad', 'merchant', 'description', 'postal_code', 'recurring_payment']`
  - `render_monthly_briefing_email` renders 4 KPI cards (`生活总支出`, `占工资比`, `净投资`, `较近6月均值`)

- [ ] **Step 1: Add `postal_code: str | None = None` to `CadExpense` and populate in `fetch_cad_expenses` (while verifying `_serialize_transaction` in `tools.py` still strips it)**
- [ ] **Step 2: Add `variable_vs_6m_avg_delta_cad` and `variable_vs_6m_avg_pct` to `compute_monthly_highlights`**
- [ ] **Step 3: Update `build_expenses_csv_attachment` (`date_local`, `timezone`, `postal_code`) and add 4th KPI card `较近6月均值` in `render_monthly_briefing_email`**
- [ ] **Step 4: Update/add unit tests and run `rtk uv run pytest tests/unit/ -v`**

---

### Task 2: Bank of Canada CPI Fetcher & Period Summary Calculator

**Files:**
- Create: `advisor_subscription/advisors/expense_report/inflation.py`
- Modify: `advisor_subscription/advisors/expense_report/calculators.py`
- Test: `tests/unit/advisors/expense_report/test_calculators_reconciliation_and_goal.py`

**Interfaces:**
- Produces:
  - `fetch_canada_annual_cpi_pct(year: int, http_client: httpx.Client | None = None, timeout: float = 5.0) -> float | None`
  - `compute_period_summary(target_month: str, current_expenses: list[CadExpense], prior_year_expenses: list[CadExpense], tz_name: str = 'America/Toronto') -> dict` returning:
    - `'period_type': 'half_year' | 'year_end'`
    - `'year': int`, `'month_count': int` (`6` or `12`)
    - `'variable_spending_cad': float`, `'prior_variable_spending_cad': float`, `'variable_yoy_delta_cad': float | None`, `'variable_yoy_pct': float | None`
    - `'net_investment_cad': float`, `'prior_net_investment_cad': float`, `'investment_yoy_delta_cad': float | None`, `'investment_yoy_pct': float | None`
    - `'monthly_avg_variable_cad': float`
    - `'has_yoy_data': bool`
    - `'top_categories': list[dict]` (top 5 for H1, top 8 for Year-End; ex-`Investment` & `Housing`, each with `category`, `net_cad`, `share_pct`, `prior_net_cad`, `yoy_delta_cad`, `yoy_pct`)
    - `'monthly_breakdown': list[dict]` (`6` or `12` chronological items `{month, label, variable_cad, investment_cad}`)
    - `'h1_vs_h2': dict | None` (Year-End only: `{h1_variable_cad, h2_variable_cad, h1_investment_cad, h2_investment_cad}`)
    - `'superlatives': dict` (`{lightest_month, heaviest_month, largest_single_expense, total_transactions}`)

- [ ] **Step 1: Implement `inflation.py` with `httpx` client injection for unit testing and full exception safety**
- [ ] **Step 2: Implement `compute_period_summary()` in `calculators.py`**
- [ ] **Step 3: Add unit tests for `fetch_canada_annual_cpi_pct` (success, HTTP 500, timeout, empty observations) and `compute_period_summary` (H1 with/without YoY, Year-End with superlatives + H1/H2 split + empty year edge case)**
- [ ] **Step 4: Run `rtk uv run pytest tests/unit/advisors/expense_report/test_calculators_reconciliation_and_goal.py -v`**

---

### Task 3: `MidYearNarrative` & `YearEndNarrative` Schemas + Deterministic HTML Renderers

**Files:**
- Modify: `advisor_subscription/advisors/expense_report/narrative.py`
- Modify: `advisor_subscription/advisors/expense_report/templates.py`
- Test: `tests/unit/core/test_email_and_templates.py`

**Interfaces:**
- Produces:
  - `MidYearNarrative(headline, expense_and_saving_drivers, h2_suggestions: list[str])` + `parse_mid_year_narrative(raw_text: str) -> MidYearNarrative`
  - `YearEndNarrative(headline, yoy_attribution, surprises: list[str], next_year_suggestions: list[str])` + `parse_year_end_narrative(raw_text: str) -> YearEndNarrative`
  - `render_mid_year_review_email(target_month: str, goal: dict, summary: dict, narrative: MidYearNarrative | None, attachments: tuple[EmailAttachment, ...] = (), degraded: bool = False) -> EmailPayload`
  - `render_year_end_review_email(target_month: str, goal: dict, summary: dict, annual_cpi_pct: float | None, narrative: YearEndNarrative | None, attachments: tuple[EmailAttachment, ...] = (), degraded: bool = False) -> EmailPayload`

- [ ] **Step 1: Add `MidYearNarrative`, `YearEndNarrative`, and parsers in `narrative.py` (sharing a common JSON-extraction helper)**
- [ ] **Step 2: Implement `render_mid_year_review_email()` (progress bar with 50% marker, H1 YoY, Top 5 categories, 6-bar Jan–Jun chart, H2 playbook) and `render_year_end_review_email()` (goal achievement card, 4-tile 年度之最, 12-bar Jan–Dec chart, H1 vs H2 card, Top categories + YoY + Canada CPI benchmark, surprises & next-year suggestions)**
- [ ] **Step 3: Add unit tests covering H1/Year-End rendering, Year-1 YoY/CPI suppression, CPI benchmark display when `has_yoy_data=True`, HTML escaping, and fallback banner**
- [ ] **Step 4: Run `rtk uv run pytest tests/unit/core/test_email_and_templates.py -v`**

---

### Task 4: Wire `SKILL.md`, `ExpenseReportAdvisor`, `README.md` & Full Verification

**Files:**
- Modify: `advisor_subscription/advisors/expense_report/SKILL.md`
- Modify: `advisor_subscription/advisors/expense_report/plugin.py`
- Modify: `README.md`
- Test: `tests/unit/advisors/expense_report/test_plugin_and_tools.py`

- [ ] **Step 1: Update `SKILL.md` Mode 2 into Mode 2a (`MidYearNarrative` JSON) and Mode 2b (`YearEndNarrative` JSON) with concise synthetic examples**
- [ ] **Step 2: Update `ExpenseReportAdvisor._run_monthly_report` in `plugin.py` to compute `period_summary`, fetch `annual_cpi_pct` (only on Year-End when `has_yoy_data` is `True`, injectable for tests), parse `MidYearNarrative`/`YearEndNarrative`, and render via `render_mid_year_review_email` / `render_year_end_review_email` with graceful fallback and CSV attachment**
- [ ] **Step 3: Update `README.md` and `tests/unit/advisors/expense_report/test_plugin_and_tools.py` (including malformed-JSON fallback on period review and verifying CPI fetcher is injected/mocked)**
- [ ] **Step 4: Run full test suite (`rtk uv run pytest tests/unit/ -v`) and Ruff (`rtk uvx ruff check` & `ruff format --check`)**
