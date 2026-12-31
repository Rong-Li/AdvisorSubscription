# Half-Year & Year-End Reviews Redesign + CSV & Monthly KPI Additions

## 1. Intent & Why

On Jul 1 (`-06`) and Jan 1 (`-12`), `AdvisorSubscription` sends a standalone review email alongside the regular monthly briefing. Currently, both reviews still use free-form Markdown powered only by `get_annual_savings_goal_progress`. They should instead follow the same **Approach A** pattern (deterministic Simplified Chinese HTML + strict Pydantic JSON narrative from Gemini, keeping MongoDB categories/merchants/descriptions in English) — with **distinct** content tailored to each milestone:

- **Mid-Year (`H1`):** a focused checkpoint — `$50K` goal pace, H1 YoY comparison, top H1 expense/saving drivers, Jan–Jun monthly bar chart, and concrete H2 levers.
- **Year-End (`全年`):** a richer, more memorable annual wrap-up — total savings & goal achievement, top expenses, YoY comparison benchmarked against **Canada CPI inflation** (handling Year-1 edge cases cleanly), 12-month rhythm chart, H1 vs. H2 momentum, annual superlatives (`年度之最`), AI "surprises" (`年度意外发现`), and a next-year playbook.

Two small companion improvements are bundled in:
1. **Monthly report 4th KPI card:** add `较近6月均值` (`+$X (+Y%)` of `生活总支出` vs. trailing 6-month average) right after `净投资`.
2. **CSV export:** include `postal_code` (kept strictly stripped from all LLM `ToolSpec` outputs) and an explicit `timezone` column (`America/Toronto`).

## 2. Goals, Non-Goals & Anti-Goals

### Goals
- Separate deterministic HTML templates and strict Pydantic JSON schemas for `MidYearNarrative` (`-06`) and `YearEndNarrative` (`-12`).
- Fetch official **Bank of Canada Valet API** (`STATIC_TOTALCPICHANGE`) annual average CPI inflation via `httpx` with a short timeout (5s) and graceful `None` fallback.
- Handle **first-year edge cases** cleanly: when prior-year H1 or full-year data is all `$0`, omit YoY and inflation-adjusted columns and show a clean note instead of fake `+100%` deltas.
- Keep `postal_code` **strictly out of LLM tool outputs** (`_serialize_transaction` in `tools.py` never includes it) while exporting it in the deterministic CSV attachment.
- Preserve CAD-only filtering, read-only MongoDB, provider-agnostic LLM layer, redacted logging, and graceful deterministic fallback on LLM/JSON failure.

### Non-Goals
- Adding external chart-image hosting or JavaScript.
- Changing EventBridge Scheduler schedules (same Jul 1 / Jan 1 `monthly_report` trigger).

### Anti-Goals
- Letting Mid-Year and Year-End look like identical templates.
- Failing a Year-End report if Bank of Canada's API is slow or unreachable.
- Exposing `postal_code` to any LLM tool or prompt.

## 3. Approach

**Approach A (Chosen):** Deterministic Python calculators + inline-CSS HTML renderers + strict Pydantic JSON narratives (`MidYearNarrative` and `YearEndNarrative`), matching the redesigned monthly briefing.
- **Why:** Guarantees crisp, email-safe charts (goal progress bar with 50% marker, 6-month / 12-month bar charts), consistent Simplified Chinese layout with English MongoDB terms, zero broken Markdown, and seamless deterministic fallback with CSV attached.

## 4. Detailed Design

### 4.1 Monthly Report 4th KPI Card
- Extend `compute_monthly_highlights()` with `variable_vs_6m_avg_delta_cad` and `variable_vs_6m_avg_pct` (comparing current month `variable_spending_cad` against the mean of the trailing 6 months' `variable_spending_cad`).
- Render a 4-card KPI strip in `render_monthly_briefing_email()`:
  1. `生活总支出` (ex-`Investment` & `Housing`)
  2. `占工资比`
  3. `净投资`
  4. `较近6月均值` (`+$X (+Y%)` or `—`)

### 4.2 CSV Export (`postal_code` + explicit timezone)
- Add optional `postal_code: str | None = None` to `CadExpense` (populated from `doc.get('postal_code')` in `mongo_ro.py`).
- Verify `_serialize_transaction()` in `tools.py` continues to exclude `_id`, `receipt_id`, and `postal_code` (strict LLM PII boundary).
- Update `build_expenses_csv_attachment()` columns to:
  `date_local,timezone,category,transaction_type,amount_cad,merchant,description,postal_code,recurring_payment`
  where `timezone` is explicitly `tz_name` (e.g., `America/Toronto`) and `postal_code` is formula-escaped.

### 4.3 Canada CPI Inflation Fetcher (`inflation.py`)
- `fetch_canada_annual_cpi_pct(year: int, http_client: httpx.Client | None = None, timeout: float = 5.0) -> float | None`
- Calls `https://www.bankofcanada.ca/valet/observations/STATIC_TOTALCPICHANGE/json?start_date={year}-01-01&end_date={year}-12-31`.
- Averages valid numeric `v` values across available observations for `{year}` rounded to 2 decimals; returns `None` on any HTTP/network/parse error or empty list.

### 4.4 Mid-Year (`H1`) Review (`render_mid_year_review_email`)
1. **Goal Checkpoint Card:** `$50K` progress bar with a 50% halfway marker, completion `%`, `年内累计储蓄`, `距目标差额`, `剩余月均需储蓄`, and core vs. windfall split (with transaction-implied fallback note if balance missing).
2. **H1 同比对比 (when prior-year H1 has data):** H1 `生活总支出` & `净投资` vs. prior-year H1; hidden cleanly in Year 1 with a 1-line note.
3. **Top 5 H1 支出分类 (ex-`Investment` & `Housing`):** cumulative CAD, share `%`, H1 YoY delta (when available), plus H1 monthly average burn rate.
4. **1–6 月月度支出柱状图:** 6-bar inline HTML chart (`Jan`–`Jun`).
5. **AI 驱动因素与下半年建议 (`MidYearNarrative` JSON):**
   - `headline`: 1–2 sentences
   - `expense_and_saving_drivers`: 2–3 sentences naming top expense & saving drivers
   - `h2_suggestions`: 2–3 concrete Chinese bullet strings for Jul–Dec
- Attaches `expenses-YYYY-H1.csv`.

### 4.5 Year-End (`全年`) Review (`render_year_end_review_email`)
1. **年度储蓄与目标达成卡片:** Total savings `(year-end balance − year-start balance) + net investment` (or transaction-implied fallback), achievement badge (`已达成目标` / `距目标差额 $X`), progress bar, core vs. windfall split, and total `净投资`.
2. **年度之最 (Annual Superlatives):** 4 compact tiles — `最省钱月份`, `最高消费月份`, `单笔最大非固定消费` (English category + amount), `全年记账笔数`.
3. **1–12 月年度节奏柱状图 + H1 vs. H2 对比:** 12-bar inline HTML chart (`Jan`–`Dec`) + compact H1 vs. H2 spending & investment comparison.
4. **年度 Top 消费分类 & 同比 / 通胀对比:** Top 8 categories (ex-`Investment` & `Housing`) with full-year CAD & share `%`. When prior-year data exists, adds `同比` column and benchmarks overall / category YoY % against **Canada CPI inflation** (`vs 加拿大通胀 X.X%`); in Year 1 (`has_yoy_data=False`), omits YoY/CPI columns with a clean note.
5. **AI 年度复盘 (`YearEndNarrative` JSON):**
   - `headline`: 1–2 sentences summarizing the year
   - `yoy_attribution`: 2–3 sentences comparing expense & saving drivers vs. last year (or H1 vs. H2 in Year 1)
   - `surprises`: 2–3 bullets highlighting unexpected lows, hidden wins, or surprising patterns (`年度意外发现`)
   - `next_year_suggestions`: 2–3 concrete bullets for next year's savings goal
- Attaches `expenses-YYYY-full-year.csv`.
