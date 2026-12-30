"""Read-only ToolSpec builders exposing deterministic expense calculations to the LLM."""

from datetime import date, datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

from advisor_subscription.advisors.expense_report.calculators import (
    audit_logging_and_hygiene,
    compute_annual_savings_goal,
    compute_category_comparisons,
    compute_monthly_overview,
    compute_quarterly_reconciliation,
)
from advisor_subscription.advisors.expense_report.dates import (
    _parse_month,
    month_utc_bounds,
    same_month_last_year,
    trailing_month_keys,
)
from advisor_subscription.advisors.expense_report.mongo_ro import CadExpense, ReadOnlyMongoStore
from advisor_subscription.core.llm.base import ToolSpec

_MAX_QUERY_LIMIT = 50
_DEFAULT_QUERY_LIMIT = 20
_VALID_SORT_BY = frozenset({'amount_desc', 'date_asc'})


def _expense_to_utc(exp: CadExpense) -> datetime:
    """Normalize a CadExpense timestamp to timezone-aware UTC."""
    if exp.created_at.tzinfo is None:
        return exp.created_at.replace(tzinfo=timezone.utc)
    return exp.created_at.astimezone(timezone.utc)


def _serialize_transaction(exp: CadExpense, tz: ZoneInfo) -> dict[str, Any]:
    """Serialize a CadExpense into a sanitized, PII-free dictionary for LLM consumption."""
    created_utc = _expense_to_utc(exp)
    return {
        'date_et': created_utc.astimezone(tz).strftime('%Y-%m-%d'),
        'created_at_utc': created_utc.isoformat(),
        'category': exp.category,
        'transaction_type': exp.transaction_type,
        'amount_cad': round(exp.amount, 2),
        'merchant': exp.merchant,
        'description': exp.description,
        'recurring_payment': exp.recurring_payment,
    }


def _require_str(args: dict[str, Any], key: str) -> str:
    """Validate and return a required string argument."""
    value = args.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'Argument {key!r} must be a non-empty YYYY-MM string')
    return value.strip()


def _run_query_month_transactions(store: ReadOnlyMongoStore, tz_name: str, tz: ZoneInfo, args: dict[str, Any]) -> dict[str, Any]:
    """Validate arguments and return sanitized, sorted, limited monthly transactions."""
    month = _require_str(args, 'month')
    category = args.get('category')
    if category is not None and not isinstance(category, str):
        raise ValueError("Argument 'category' must be a string when provided")
    sort_by = args.get('sort_by', 'amount_desc')
    if sort_by not in _VALID_SORT_BY:
        raise ValueError(f"Argument 'sort_by' must be one of {sorted(_VALID_SORT_BY)}")
    raw_limit = args.get('limit', _DEFAULT_QUERY_LIMIT)
    if not isinstance(raw_limit, int) or isinstance(raw_limit, bool) or raw_limit < 1:
        raise ValueError("Argument 'limit' must be a positive integer")
    limit = min(raw_limit, _MAX_QUERY_LIMIT)

    start_utc, end_utc = month_utc_bounds(month, tz_name)
    expenses = store.fetch_cad_expenses(start_utc, end_utc)
    if category:
        norm_cat = category.strip().casefold()
        expenses = [exp for exp in expenses if exp.category.casefold() == norm_cat]

    ordered = (
        sorted(expenses, key=lambda exp: (-exp.amount, _expense_to_utc(exp))) if sort_by == 'amount_desc' else sorted(expenses, key=_expense_to_utc)
    )
    selected = ordered[:limit]
    return {
        'month': month,
        'category': category,
        'sort_by': sort_by,
        'limit': limit,
        'total_matching': len(ordered),
        'count': len(selected),
        'transactions': [_serialize_transaction(exp, tz) for exp in selected],
    }


def _run_annual_savings_goal(
    store: ReadOnlyMongoStore,
    tz_name: str,
    default_goal_cad: float,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Validate arguments and compute YTD annual CAD savings goal progress."""
    as_of_month = _require_str(args, 'as_of_month')
    year, _ = _parse_month(as_of_month)
    raw_goal = args.get('annual_goal_cad')
    if raw_goal is None:
        goal_cad = default_goal_cad
    elif isinstance(raw_goal, (int, float)) and not isinstance(raw_goal, bool):
        goal_cad = float(raw_goal)
    else:
        raise ValueError("Argument 'annual_goal_cad' must be a number when provided")

    ytd_start_utc, _ = month_utc_bounds(f'{year:04d}-01', tz_name)
    _, as_of_end_utc = month_utc_bounds(as_of_month, tz_name)
    ytd_expenses = store.fetch_cad_expenses(ytd_start_utc, as_of_end_utc)
    balances = store.fetch_balances()
    return compute_annual_savings_goal(
        as_of_month=as_of_month,
        ytd_expenses=ytd_expenses,
        balances=balances,
        annual_goal_cad=goal_cad,
        tz_name=tz_name,
    )


def build_expense_report_tools(
    store: ReadOnlyMongoStore,
    tz_name: str = 'America/Toronto',
    default_goal_cad: float = 50000.0,
    expected_min_monthly_paychecks: int = 4,
    as_of_date: date | None = None,
) -> list[ToolSpec]:
    """Build the 6 read-only, PII-stripped ToolSpec definitions for ExpenseReportAdvisor."""
    tz = ZoneInfo(tz_name)

    def _get_monthly_overview(args: dict[str, Any]) -> dict[str, Any]:
        month = _require_str(args, 'month')
        start_utc, end_utc = month_utc_bounds(month, tz_name)
        expenses = store.fetch_cad_expenses(start_utc, end_utc)
        return compute_monthly_overview(month, expenses)

    def _get_category_comparisons(args: dict[str, Any]) -> dict[str, Any]:
        month = _require_str(args, 'month')
        keys = [month, *trailing_month_keys(month, 6), same_month_last_year(month)]
        expenses_by_month: dict[str, list[CadExpense]] = {}
        for key in dict.fromkeys(keys):
            start_utc, end_utc = month_utc_bounds(key, tz_name)
            expenses_by_month[key] = store.fetch_cad_expenses(start_utc, end_utc)
        return compute_category_comparisons(month, expenses_by_month)

    def _audit_logging_and_hygiene(args: dict[str, Any]) -> dict[str, Any]:
        month = _require_str(args, 'month')
        start_utc, end_utc = month_utc_bounds(month, tz_name)
        month_expenses = store.fetch_cad_expenses(start_utc, end_utc)
        schedules = store.fetch_active_cad_schedules(start_utc, end_utc)
        cash = store.fetch_cash_status()
        effective_as_of = as_of_date if as_of_date is not None else datetime.now(tz).date()
        return audit_logging_and_hygiene(
            month=month,
            month_expenses=month_expenses,
            schedules=schedules,
            cash=cash,
            as_of_date=effective_as_of,
            expected_min_monthly_paychecks=expected_min_monthly_paychecks,
        )

    def _query_month_transactions(args: dict[str, Any]) -> dict[str, Any]:
        return _run_query_month_transactions(store, tz_name, tz, args)

    def _get_quarterly_reconciliation(args: dict[str, Any]) -> dict[str, Any]:
        quarter_end_month = _require_str(args, 'quarter_end_month')
        balances = store.fetch_balances()
        return compute_quarterly_reconciliation(
            quarter_end_month=quarter_end_month,
            balances=balances,
            fetch_expenses_fn=store.fetch_cad_expenses,
            tz_name=tz_name,
        )

    def _get_annual_savings_goal_progress(args: dict[str, Any]) -> dict[str, Any]:
        return _run_annual_savings_goal(store, tz_name, default_goal_cad, args)

    return [
        ToolSpec(
            name='get_monthly_overview',
            description='Compute deterministic CAD totals, earnings, living spending, investment, fixed/discretionary split, and savings rate for a month.',
            json_schema={
                'type': 'object',
                'properties': {'month': {'type': 'string', 'description': 'Target calendar month in YYYY-MM format (America/Toronto).'}},
                'required': ['month'],
                'additionalProperties': False,
            },
            handler=_get_monthly_overview,
        ),
        ToolSpec(
            name='get_category_comparisons',
            description='Compare a month category net CAD totals against prior month (MoM), same month last year (YoY), and trailing 6-month average.',
            json_schema={
                'type': 'object',
                'properties': {'month': {'type': 'string', 'description': 'Target calendar month in YYYY-MM format (America/Toronto).'}},
                'required': ['month'],
                'additionalProperties': False,
            },
            handler=_get_category_comparisons,
        ),
        ToolSpec(
            name='audit_logging_and_hygiene',
            description='Run deterministic checks for flipped earning debits, missing salary entries, missed recurring schedules, duplicates, and stale cash.',
            json_schema={
                'type': 'object',
                'properties': {'month': {'type': 'string', 'description': 'Target calendar month in YYYY-MM format (America/Toronto).'}},
                'required': ['month'],
                'additionalProperties': False,
            },
            handler=_audit_logging_and_hygiene,
        ),
        ToolSpec(
            name='query_month_transactions',
            description='Return sanitized, PII-free CAD transactions for a month with optional category filter, sort order, and limit (max 50).',
            json_schema={
                'type': 'object',
                'properties': {
                    'month': {'type': 'string', 'description': 'Target calendar month in YYYY-MM format (America/Toronto).'},
                    'category': {'type': 'string', 'description': 'Optional exact category name to filter transactions.'},
                    'sort_by': {'type': 'string', 'enum': ['amount_desc', 'date_asc'], 'description': 'Sort order for returned transactions.'},
                    'limit': {'type': 'integer', 'minimum': 1, 'maximum': _MAX_QUERY_LIMIT, 'description': 'Maximum transactions to return (<= 50).'},
                },
                'required': ['month'],
                'additionalProperties': False,
            },
            handler=_query_month_transactions,
        ),
        ToolSpec(
            name='get_quarterly_reconciliation',
            description='Reconcile a quarter-end CAD balance snapshot against the most recent prior snapshot using fixed closing windows.',
            json_schema={
                'type': 'object',
                'properties': {
                    'quarter_end_month': {
                        'type': 'string',
                        'description': 'Quarter-end month in YYYY-MM format ending in 03, 06, 09, or 12.',
                    }
                },
                'required': ['quarter_end_month'],
                'additionalProperties': False,
            },
            handler=_get_quarterly_reconciliation,
        ),
        ToolSpec(
            name='get_annual_savings_goal_progress',
            description='Compute YTD progress toward the annual CAD savings goal using bank delta + investments or transaction-implied fallback.',
            json_schema={
                'type': 'object',
                'properties': {
                    'as_of_month': {'type': 'string', 'description': 'Ending calendar month in YYYY-MM format for YTD calculation.'},
                    'annual_goal_cad': {'type': 'number', 'description': 'Optional annual savings goal override in CAD.'},
                },
                'required': ['as_of_month'],
                'additionalProperties': False,
            },
            handler=_get_annual_savings_goal_progress,
        ),
    ]
