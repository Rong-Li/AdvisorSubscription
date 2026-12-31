# Monthly Report Redesign (Approach A) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Redesign the monthly financial briefing into a concise, 1–2 page Simplified Chinese executive HTML email (preserving English MongoDB categories, merchants, and descriptions) rendered deterministically in Python with strict JSON narrative slots from Gemini.

**Architecture:** Python computes all monthly KPIs, standout category shifts, top non-fixed expense spotlight, 6-month variable-spend trend, hygiene audit, and quarter-end reconciliation, and renders an email-safe inline-CSS HTML layout. Gemini runs read-only tools via `SkillRunner` and outputs a strict `MonthlyNarrative` JSON object filling only short Simplified Chinese narrative slots; invalid JSON or LLM errors fall back gracefully to the same clean deterministic HTML layout with a subtle Chinese notice banner.

**Tech Stack:** Python 3.14, `uv`, Pydantic v2 (`pydantic`), `pytest`, Ruff.

**Spec:** [docs/superpowers/specs/2026-12-30-monthly-report-redesign-design.md](docs/superpowers/specs/2026-12-30-monthly-report-redesign-design.md)

## Global Constraints

- Python `>=3.14`; manage dependencies and test runs strictly via `uv` (`rtk uv run ...`, `rtk uvx ruff ...`).
- Ruff formatting: 4-space indent, single quotes, 150-char line length, rules `E, W, F, I, C, B`.
- All reports, subjects, headings, labels, and fallbacks in **Simplified Chinese**; preserve MongoDB `category`, `merchant`, and `description` strings in **English**.
- **No Net Earnings** in the monthly briefing's top KPI strip (only `生活总支出`, `非固定支出`, `净投资投入`).
- Quarter-end subject puts quarter-end wording first with no bolding tricks: `Q{n} 季度对账 · HomeApp 财务简报 — {year}年{month}月`.
- Strict CAD-only queries, read-only MongoDB, PII stripping, zero vendor LLM imports under `advisors/`, redacted logging (no dollar amounts, merchants, credentials, or rendered bodies in logs), and never commit secrets or real financial figures.

## Review Focus

1. **LLM wraps JSON in Markdown fences or extra prose:** `parse_monthly_narrative` must extract valid JSON inside ` ```json ... ``` ` and raise `ValueError` on malformed JSON so `ExpenseReportAdvisor` cleanly falls back without crashing.
2. **Zero or net-negative variable spending month:** `compute_monthly_highlights` and the 6-month inline HTML bar chart must handle `$0` / negative net categories without division-by-zero (`top_non_fixed_category` is `None` when no positive non-fixed category exists).
3. **No prior-year data (`has_yoy_data == False`):** The standout-shifts table must completely omit the `同比` column rather than displaying noisy `$0` baselines.
4. **Special characters in MongoDB strings or AI prose (`<`, `>`, `&`):** Every interpolated dynamic string in `render_monthly_briefing_email` must be HTML-escaped.
5. **No Net Earnings leakage in monthly HTML:** Neither `net_earnings_cad` nor `regular_earnings_cad` may appear in the rendered monthly KPI strip or HTML output.

---

## File Structure

| File | Responsibility |
| --- | --- |
| `advisor_subscription/advisors/expense_report/calculators.py` | Add `compute_monthly_highlights()` for variable spend, top non-fixed category, `has_yoy_data`, filtered standout living categories (cap 6), and 6-month variable-spend trend. |
| `advisor_subscription/advisors/expense_report/narrative.py` *(new)* | Define Pydantic models `StandoutNote` and `MonthlyNarrative` plus `parse_monthly_narrative(raw_text: str) -> MonthlyNarrative`. |
| `advisor_subscription/advisors/expense_report/templates.py` | Update subjects & quarter reminder to Simplified Chinese; add `render_monthly_briefing_email()` deterministic HTML/text renderer with KPI cards, quarter-end highlight card, hygiene bar, top-expense spotlight, standout-shifts table, and 6-month inline bar chart. |
| `advisor_subscription/advisors/expense_report/SKILL.md` | Rewrite instructions in Simplified Chinese for strict `MonthlyNarrative` JSON output (with anti-patterns + synthetic example) and Simplified Chinese standalone period reviews. |
| `advisor_subscription/advisors/expense_report/plugin.py` | Pre-compute deterministic monthly datasets, call `SkillRunner` → `parse_monthly_narrative`, render via `render_monthly_briefing_email`, and localize period review prompt/title. |
| `README.md` | Update subject examples in `Report Schedule & Contents` to Simplified Chinese. |
| `tests/unit/advisors/expense_report/test_calculators_monthly.py` | Test `compute_monthly_highlights` (normal, `has_yoy_data=False`, zero/negative month). |
| `tests/unit/core/test_email_and_templates.py` | Test `parse_monthly_narrative`, Simplified Chinese subjects/reminder, `render_monthly_briefing_email` (KPI strip without Net Earnings, YoY column toggle, quarter-end card, HTML escaping, fallback banner). |
| `tests/unit/advisors/expense_report/test_plugin_and_tools.py` | Test JSON narrative wiring, malformed-JSON fallback, quarter-end subject placement, and redacted logging. |
| `tests/unit/test_handler_and_cli.py` | Update any subject string fixture if needed and verify end-to-end handler/CLI behavior. |

---

### Task 1: Monthly Highlights & 6-Month Variable Trend Calculator

**Files:**
- Modify: `advisor_subscription/advisors/expense_report/calculators.py`
- Test: `tests/unit/advisors/expense_report/test_calculators_monthly.py`

**Interfaces:**
- Consumes: `compute_category_comparisons`, `LIVING_EXPENSE_CATEGORIES`, `trailing_month_keys`, `same_month_last_year`, `_category_net_map` in `calculators.py`
- Produces: `compute_monthly_highlights(month: str, expenses_by_month: dict[str, list[CadExpense]]) -> dict` returning:
  - `'month': str`
  - `'variable_spending_cad': float` (net sum of `LIVING_EXPENSE_CATEGORIES - {'Housing'}`)
  - `'top_non_fixed_category': dict | None` (`{'category', 'net_cad', 'share_of_variable_pct', 'rolling_6m_avg_cad', 'vs_6m_avg_delta_cad', 'vs_6m_avg_pct'}`)
  - `'has_yoy_data': bool`
  - `'standout_categories': list[dict]` (at most 6 notable living categories, sorted by `abs(rolling_6m_delta_cad or mom_delta_cad or 0)` descending, each carrying `category`, `current_net_cad`, `mom_delta_cad`, `mom_delta_pct`, `yoy_delta_cad`, `yoy_delta_pct`, `rolling_6m_avg_cad`, `rolling_6m_delta_cad`, `rolling_6m_delta_pct`)
  - `'six_month_variable_trend': list[dict]` (6 chronological entries from 5 months prior through `month`, each `{'month': 'YYYY-MM', 'label': 'Jul', 'amount_cad': float}`)

- [ ] **Step 1: Write the failing tests in `tests/unit/advisors/expense_report/test_calculators_monthly.py`**

```python
def test_compute_monthly_highlights_excludes_housing_investment_and_detects_yoy():
    expenses_by_month = {
        '2026-06': [
            CadExpense(5000.0, 'Salary', 'Credit', datetime(2026, 6, 1, tzinfo=timezone.utc), None, None, False),
            CadExpense(3000.0, 'Investment', 'Debit', datetime(2026, 6, 2, tzinfo=timezone.utc), None, None, False),
            CadExpense(2000.0, 'Housing', 'Debit', datetime(2026, 6, 3, tzinfo=timezone.utc), None, None, True),
            CadExpense(900.0, 'Travel', 'Debit', datetime(2026, 6, 4, tzinfo=timezone.utc), None, None, False),
            CadExpense(300.0, 'Groceries', 'Debit', datetime(2026, 6, 5, tzinfo=timezone.utc), None, None, False),
        ],
        '2026-05': [
            CadExpense(2000.0, 'Housing', 'Debit', datetime(2026, 5, 3, tzinfo=timezone.utc), None, None, True),
            CadExpense(100.0, 'Travel', 'Debit', datetime(2026, 5, 4, tzinfo=timezone.utc), None, None, False),
            CadExpense(280.0, 'Groceries', 'Debit', datetime(2026, 5, 5, tzinfo=timezone.utc), None, None, False),
        ],
        '2025-06': [],
    }
    res = compute_monthly_highlights('2026-06', expenses_by_month)
    assert res['variable_spending_cad'] == 1200.0
    assert res['has_yoy_data'] is False
    assert res['top_non_fixed_category']['category'] == 'Travel'
    assert res['top_non_fixed_category']['net_cad'] == 900.0
    assert res['top_non_fixed_category']['share_of_variable_pct'] == 75.0
    assert [row['category'] for row in res['standout_categories']] == ['Travel']
    assert len(res['six_month_variable_trend']) == 6
    assert res['six_month_variable_trend'][-1] == {'month': '2026-06', 'label': 'Jun', 'amount_cad': 1200.0}
    assert res['six_month_variable_trend'][-2] == {'month': '2026-05', 'label': 'May', 'amount_cad': 380.0}


def test_compute_monthly_highlights_handles_zero_and_negative_variable_month():
    expenses_by_month = {
        '2026-06': [CadExpense(100.0, 'Gift', 'Credit', datetime(2026, 6, 5, tzinfo=timezone.utc), None, None, False)],
        '2025-06': [CadExpense(50.0, 'Groceries', 'Debit', datetime(2025, 6, 5, tzinfo=timezone.utc), None, None, False)],
    }
    res = compute_monthly_highlights('2026-06', expenses_by_month)
    assert res['variable_spending_cad'] == -100.0
    assert res['top_non_fixed_category'] is None
    assert res['has_yoy_data'] is True
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `rtk uv run pytest tests/unit/advisors/expense_report/test_calculators_monthly.py -k highlights -v`
Expected: FAIL with `ImportError` (`compute_monthly_highlights` not defined).

- [ ] **Step 3: Implement `compute_monthly_highlights` in `advisor_subscription/advisors/expense_report/calculators.py`**

Define `_VARIABLE_EXPENSE_CATEGORIES = LIVING_EXPENSE_CATEGORIES - {'Housing'}` and implement `compute_monthly_highlights(month: str, expenses_by_month: dict[str, list[CadExpense]]) -> dict`:
- Reuse `compute_category_comparisons(month, expenses_by_month)` for MoM, YoY, 6-month avg, and `is_notable_change`.
- Compute `has_yoy_data = any(abs(v) >= 0.01 for v in _category_net_map(expenses_by_month.get(same_month_last_year(month), [])).values())`.
- Filter `standout_categories` to `cat in LIVING_EXPENSE_CATEGORIES` with `is_notable_change is True`, sorted by `max(abs(rolling_6m_delta_cad or 0.0), abs(mom_delta_cad or 0.0))` descending, capped at 6.
- Pick `top_non_fixed_category` as the highest strictly positive (`> 0`) category in `_VARIABLE_EXPENSE_CATEGORIES`, computing `share_of_variable_pct` safely when `variable_spending_cad > 0` (else `None`).
- Build `six_month_variable_trend` in chronological order (`list(reversed(trailing_month_keys(month, 5))) + [month]`) with `calendar.month_abbr[month_num]` labels.

- [ ] **Step 4: Run tests to verify they pass**

Run: `rtk uv run pytest tests/unit/advisors/expense_report/test_calculators_monthly.py -v`
Expected: All tests PASS.

---

### Task 2: `MonthlyNarrative` Schema & Simplified Chinese Deterministic HTML Renderer

**Files:**
- Create: `advisor_subscription/advisors/expense_report/narrative.py`
- Modify: `advisor_subscription/advisors/expense_report/templates.py`
- Test: `tests/unit/core/test_email_and_templates.py`

**Interfaces:**
- Consumes: `compute_monthly_highlights` dict shape from Task 1; `EmailAttachment`, `EmailPayload` from `advisor_subscription.core.plugin`
- Produces:
  - `StandoutNote(BaseModel)` (`category: str`, `note: str`)
  - `MonthlyNarrative(BaseModel)` (`headline: str`, `top_expense_story: str | None = None`, `core_vs_oneoffs: str`, `standout_notes: list[StandoutNote] = []`, `extra_hygiene_alerts: list[str] = []`, `reconciliation_note: str | None = None`)
  - `parse_monthly_narrative(raw_text: str) -> MonthlyNarrative`
  - `build_report_subject(target_month: str, modes: list[str], degraded: bool = False) -> str`
  - `build_period_review_subject(target_month: str, degraded: bool = False) -> str`
  - `build_quarter_reminder_email(reference_date: date) -> EmailPayload`
  - `build_fallback_period_review_markdown(target_month: str, goal: dict) -> str`
  - `render_monthly_briefing_email(target_month: str, overview: dict, highlights: dict, hygiene: dict, reconciliation: dict | None, narrative: MonthlyNarrative | None, degraded: bool = False) -> EmailPayload`

- [ ] **Step 1: Write failing tests in `tests/unit/core/test_email_and_templates.py`**

Add tests covering:
- `test_parse_monthly_narrative_handles_fences_and_rejects_invalid_json`: parses fenced ` ```json {...} ``` ` and raw JSON into `MonthlyNarrative`; raises `ValueError` on malformed JSON or missing required fields.
- `test_chinese_subjects_and_quarter_reminder`:
  - `build_report_subject('2026-11', ['monthly']) == 'HomeApp 月度财务简报 — 2026年11月'`
  - `build_report_subject('2026-12', ['monthly', 'quarterly_reconciliation']) == 'Q4 季度对账 · HomeApp 财务简报 — 2026年12月'`
  - `build_report_subject('2026-12', ['monthly', 'quarterly_reconciliation'], degraded=True).endswith(' [基础汇总]')`
  - `build_period_review_subject('2026-06') == 'HomeApp 半年财务回顾 — 2026 H1'`
  - `build_period_review_subject('2026-12') == 'HomeApp 年度财务回顾 — 2026'`
  - `build_quarter_reminder_email(date(2026, 12, 30))` contains `'Hello Janice'` and `'2026 Q4'` and `'2026-12-31'`.
- `test_render_monthly_briefing_email_layout_escaping_yoy_toggle_and_no_net_earnings`:
  - Asserts `生活总支出`, `非固定支出`, `净投资投入` appear in HTML.
  - Asserts `net_earnings_cad` (`9876.54`) does **NOT** appear anywhere in `html_body` or `text_body`.
  - Asserts `同比` is **absent** when `has_yoy_data=False`, and **present** when `has_yoy_data=True`.
  - Asserts `全部正常` appears when `hygiene['issues'] == []` and `extra_hygiene_alerts == []`.
  - Asserts Quarter-End Reconciliation card renders near the top when `reconciliation` is passed.
  - Asserts `<script>` in `headline` or category/alert text is HTML-escaped (`&lt;script&gt;`).
  - Asserts `degraded=True` with `narrative=None` renders clean HTML with `AI 摘要暂不可用` notice and zero crash on `$0` 6-month trend bars.

- [ ] **Step 2: Run tests to verify they fail**

Run: `rtk uv run pytest tests/unit/core/test_email_and_templates.py -v`
Expected: FAIL on missing `narrative` module, `render_monthly_briefing_email`, and updated Chinese subjects.

- [ ] **Step 3: Create `advisor_subscription/advisors/expense_report/narrative.py`**

Implement `StandoutNote`, `MonthlyNarrative`, and `parse_monthly_narrative(raw_text: str) -> MonthlyNarrative` (strips optional markdown code fences, extracts outermost `{...}`, validates with `MonthlyNarrative.model_validate_json`, caps `standout_notes` to 3 and `extra_hygiene_alerts` to 3).

- [ ] **Step 4: Update `advisor_subscription/advisors/expense_report/templates.py`**

Update `build_quarter_reminder_email`, `build_report_subject`, `build_period_review_subject`, and `build_fallback_period_review_markdown` to Simplified Chinese per Spec §4.1. Implement `render_monthly_briefing_email(...) -> EmailPayload` with clean email-safe inline CSS covering all 6 sections in Spec §4.2, HTML-escaping all dynamic strings and producing a matching concise plain-text `text_body`.

- [ ] **Step 5: Run tests to verify they pass**

Run: `rtk uv run pytest tests/unit/core/test_email_and_templates.py -v`
Expected: All tests PASS.

---

### Task 3: Simplified Chinese `SKILL.md` & `ExpenseReportAdvisor` Wiring

**Files:**
- Modify: `advisor_subscription/advisors/expense_report/SKILL.md`
- Modify: `advisor_subscription/advisors/expense_report/plugin.py`
- Test: `tests/unit/advisors/expense_report/test_plugin_and_tools.py`

**Interfaces:**
- Consumes: `compute_monthly_highlights` (Task 1), `parse_monthly_narrative` & `render_monthly_briefing_email` (Task 2)
- Produces: `ExpenseReportAdvisor.execute` returning Simplified Chinese `EmailPayload` (or `[monthly_email, review_email]` on `-06`/`-12`) with strict JSON narrative parsing + deterministic fallback.

- [ ] **Step 1: Update tests in `tests/unit/advisors/expense_report/test_plugin_and_tools.py`**

Update assertions for:
- Valid JSON LLM response renders via `render_monthly_briefing_email` with `headline` present and `degraded=False` (no `[基础汇总]`).
- Malformed non-JSON LLM response (e.g. `'not json'`) triggers fallback (`[基础汇总]`, `AI 摘要暂不可用`, `ERROR` logged, no merchant/amount leaked in logs).
- Quarter-end subject starts with `Q2 季度对账` / `Q4 季度对账`; standalone review subject contains `半年财务回顾` / `年度财务回顾` and carries the CSV attachment.

- [ ] **Step 2: Run tests to verify they fail**

Run: `rtk uv run pytest tests/unit/advisors/expense_report/test_plugin_and_tools.py -v`
Expected: FAIL on old English subjects and Markdown expectations.

- [ ] **Step 3: Rewrite `advisor_subscription/advisors/expense_report/SKILL.md`**

Write crisp Simplified Chinese instructions:
- Monthly briefing mode: call `get_monthly_overview`, `get_category_comparisons`, `audit_logging_and_hygiene`, selectively `query_month_transactions` (for top non-fixed expense, notable spikes, or suspicious logging), and `get_quarterly_reconciliation` on quarter-end months; return **strictly one JSON object** matching `MonthlyNarrative` (with explicit anti-patterns: no repeating KPI numbers, no receipt dumps, no generic filler, preserve English MongoDB terms, and include 1 concise synthetic JSON example).
- Standalone Half-Year / Year-End review mode: write concise Simplified Chinese Markdown focused on `$50K` goal progress and core vs. windfall savings.

- [ ] **Step 4: Update `advisor_subscription/advisors/expense_report/plugin.py`**

In `ExpenseReportAdvisor._run_monthly_report`:
- Always compute deterministic `overview`, `highlights` (fetching the 6-month + YoY window once per unique month key), `hygiene`, and (if `quarterly_reconciliation` in `monthly_modes`) `reconciliation` before/around the LLM call.
- Run `SkillRunner` with the monthly JSON prompt and parse via `parse_monthly_narrative(raw_response)`.
- On any exception (HTTP error, timeout, turn limit, or JSON validation error), log redacted `ERROR` (`advisor`, `job`, `target_month`, `error_type`, `status_code`), set `degraded=True`, and pass `narrative=None` to `render_monthly_briefing_email(...)`.
- Localize standalone period review prompt and title to Simplified Chinese.

- [ ] **Step 5: Run tests to verify they pass**

Run: `rtk uv run pytest tests/unit/advisors/expense_report/test_plugin_and_tools.py -v`
Expected: All tests PASS.

---

### Task 4: Update Documentation & Full Verification

**Files:**
- Modify: `README.md`
- Check: `tests/unit/test_handler_and_cli.py`

- [ ] **Step 1: Update `README.md`**

Update `## Report Schedule & Contents` to reflect the Simplified Chinese highlight-first monthly layout (no Net Earnings in KPI strip, 6-month variable-spend trend, English MongoDB data preserved, quarter-end subject prefix) and updated Chinese subject examples.

- [ ] **Step 2: Run full test suite and Ruff checks**

Run:
```sh
rtk uv run pytest tests/unit/ -v --cov=advisor_subscription --cov-report=term-missing
rtk uvx ruff check advisor_subscription tests
rtk uvx ruff format --check advisor_subscription tests
```
Expected: All unit tests PASS, Ruff check clean, Ruff format clean.
