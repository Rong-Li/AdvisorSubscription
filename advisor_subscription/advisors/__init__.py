"""Advisor plugins package and default registry builder."""

from collections.abc import Callable

from advisor_subscription.advisors.credit_card_offers.plugin import CreditCardOffersAdvisor
from advisor_subscription.advisors.expense_report.mongo_ro import ReadOnlyMongoStore
from advisor_subscription.advisors.expense_report.plugin import ExpenseReportAdvisor
from advisor_subscription.core.config import AdvisorSettings
from advisor_subscription.core.plugin import PluginRegistry


def build_default_registry(
    store_factory: Callable[[AdvisorSettings], ReadOnlyMongoStore] | None = None,
) -> PluginRegistry:
    """Build a PluginRegistry populated with all active advisor plugins."""
    registry = PluginRegistry()
    registry.register(ExpenseReportAdvisor(store_factory=store_factory))
    registry.register(CreditCardOffersAdvisor())
    return registry
