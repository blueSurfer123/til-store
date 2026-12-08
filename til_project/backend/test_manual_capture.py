"""Tests for the manual-capture payment flow.

Under manual capture the browser's confirm only AUTHORISES the card (a hold); the server
captures the money in confirm_payment_intent, after every guard has passed. An abandoned
checkout therefore leaves an uncaptured authorisation that expires on its own - no charge,
nothing to refund - which is what makes the pay/checkout flow safe without a Stripe webhook.
"""
from decimal import Decimal
from unittest.mock import patch

import stripe
from django.test import SimpleTestCase, override_settings
from stripe import StripeObject

from backend.payments import cancel_payment_intent, confirm_payment_intent, create_payment_intent


def _stripe(**fields):
    """A real stripe object (not a dict / SimpleNamespace) so tests exercise the same type
    production does - attribute access works, .get() raises, nested metadata is a StripeObject
    with .to_dict(). A fake dict here is exactly what hid the webhook .get() bug."""
    return StripeObject.construct_from(fields, key=None)


@override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
class ManualCaptureCreateTests(SimpleTestCase):
    @patch("backend.payments.stripe.PaymentIntent.create")
    def test_intent_is_created_with_manual_capture(self, mock_create):
        mock_create.return_value = _stripe(client_secret="cs", id="pi_1")
        create_payment_intent(Decimal("20.00"), "AUD", metadata={"user_id": "1"})
        self.assertEqual(mock_create.call_args.kwargs["capture_method"], "manual")


@override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
class ManualCaptureConfirmTests(SimpleTestCase):
    def _intent(self, **kw):
        base = dict(status="requires_capture", amount=2000, currency="aud",
                    id="pi_x", metadata={"user_id": "5"}, latest_charge=None)
        base.update(kw)
        return _stripe(**base)

    @patch("backend.payments.stripe.PaymentIntent.capture")
    @patch("backend.payments.stripe.PaymentIntent.retrieve")
    def test_an_authorized_intent_is_captured_on_success(self, mock_retrieve, mock_capture):
        mock_retrieve.return_value = self._intent()
        result = confirm_payment_intent("pi_x", Decimal("20.00"), "AUD", user_id=5)
        self.assertEqual(result["outcome"], "success")
        self.assertEqual(result["payment_provider_ref"], "pi_x")
        mock_capture.assert_called_once_with("pi_x")

    @patch("backend.payments.stripe.PaymentIntent.capture", side_effect=stripe.error.StripeError("x"))
    @patch("backend.payments.stripe.PaymentIntent.retrieve")
    def test_a_capture_failure_is_reported_as_failure(self, mock_retrieve, mock_capture):
        mock_retrieve.return_value = self._intent()
        result = confirm_payment_intent("pi_x", Decimal("20.00"), "AUD", user_id=5)
        self.assertEqual(result["outcome"], "failure")

    @patch("backend.payments.stripe.Refund.create")
    @patch("backend.payments.stripe.PaymentIntent.cancel")
    @patch("backend.payments.stripe.PaymentIntent.capture")
    @patch("backend.payments.stripe.PaymentIntent.retrieve")
    def test_amount_mismatch_cancels_the_authorization_not_refund(
        self, mock_retrieve, mock_capture, mock_cancel, mock_refund
    ):
        mock_retrieve.return_value = self._intent(amount=9999)   # total changed since authorising
        result = confirm_payment_intent("pi_x", Decimal("20.00"), "AUD", user_id=5)
        self.assertEqual(result["outcome"], "failure")
        mock_cancel.assert_called_once_with("pi_x")
        mock_refund.assert_not_called()   # nothing captured, so nothing to refund
        mock_capture.assert_not_called()

    @patch("backend.payments.stripe.PaymentIntent.capture")
    @patch("backend.payments.stripe.PaymentIntent.retrieve")
    def test_a_canceled_intent_is_rejected_and_not_captured(self, mock_retrieve, mock_capture):
        mock_retrieve.return_value = self._intent(status="canceled")
        result = confirm_payment_intent("pi_x", Decimal("20.00"), "AUD", user_id=5)
        self.assertEqual(result["outcome"], "failure")
        mock_capture.assert_not_called()

    @patch("backend.payments.stripe.PaymentIntent.capture")
    @patch("backend.payments.stripe.PaymentIntent.retrieve")
    def test_an_already_captured_succeeded_intent_is_accepted_without_recapture(
        self, mock_retrieve, mock_capture
    ):
        # an auto-capture / already-captured intent is still honoured, but not captured again
        mock_retrieve.return_value = self._intent(status="succeeded")
        result = confirm_payment_intent("pi_x", Decimal("20.00"), "AUD", user_id=5)
        self.assertEqual(result["outcome"], "success")
        mock_capture.assert_not_called()


class CancelAuthorizationTests(SimpleTestCase):
    @override_settings(STRIPE_SECRET_KEY="")
    @patch("backend.payments.stripe.PaymentIntent.cancel")
    def test_cancel_is_a_noop_in_mock_mode(self, mock_cancel):
        result = cancel_payment_intent("pi_x")
        self.assertEqual(result["outcome"], "success")
        mock_cancel.assert_not_called()

    @override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
    @patch("backend.payments.stripe.PaymentIntent.cancel")
    def test_cancel_releases_a_real_authorization(self, mock_cancel):
        result = cancel_payment_intent("pi_x")
        self.assertEqual(result["outcome"], "success")
        mock_cancel.assert_called_once_with("pi_x")

    @override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
    @patch("backend.payments.stripe.PaymentIntent.cancel", side_effect=stripe.error.StripeError("x"))
    def test_cancel_failure_is_reported(self, mock_cancel):
        result = cancel_payment_intent("pi_x")
        self.assertEqual(result["outcome"], "failure")

    @override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
    @patch("backend.payments.stripe.PaymentIntent.cancel")
    @patch("backend.payments.stripe.PaymentIntent.retrieve")
    def test_cancel_refuses_an_intent_owned_by_another_user(self, mock_retrieve, mock_cancel):
        # the id is taken from the request body; an intent whose metadata says user 999
        # must not be released on behalf of user 1 (griefing another user's pending hold)
        mock_retrieve.return_value = _stripe(metadata={"user_id": "999"})
        result = cancel_payment_intent("pi_x", user_id=1)
        self.assertEqual(result["outcome"], "failure")
        mock_cancel.assert_not_called()

    @override_settings(STRIPE_SECRET_KEY="sk_test_dummy")
    @patch("backend.payments.stripe.PaymentIntent.cancel")
    @patch("backend.payments.stripe.PaymentIntent.retrieve")
    def test_cancel_releases_the_owners_own_intent(self, mock_retrieve, mock_cancel):
        mock_retrieve.return_value = _stripe(metadata={"user_id": "1"})
        result = cancel_payment_intent("pi_x", user_id=1)
        self.assertEqual(result["outcome"], "success")
        mock_cancel.assert_called_once_with("pi_x")
