"""Read-only MongoDB store enforcing CAD-only queries and PII stripping."""

from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from typing import TYPE_CHECKING, Self

from pymongo import ASCENDING, DESCENDING, MongoClient

if TYPE_CHECKING:
    from pymongo.database import Database

    from advisor_subscription.core.config import AdvisorSettings

CAD_CURRENCY_FILTER: dict = {'$or': [{'currency': 'CAD'}, {'currency': {'$exists': False}}]}


@dataclass(frozen=True)
class CadExpense:
    """Sanitized CAD transaction record (postal_code is strictly for deterministic CSV, never LLM tools)."""

    amount: float
    category: str
    transaction_type: str
    created_at: datetime
    merchant: str | None
    description: str | None
    recurring_payment: bool
    postal_code: str | None = None


@dataclass(frozen=True)
class BalanceSnapshot:
    """CAD bank balance snapshot (ignores rmb_balance)."""

    cad_balance: float
    record_time: datetime
    note: str | None


@dataclass(frozen=True)
class ScheduleRecord:
    """CAD recurring payment schedule record."""

    name: str
    amount: float
    transaction_type: str
    category: str
    merchant: str | None
    frequency: str
    monthly_dates: list[int] | None
    start_date: datetime
    end_date: datetime | None


@dataclass(frozen=True)
class CashStatus:
    """Current physical cash balance status."""

    balance: float
    last_updated_date: date | None
    recent_transaction_count: int


def _to_utc(value: datetime | date | str) -> datetime:
    """Normalize a datetime, date, or ISO string to timezone-aware UTC."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    elif isinstance(value, date) and not isinstance(value, datetime):
        return datetime.combine(value, time.min, tzinfo=timezone.utc)
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _to_date(value: date | datetime | str | None) -> date | None:
    """Normalize a date, datetime, or ISO string to a calendar date."""
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return datetime.fromisoformat(value).date()


class ReadOnlyMongoStore:
    """Strictly read-only access layer over HomeApp MongoDB collections."""

    def __init__(self, db: 'Database') -> None:
        self._db = db
        self._client: MongoClient | None = None

    @classmethod
    def from_settings(cls, settings: 'AdvisorSettings') -> Self:
        """Construct a ReadOnlyMongoStore from AdvisorSettings."""
        uri = settings.mongo_ro_uri.get_secret_value()
        if not uri:
            raise ValueError('mongo_ro_uri must be configured')
        client = MongoClient(uri, tz_aware=True)
        store = cls(client[settings.mongo_database])
        store._client = client
        return store

    def close(self) -> None:
        """Close the underlying MongoClient if owned by this store."""
        if self._client is not None:
            self._client.close()

    def fetch_cad_expenses(self, start_utc: datetime, end_utc: datetime) -> list[CadExpense]:
        """Fetch CAD-only expense and earning transactions within [start_utc, end_utc]."""
        start = _to_utc(start_utc)
        end = _to_utc(end_utc)
        query = {
            '$and': [
                {'created_at': {'$gte': start, '$lte': end}},
                CAD_CURRENCY_FILTER,
            ]
        }
        cursor = self._db.expense.find(query).sort('created_at', ASCENDING)
        return [
            CadExpense(
                amount=float(doc['amount']),
                category=str(doc['category']),
                transaction_type=str(doc['transaction_type']),
                created_at=_to_utc(doc['created_at']),
                merchant=doc.get('merchant'),
                description=doc.get('description'),
                recurring_payment=bool(doc.get('recurring_payment', False)),
                postal_code=doc.get('postal_code'),
            )
            for doc in cursor
        ]

    def fetch_balances(self) -> list[BalanceSnapshot]:
        """Fetch all CAD balance snapshots ordered newest first."""
        cursor = self._db.balance.find({}).sort('record_time', DESCENDING)
        return [
            BalanceSnapshot(
                cad_balance=float(doc.get('cad_balance', 0.0)),
                record_time=_to_utc(doc['record_time']),
                note=doc.get('note'),
            )
            for doc in cursor
        ]

    def fetch_active_cad_schedules(self, start_utc: datetime, end_utc: datetime) -> list[ScheduleRecord]:
        """Fetch CAD payment schedules overlapping [start_utc, end_utc]."""
        start = _to_utc(start_utc)
        end = _to_utc(end_utc)
        query = {
            '$and': [
                CAD_CURRENCY_FILTER,
                {'start_date': {'$lte': end}},
                {
                    '$or': [
                        {'end_date': None},
                        {'end_date': {'$exists': False}},
                        {'end_date': {'$gte': start}},
                    ]
                },
            ]
        }
        cursor = self._db.payment_schedule.find(query).sort('created_at', DESCENDING)
        return [
            ScheduleRecord(
                name=str(doc['name']),
                amount=float(doc['amount']),
                transaction_type=str(doc.get('transaction_type', 'Debit')),
                category=str(doc['category']),
                merchant=doc.get('merchant'),
                frequency=str(doc['frequency']),
                monthly_dates=list(doc['monthly_dates']) if doc.get('monthly_dates') is not None else None,
                start_date=_to_utc(doc['start_date']),
                end_date=_to_utc(doc['end_date']) if doc.get('end_date') is not None else None,
            )
            for doc in cursor
        ]

    def fetch_cash_status(self) -> CashStatus:
        """Fetch the current cash balance document and recent cash transaction count."""
        balance_doc = self._db.cash.find_one({'record_type': 'balance'})
        txn_count = int(self._db.cash.count_documents({'record_type': 'transaction'}))
        if balance_doc is None:
            return CashStatus(balance=0.0, last_updated_date=None, recent_transaction_count=txn_count)
        return CashStatus(
            balance=float(balance_doc.get('balance', 0.0)),
            last_updated_date=_to_date(balance_doc.get('last_updated_date')),
            recent_transaction_count=txn_count,
        )
