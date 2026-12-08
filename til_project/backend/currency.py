"""
Currency conversion backed by the Frankfurter exchange-rate API (external API).

Frankfurter (https://frankfurter.dev) publishes the European Central Bank's daily
reference rates. It is free and needs no API key, so there is no secret to manage.

All game prices are stored in AUD. The server fetches AUD-based rates, caches them
(the ECB only updates once per working day), and exposes them at
GET /api/currency/rates/ so the frontend can display prices in the viewer's
preferred currency. Other backend code (e.g. order creation) can call convert().
"""
import json
from decimal import ROUND_HALF_UP, Decimal
from urllib.error import URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.core.cache import cache
from rest_framework import status
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response

BASE_CURRENCY = "AUD"
SUPPORTED_CURRENCIES = ("AUD", "USD", "EUR", "GBP", "JPY", "CNY", "NZD", "CAD")
# Currencies whose smallest unit is the whole currency (no cents).
ZERO_DECIMAL_CURRENCIES = {"JPY"}

CACHE_KEY = "currency:rates"
# Last successful response, kept much longer so a Frankfurter outage still serves
# slightly old rates instead of breaking every price on the site.
STALE_CACHE_KEY = "currency:rates:stale"
STALE_CACHE_SECONDS = 7 * 24 * 60 * 60
REQUEST_TIMEOUT_SECONDS = 5
# A real Frankfurter response is a few hundred bytes. Anything far bigger is not a
# rates payload, so stop reading instead of loading it all into memory.
MAX_RESPONSE_BYTES = 64 * 1024


class CurrencyServiceUnavailable(Exception):
    """Raised when no rates can be fetched and none are cached."""


def _fetch_rates():
    targets = [code for code in SUPPORTED_CURRENCIES if code != BASE_CURRENCY]
    query = urlencode({"base": BASE_CURRENCY, "symbols": ",".join(targets)})
    request = Request(
        f"{settings.EXCHANGE_RATE_API_URL}?{query}",
        headers={"Accept": "application/json", "User-Agent": "TIL-Store/1.0"},
    )
    with urlopen(request, timeout=REQUEST_TIMEOUT_SECONDS) as response:
        raw = response.read(MAX_RESPONSE_BYTES + 1)
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("Exchange-rate response is too large.")
    payload = json.loads(raw)

    rates = {code: str(rate) for code, rate in payload["rates"].items() if code in targets}
    rates[BASE_CURRENCY] = "1"
    return {"base": BASE_CURRENCY, "date": payload["date"], "rates": rates}


def get_rates():
    """Return {"base", "date", "rates": {code: "rate"}} using the cache when possible."""
    data = cache.get(CACHE_KEY)
    if data is not None:
        return data

    try:
        data = _fetch_rates()
    except (URLError, TimeoutError, ValueError, KeyError) as error:
        stale = cache.get(STALE_CACHE_KEY)
        if stale is not None:
            return stale
        raise CurrencyServiceUnavailable("Exchange rates are unavailable right now.") from error

    cache.set(CACHE_KEY, data, settings.EXCHANGE_RATE_CACHE_SECONDS)
    cache.set(STALE_CACHE_KEY, data, STALE_CACHE_SECONDS)
    return data


def convert(amount, to_currency):
    """Convert an AUD amount to to_currency, rounded to that currency's minor unit."""
    to_currency = to_currency.upper()
    if to_currency not in SUPPORTED_CURRENCIES:
        raise ValueError(f"Unsupported currency: {to_currency}")

    amount = Decimal(str(amount))
    if to_currency != BASE_CURRENCY:
        # The upstream API can leave out a currency. Treat that like an outage so
        # callers fall back to AUD instead of crashing with a KeyError.
        rate = get_rates()["rates"].get(to_currency)
        if rate is None:
            raise CurrencyServiceUnavailable(f"No exchange rate for {to_currency} right now.")
        amount *= Decimal(rate)

    places = Decimal("1") if to_currency in ZERO_DECIMAL_CURRENCIES else Decimal("0.01")
    return amount.quantize(places, rounding=ROUND_HALF_UP)


@api_view(["GET"])
@permission_classes([AllowAny])
def api_exchange_rates(request):
    try:
        data = get_rates()
    except CurrencyServiceUnavailable as error:
        return Response({"detail": str(error)}, status=status.HTTP_503_SERVICE_UNAVAILABLE)
    return Response({**data, "supported": list(SUPPORTED_CURRENCIES)})
