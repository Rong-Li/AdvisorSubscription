# Credit Card Offers Advisor (`credit_card_offers`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the `credit_card_offers` advisor plugin (`monthly_deals` job) to `AdvisorSubscription`, using Tavily `web_search` and `extract_page` tools driven by `SKILL.md` to email a Simplified Chinese monthly Canadian credit card deals report (Top 3 + 5 more ranked credit card deals, plus an understated footer with up to 3 standout non-credit-card deals).

**Architecture:** Extend `AdvisorSettings` with an optional `tavily_api_key` (non-breaking for `expense_report` SSM runs). Implement a self-contained `advisor_subscription/advisors/credit_card_offers/` package with a thin `httpx` Tavily client, two provider-agnostic `ToolSpec` tools (`web_search`, `extract_page`), Pydantic JSON output models, a `SKILL.md` research/ranking playbook, a responsive inline-CSS HTML/text renderer, and `CreditCardOffersAdvisor` registered in `build_default_registry()`.

**Tech Stack:** Python >= 3.14, `uv`, `httpx`, `pydantic`, `pydantic-settings`, `pytest`, `moto[ssm]`, `ruff` (zero new runtime dependencies).

**Spec:** `docs/superpowers/specs/2026-12-31-credit-card-offers-design.md`

## Global Constraints

- Python `>=3.14`; manage environment and run all commands via `uv` prefixed with `rtk` (e.g., `rtk uv run pytest ...`, `rtk uvx ruff check ...`).
- Zero new runtime dependencies in `pyproject.toml`; keep `boto3` lazy inside `get_settings()`.
- Formatting/linting: 4-space indent, single quotes, 150-char max line length, Ruff rules `E, W, F, I, C, B`.
- Provider-agnostic LLM layer: zero vendor SDK imports (`google.genai`, `anthropic`, `openai`) under `advisor_subscription/advisors/`.
- Public repository: zero real emails, API keys, or secrets in code, tests, or fixtures.
- Redacted logging: never log `tavily_api_key`, raw extracted page text, or rendered email bodies; log only safe metadata (advisor, job, month key, turn count, tool name, result counts, error class/HTTP status).
- No email sending from `cli.py`; only `handler.py` sends email.
- Do not commit or push unless explicitly requested by the user.

## Review Focus

1. **Optional SSM `tavily_api_key` absent on existing deployments:** `get_settings()` with `use_ssm=True` must succeed when `/advisor-subscription/tavily_api_key` is missing so `expense_report` never breaks; `CreditCardOffersAdvisor` must fail clearly only when `monthly_deals` runs without a key. *(Pinned in Task 1 & Task 5)*
2. **Untrusted/malformed URLs or HTML in LLM output:** `templates.py` must reject non-`http://`/`https://` URLs (e.g., `javascript:`, `data:`) and HTML-escape all dynamic fields to prevent injection. *(Pinned in Task 4)*
3. **LLM returns out-of-bounds deal counts or empty credit card list:** `parse_credit_card_deals_report()` must cap credit card deals at 8 total (top 3 + up to 5 more), cap non-card deals at 3, strip blank entries, and raise `ValueError` if zero credit card deals are returned. *(Pinned in Task 3)*
4. **Oversized Tavily `/extract` payloads and secret-safe errors:** `TavilyClient` must truncate extracted page text per URL to a safe ceiling (`12_000` chars) so LLM context stays bounded, handle failed URLs gracefully, and never leak `tavily_api_key` or raw content in logs. *(Pinned in Task 2)*
5. **Empty `bonus_non_card_deals` list:** `templates.py` must omit the understated bottom non-credit-card section completely when no non-card deals qualify. *(Pinned in Task 4)*

---

### Task 1: Optional `tavily_api_key` Configuration & SSM Loading

**Files:**
- Modify: `advisor_subscription/core/config.py:1-68`
- Test: `tests/unit/core/test_config.py`

**Interfaces:**
- Consumes: Existing `AdvisorSettings` and `_load_ssm_secrets()` in `advisor_subscription/core/config.py`.
- Produces:
  - `AdvisorSettings.tavily_api_key: SecretStr = SecretStr('')`
  - `AdvisorSettings.tavily_http_timeout_seconds: float = 30.0`
  - `_OPTIONAL_SSM_SECRET_FIELDS = ('tavily_api_key',)` loaded from `{prefix}/tavily_api_key` when present in SSM, silently omitted when absent.

- [ ] **Step 1: Write failing tests in `tests/unit/core/test_config.py`**

Add tests covering:
```python
def test_settings_loads_tavily_api_key_from_env(monkeypatch):
    get_settings.cache_clear()
    monkeypatch.setenv('TAVILY_API_KEY', 'tvly-test-key')
    monkeypatch.setenv('USE_SSM', 'false')

    settings = AdvisorSettings(_env_file=None)
    assert settings.tavily_api_key.get_secret_value() == 'tvly-test-key'
    assert settings.tavily_http_timeout_seconds == 30.0


@mock_aws
def test_settings_loads_optional_tavily_key_from_ssm_when_present(monkeypatch):
    get_settings.cache_clear()
    ssm = boto3.client('ssm', region_name='ca-central-1')
    ssm.put_parameter(Name='/advisor-subscription/mongo_ro_uri', Value='mongodb+srv://ro:pw@host/db', Type='SecureString')
    ssm.put_parameter(Name='/advisor-subscription/llm_api_key', Value='ssm-llm-key', Type='SecureString')
    ssm.put_parameter(Name='/advisor-subscription/smtp_app_password', Value='ssm-pw', Type='SecureString')
    ssm.put_parameter(Name='/advisor-subscription/tavily_api_key', Value='tvly-ssm-key', Type='SecureString')
    monkeypatch.setenv('USE_SSM', 'true')
    monkeypatch.setenv('SSM_PREFIX', '/advisor-subscription')
    monkeypatch.delenv('TAVILY_API_KEY', raising=False)

    settings = get_settings()
    assert settings.tavily_api_key.get_secret_value() == 'tvly-ssm-key'


@mock_aws
def test_settings_ssm_succeeds_when_optional_tavily_key_is_absent(monkeypatch):
    get_settings.cache_clear()
    ssm = boto3.client('ssm', region_name='ca-central-1')
    ssm.put_parameter(Name='/advisor-subscription/mongo_ro_uri', Value='mongodb+srv://ro:pw@host/db', Type='SecureString')
    ssm.put_parameter(Name='/advisor-subscription/llm_api_key', Value='ssm-llm-key', Type='SecureString')
    ssm.put_parameter(Name='/advisor-subscription/smtp_app_password', Value='ssm-pw', Type='SecureString')
    monkeypatch.setenv('USE_SSM', 'true')
    monkeypatch.setenv('SSM_PREFIX', '/advisor-subscription')
    monkeypatch.delenv('TAVILY_API_KEY', raising=False)

    settings = get_settings()
    assert settings.tavily_api_key.get_secret_value() == ''
```

- [ ] **Step 2: Run tests to verify failure**

Run: `rtk uv run pytest tests/unit/core/test_config.py -v`
Expected: FAIL (`AttributeError: 'AdvisorSettings' object has no attribute 'tavily_api_key'`).

- [ ] **Step 3: Update `advisor_subscription/core/config.py`**

Add `tavily_api_key: SecretStr = SecretStr('')` and `tavily_http_timeout_seconds: float = 30.0` to `AdvisorSettings`. Add `_OPTIONAL_SSM_SECRET_FIELDS = ('tavily_api_key',)` and pass both required and optional parameter names in a single `client.get_parameters(..., WithDecryption=True)` call; only raise `RuntimeError` for missing fields in `_SSM_SECRET_FIELDS`.

- [ ] **Step 4: Run tests to verify pass**

Run: `rtk uv run pytest tests/unit/core/test_config.py -v`
Expected: PASS (all existing + 3 new tests).

---

### Task 2: Tavily `httpx` Client & Generic `ToolSpec` Builders

**Files:**
- Create: `advisor_subscription/advisors/credit_card_offers/__init__.py`
- Create: `advisor_subscription/advisors/credit_card_offers/tavily.py`
- Create: `advisor_subscription/advisors/credit_card_offers/tools.py`
- Test: `tests/unit/advisors/credit_card_offers/test_tavily_and_tools.py`

**Interfaces:**
- Consumes: `ToolSpec` from `advisor_subscription.core.llm.base`, `httpx`.
- Produces:
  - `TavilyClient(api_key: str, http_client: httpx.Client | None = None, timeout: float = 30.0, base_url: str = 'https://api.tavily.com', max_extract_chars: int = 12_000)`
    - `.search(query: str, include_domains: list[str] | None = None, max_results: int = 8, time_range: str | None = 'month', search_depth: str = 'advanced') -> dict[str, Any]`
    - `.extract(urls: list[str]) -> dict[str, Any]`
    - `.close() -> None`
  - `build_credit_card_offers_tools(client: TavilyClient) -> list[ToolSpec]` returning 2 tools: `web_search` and `extract_page`.

- [ ] **Step 1: Write failing tests in `tests/unit/advisors/credit_card_offers/test_tavily_and_tools.py`**

Test using `httpx.MockTransport` (zero live network):
```python
def test_tavily_search_sends_bearer_auth_and_normalizes_results():
    # Assert POST https://api.tavily.com/search with Authorization: Bearer tvly-secret,
    # query, include_domains, max_results, time_range, search_depth='advanced'.
    # Assert returned dict has 'query', 'results' (title, url, content, score).

def test_tavily_extract_truncates_oversized_content_and_keeps_failed_urls():
    # Mock /extract returning 20_000 chars of raw_content for url1 and failed_results for url2.
    # Assert extracted content is truncated to <= 12_000 chars with truncated=True flag,
    # and failed_urls includes url2.

def test_tavily_client_rejects_empty_api_key():
    # Assert ValueError when api_key is empty/whitespace.

def test_tools_validate_arguments_and_log_no_secrets(caplog):
    # Verify build_credit_card_offers_tools returns ['web_search', 'extract_page'].
    # Verify empty query / empty urls / >5 urls raise ValueError.
    # Verify caplog contains neither api_key nor raw page body text.
```

- [ ] **Step 2: Run tests to verify failure**

Run: `rtk uv run pytest tests/unit/advisors/credit_card_offers/test_tavily_and_tools.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `tavily.py` and `tools.py`**

- `tavily.py`: Validate non-empty `api_key`; send `Authorization: Bearer {api_key}` header to `POST {base_url}/search` and `POST {base_url}/extract`. In `search()`, cap `max_results` to `[1, 10]`, truncate each result's `content` to `2_000` chars. In `extract()`, accept up to 5 URLs per call, truncate each `raw_content` to `max_extract_chars` (`12_000`), and include `truncated: bool` + `failed_urls`. Log only tool/endpoint name, count, and HTTP status on errors—never `api_key` or raw bodies.
- `tools.py`: Build `web_search` (`query`, optional `include_domains: list[str]`, optional `max_results: int`, optional `time_range: 'day'|'week'|'month'|'year'`) and `extract_page` (`urls: list[str]`, 1–5 `http://`/`https://` URLs). Validate inputs and raise `ValueError` on invalid arguments (caught cleanly by `SkillRunner`).

- [ ] **Step 4: Run tests to verify pass**

Run: `rtk uv run pytest tests/unit/advisors/credit_card_offers/test_tavily_and_tools.py -v`
Expected: PASS.

---

### Task 3: Structured Report Models & JSON Parser

**Files:**
- Create: `advisor_subscription/advisors/credit_card_offers/models.py`
- Test: `tests/unit/advisors/credit_card_offers/test_models.py`

**Interfaces:**
- Consumes: `pydantic.BaseModel`, `pydantic.Field`.
- Produces:
  - `HistoricalStatus = Literal['all_time_high', 'elevated', 'standard', 'unknown']`
  - `CreditCardDeal(BaseModel)`: `rank: int`, `card_name: str`, `issuer: str`, `welcome_bonus: str`, `historical_status: HistoricalStatus`, `historical_context: str`, `rebate_summary: str`, `annual_fee: str`, `minimum_spend: str`, `reward_focus: str`, `why_ranked: str`, `caveats: str = ''`, `source_urls: list[str] = Field(default_factory=list)`
  - `BonusNonCardDeal(BaseModel)`: `title: str`, `provider: str`, `offer_summary: str`, `why_notable: str`, `source_url: str = ''`
  - `CreditCardDealsReport(BaseModel)`: `month: str`, `executive_summary: str`, `credit_card_deals: list[CreditCardDeal]`, `bonus_non_card_deals: list[BonusNonCardDeal] = Field(default_factory=list)`
  - `parse_credit_card_deals_report(raw_text: str) -> CreditCardDealsReport`

- [ ] **Step 1: Write failing tests in `tests/unit/advisors/credit_card_offers/test_models.py`**

```python
def test_parse_report_strips_code_fences_and_validates_fields():
    # Parse valid JSON wrapped in ```json ... ``` with 8 credit cards and 2 non-card deals.
    # Assert month, executive_summary, len(credit_card_deals) == 8, len(bonus_non_card_deals) == 2.

def test_parse_report_enforces_max_8_credit_cards_and_max_3_non_card_deals():
    # Feed 11 credit card deals (unsorted ranks) and 5 non-card deals.
    # Assert sorted by rank, capped at 8 credit card deals (re-indexed 1..8) and 3 non-card deals.

def test_parse_report_raises_on_empty_credit_cards_or_invalid_json():
    # Assert ValueError when credit_card_deals is empty or raw_text has no JSON object.
```

- [ ] **Step 2: Run tests to verify failure**

Run: `rtk uv run pytest tests/unit/advisors/credit_card_offers/test_models.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `advisor_subscription/advisors/credit_card_offers/models.py`**

Strip optional markdown code fences and extract the outermost JSON object (same pattern as `expense_report/narrative.py`). Validate via `CreditCardDealsReport.model_validate_json(...)`. Require at least 1 credit card deal (`ValueError` if empty), sort `credit_card_deals` by `rank`, cap to 8 (renumbering `1..N`), strip whitespace on `source_urls`, and cap `bonus_non_card_deals` to 3.

- [ ] **Step 4: Run tests to verify pass**

Run: `rtk uv run pytest tests/unit/advisors/credit_card_offers/test_models.py -v`
Expected: PASS.

---

### Task 4: Email-Safe HTML/Text Renderer & `SKILL.md` Playbook

**Files:**
- Create: `advisor_subscription/advisors/credit_card_offers/templates.py`
- Create: `advisor_subscription/advisors/credit_card_offers/SKILL.md`
- Test: `tests/unit/advisors/credit_card_offers/test_templates.py`

**Interfaces:**
- Consumes: `CreditCardDealsReport`, `CreditCardDeal`, `BonusNonCardDeal` from `models.py`; `EmailPayload` from `advisor_subscription.core.plugin`.
- Produces:
  - `render_monthly_deals_email(report: CreditCardDealsReport) -> EmailPayload`
  - `advisor_subscription/advisors/credit_card_offers/SKILL.md` (loadable via `load_skill_markdown()`)

- [ ] **Step 1: Write failing tests in `tests/unit/advisors/credit_card_offers/test_templates.py`**

```python
def test_render_email_has_top_3_picks_plus_5_more_and_muted_non_card_footer():
    # Render a report with 8 credit cards (ranks 1..8) and 2 bonus_non_card_deals.
    # Assert subject includes report.month and Simplified Chinese title.
    # Assert Top 3 callout section, ranked comparison table of all 8 cards, and per-deal notes exist.
    # Assert non-card section appears AFTER all credit card deals, in a separate muted container
    # (smaller font size / muted color) and never inside the main credit card table.

def test_render_email_omits_non_card_section_when_empty():
    # Render report with bonus_non_card_deals=[].
    # Assert footer heading for non-card deals does not appear in html_body or text_body.

def test_render_email_escapes_html_and_drops_unsafe_urls():
    # Include '<script>alert(1)</script>' in card_name/why_ranked and 'javascript:alert(1)' in source_urls.
    # Assert '<script>' is escaped and 'javascript:' never appears in an href attribute.

def test_skill_markdown_loads_cleanly_and_contains_required_rules():
    # load_skill_markdown(Path('advisor_subscription/advisors/credit_card_offers/SKILL.md'))
    # Assert mentions Prince of Travel, Frugal Flyer, Great Canadian Rebates, CreditCardGenius,
    # Rewards Canada, Top 3 + 5 more (8 total), Simplified Chinese with English terms,
    # and strictly separating bonus_non_card_deals (max 3).
```

- [ ] **Step 2: Run tests to verify failure**

Run: `rtk uv run pytest tests/unit/advisors/credit_card_offers/test_templates.py -v`
Expected: FAIL (`ModuleNotFoundError`).

- [ ] **Step 3: Implement `templates.py` and `SKILL.md`**

- `templates.py`:
  - Subject format: `加拿大信用卡开卡奖励月报 ({YYYY年M月})` (e.g., `加拿大信用卡开卡奖励月报 (2026年5月)`).
  - Email-safe inline CSS (`max-width: 680px` layout matching `core/email.py` visual polish):
    1. Header banner + executive summary.
    2. **本月 Top 3 必看推荐** callout cards for ranks #1–#3 (with historical-status badge: `历史新高` / `高于常规` / `常规` / `待确认`, rebate badge, welcome bonus, annual fee, minimum spend).
    3. **完整排行榜（Top 1–8）** compact comparison table for all ranked credit card deals (strictly credit cards).
    4. **详细点评与来源** concise notes for ranks #1–#8 with sanitized `http://`/`https://` source links (`html.escape` on all dynamic strings).
    5. **附：本月偶遇的站外非信用卡神单（仅供参考）** — rendered **only** when `bonus_non_card_deals` is non-empty, placed below a divider at the very bottom in a low-contrast muted box (`font-size:12px`, `color:#64748b`, `background-color:#f8fafc`), clearly subordinate to the credit card report.
  - Plain-text fallback (`text_body`) mirroring the same hierarchy.
- `SKILL.md`:
  - Instructs the agent to batch tool calls efficiently within `MAX_TOOL_TURNS = 10`:
    1. Search current month's Canadian credit card best-offer roundups & historical highs (`princeoftravel.com`, `frugalflyer.ca`, `rewardscanada.ca`, `creditcardgenius.ca`).
    2. Extract live rebate pages (`greatcanadianrebates.ca`, `frugalflyer.ca`, `creditcardgenius.ca`) to verify current stackable cash rebates.
    3. Rank strictly **8 Canadian credit card deals** (Top 3 + 5 more) from best to worst: historically elevated / all-time high > stackable third-party cash rebates > flight-redemption points > hotel points > historically exceptional cash back/other.
    4. Collect up to 3 truly standout ("insane") non-credit-card deals *only* if seen incidentally during research (never spend extra searches on them; return `[]` if none stand out).
    5. Output strictly one valid `CreditCardDealsReport` JSON object in **Simplified Chinese**, preserving English card names, issuers, points programs, and portal terms (`Avion points`, `Aeroplan`, `Great Canadian Rebates`, `FYF`, etc.), with real source URLs from tool outputs.

- [ ] **Step 4: Run tests to verify pass**

Run: `rtk uv run pytest tests/unit/advisors/credit_card_offers/test_templates.py -v`
Expected: PASS.

---

### Task 5: `CreditCardOffersAdvisor` Plugin, Registry Wiring & End-to-End Verification

**Files:**
- Create: `advisor_subscription/advisors/credit_card_offers/plugin.py`
- Modify: `advisor_subscription/advisors/__init__.py:1-17`
- Test: `tests/unit/advisors/credit_card_offers/test_plugin.py`

**Interfaces:**
- Consumes: `AdvisorPlugin`, `EmailPayload`, `RuntimeContext` (`core/plugin.py`); `SkillRunner`, `load_skill_markdown` (`core/runner.py`); `TavilyClient` (`tavily.py`); `build_credit_card_offers_tools` (`tools.py`); `parse_credit_card_deals_report` (`models.py`); `render_monthly_deals_email` (`templates.py`).
- Produces:
  - `CreditCardOffersAdvisor(client_factory: Callable[[AdvisorSettings], TavilyClient] | None = None, skill_path: Path | None = None)` with `name = 'credit_card_offers'`, `jobs = {'monthly_deals'}`, `execute(job, payload, ctx) -> EmailPayload`.
  - Registered in `build_default_registry()` alongside `ExpenseReportAdvisor`.

- [ ] **Step 1: Write failing tests in `tests/unit/advisors/credit_card_offers/test_plugin.py`**

```python
def test_registry_registers_credit_card_offers_and_dispatches_monthly_deals():
    # Mock LLMProvider executing 1 web_search tool call + returning valid CreditCardDealsReport JSON.
    # Mock TavilyClient via client_factory.
    # Assert EmailPayload subject uses current America/Toronto month (e.g., 2026-05 -> '2026年5月')
    # and html_body contains the ranked credit card deals.

def test_plugin_honors_explicit_target_month_override():
    # Pass payload={'target_month': '2026-06'} and assert prompt/report targets '2026-06'.

def test_plugin_raises_and_logs_redacted_error_when_tavily_key_missing(caplog):
    # Empty tavily_api_key -> raises ValueError, logs ERROR with advisor/job/month and no secrets.

def test_plugin_raises_and_logs_redacted_error_on_llm_or_parse_failure(caplog):
    # LLM returns invalid JSON or raises httpx.HTTPStatusError -> re-raises after logging ERROR
    # containing advisor, job, target_month, error_type, without raw body or API key.

def test_cli_preview_supports_credit_card_offers_without_sending_email(tmp_path, monkeypatch):
    # Invoke cli.main(['preview', '--advisor', 'credit_card_offers', '--job', 'monthly_deals', '--output', ...])
    # with mocked LLM + Tavily client and assert HTML file written and no SMTP called.
```

- [ ] **Step 2: Run tests to verify failure**

Run: `rtk uv run pytest tests/unit/advisors/credit_card_offers/test_plugin.py -v`
Expected: FAIL (`ModuleNotFoundError` / `ValueError: Unknown advisor: credit_card_offers`).

- [ ] **Step 3: Implement `plugin.py` and register in `advisor_subscription/advisors/__init__.py`**

- `plugin.py`:
  - Determine `target_month`: `payload.get('target_month')` if provided (validated as `YYYY-MM`), otherwise `ctx.now_utc.astimezone(ZoneInfo(ctx.settings.timezone)).strftime('%Y-%m')` (current month, matching the 2nd-of-month schedule).
  - Validate `ctx.llm is not None` and `ctx.settings.tavily_api_key.get_secret_value().strip()` is non-empty (when using default `client_factory`).
  - Run `SkillRunner(ctx.llm).run(skill_markdown, user_prompt, tools)`, parse with `parse_credit_card_deals_report()`, close `TavilyClient` in `finally`, and return `render_monthly_deals_email(report)`.
  - On any exception, log redacted `ERROR` (`advisor`, `job`, `target_month`, `error_type`, `status_code`) and re-raise.
- `advisor_subscription/advisors/__init__.py`: Register `CreditCardOffersAdvisor()` in `build_default_registry()`.

- [ ] **Step 4: Run full test suite & Ruff checks**

Run:
```sh
rtk uv run pytest tests/unit/ -v
rtk uvx ruff check advisor_subscription tests
rtk uvx ruff format --check advisor_subscription tests
```
Expected: All unit tests PASS, Ruff check & format clean with 0 errors.
