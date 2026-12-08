"""Sale pricing helpers.

A sale is a store wide percentage discount (see the Sale model). These helpers
keep the "what does this cost right now" logic in one place so the storefront,
order creation and cart checkout all price the same way.
"""
from decimal import Decimal

from .models import Sale


def current_sale():
    """The active sale, or None. Thin wrapper so callers don't import the model."""
    return Sale.current()


def discounted(base_price, sale):
    """The base (AUD) price after the sale, as a Decimal and not yet rounded.

    A percentage discount is currency agnostic, so we discount the base price and
    let convert() round to the buyer's currency. With no sale the price is unchanged.
    """
    base = Decimal(str(base_price))
    if sale is None:
        return base
    return base * (Decimal(100) - sale.percent_off) / Decimal(100)
