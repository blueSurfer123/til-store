import stripe
from django.conf import settings

from .currency import ZERO_DECIMAL_CURRENCIES

# Every Stripe call gives up after STRIPE_TIMEOUT_SECONDS instead of the library's 80, with
# 5 seconds to connect. The library already retries network errors (max_network_retries),
# which is safe for refunds because they carry an idempotency key (see refund_payment).
stripe.default_http_client = stripe.RequestsClient(timeout=(5, settings.STRIPE_TIMEOUT_SECONDS))


def _minor_units(amount, currency):
    # Stripe wants an integer in the currency's smallest unit (cents, or whole yen).
    if currency.upper() in ZERO_DECIMAL_CURRENCIES:
        return int(amount)
    return int(amount * 100)


def create_payment_intent(amount, currency, metadata=None):
    """Create a PaymentIntent for the embedded Payment Element and return the client
    secret the browser needs to confirm the card. The card is collected and confirmed
    in the browser; fulfilment happens in checkout once the intent has succeeded.
    metadata (e.g. the user id) is stored on the intent and checked at fulfilment."""
    if amount <= 0:
        # free cart: nothing to charge, the browser skips Stripe and checks out directly
        return {"client_secret": None, "payment_intent_id": "free_no_charge", "free": True}
    if not settings.STRIPE_SECRET_KEY:
        # mock mode (no key configured): let the flow proceed without real Stripe
        return {"client_secret": "mock_client_secret", "payment_intent_id": "mock_provider", "free": False}

    stripe.api_key = settings.STRIPE_SECRET_KEY
    intent = stripe.PaymentIntent.create(
        amount=_minor_units(amount, currency),
        currency=currency.lower(),
        automatic_payment_methods={"enabled": True, "allow_redirects": "never"},
        # manual capture: the browser's confirm only AUTHORISES the card (places a hold);
        # the money is taken by our server in confirm_payment_intent, after every guard has
        # passed and we're about to record the order. If the browser never comes back (closed
        # tab, dropped connection) the authorisation simply expires uncaptured - no charge,
        # nothing to refund - so an abandoned checkout can never leave a captured-but-orphaned
        # payment. This is why the whole pay/checkout flow is safe without a Stripe webhook.
        capture_method="manual",
        metadata=metadata or {},            # who the intent was created for, checked at fulfilment
    )
    return {"client_secret": intent.client_secret, "payment_intent_id": intent.id, "free": False}


def confirm_payment_intent(payment_intent_id, amount, currency, user_id=None):
    """Verify an intent the browser confirmed before we hand over any games.

    Without a real key we are in mock mode (dev/tests) and accept anything. With a real
    key: "free_no_charge" is valid only when there is genuinely nothing to charge,
    "mock_provider" and other non-intent ids are rejected, and a real intent must have
    succeeded, belong to this user, and be for exactly this amount. If it is the user's
    own paid intent but the total has since changed, the charge is reversed. Replay
    (reusing a paid intent for a second cart) is caught at the call site."""
    if not settings.STRIPE_SECRET_KEY:
        # mock mode (no real stripe configured) - dev and tests only, no real money
        return {"outcome": "success", "payment_provider_ref": payment_intent_id or "mock_provider"}

    if payment_intent_id == "free_no_charge":
        # only a genuinely free cart, never a paid one dressed up as free
        if amount <= 0:
            return {"outcome": "success", "payment_provider_ref": "free_no_charge"}
        return {"outcome": "failure", "payment_provider_ref": ""}

    if not (payment_intent_id or "").startswith("pi_"):
        # "mock_provider" or any non-intent id is not acceptable once a real key is set
        return {"outcome": "failure", "payment_provider_ref": ""}

    stripe.api_key = settings.STRIPE_SECRET_KEY
    try:
        intent = stripe.PaymentIntent.retrieve(payment_intent_id, expand=["latest_charge"])
    except stripe.error.StripeError:
        return {"outcome": "failure", "payment_provider_ref": ""}

    # "requires_capture" = the browser authorised the card under manual capture and we
    # haven't taken the money yet; "succeeded" = already captured (an older auto-capture
    # intent, or one we captured on a previous call). Anything else (declined / unpaid /
    # canceled) has no money on it and is rejected.
    if intent.status not in ("succeeded", "requires_capture"):
        return {"outcome": "failure", "payment_provider_ref": ""}

    # a captured intent carries a charge; a manual-capture authorisation does not yet. A
    # refunded intent stays "succeeded" at Stripe, so without this an intent we reversed for
    # a stale total (or any refunded one) could be replayed for free - reject it.
    charge = getattr(intent, "latest_charge", None)
    if charge is not None and (getattr(charge, "refunded", False) or (getattr(charge, "amount_refunded", 0) or 0) > 0):
        return {"outcome": "failure", "payment_provider_ref": ""}

    metadata = getattr(intent, "metadata", {})
    if hasattr(metadata, "to_dict"):
        metadata = metadata.to_dict()
    user_ok = user_id is None or str(metadata.get("user_id", "")) == str(user_id)
    amount_ok = intent.amount == _minor_units(amount, currency) and intent.currency == currency.lower()
    if user_ok and amount_ok:
        if intent.status == "requires_capture":
            # every guard has passed and we're about to record the order, so take the money now
            try:
                stripe.PaymentIntent.capture(intent.id)
            except stripe.error.StripeError:
                return {"outcome": "failure", "payment_provider_ref": ""}
        return {"outcome": "success", "payment_provider_ref": intent.id}

    if user_ok and not amount_ok:
        # the user's own intent but the total changed in between (sale toggled, rates
        # refreshed, item removed elsewhere) - release it so they aren't out of pocket. An
        # authorisation is cancelled (never captured); an already-captured intent is refunded.
        try:
            if intent.status == "requires_capture":
                stripe.PaymentIntent.cancel(intent.id)
            else:
                stripe.Refund.create(payment_intent=intent.id)
        except stripe.error.StripeError:
            pass
    return {"outcome": "failure", "payment_provider_ref": ""}


def process_payment(order):
    if not settings.STRIPE_SECRET_KEY:
        return {"outcome": "success", "payment_provider_ref": "mock_provider"}

    if order.amount_payable <= 0:                      # free game: nothing to charge, Stripe rejects a 0 amount
        return {"outcome": "success", "payment_provider_ref": "free_no_charge"}

    stripe.api_key = settings.STRIPE_SECRET_KEY        # authenticate

    currency = order.currency.upper()
    if currency in ZERO_DECIMAL_CURRENCIES:
        amount = int(order.amount_payable)            # zero-decimal (e.g. JPY): whole units, no x100
    else:
        amount = int(order.amount_payable * 100)      # cents

    try:
        intent = stripe.PaymentIntent.create(         # call Stripe over the internet
            amount=amount,
            currency=currency.lower(),
            payment_method="pm_card_visa",            # test card that succeeds
            confirm=True,
            automatic_payment_methods={"enabled": True, "allow_redirects": "never"},
        )
    except stripe.error.StripeError:                  # network error, declined card, invalid request, etc.
        return {"outcome": "failure", "payment_provider_ref": ""}

    outcome = "success" if intent.status == "succeeded" else "failure"
    return {"outcome": outcome, "payment_provider_ref": intent.id}


def refund_payment(payment_provider_ref, amount, currency, idempotency_key=None):
    """Refund part or all of a PaymentIntent.

    idempotency_key makes retries safe: Stripe returns the first refund made with a key
    instead of creating another, so a retry after a timeout or a failed database save
    can't refund the same money twice.
    """
    if not settings.STRIPE_SECRET_KEY or payment_provider_ref in ("", "mock_provider", "free_no_charge"):
        return {"outcome": "success", "refund_ref": "mock_refund"}

    stripe.api_key = settings.STRIPE_SECRET_KEY

    currency = currency.upper()
    if currency in ZERO_DECIMAL_CURRENCIES:
        minor_amount = int(amount)                     # zero-decimal (e.g. JPY): whole units
    else:
        minor_amount = int(amount * 100)               # cents

    options = {"idempotency_key": idempotency_key} if idempotency_key else {}
    try:
        refund = stripe.Refund.create(                 # partial refund off the shared PaymentIntent
            payment_intent = payment_provider_ref,
            amount = minor_amount,
            **options,
        )
    except stripe.error.StripeError:                   # over-refund, already refunded, network error, etc.
        return {"outcome": "failure", "refund_ref": ""}

    outcome = "success" if refund.status in ("succeeded", "pending") else "failure"
    return {"outcome": outcome, "refund_ref": refund.id}


def cancel_payment_intent(payment_intent_id, user_id=None):
    """Release a manual-capture authorisation that was never captured (the buyer already
    owns the game, it was taken down, or a cart item went stale before settlement). Cancel,
    not refund: no money has moved on an authorisation, so there is nothing to give back -
    cancelling just drops the hold on the card. Mock/free refs and non-intent ids never
    placed a hold, so there is nothing to do.

    When user_id is given we only cancel an intent whose metadata says it belongs to that
    user - the id comes straight from the request body, so without this check anyone who
    learned another user's pi id could drop their pending hold by hitting a reject path."""
    if not settings.STRIPE_SECRET_KEY or not (payment_intent_id or "").startswith("pi_"):
        return {"outcome": "success"}

    stripe.api_key = settings.STRIPE_SECRET_KEY
    try:
        if user_id is not None:
            intent = stripe.PaymentIntent.retrieve(payment_intent_id)
            metadata = getattr(intent, "metadata", {})
            if hasattr(metadata, "to_dict"):
                metadata = metadata.to_dict()
            if str(metadata.get("user_id", "")) != str(user_id):
                # not this user's intent - don't touch someone else's hold
                return {"outcome": "failure"}
        stripe.PaymentIntent.cancel(payment_intent_id)
    except stripe.error.StripeError:   # already captured/canceled, network error, etc.
        return {"outcome": "failure"}
    return {"outcome": "success"}


class WebhookError(Exception):
    """The webhook payload could not be trusted (bad/missing signature, or no secret set)."""


def verify_webhook_event(payload, sig_header):
    """Authenticate a Stripe webhook. The endpoint is unauthenticated and csrf-exempt, so
    the signature IS the security boundary: construct_event recomputes the HMAC over the raw
    body with our signing secret and rejects anything that doesn't match (or is too old).
    Raises WebhookError on any failure; returns the parsed event as a plain dict on success."""
    if not settings.STRIPE_WEBHOOK_SECRET:
        # no secret configured (mock mode / misconfig): never trust an unsigned event
        raise WebhookError("webhook secret not configured")
    try:
        event = stripe.Webhook.construct_event(
            payload, sig_header, settings.STRIPE_WEBHOOK_SECRET
        )
    except (ValueError, stripe.error.SignatureVerificationError) as exc:
        raise WebhookError(str(exc))
    # construct_event returns a stripe.Event whose objects are NOT dicts in stripe>=16:
    # event.get(...) / charge.get(...) raise AttributeError, so a real signed event would
    # 500 the handler (tests missed this by patching this function to return a dict). Return
    # a plain, deep-converted dict so the view's dict access works.
    return event.to_dict()