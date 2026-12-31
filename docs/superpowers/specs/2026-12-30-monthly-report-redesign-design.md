# Monthly Report Redesign — Highlight-First Simplified Chinese Briefing (Approach A)

## 1. Intent & Why

HomeApp already provides full transaction lists and category tables. The monthly email should not duplicate a 4–5 page data dump; its job is to deliver a **1–2 page, 60-second highlight reel** in **Simplified Chinese** (keeping MongoDB category names, merchants, and descriptions in English) that surfaces signals HomeApp does not make obvious at a glance:

- Potential logging errors (automated hygiene + AI anomaly checks)
- Standout category shifts (**同比 YoY**, **环比 MoM**, and **对比近6个月均值**) with lightweight email-safe visualizations
- The #1 non-fixed expense category of the month (excluding `Investment` and `Housing`) and what drove it
- Core recurring run-rate vs. one-off spikes, plus a 6-month variable-spending trend
- Visually emphasized **Quarter-End Reconciliation** in Mar/Jun/Sep/Dec

## 2. Goals, Non-Goals & Anti-Goals

### Goals
- **Clean 1–2 page executive HTML layout** rendered deterministically in Python (table/card structure, inline CSS bars, zero broken Markdown lists, zero noisy inline-code pills).
- **All reports in Simplified Chinese** (monthly briefing, quarter-end reminder, half-year/year-end review subjects & headings, fallbacks), while preserving English MongoDB values (`category`, `merchant`, `description`).
- **Hide Net Earnings** from the monthly briefing's top KPI strip.
- **Emphasize Quarter-End** both in the subject line (quarter-end wording moved to the front, no bolding tricks) and inside the email (accented card near the top).
- **Auto-hide noisy data:** omit YoY (同比) column when prior-year month has `$0` across categories; show only standout categories in the shifts table; collapse hygiene to one green "全部正常" line when clean.
- **Preserve all security & architecture invariants:** CAD-only, read-only MongoDB, PII stripping, provider-agnostic `core/llm/`, redacted logging, graceful fallback on LLM/JSON failure.

### Non-Goals
- Redesigning the standalone Half-Year / Year-End review layout beyond switching its subject/headings/prompt to Simplified Chinese (can be refined in a follow-up if needed).
- Adding external chart-image hosting or JavaScript (email clients block JS and external images).

### Anti-Goals (Failure Modes to Prevent)
- Repeating the same figures 3–4 times across prose and tables.
- Dumping all 16 categories or listing raw receipts inline in prose sentences.
- Generic filler advice (*"set a holiday cap"*, *"decide how much to keep liquid"*).
- Showing `Net Earnings` / salary totals in the monthly KPI strip.

## 3. Approaches Considered

| Approach | Summary | Trade-offs | Decision |
| --- | --- | --- | --- |
| **A. Structured JSON + Deterministic Python HTML Template** | Python computes all stats/trends and renders the full HTML layout (KPI cards, 6-month inline CSS bar chart, standout-shifts table, quarter-end highlight card, hygiene bar). Gemini calls read-only tools and returns strict JSON filling only short Simplified Chinese narrative slots. | Guaranteed 1–2 page layout, real email-safe visualizations, zero broken Markdown/code pills, clean fallback. Adds ~150 lines of HTML template + JSON validation. | **Chosen** — directly fixes every formatting, verbosity, and repetition flaw. |
| **B. Tightened `SKILL.md` + Free-Form Markdown** | Keep Markdown pipeline; rewrite `SKILL.md` in Chinese with strict caps and few-shot example. | Lowest code churn, but cannot reliably render inline bar charts and LLMs still drift on length and Markdown syntax. | Rejected |
| **C. Python Visual Shell + One Short Markdown Block** | Python renders fixed visuals; Gemini outputs one 3-bullet Chinese Markdown block. | Simpler than JSON slots, but commentary cannot be anchored inside specific sections (Top Expense Spotlight, Reconciliation card). | Rejected |

## 4. Detailed Design (Approach A)

### 4.1 Subject Lines (Simplified Chinese, Quarter-End First)
- **Regular month:** `HomeApp 月度财务简报 — 2026年11月`
- **Quarter-end month (`-03`, `-06`, `-09`, `-12`):** `Q4 季度对账 · HomeApp 财务简报 — 2026年12月`
- **Quarter-end reminder:** `提醒：请记录 2026 Q4 期末 CAD 余额 (2026-12-31)`
- **Half-Year / Year-End review:** `HomeApp 半年财务回顾 — 2026 H1` / `HomeApp 年度财务回顾 — 2026`
- **Degraded fallback suffix:** ` [基础汇总]`

### 4.2 Monthly Email Visual Layout (1–2 Pages, Email-Safe Inline CSS)
1. **Top KPI Strip (3 cards — no Net Earnings):**
   - `生活总支出` (`net_living_spending_cad`)
   - `非固定支出` (living spending excluding `Housing` & `Investment`)
   - `净投资投入` (`net_investment_cad`)
   - Directly beneath: **1–2 sentence Chinese `headline`** from Gemini.
2. **Quarter-End Reconciliation Highlight Card *(Mar/Jun/Sep/Dec only, placed prominently right below KPI strip)*:**
   - Distinct left accent border + soft tinted background.
   - Compact key-value summary: Prior Snapshot, Closing Snapshot, Span (days & txn count), Expected vs. Actual, Difference & 2% status (or missed-quarter / missing-snapshot notice, respecting the 2-quarter / 210-day lookback).
   - 1–2 sentence Chinese `reconciliation_note` from Gemini when a gap or notable condition exists.
3. **记账与异常检查 (Logging & Hygiene Alerts):**
   - If automated `issues == []` **and** Gemini `extra_hygiene_alerts == []`: single compact green pill/row (`全部正常：未发现漏记、收支方向错误或重复入账`).
   - Otherwise: concise severity-badged list of automated issues + any AI-spotted potential logging errors (capped at 3 items).
4. **本月最高非固定支出 (Top Non-Fixed Expense Spotlight):**
   - Deterministically identifies the #1 living expense category excluding `Investment` and `Housing` (amount, share of non-fixed spend, vs. 6m avg).
   - 1–2 sentence Chinese `top_expense_story` from Gemini explaining what drove it (preserving English category/merchant/description terms).
5. **显著波动分类 (Standout Shifts — 同比 / 环比 / 近6个月均值):**
   - Filtered deterministically to **only standout living categories** (`is_notable_change == True`, excluding `Salary`/`Investment`, capped at top 6 by absolute delta).
   - Compact columns: `分类` (English), `本月`, `环比` (`+$X / +Y%` + color-coded delta badge), `同比` *(auto-hidden when prior-year month has all `$0`)*, `vs 近6个月均值` (with inline horizontal CSS magnitude bar).
   - Optional 1-line Chinese `standout_notes` bullets from Gemini for the top 2–3 movers (only when adding context beyond the numbers).
6. **日常趋势与一次性支出 (Core Run-Rate vs. One-Offs & 6-Month Trend):**
   - **6-Month Variable Spend Bar Chart:** deterministic inline HTML/CSS bar chart of the last 6 months (current + 5 prior) of living spending excluding `Investment` and `Housing`, showing month labels (`Jul`..`Dec`) and CAD amounts.
   - **2–3 sentence Chinese `core_vs_oneoffs`** from Gemini separating one-off spikes (travel, annual fees, car maintenance, gifts) from everyday run-rate.

### 4.3 Gemini Structured JSON Contract
Gemini still runs inside `SkillRunner` with the existing 6 read-only tools (so it can call `query_month_transactions` to inspect causes behind spikes or spot subtle logging errors), but its **final response** must be a single valid JSON object (fenced or raw JSON) validated against a Pydantic schema:

```json
{
  "headline": "1–2 句中文总评（不超过 60 字），不重复 KPI 数字。",
  "top_expense_story": "1–2 句中文说明本月最高非固定支出的主要驱动因素（保留英文分类/商户/描述）。",
  "core_vs_oneoffs": "2–3 句中文区分一次性大额支出与日常消费基线。",
  "standout_notes": [
    {"category": "Travel", "note": "1 句简短中文原因说明"}
  ],
  "extra_hygiene_alerts": [
    "仅在发现自动化未捕获的疑似记账错误时填写，否则为空数组 []"
  ],
  "reconciliation_note": "仅季度末有差异或需说明时写 1–2 句中文，否则为 null"
}
```

- **Resilient parsing & fallback:** Strip optional markdown code fences, parse & validate with Pydantic. If the LLM errors or returns invalid JSON, log `ERROR` (redacted metadata only) and render the **exact same deterministic HTML layout** with a subtle Chinese notice banner (`AI 摘要暂不可用，以下为基于账单数据的自动汇总`) and no AI prose slots.

### 4.4 Deterministic Data Additions (`calculators.py`)
Add one small pure-Python helper (or extend `compute_monthly_overview` / add `compute_monthly_highlights`):
- `variable_spending_cad`: net living spending excluding `Housing` (and `Investment`, already separate).
- `top_non_fixed_category`: `#1` living category excluding `Housing` (name, net CAD, share %, vs. 6m avg).
- `has_yoy_data`: `bool` (`True` iff any category in `yoy_month` has non-zero activity).
- `six_month_variable_trend`: list of 6 `{month, label, amount_cad}` dicts (5 prior months + current month) for the inline HTML bar chart.

### 4.5 Local Iteration & Verification
- Test locally with zero emails sent via `rtk uv run advisor preview --target-month 2026-11 --output out/nov.html` and `--target-month 2026-12 --output out/dec.html`.
- Unit tests cover: new calculator fields, `has_yoy_data` suppression, JSON parsing/validation & fallback rendering, Simplified Chinese subjects (quarter-end first), English MongoDB category preservation, absence of `Net Earnings` in monthly HTML, and PII/log redaction.
