# Credit Card Offers Advisor (`credit_card_offers`) Design

**Date:** 2026-12-31
**Project:** AdvisorSubscription — Advisor #2 (`credit_card_offers`)
**Status:** Draft (pending user approval)

---

## 1. Intent & Why

Build a monthly Canadian credit card deals advisor as the second `AdvisorPlugin` inside `AdvisorSubscription`. Every month on the **2nd** (`America/Toronto`), it researches current Canadian welcome bonuses and third-party cash rebates (such as Great Canadian Rebates, Frugal Flyer FlyerFunds, and CreditCardGenius GeniusCash) and emails a single report ranked from best to worst.

The core motivation is **zero ongoing scraper maintenance**: Canadian deal and rebate sites frequently change HTML markup, have no public APIs/RSS feeds, or use JavaScript rendering. Rather than writing brittle site-specific scrapers that require repeated code updates, all research strategy, source prioritization, historical-value evaluation, and ranking logic live in a `SKILL.md` executed by `SkillRunner` with two generic web tools backed by Tavily.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- **Monthly ranked Canadian credit card deals email:** Sent on the 2nd of every month (`America/Toronto`) via a dedicated EventBridge Scheduler rule targeting the existing `lambda-home-advisor-subscription` function.
- **Zero-maintenance AI + `SKILL.md` research:** Use generic `web_search` and `extract_page` tools (Tavily REST API over `httpx`) so tuning sources, ranking rules, or deal criteria requires only editing `SKILL.md`, never rewriting HTML parsers.
- **Ranking tailored to welcome-bonus & rebate chasing:**
  1. **Historically elevated offers** (All-Time High / Elevated vs. baseline) rank highest.
  2. **Stackable third-party cash rebates** (Great Canadian Rebates, Frugal Flyer, CreditCardGenius, etc.) give a meaningful boost.
  3. **Reward utility:** Points useful for international flights rank first, hotel points are secondary, and cash back or other programs still make the list when the offer is historically exceptional.
- **Strict separation of non-credit-card deals:** The main ranked list contains **strictly credit card deals**. Because Canadian rebate/deal pages also surface non-credit-card offers (bank account bonuses, brokerage promos, etc.), the AI selects up to **3 standout ("insane") non-credit-card deals** that appeared during research and places them at the very end of the email in a totally separate, visually understated section.
- **General Canadian market as-is:** Stateless across runs; no personal card inventory, eligibility filtering, or MongoDB spending integration.
- **Local preview parity:** Previewable locally via `uv run advisor preview --advisor credit_card_offers --job monthly_deals` without sending emails.

### Non-Goals
- Personalization by existing cards, credit score, income, or MongoDB spending categories.
- Direct bank website scraping or headless browser automation (Playwright/Selenium).
- Storing historical offer snapshots in a database (Project 2 relies on Canadian trackers like Prince of Travel and Frugal Flyer that already report historical-high / elevated status).
- Real-time or daily deal alerting.
- Deploying AWS infrastructure (SSM parameter creation and EventBridge Scheduler setup happen separately after user approval).

### Anti-Goals (Failure Modes to Avoid)
- **Site-specific CSS/DOM scrapers:** Any code that hardcodes HTML selectors or site-specific table parsers.
- **Breaking existing `expense_report` runs:** Missing `tavily_api_key` in `.env` or AWS SSM must never break `expense_report` jobs.
- **Hallucinated offers or stale promos presented as verified:** Every ranked deal must come from tool outputs in the current run and include its source URL(s).
- **Non-credit-card deals eclipsing credit card deals:** The bonus non-card section must never appear inside the main table or visually compete with credit card offers.
- **Emailing empty/broken lists on outage:** On Tavily or LLM failure, fail the Lambda invocation for CloudWatch alerting rather than emailing a broken report.

---

## 3. Approaches Considered

| Approach | How It Works | Trade-Offs | Decision |
| --- | --- | --- | --- |
| **1. Generic Search + Page-Extract Tools (Tavily) + `SKILL.md`** | Expose `web_search` (`POST /search`) and `extract_page` (`POST /extract`) via `httpx` as `ToolSpec` tools to `SkillRunner`. `SKILL.md` drives source discovery, full-page extraction of rebate portals (GCR, Frugal Flyer, etc.), and ranking. | **Pros:** 100% LLM-provider-agnostic (zero changes to `core/llm/`); reads full live rebate pages reliably instead of relying on search snippets; zero new Python dependencies; zero scraper maintenance; free at monthly volume (1,000 free credits/mo, ~15–30 used per run). **Cons:** Adds one extra API key (`TAVILY_API_KEY`) in `.env` and SSM. | **Selected** |
| **2. Native Gemini `google_search` Grounding + `SKILL.md`** | Extend `GeminiProvider` to enable Gemini's built-in `google_search` tool in `generateContent`. | **Pros:** Zero new API keys or accounts; minimal code. **Cons:** Ties web search to Gemini (breaking provider-agnosticism unless replicated per vendor); relies on search snippets rather than explicitly reading full rebate tables, increasing risk of stale or missing rebate amounts. | Not selected |
| **3. Direct `httpx` HTML/CSS Scraping** *(Dropped)* | Fetch Canadian sites directly with `httpx` and parse DOM tables/cards in Python. | **Pros:** Zero external search APIs. **Cons:** Great Canadian Rebates has no API/RSS; directly violates the zero-maintenance requirement because markup changes and Cloudflare/JS blocks break scrapers. | Dropped |

---

## 4. Architecture & Module Layout

```mermaid
flowchart LR
    EB["EventBridge Scheduler<br/>2nd of month (America/Toronto)"] --> H["handler.py"]
    CLI["cli.py<br/>advisor preview"] --> R["PluginRegistry"]
    H --> R
    R --> P["CreditCardOffersAdvisor<br/>(job: monthly_deals)"]
    P --> SR["SkillRunner<br/>(SKILL.md + ToolSpec loop)"]
    SR --> LLM["LLMProvider<br/>(Gemini / Anthropic / OpenAI)"]
    SR --> T1["web_search<br/>(Tavily /search)"]
    SR --> T2["extract_page<br/>(Tavily /extract)"]
    SR --> JSON["Structured JSON<br/>(CreditCardDealsReport)"]
    JSON --> TPL["templates.py<br/>(HTML + Plain Text EmailPayload)"]
```

### Files to Add / Update
- **`advisor_subscription/core/config.py`** *(update)*:
  - Add optional `tavily_api_key: SecretStr = SecretStr('')`.
  - Keep `_SSM_SECRET_FIELDS` for required secrets (`mongo_ro_uri`, `llm_api_key`, `smtp_app_password`), and load `/advisor-subscription/tavily_api_key` as an **optional** SSM parameter when `use_ssm=True` (do not raise if absent; `CreditCardOffersAdvisor` validates that `tavily_api_key` is non-empty when `monthly_deals` runs).
- **`advisor_subscription/advisors/__init__.py`** *(update)*:
  - Register `CreditCardOffersAdvisor()` in `build_default_registry()`.
- **`advisor_subscription/advisors/credit_card_offers/`** *(new package)*:
  - `tavily.py` — Thin `httpx` client wrapping `POST https://api.tavily.com/search` and `POST https://api.tavily.com/extract` with timeout, response-size truncation guards (to keep LLM context bounded), and redacted error logging (never logging API keys or raw page bodies).
  - `tools.py` — `build_credit_card_offers_tools(client)` exposing `web_search` and `extract_page` as `ToolSpec` definitions with explicit JSON schemas.
  - `models.py` — Pydantic models (`CreditCardDeal`, `TopPick`, `BonusNonCardDeal`, `CreditCardDealsReport`) + strict JSON parser (stripping optional markdown fences) so malformed LLM output is caught cleanly.
  - `SKILL.md` — Research playbook, Canadian source list, cross-checking instructions, ranking rubric, and exact JSON output contract.
  - `templates.py` — Renders `CreditCardDealsReport` into a responsive, email-safe inline-CSS HTML + plain-text `EmailPayload` (with HTML escaping and safe `http://`/`https://` URL validation).
  - `plugin.py` — `CreditCardOffersAdvisor` implementing `AdvisorPlugin` (`name = 'credit_card_offers'`, `jobs = {'monthly_deals'}`).
- **`tests/unit/advisors/credit_card_offers/`** *(new tests)*:
  - Unit tests using `httpx.MockTransport` and mocked `LLMProvider` covering Tavily client requests/truncation/errors, tool schemas, JSON parsing, HTML rendering (including muted non-card footer and omission when empty), failure propagation, and redacted logging.

---

## 5. Key Behavioral Decisions

### User-Decided Requirements
1. **Schedule:** Separate EventBridge Scheduler rule running on the **2nd of every month** in `America/Toronto` with payload `{"advisor": "credit_card_offers", "job": "monthly_deals"}` (targeting the existing `lambda-home-advisor-subscription` function).
2. **Market Scope:** General Canadian credit card market as-is (no personal card/income/spending filtering).
3. **Sourcing:** Tavily `web_search` + `extract_page` driven by `SKILL.md` (no site-specific scrapers).
4. **Report Language:** **Simplified Chinese** (`简体中文`) for explanations, headings, and commentary, keeping English names and domain terms as-is (e.g., card names, `Avion points`, `Aeroplan`, `Amex Membership Rewards`, `Great Canadian Rebates`, `FYF`).
5. **Report Length & Layout (strictly credit card deals):** **6 ranked credit card deals total** — concise, high-visibility **Top 3** picks followed directly by a lower-visibility continuation of **3 more** ranked deals (#4–#6), with source links inline (no duplicate full table and no separate detail section).
6. **Main Ranking Rubric (strictly credit card deals, best to worst):**
   - Prioritize **historically elevated / all-time high** welcome bonuses over standard baseline offers.
   - Boost offers with **stackable third-party cash rebates** (e.g., Great Canadian Rebates, Frugal Flyer FlyerFunds, CreditCardGenius GeniusCash).
   - Weight reward utility as: **flights home (international flight points)** > **hotel points** > **cash back / other programs** (still included when historically exceptional).
7. **Secondary Non-Credit-Card Section:** At the very end of the email, in a totally separate and visually understated/muted section (smaller, lower-contrast styling clearly subordinate to the main credit card report), list up to **top 3 "insane" non-credit-card deals** (Canadian retail deals/cash-back boosts, brokerage promos, etc.) using at most **1 quick `web_search`** plus anything discovered incidentally, **strictly excluding any offer that requires a direct deposit**. Omit the section if fewer than 1 truly stands out.

### Designer Calls (Made for Sensible Defaults — Confirm or Override)
1. **Structured JSON + Custom HTML Template (instead of raw LLM Markdown):** Following `expense_report`'s pattern, the LLM returns a strict JSON object (`CreditCardDealsReport`) and `templates.py` renders the HTML. This guarantees consistent table formatting, safe URL/HTML escaping, and exact visual subordination of the bottom non-credit-card section.
2. **Turn Budget:** Default to `MAX_TOOL_TURNS = 10` with batched tool calls in `SKILL.md` (e.g., 2–3 search turns + 2–3 extract turns + 1 final JSON turn = ~6–7 turns, comfortably within 10).
3. **Failure Behavior:** If `tavily_api_key` is missing, Tavily fails across all calls, the LLM fails, or JSON parsing fails, log a redacted `ERROR` (advisor, job, target month, error class, HTTP status) and **re-raise** so Lambda marks the invocation failed and CloudWatch alerts fire — rather than sending an empty or broken email.
4. **Target Month Semantics:** Unlike `expense_report` (which summarizes the *previous* completed month), `credit_card_offers` reports **current month's live deals** (e.g., when running on `2026-05-02`, the report title/subject is `2026年5月` / `2026-05`, unless `--target-month` is explicitly passed in CLI preview).

---

## 6. Constraints & Security Invariants

- **Public Repo Hygiene:** Never commit API keys, `.env` files, or real emails; use synthetic fixtures in tests.
- **No New Runtime Dependencies:** Use existing `httpx` and `pydantic` from `pyproject.toml`; keep `boto3` lazy.
- **Provider-Agnostic LLM Layer:** No vendor SDK imports (`google.genai`, `anthropic`, `openai`) anywhere under `advisor_subscription/advisors/`.
- **Redacted Logging:** Never log `tavily_api_key`, raw extracted webpage text, or rendered email bodies. Log only metadata (advisor, job, month key, turn count, tool name, result counts, error class/HTTP status).
- **No Email Sending from CLI:** `cli.py` continues to write local HTML previews only; only `handler.py` sends email.

---

## 7. Left to the Builder

The following implementation details are intentionally left to the builder:
- Exact Tavily HTTP parameters (`search_depth`, `max_results`, per-page character truncation ceiling, timeout tuning within Lambda limits).
- Exact `SKILL.md` prompt phrasing and search query templates, provided it targets Canadian sources (including Prince of Travel, Frugal Flyer, Great Canadian Rebates, CreditCardGenius, Rewards Canada), enforces the ranking rubric, requires source URLs from tool output, and keeps non-card deals strictly out of the main list.
- Exact HTML/CSS styling tokens in `templates.py`, provided it is email-safe inline CSS, responsive at `max-width: 680px`, escapes all dynamic text/URLs, and visually subordinates the bottom non-credit-card section.
- Exact unit test file organization under `tests/unit/advisors/credit_card_offers/`.
